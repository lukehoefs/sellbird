"""LHTech fork: LeadOcean discovery provider."""

import asyncio
import os
import subprocess
import sys

import httpx
import pytest

from sellbird.collectors import discover
from sellbird.collectors.discover import DiscoveryQuery, ProviderExhausted
from sellbird.collectors.leadocean import LeadOcean, keywords_for, location_filters

ENV = {"leadocean_api_key": "lo_test_key"}

SAMPLE = {
    "success": True,
    "data": [
        {"company_data": {
            "company_id": "60011306",
            "company_name": "Valleywide Plumbing",
            "company_domain": "valleywideplumbing.com",
            "company_industries": [{"name3": "Plumbing", "name2": "construction"}],
            "company_primary_address": {"city": "Phoenix", "state": "Arizona",
                                        "country_code": "US"},
        }},
        {"company_data": {"company_id": "2", "company_name": "No Site Co"}},
    ],
    "meta": {"count": 2},
}


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_registered():
    assert "leadocean" in discover.PROVIDERS
    p = discover.PROVIDERS["leadocean"]
    assert not p.configured({})
    assert p.configured(ENV)


def test_keywords_split_icp_phrase():
    assert keywords_for("Manufacturing (screen printing, 3PL, light manufacturing)") == [
        "Manufacturing", "screen printing", "3PL", "light manufacturing"]
    assert keywords_for("Home Services & Landscaping (plumbing, contractors)") == [
        "Home Services", "Landscaping", "plumbing", "contractors"]
    assert keywords_for("Logistics & Freight") == ["Logistics", "Freight"]
    assert keywords_for("roofing contractor") == ["roofing contractor"]


@pytest.mark.parametrize("place,expected", [
    ("Phoenix, Arizona", {"hqCity": ["Phoenix"], "hqState": ["Arizona"]}),
    ("United States", {"hqCountry": ["US"]}),
    ("Canada", {"hqCountry": ["CA"]}),
    ("Austin, TX, United States",
     {"hqCountry": ["US"], "hqCity": ["Austin"], "hqState": ["TX"]}),
    ("Arizona", {"hqState": ["Arizona"]}),
    ("Denver", {"hqCity": ["Denver"]}),
    ("", {}),
])
def test_location_filters(place, expected):
    assert location_filters(place) == expected


def test_fetch_maps_companies_and_sends_filters():
    asyncio.run(_test_fetch_maps_companies_and_sends_filters())


async def _test_fetch_maps_companies_and_sends_filters():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers.get("x-api-key")
        seen["body"] = __import__("json").loads(request.content)
        return httpx.Response(200, json=SAMPLE)

    q = DiscoveryQuery(term="Home Services (plumbing)", location="Phoenix, Arizona", limit=20)
    async with _client(handler) as c:
        out = await LeadOcean().fetch(c, ENV, q)

    assert seen["url"].endswith("/v1/companies/search")
    assert seen["key"] == "lo_test_key"
    assert seen["body"]["keywords"] == ["Home Services", "plumbing"]
    assert seen["body"]["hqCity"] == ["Phoenix"]
    assert seen["body"]["hasMailableContacts"] is True
    assert seen["body"]["limit"] == 20
    assert len(out) == 1                      # the record without a domain is skipped
    b = out[0]
    assert (b.name, b.domain, b.location, b.category) == (
        "Valleywide Plumbing", "valleywideplumbing.com", "Phoenix, Arizona", "Plumbing")
    assert b.external_id == "leadocean:60011306"
    assert b.provider == "leadocean"


def test_limit_capped_at_page_max():
    q = DiscoveryQuery(term="x", limit=500)
    assert LeadOcean().body(q)["limit"] == 100


@pytest.mark.parametrize("status", [401, 402, 403, 429])
def test_refusals_stop_the_run(status):
    asyncio.run(_refusal(status))


async def _refusal(status):
    async with _client(lambda r: httpx.Response(status, json={})) as c:
        with pytest.raises(ProviderExhausted):
            await LeadOcean().fetch(c, ENV, DiscoveryQuery(term="x"))


def test_server_error_raises():
    asyncio.run(_test_server_error_raises())


async def _test_server_error_raises():
    async with _client(lambda r: httpx.Response(502)) as c:
        with pytest.raises(httpx.HTTPStatusError):
            await LeadOcean().fetch(c, ENV, DiscoveryQuery(term="x"))


def test_env_key_loaded(monkeypatch):
    from sellbird.config import load_env
    monkeypatch.setenv("LEADOCEAN_API_KEY", " lo_abc ")
    assert load_env().leadocean_api_key == "lo_abc"


def test_default_provider_from_env():
    # A fresh interpreter, so the module-level default is read with the env set.
    code = "from sellbird.collectors.discover import DEFAULT_PROVIDER as d; print(d)"
    env = {**os.environ, "SELLBIRD_DISCOVERY_PROVIDER": "leadocean"}
    out = subprocess.run([sys.executable, "-c", code], env=env,
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "leadocean"
