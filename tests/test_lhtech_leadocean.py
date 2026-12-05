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


def test_keywords_keep_and_in_industry_labels():
    assert keywords_for("Food and Beverage Manufacturing (Dairy Product Manufacturing, pet food)") == [
        "Food and Beverage Manufacturing", "Dairy Product Manufacturing", "pet food"]
    assert keywords_for("Paper and Forest Product Manufacturing") == [
        "Paper and Forest Product Manufacturing"]


def test_instance_filters_merged_into_every_search():
    env = {**ENV, "leadocean_filters":
           '{"employeeRange": ["501-1000", "10001+"], "hqCountry": ["US"],'
           ' "excludeKeywords": ["Truck Transportation", "3PL"]}'}
    body = LeadOcean().body(DiscoveryQuery(term="Chemical Manufacturing",
                                           location="Canada"), env)
    assert body["employeeRange"] == ["501-1000", "10001+"]
    assert body["excludeKeywords"] == ["Truck Transportation", "3PL"]
    assert body["hqCountry"] == ["US"]          # the instance filter wins
    assert body["keywords"] == ["Chemical Manufacturing"]


@pytest.mark.parametrize("raw", ["{not json", "[1, 2]"])
def test_bad_instance_filters_stop_the_run(raw):
    with pytest.raises(ProviderExhausted):
        LeadOcean().body(DiscoveryQuery(term="x"), {**ENV, "leadocean_filters": raw})


def test_filters_env_loaded(monkeypatch):
    from sellbird.config import load_env
    monkeypatch.setenv("LEADOCEAN_FILTERS", '{"hqCountry": ["US"]}')
    assert load_env().leadocean_filters == '{"hqCountry": ["US"]}'


@pytest.mark.parametrize("domain,countries,expected", [
    ("urc.com.ph", ["US"], True),
    ("kerryfoods.co.uk", ["US"], True),
    ("daw.de", ["US"], True),
    ("lyonsmagnus.com", ["US"], False),
    ("acme.us", ["US"], False),
    ("acme.io", ["US"], False),            # generic use, not a country
    ("kerryfoods.co.uk", ["GB"], False),   # GB's own TLD is .uk
    ("daw.de", [], False),                 # no country pinned: keep everything
])
def test_foreign_domain(domain, countries, expected):
    from sellbird.collectors.leadocean import foreign_domain
    assert foreign_domain(domain, countries) is expected


def test_fetch_skips_foreign_domains_when_country_pinned():
    asyncio.run(_test_fetch_skips_foreign())


async def _test_fetch_skips_foreign():
    payload = {"data": [
        {"company_data": {"company_id": "1", "company_name": "URC",
                          "company_domain": "urc.com.ph"}},
        {"company_data": {"company_id": "2", "company_name": "Lyons Magnus",
                          "company_domain": "lyonsmagnus.com"}},
    ]}
    env = {**ENV, "leadocean_filters": '{"hqCountry": ["US"]}'}
    async with _client(lambda r: httpx.Response(200, json=payload)) as c:
        out = await LeadOcean().fetch(c, env, DiscoveryQuery(term="Food"))
    assert [b.domain for b in out] == ["lyonsmagnus.com"]


def test_validation_error_stops_with_leadocean_reason():
    asyncio.run(_test_validation_error())


async def _test_validation_error():
    body = {"success": False, "error": {"message": "Validation failed", "details": [
        {"path": "excludeIndustry", "message": "Array must contain at most 50 element(s)"}]}}
    async with _client(lambda r: httpx.Response(400, json=body)) as c:
        with pytest.raises(ProviderExhausted, match="excludeIndustry: Array must contain at most 50"):
            await LeadOcean().fetch(c, ENV, DiscoveryQuery(term="x"))
