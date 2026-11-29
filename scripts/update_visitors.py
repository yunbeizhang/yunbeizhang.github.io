"""Save Google Analytics (GA4) visitor statistics for the private analysis page.

Reads aggregated reports through the Google Analytics Data API with a read-only
service account and merges them into visitors.json (kept in the private
analysis-data repository):

* days:     visitors, visits and page views per day
* cities:   visits and page views per day for each city
* pages, sources: page views per page and visits per source, per day
* users:    unique visitors over the last 7, 30, 182 and 365 days and all time
* places:   map coordinates for each city, looked up once on OpenStreetMap

No IP addresses or per-visitor records are stored; GA4 reports only aggregates.

Environment: GA_PROPERTY_ID (the numeric property ID) and GA_CREDENTIALS (the
service account's JSON key).
"""

import argparse
from datetime import date, datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

API = "https://analyticsdata.googleapis.com/v1beta/properties/{}:runReport"
SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
FIRST_DATE = "2015-08-14"          # the earliest date the API accepts
REFETCH_DAYS = 35                  # GA can still adjust recent days
WINDOWS = {"7": 7, "30": 30, "182": 182, "365": 365}
GEOCODER = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "yunbeizhang.github.io visitor map (GitHub Actions; once per new city)"
MAX_LOOKUPS = 40                   # per run; OpenStreetMap asks for light use


class ReportError(ValueError):
    pass


def warn(message):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "Warning: "
    print(prefix + message, file=sys.stderr)


def authorized_post():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    try:
        info = json.loads(os.environ["GA_CREDENTIALS"])
    except (KeyError, ValueError):
        raise ReportError("GA_CREDENTIALS is missing or is not the service account's JSON key")
    session = AuthorizedSession(service_account.Credentials.from_service_account_info(info, scopes=[SCOPE]))

    def post(url, body):
        response = session.post(url, json=body, timeout=60)
        if response.status_code != 200:
            try:
                message = response.json()["error"]["message"]
            except (ValueError, KeyError, TypeError):
                message = f"HTTP {response.status_code}"
            raise ReportError(f"Google Analytics: {message}")
        return response.json()

    return post


def number(text):
    return int(round(float(text or 0)))


def report(post, prop, dimensions, metrics, start, end="today"):
    """All rows of one report as (dimension values, metric values)."""
    rows, offset = [], 0
    while True:
        body = {
            "dateRanges": [{"startDate": start, "endDate": end}],
            "dimensions": [{"name": name} for name in dimensions],
            "metrics": [{"name": name} for name in metrics],
            "limit": 100000, "offset": offset,
        }
        data = post(API.format(prop), body)
        for row in data.get("rows") or []:
            rows.append(([v.get("value", "") for v in row.get("dimensionValues") or []],
                         [number(v.get("value")) for v in row.get("metricValues") or []]))
        offset += 100000
        if offset >= int(data.get("rowCount") or 0):
            return rows


def iso(day):
    return f"{day[:4]}-{day[4:6]}-{day[6:]}" if len(day) == 8 and day.isdecimal() else None


def collect(post, prop, since):
    days, cities, pages, sources, countries = {}, {}, {}, {}, {}
    for (day,), (users, visits, views) in report(post, prop, ["date"], ["activeUsers", "sessions", "screenPageViews"], since):
        if iso(day):
            days[iso(day)] = {"users": users, "visits": visits, "views": views}
    for (day, code, country, region, city), (visits, views) in report(
            post, prop, ["date", "countryId", "country", "region", "city"], ["sessions", "screenPageViews"], since):
        if not iso(day):
            continue
        code = code if len(code) == 2 else "ZZ"
        countries.setdefault(code, country)
        key = "|".join((code, region, city))
        cities.setdefault(iso(day), {})[key] = [visits, views]
    for (day, path), (views,) in report(post, prop, ["date", "pagePath"], ["screenPageViews"], since):
        if iso(day):
            pages.setdefault(iso(day), {})[path] = views
    for (day, source), (visits,) in report(post, prop, ["date", "sessionSource"], ["sessions"], since):
        if iso(day):
            sources.setdefault(iso(day), {})[source] = visits
    users = {}
    for name, span in [*WINDOWS.items(), ("all", None)]:
        rows = report(post, prop, [], ["activeUsers"], f"{span - 1}daysAgo" if span else FIRST_DATE)
        users[name] = rows[0][1][0] if rows else 0
    return {"days": days, "cities": cities, "pages": pages, "sources": sources, "countries": countries, "users": users}


def merge(saved, fresh, since):
    """Replace every day from `since` on with the fresh report; keep older days."""
    for field in ("days", "cities", "pages", "sources"):
        kept = {day: value for day, value in (saved.get(field) or {}).items() if day < since}
        saved[field] = dict(sorted({**kept, **fresh[field]}.items()))
    saved["countries"] = {**(saved.get("countries") or {}), **fresh["countries"]}
    saved["users"] = fresh["users"]
    return saved


def geocode(saved, lookup, limit=MAX_LOOKUPS):
    """Add map coordinates for cities seen for the first time."""
    places = saved.setdefault("places", {})
    wanted = sorted({key for day in saved["cities"].values() for key in day} - set(places))
    done = 0
    for key in wanted:
        code, region, city = (key.split("|") + ["", "", ""])[:3]
        if city in ("", "(not set)"):
            places[key] = None
            continue
        if done >= limit:
            break
        country = saved["countries"].get(code, code)
        try:
            places[key] = lookup(city, region if region != "(not set)" else "", country)
        except OSError as error:
            warn(f"map lookup for {city} failed ({type(error).__name__}); will retry next run")
            continue
        done += 1
    return done


def nominatim(city, region, country):
    query = {"city": city, "country": country, "format": "jsonv2", "limit": 1}
    if region:
        query["state"] = region
    for params in (query, {"q": ", ".join(p for p in (city, region, country) if p), "format": "jsonv2", "limit": 1}):
        time.sleep(1.1)  # at most one request a second
        with urlopen(Request(f"{GEOCODER}?{urlencode(params)}", headers={"User-Agent": USER_AGENT}), timeout=30) as response:
            found = json.load(response)
        if found:
            return {"lat": round(float(found[0]["lat"]), 3), "lon": round(float(found[0]["lon"]), 3)}
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="visitors.json to update")
    parser.add_argument("--full", action="store_true", help="fetch every day again, not just the last five weeks")
    args = parser.parse_args()
    prop = os.environ.get("GA_PROPERTY_ID", "").strip()
    if not prop:
        print("GA_PROPERTY_ID is not set; skipping visitor statistics.")
        return 0
    try:
        saved = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else {"schema_version": 1}
        full = args.full or not saved.get("days")
        since = FIRST_DATE if full else (date.today() - timedelta(days=REFETCH_DAYS)).isoformat()
        fresh = collect(authorized_post(), prop, since)
        merge(saved, fresh, since)
        looked_up = geocode(saved, nominatim)
        saved["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(saved, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, TypeError) as error:
        detail = str(error) if isinstance(error, ReportError) else type(error).__name__
        print(f"Visitor update failed: {detail}", file=sys.stderr)
        return 1
    print(f"Saved {len(saved['days'])} days of visits, {len(saved.get('places', {}))} places "
          f"({looked_up} new map lookups).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
