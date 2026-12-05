"""Buyer contacts from a people database (LHTech fork).

`sellbird discover` finds companies; Sellbird's own contact finding then reads
each company's website for a team page. That works for small firms and
rarely for large ones, whose buyers are not listed online. This step asks
LeadOcean instead: the top few people per company whose titles match, then
each one's work email.

- Companies come from ``companies_needing_prospects`` (on file, no contacts
  yet). A company whose domain is suppressed or on compliance.do_not_contact
  is never looked up.
- One search covers many companies at once (``maxPerCompany`` caps people
  per company); each person found costs one LeadOcean record, and each email
  lookup costs one more.
- Only a work address at the company's own domain is kept. ``verified``
  becomes a sendable ``verified``; ``catch_all`` is stored as ``guess``
  (visible, never auto-sent) unless LEADOCEAN_PEOPLE_ACCEPT_CATCH_ALL is set,
  which stores it as ``risky``.

Env: LEADOCEAN_API_KEY; LEADOCEAN_PEOPLE_TITLES (comma-separated title
keywords, default: the ICP's titles); LEADOCEAN_PEOPLE_SENIORITY (default
vp,head,director,manager); LEADOCEAN_PEOPLE_COUNTRY (ISO code, optional);
LEADOCEAN_PEOPLE_EMAIL_STATUS (e.g. "verified": only search people already
verified, so no record goes on someone who cannot be emailed).
"""

from __future__ import annotations

import os

import httpx

from sellbird.collectors.leadocean import _error_detail
from sellbird.models.prospect import Prospect

SEARCH_URL = "https://api.leadocean.io/v1/people/search"
ENRICH_URL = "https://api.leadocean.io/v1/people/enrich"
DOMAINS_PER_SEARCH = 50
PAGE = 100
DEFAULT_SENIORITY = ["vp", "head", "director", "manager"]
SOURCE = "leadocean_people"


class PeopleDbStopped(Exception):
    """The run cannot continue (bad key, out of records, rejected filters)."""


def _csv(name: str) -> list[str]:
    return [p.strip() for p in os.getenv(name, "").split(",") if p.strip()]


def title_keywords(icp_titles: list[str]) -> list[str]:
    return _csv("LEADOCEAN_PEOPLE_TITLES") or [t for t in icp_titles if t.strip()]


def seniority_bands() -> list[str]:
    return _csv("LEADOCEAN_PEOPLE_SENIORITY") or list(DEFAULT_SENIORITY)


def accept_catch_all() -> bool:
    return os.getenv("LEADOCEAN_PEOPLE_ACCEPT_CATCH_ALL", "").strip().lower() in ("1", "true", "yes")


def same_domain(email_domain: str, company_domain: str) -> bool:
    e, c = email_domain.lower().strip("."), company_domain.lower().strip(".")
    return bool(c) and (e == c or e.endswith("." + c))


def _stop_on(r: httpx.Response):
    if r.status_code in (401, 403):
        raise PeopleDbStopped(f"LeadOcean refused the API key (HTTP {r.status_code}).")
    if r.status_code == 402:
        raise PeopleDbStopped("LeadOcean: this month's records are used up.")
    if r.status_code == 429:
        raise PeopleDbStopped("LeadOcean is rate limiting this key; try again shortly.")
    if 400 <= r.status_code < 500 and r.status_code != 404:
        raise PeopleDbStopped(f"LeadOcean rejected the request (HTTP {r.status_code}): "
                              f"{_error_detail(r)}.")
    if r.status_code >= 500:
        r.raise_for_status()


def email_statuses() -> list[str]:
    """LEADOCEAN_PEOPLE_EMAIL_STATUS, e.g. "verified": only search people whose
    email already carries that status, so no record is spent on someone who
    can't be emailed. Empty: LeadOcean's default (verified or catch-all)."""
    return _csv("LEADOCEAN_PEOPLE_EMAIL_STATUS")


def search_body(domains, titles, seniority, per_company, country="", cursor="") -> dict:
    body = {"domain": list(domains), "title": list(titles), "seniority": list(seniority),
            "maxPerCompany": per_company, "limit": PAGE, "slim": True}
    if country:
        body["country"] = [country]
    if email_statuses():
        body["emailStatus"] = email_statuses()
    if cursor:
        body["cursor"] = cursor
    return body


def candidate(row: dict) -> dict | None:
    """A search row as {person_id, first, last, linkedin, title, level, domain}."""
    prof = row.get("profile_data") or {}
    exps = (row.get("contact_data") or {}).get("contact_current_experiences") or []
    exp = next((x for x in exps if isinstance(x, dict) and x.get("current", True)), None) or {}
    pid = ((row.get("meta") or {}).get("source_ids") or {}).get("person_id") or ""
    first, last = (prof.get("profile_first_name") or "").strip(), (prof.get("profile_last_name") or "").strip()
    domain = (exp.get("company_domain") or "").lower().strip()
    if not (pid and first and last and domain and exp.get("job_title")):
        return None
    return {"person_id": str(pid), "first": first, "last": last,
            "linkedin": (prof.get("profile_url") or "").strip(),
            "title": exp["job_title"].strip(),
            "level": ((exp.get("job_seniority") or {}).get("job_level") or "").lower(),
            "domain": domain}


async def search_buyers(client, key, domains, titles, seniority, per_company, country="") -> list[dict]:
    out: list[dict] = []
    for i in range(0, len(domains), DOMAINS_PER_SEARCH):
        chunk, cursor = domains[i:i + DOMAINS_PER_SEARCH], ""
        while True:
            r = await client.post(SEARCH_URL, headers={"x-api-key": key},
                                  json=search_body(chunk, titles, seniority, per_company, country, cursor))
            _stop_on(r)
            payload = r.json()
            for row in payload.get("items") or payload.get("data") or []:
                c = candidate(row)
                if c:
                    out.append(c)
            cursor = (payload.get("meta") or {}).get("nextCursor") or ""
            if not cursor:
                break
    return out


def pick_work_email(person: dict, company_domain: str) -> tuple[str, str]:
    """(address, sellbird email_status) from an enriched record, or ("", "")."""
    emails = (person.get("contact_data") or {}).get("contact_emails") or []
    for e in emails:
        if not isinstance(e, dict):
            continue
        addr = (e.get("email") or e.get("address") or "").strip().lower()
        if "@" not in addr or (e.get("type") or "") != "work":
            continue
        if not same_domain(addr.split("@")[1], company_domain):
            continue
        status = (e.get("status") or e.get("email_status") or "").lower()
        if status == "verified":
            return addr, "verified"
        if status in ("catch_all", "catch_all_valid"):
            return addr, "risky" if accept_catch_all() else "guess"
    return "", ""


async def work_email(client, key, person_id: str, company_domain: str) -> tuple[str, str]:
    r = await client.get(ENRICH_URL, headers={"x-api-key": key},
                         params={"person_id": person_id, "reveal_email": "true"})
    if r.status_code == 404:
        return "", ""
    _stop_on(r)
    payload = r.json()
    person = payload.get("person") or (payload.get("data") or {}).get("person") or payload.get("data") or {}
    return pick_work_email(person, company_domain)


async def blocked_domains(state, domains, do_not_contact) -> set[str]:
    """Domains that are suppressed or on compliance.do_not_contact."""
    from sellbird.gate import do_not_contact_domain_match
    probes = {f"probe@{d}": d for d in domains}
    hit = await state.suppressed_among(list(probes))
    out = {probes[p] for p in hit}
    out |= {d for d in domains if do_not_contact and do_not_contact_domain_match(d, do_not_contact)}
    return out


async def pull_contacts(state, env: dict, icp_titles: list[str], *, companies: int = 100,
                        per_company: int = 3, max_records: int = 2000, do_not_contact=(),
                        client: httpx.AsyncClient | None = None) -> dict:
    key = (env.get("leadocean_api_key") or "").strip()
    if not key:
        raise PeopleDbStopped("LEADOCEAN_API_KEY is not set.")
    titles = title_keywords(icp_titles)
    if not titles:
        raise PeopleDbStopped("No titles to search for: set icp.titles or LEADOCEAN_PEOPLE_TITLES.")
    summary = {"companies": 0, "blocked": 0, "people": 0, "verified": 0, "unsendable": 0,
               "no_email": 0, "records": 0, "stopped": ""}

    rows = await state.companies_needing_prospects(limit=companies, stale_days=30)
    by_domain = {(c.get("domain") or "").lower(): c for c in rows if c.get("domain")}
    blocked = await blocked_domains(state, list(by_domain), list(do_not_contact))
    for d in blocked:
        await state.mark_prospects_checked(by_domain.pop(d)["id"])
    summary["blocked"], summary["companies"] = len(blocked), len(by_domain)
    if not by_domain:
        return summary

    own = client is None
    client = client or httpx.AsyncClient(timeout=60)
    # A company is marked checked only once it is really done: searched and
    # every person found there looked up. A run that stops early leaves the
    # rest for next time instead of skipping them for 30 days.
    done: set[str] = set()
    try:
        found = await search_buyers(client, key, sorted(by_domain), titles, seniority_bands(),
                                    per_company, os.getenv("LEADOCEAN_PEOPLE_COUNTRY", "").strip())
        summary["records"] += len(found)
        # LeadOcean caps per company RECORD, and a group can hold several
        # records on one domain (one Nestlé domain, many Nestlé records), so
        # cap per domain here too, keeping the best-ranked.
        pending, kept = {}, []
        for c in found:
            if pending.get(c["domain"], 0) < per_company:
                pending[c["domain"]] = pending.get(c["domain"], 0) + 1
                kept.append(c)
        found = kept
        done = {d for d in by_domain if d not in pending}   # searched, nobody matched
        for c in found:
            company = by_domain.get(c["domain"])
            if company is None:
                continue
            if summary["records"] >= max_records:
                summary["stopped"] = f"record cap reached ({max_records})"
                break
            email, status = await work_email(client, key, c["person_id"], c["domain"])
            summary["records"] += 1
            summary["people"] += 1
            if status == "verified":
                summary["verified"] += 1
            elif email:
                summary["unsendable"] += 1
            else:
                summary["no_email"] += 1
            await state.add_prospect(Prospect(
                company_id=company["id"], first_name=c["first"], last_name=c["last"],
                email=email, email_verified=status == "verified", email_status=status,
                linkedin_url=c["linkedin"], title=c["title"], seniority=c["level"],
                department="supply_chain", source=SOURCE, source_url=c["linkedin"],
                company=company.get("name") or "", industry=company.get("industry") or "",
            ))
            pending[c["domain"]] -= 1
            if not pending[c["domain"]]:
                done.add(c["domain"])
    except PeopleDbStopped as e:
        summary["stopped"] = str(e)
    finally:
        for d in done:
            await state.mark_prospects_checked(by_domain[d]["id"])
        if own:
            await client.aclose()
    return summary
