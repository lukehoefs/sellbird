"""LHTech fork: buyer contacts from LeadOcean (sellbird contacts)."""

import asyncio
import json

import httpx
import pytest

from sellbird.collectors import people_db
from sellbird.collectors.people_db import candidate, pick_work_email, pull_contacts


def row(pid, first, last, domain, title="Director, Transportation", url=""):
    return {"profile_data": {"profile_first_name": first, "profile_last_name": last,
                             "profile_url": url or f"https://www.linkedin.com/in/{first.lower()}"},
            "contact_data": {"contact_current_experiences": [{
                "company_domain": domain, "job_title": title,
                "job_seniority": {"job_level": "Director"}, "current": True}]},
            "meta": {"source_ids": {"person_id": pid}}}


def enriched(*emails):
    return {"person": {"contact_data": {"contact_emails": list(emails)}}}


class FakeState:
    def __init__(self, companies, suppressed=()):
        self.companies, self.suppressed = companies, set(suppressed)
        self.prospects, self.checked = [], []

    async def companies_needing_prospects(self, limit=50, stale_days=30):
        return self.companies[:limit]

    async def suppressed_among(self, emails):
        return {e: "manual" for e in emails if e.split("@")[1] in self.suppressed}

    async def mark_prospects_checked(self, company_id):
        self.checked.append(company_id)

    async def add_prospect(self, p):
        self.prospects.append(p)
        return p.id


COMPANIES = [{"id": "c1", "name": "Acme Foods", "domain": "acme.com", "industry": "Food"},
             {"id": "c2", "name": "Beta Paper", "domain": "beta.com", "industry": "Paper"},
             {"id": "c3", "name": "Blocked Co", "domain": "blocked.com", "industry": "X"}]


def transport(search_rows, emails_by_pid, seen):
    def handler(request):
        if request.url.path == "/v1/people/search":
            seen.setdefault("search", []).append(json.loads(request.content))
            return httpx.Response(200, json={"items": search_rows, "meta": {"nextCursor": None}})
        pid = request.url.params["person_id"]
        seen.setdefault("enrich", []).append(pid)
        if pid not in emails_by_pid:
            return httpx.Response(404, json={})
        return httpx.Response(200, json=enriched(*emails_by_pid[pid]))
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_candidate_parses_search_row():
    c = candidate(row("7", "Connor", "Sinclair", "Cargill.com", "Director, Transportation Sourcing"))
    assert c == {"person_id": "7", "first": "Connor", "last": "Sinclair",
                 "linkedin": "https://www.linkedin.com/in/connor", "level": "director",
                 "title": "Director, Transportation Sourcing", "domain": "cargill.com"}
    assert candidate({"profile_data": {"profile_first_name": "No"}}) is None


@pytest.mark.parametrize("email,expected", [
    ({"email": "a@acme.com", "type": "work", "status": "verified"}, ("a@acme.com", "verified")),
    ({"email": "a@us.acme.com", "type": "work", "status": "verified"}, ("a@us.acme.com", "verified")),
    ({"email": "a@acme.com", "type": "work", "status": "catch_all"}, ("a@acme.com", "guess")),
    ({"email": "a@other.com", "type": "work", "status": "verified"}, ("", "")),   # another employer
    ({"email": "a@gmail.com", "type": "personal", "status": "verified"}, ("", "")),
    ({"email": "a@acme.com", "type": "work", "status": "risky"}, ("", "")),
])
def test_only_a_work_address_at_the_company_counts(email, expected):
    assert pick_work_email(enriched(email)["person"], "acme.com") == expected


def test_catch_all_sendable_only_when_opted_in(monkeypatch):
    monkeypatch.setenv("LEADOCEAN_PEOPLE_ACCEPT_CATCH_ALL", "true")
    e = {"email": "a@acme.com", "type": "work", "status": "catch_all"}
    assert pick_work_email(enriched(e)["person"], "acme.com") == ("a@acme.com", "risky")


def test_pull_contacts_skips_blocked_and_keeps_verified():
    asyncio.run(_pull())


async def _pull():
    seen = {}
    state = FakeState(COMPANIES, suppressed={"blocked.com"})
    rows = [row("1", "Ann", "Lee", "acme.com"), row("2", "Bo", "Ray", "acme.com")]
    emails = {"1": [{"email": "ann@acme.com", "type": "work", "status": "verified"}]}
    async with transport(rows, emails, seen) as client:
        s = await pull_contacts(state, {"leadocean_api_key": "k"}, ["Director of Logistics"],
                                client=client)
    body = seen["search"][0]
    assert sorted(body["domain"]) == ["acme.com", "beta.com"]        # blocked.com never asked
    assert body["maxPerCompany"] == 3 and body["title"] == ["Director of Logistics"]
    assert [p.email for p in state.prospects] == ["ann@acme.com", ""]
    assert state.prospects[0].email_status == "verified" and state.prospects[0].email_verified
    assert state.prospects[1].email_status == ""                     # 404: kept, no email
    assert sorted(state.checked) == ["c1", "c2", "c3"]
    assert s["verified"] == 1 and s["no_email"] == 1 and s["blocked"] == 1
    assert s["records"] == 4                                          # 2 found + 2 lookups


def test_record_cap_leaves_unfinished_companies_for_next_run():
    asyncio.run(_cap())


async def _cap():
    state = FakeState(COMPANIES[:2])
    rows = [row("1", "Ann", "Lee", "acme.com"), row("2", "Bo", "Ray", "beta.com")]
    async with transport(rows, {}, {}) as client:
        s = await pull_contacts(state, {"leadocean_api_key": "k"}, ["x"], max_records=3,
                                client=client)
    assert "record cap" in s["stopped"]
    assert state.checked == ["c1"]                   # beta.com's person never looked up


def test_rejected_search_stops_with_reason():
    asyncio.run(_rejected())


async def _rejected():
    body = {"error": {"details": [{"path": "title", "message": "Required"}]}}
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(400, json=body)))
    state = FakeState(COMPANIES[:1])
    async with client:
        s = await pull_contacts(state, {"leadocean_api_key": "k"}, ["x"], client=client)
    assert "title: Required" in s["stopped"] and state.checked == []


def test_titles_from_env_override_icp(monkeypatch):
    monkeypatch.setenv("LEADOCEAN_PEOPLE_TITLES", "logistics, supply chain")
    assert people_db.title_keywords(["VP Logistics"]) == ["logistics", "supply chain"]


def test_scout_skips_suppressed_domain():
    from sellbird.agents.scout import Scout
    scout = Scout.__new__(Scout)
    scout.config, scout.state = None, FakeState([], suppressed={"blocked.com"})
    company = {"id": "c3"}
    assert asyncio.run(scout._skip_listed_company(company, "blocked.com")) is True
    assert scout.state.checked == ["c3"]
    assert asyncio.run(scout._skip_listed_company({"id": "c1"}, "acme.com")) is False


def test_per_domain_cap_when_a_group_has_several_records():
    asyncio.run(_group())


async def _group():
    state = FakeState(COMPANIES[:1])
    rows = [row(str(i), f"P{i}", "X", "acme.com") for i in range(7)]
    emails = {str(i): [{"email": f"p{i}@acme.com", "type": "work", "status": "verified"}] for i in range(7)}
    seen = {}
    async with transport(rows, emails, seen) as client:
        s = await pull_contacts(state, {"leadocean_api_key": "k"}, ["x"], per_company=3, client=client)
    assert len(state.prospects) == 3 and len(seen["enrich"]) == 3
    assert [p.first_name for p in state.prospects] == ["P0", "P1", "P2"]   # best-ranked kept
    assert s["records"] == 7 + 3


def test_email_status_filter_from_env(monkeypatch):
    monkeypatch.setenv("LEADOCEAN_PEOPLE_EMAIL_STATUS", "verified")
    body = people_db.search_body(["a.com"], ["x"], ["vp"], 3)
    assert body["emailStatus"] == ["verified"]
    monkeypatch.delenv("LEADOCEAN_PEOPLE_EMAIL_STATUS")
    assert "emailStatus" not in people_db.search_body(["a.com"], ["x"], ["vp"], 3)
