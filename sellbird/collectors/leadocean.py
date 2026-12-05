"""LeadOcean company search as a discovery provider (LHTech fork).

LeadOcean (https://leadocean.io) holds B2B company records with headcount,
industry and headquarters. Sellbird asks it "who exists" the same way it asks
a listings provider: one search per ICP phrase and place.

- Auth: ``LEADOCEAN_API_KEY`` sent as ``x-api-key``.
- Endpoint: ``POST https://api.leadocean.io/v1/companies/search``.
- An ICP phrase such as "Manufacturing (screen printing, 3PL)" becomes the
  keywords ``Manufacturing``, ``screen printing`` and ``3PL``; LeadOcean ORs
  keyword values together and matches each against name, description,
  specialties, tags and industry labels.
- A place becomes headquarters filters: "Phoenix, Arizona" is city + state,
  "United States" is a country, "Austin, TX, United States" is all three.
- Only companies with at least one mailable contact are asked for, since a
  company Sellbird can't reach is no use to an outbound pipeline.
- ``LEADOCEAN_FILTERS`` (JSON object, optional) adds fixed filters to every
  search for this instance, e.g. a size floor and excluded industries:
  ``{"employeeRange": ["501-1000", "1001-5000"], "excludeKeywords": ["3PL"]}``.
  Keys are LeadOcean company-search fields; they override the defaults above.
  ``excludeIndustry`` takes exact industry labels and is safer than
  ``excludeKeywords``, which also matches company descriptions.
- When a search is pinned to countries (``hqCountry``), a company whose site
  is on another country's TLD (``.com.ph``, ``.co.uk``, ``.de``) is skipped.
"""

from __future__ import annotations

import json
import re

import httpx

from sellbird.collectors.discover import (
    Business,
    DiscoveryProvider,
    ProviderExhausted,
    normalize_domain,
)

API_URL = "https://api.leadocean.io/v1/companies/search"
PAGE_MAX = 100

# Place names people write in an ICP's geography, mapped to the ISO codes
# LeadOcean's hqCountry filter takes.
COUNTRIES = {
    "united states": "US", "united states of america": "US", "usa": "US",
    "us": "US", "america": "US",
    "canada": "CA",
    "united kingdom": "GB", "uk": "GB", "great britain": "GB", "england": "GB",
    "scotland": "GB", "wales": "GB",
    "ireland": "IE", "australia": "AU", "new zealand": "NZ",
    "germany": "DE", "france": "FR", "spain": "ES", "italy": "IT",
    "netherlands": "NL", "mexico": "MX", "india": "IN", "singapore": "SG",
    "south africa": "ZA", "united arab emirates": "AE", "uae": "AE",
}


def keywords_for(term: str) -> list[str]:
    """Split an ICP phrase into the keyword values LeadOcean ORs together.

    "Home Services & Landscaping (plumbing, contractors)" ->
    ["Home Services", "Landscaping", "plumbing", "contractors"]
    """
    # "and" is not a separator: LeadOcean's own industry labels contain it
    # ("Food and Beverage Manufacturing"), and an exact label matches every
    # company filed under it.
    head, _, rest = term.partition("(")
    parts = re.split(r"\s*[,&/]\s*", head) + re.split(r"\s*,\s*", rest.rstrip(") "))
    out: list[str] = []
    for part in parts:
        part = part.strip(" ()-.")
        if len(part) >= 2 and part.lower() not in {p.lower() for p in out}:
            out.append(part)
    return out or [term.strip()]


def location_filters(location: str) -> dict:
    """"Phoenix, Arizona" -> {"hqCity": ["Phoenix"], "hqState": ["Arizona"]}."""
    parts = [p.strip() for p in location.split(",") if p.strip()]
    if not parts:
        return {}
    filters: dict = {}
    country = COUNTRIES.get(parts[-1].lower())
    if country:
        filters["hqCountry"] = [country]
        parts = parts[:-1]
    if len(parts) == 1:
        # One name left: a state or province ("Arizona", "TX"), else a city.
        word = parts[0]
        is_state = word.lower() in _STATE_NAMES or (len(word) == 2 and word.isupper())
        filters["hqState" if is_state else "hqCity"] = [word]
    elif len(parts) >= 2:
        filters["hqCity"] = [parts[0]]
        filters["hqState"] = [parts[1]]
    return filters


_STATE_NAMES = {
    "alabama", "alaska", "arizona", "arkansas", "california", "colorado",
    "connecticut", "delaware", "florida", "georgia", "hawaii", "idaho",
    "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
    "maryland", "massachusetts", "michigan", "minnesota", "mississippi",
    "missouri", "montana", "nebraska", "nevada", "new hampshire",
    "new jersey", "new mexico", "new york", "north carolina", "north dakota",
    "ohio", "oklahoma", "oregon", "pennsylvania", "rhode island",
    "south carolina", "south dakota", "tennessee", "texas", "utah", "vermont",
    "virginia", "washington", "west virginia", "wisconsin", "wyoming",
    "alberta", "british columbia", "manitoba", "new brunswick",
    "newfoundland and labrador", "nova scotia", "ontario",
    "prince edward island", "quebec", "saskatchewan",
}


# Two-letter TLDs used worldwide as generic names, not as a country marker.
_GENERIC_CCTLDS = {"co", "io", "ai", "me", "tv", "cc", "ly", "gg", "to", "fm", "ws"}
# Where a country's own TLD differs from its ISO code.
_CCTLD_FOR = {"GB": "uk"}


def foreign_domain(domain: str, countries: list[str]) -> bool:
    """True when the domain sits on another country's TLD.

    LeadOcean sometimes files a foreign group under a US address
    (urc.com.ph, yuhong.com.cn, kerryfoods.co.uk); a search pinned to the US
    should not hand those to the pipeline.
    """
    if not countries:
        return False
    tld = domain.rsplit(".", 1)[-1].lower()
    if len(tld) != 2 or tld in _GENERIC_CCTLDS:
        return False
    allowed = {_CCTLD_FOR.get(c.upper(), c.lower()) for c in countries}
    return tld not in allowed


def extra_filters(raw: str) -> dict:
    """Parse LEADOCEAN_FILTERS. A bad value stops the run rather than
    silently searching without the instance's exclusions."""
    raw = (raw or "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError as e:
        raise ProviderExhausted(f"LEADOCEAN_FILTERS is not valid JSON ({e}).") from e
    if not isinstance(value, dict):
        raise ProviderExhausted("LEADOCEAN_FILTERS must be a JSON object.")
    return value


def _error_detail(r: httpx.Response) -> str:
    """LeadOcean's validation message, e.g. "excludeIndustry: Array must
    contain at most 50 element(s)"."""
    try:
        err = (r.json() or {}).get("error") or {}
    except ValueError:
        return r.text[:200] or "no detail"
    details = [f"{d.get('path')}: {d.get('message')}" for d in err.get("details") or []
               if isinstance(d, dict)]
    return "; ".join(details) or err.get("message") or "no detail"


class LeadOcean(DiscoveryProvider):
    key = "leadocean"
    label = "LeadOcean"
    kind = "listings"
    blurb = ("B2B company database: industry, headcount and headquarters, "
             "limited to companies with at least one mailable contact.")
    cost_note = "1 LeadOcean record per company returned"
    free_tier = "depends on your LeadOcean plan"
    signup_url = "https://leadocean.io"
    env_keys = ("leadocean_api_key",)
    caveat = ("Matches ICP phrases as keywords, so broad phrases cast a wide "
              "net. Company records only; Sellbird still finds and checks "
              "each person's email itself.")

    def body(self, query, env: dict | None = None) -> dict:
        body = {
            "keywords": keywords_for(query.term),
            "hasMailableContacts": True,
            "limit": max(1, min(query.limit, PAGE_MAX)),
            "slim": True,
        }
        body.update(location_filters(query.location))
        body.update(extra_filters((env or {}).get("leadocean_filters", "")))
        return body

    async def fetch(self, client: httpx.AsyncClient, env: dict, query) -> list[Business]:
        self.last_cost = 0.0
        body = self.body(query, env)
        countries = body.get("hqCountry") or []
        r = await client.post(
            API_URL,
            headers={"x-api-key": env["leadocean_api_key"],
                     "Content-Type": "application/json"},
            json=body,
        )
        if r.status_code in (401, 403):
            raise ProviderExhausted("LeadOcean refused the API key "
                                    f"(HTTP {r.status_code}). Check LEADOCEAN_API_KEY.")
        if r.status_code == 402:
            raise ProviderExhausted("LeadOcean: this month's records are used up.")
        if r.status_code == 429:
            raise ProviderExhausted("LeadOcean is rate limiting this key; try again shortly.")
        if 400 <= r.status_code < 500:
            # A rejected request (usually LEADOCEAN_FILTERS) fails every query
            # the same way: stop, and say what LeadOcean objected to.
            raise ProviderExhausted(f"LeadOcean rejected the search (HTTP {r.status_code}): "
                                    f"{_error_detail(r)}. Check LEADOCEAN_FILTERS.")
        r.raise_for_status()
        payload = r.json()
        items = payload.get("data")
        if items is None:
            items = payload.get("items") or []
        out: list[Business] = []
        for item in items:
            data = item.get("company_data") or {}
            domain = normalize_domain(data.get("company_domain") or "")
            if not domain or foreign_domain(domain, countries):
                continue
            addr = data.get("company_primary_address") or {}
            place = ", ".join(p for p in (addr.get("city"), addr.get("state")) if p)
            industries = data.get("company_industries") or []
            category = ""
            if industries and isinstance(industries[0], dict):
                category = industries[0].get("name3") or industries[0].get("name") or ""
            out.append(Business(
                name=data.get("company_name") or "",
                domain=domain,
                website=f"https://{domain}",
                location=place or query.location,
                category=category,
                has_website=True,
                external_id=f"leadocean:{data.get('company_id') or domain}",
                source_url=f"https://{domain}",
                provider=self.key,
            ))
        return out


# Register here too: when this module is imported before discover.py, the
# import at the end of discover.py finds it half-loaded and skips it.
from sellbird.collectors import discover as _discover  # noqa: E402

_discover.PROVIDERS.setdefault(LeadOcean.key, LeadOcean())
