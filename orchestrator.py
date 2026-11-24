#!/usr/bin/env python3
"""
Multi-engine job scraping orchestrator with automatic fallback.

Idea: one `scrape()` entry point. For each portal it tries engines from the
cheapest tier upward. If an engine is blocked / returns nothing / hits a
captcha, it escalates to the next engine until one succeeds or all are
exhausted. A small per-portal cache remembers the winning engine so the next
run starts there.

Tier 0  Official API / RSS .............. httpx (works today, no deps beyond httpx)
Tier 1  Static HTML + TLS impersonation .. Scrapling Fetcher / Scrapy / Crawlee
Tier 2  JS render ........................ Crawl4AI / Crawlee(Playwright) / Scrapling Dynamic
Tier 3  Anti-bot ......................... Patchright / Scrapling Stealthy / Camoufox
Tier 4  Hard/dynamic/login ............... AgentQL / Stagehand / Browser-Use

Install (only what you use):
    pip install httpx feedparser
    pip install scrapling && scrapling install        # tiers 0-3 in one lib
    pip install crawl4ai patchright camoufox browser-use agentql scrapy crawlee

Run:
    python orchestrator.py
"""
from __future__ import annotations
import json, os, re, time, html, datetime as dt
from dataclasses import dataclass, asdict
from typing import Callable, Optional

import httpx

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"}

# ---------------------------------------------------------------- data model
@dataclass
class Job:
    source: str
    title: str
    company: str
    location: str
    region: str
    level: str
    date: str
    url: str

def seniority(title: str) -> str:
    t = title.lower()
    if re.search(r"lead|principal|staff|head|director|\bvp\b", t): return "Lead+"
    if re.search(r"senior|\bsr\b", t): return "Senior"
    if re.search(r"junior|associate|entry|assistant|fresher|trainee", t): return "Junior"
    return "Mid"

def region_of(loc: str) -> str:
    l = (loc or "").lower()
    if "india" in l: return "India"
    if any(w in l for w in ("worldwide", "anywhere", "remote", "global")): return "Worldwide"
    return "Region-locked"

DESIGN = re.compile(r"product\s*design|\bux\b|\bui\b|user\s*experience|user\s*interface|interaction design|design system", re.I)
NOT_DESIGN = re.compile(r"engineer|developer|architect|sales|recruit|talent|\bhr\b|data entry|scheduler|furniture|fashion|"
                        r"textile|apparel|garment|jewel|interior|mechanical|packaging|industrial|instructional", re.I)
def is_design(title: str) -> bool:
    return bool(title and DESIGN.search(title) and not NOT_DESIGN.search(title))

class Blocked(Exception):
    """Raised by an engine when it is blocked / empty / captcha'd so the
    orchestrator escalates to the next engine."""

# ---------------------------------------------------------------- TIER 0 engines (working today)
def t0_remoteok(_) -> list[Job]:
    d = httpx.get("https://remoteok.com/api", headers=UA, timeout=30).json()
    out = []
    for j in d[1:]:
        if is_design(j.get("position", "")):
            out.append(Job("RemoteOK", j["position"], j.get("company", ""), j.get("location", "Remote"),
                           region_of(j.get("location", "")), seniority(j["position"]),
                           (j.get("date", "") or "")[:10], j.get("url", "")))
    if not out: raise Blocked("no design rows")
    return out

def t0_remotive(_) -> list[Job]:
    d = httpx.get("https://remotive.com/api/remote-jobs?category=design&limit=100", headers=UA, timeout=30).json()
    out = [Job("Remotive", j["title"], j.get("company_name", ""), j.get("candidate_required_location", "Remote"),
               region_of(j.get("candidate_required_location", "")), seniority(j["title"]),
               (j.get("publication_date", "") or "")[:10], j.get("url", ""))
           for j in d.get("jobs", []) if is_design(j.get("title", ""))]
    if not out: raise Blocked("empty")
    return out

def t0_jobicy(_) -> list[Job]:
    d = httpx.get("https://jobicy.com/api/v2/remote-jobs?count=50&tag=design", headers=UA, timeout=30).json()
    out = [Job("Jobicy", html.unescape(j["jobTitle"]), j.get("companyName", ""), j.get("jobGeo", "Remote"),
               region_of(j.get("jobGeo", "")), seniority(j["jobTitle"]), (j.get("pubDate", "") or "")[:10], j.get("url", ""))
           for j in d.get("jobs", []) if is_design(j.get("jobTitle", ""))]
    if not out: raise Blocked("empty")
    return out

def t0_arbeitnow(_) -> list[Job]:
    d = httpx.get("https://www.arbeitnow.com/api/job-board-api", headers=UA, timeout=30).json()
    out = []
    for j in d.get("data", []):
        if is_design(j.get("title", "")):
            date = dt.datetime.utcfromtimestamp(j["created_at"]).strftime("%Y-%m-%d") if j.get("created_at") else ""
            out.append(Job("Arbeitnow", j["title"], j.get("company_name", ""), j.get("location", "Remote"),
                           region_of(j.get("location", "")), seniority(j["title"]), date, j.get("url", "")))
    if not out: raise Blocked("empty")
    return out

def t0_workingnomads(_) -> list[Job]:
    d = httpx.get("https://www.workingnomads.com/api/exposed_jobs/", headers=UA, timeout=30).json()
    out = [Job("WorkingNomads", j["title"], j.get("company_name", ""), j.get("location", "Remote"),
               region_of(j.get("location", "")), seniority(j["title"]), (j.get("pub_date", "") or "")[:10], j.get("url", ""))
           for j in d if is_design(j.get("title", ""))]
    if not out: raise Blocked("empty")
    return out

# Sources below were found by reading AienTech/dossier (AGPL-3.0). Only the public
# APIs are reused; the code is written fresh here.
def t0_freehire(_) -> list[Job]:
    """FreeHire: postings pulled from company ATS boards, public API, no key."""
    out = []
    for kw in ("product designer", "UX designer", "UI UX designer", "design systems"):
        for offset in (0, 20, 40):
            d = httpx.get("https://freehire.me/api/v1/agent/jobs/search", headers=UA, timeout=30,
                          params={"q": kw, "countries": "IN", "posted_within_days": 30, "limit": 20,
                                  "offset": offset, "description_format": "text"}).json()
            for j in d.get("data", []):
                t = (j.get("title") or "").strip()
                if is_design(t):
                    loc = j.get("location") or "India"
                    out.append(Job("FreeHire", t, (j.get("company") or "").strip(), loc, "India",
                                   seniority(t), (j.get("posted_at") or "")[:10], j.get("url") or ""))
    if not out: raise Blocked("empty")
    return out

HN_DESIGN = re.compile(r"\b(product|ux|ui|interaction|visual|design systems?)\s+design(er)?s?\b|\bdesigner\b", re.I)
HN_PLACE = re.compile(r"\b(india|bangalore|bengaluru|apac|asia|remote)\b", re.I)
HN_LOCKED = re.compile(r"remote\s*\((?![^)]*(india|apac|asia|global|worldwide|anywhere))[^)]*\)|\b(us|usa|eu|uk)[- ](only|based)\b", re.I)
def t0_hn_whoishiring(_) -> list[Job]:
    """This month's HN 'Ask HN: Who is hiring?' posts for designers open to India or remote."""
    s = httpx.get("https://hn.algolia.com/api/v1/search_by_date",
                  params={"tags": "story,author_whoishiring", "hitsPerPage": 10}, headers=UA, timeout=30).json()
    thread = next((h for h in s.get("hits", []) if (h.get("title") or "").lower().startswith("ask hn: who is hiring")), None)
    if not thread: raise Blocked("no hiring thread this month")
    posts = httpx.get(f"https://hn.algolia.com/api/v1/items/{thread['objectID']}", headers=UA, timeout=30).json().get("children", [])
    out = []
    for p in posts:
        text = html.unescape(re.sub(r"<p>", "\n", p.get("text") or ""))
        text = re.sub(r"<[^>]+>", "", text)
        header = text.split("\n", 1)[0]
        if not (HN_DESIGN.search(header) and HN_PLACE.search(header)) or HN_LOCKED.search(header):
            continue
        parts = [x.strip() for x in header.split("|")]
        role = next((x for x in parts if HN_DESIGN.search(x)), parts[1] if len(parts) > 1 else "Designer")[:120]
        out.append(Job("HN Who is hiring", role, re.sub(r"\s*\(.*\)$", "", parts[0])[:80], " · ".join(parts[1:4])[:120],
                       region_of(header), seniority(role), (p.get("created_at") or "")[:10],
                       f"https://news.ycombinator.com/item?id={p.get('id')}"))
    return out  # an empty month is a real answer, not a block

def t0_yc_jobs(_) -> list[Job]:
    """YC startups' own job posts on Hacker News (official HN API)."""
    api, out = "https://hacker-news.firebaseio.com/v0", []
    for i in httpx.get(f"{api}/jobstories.json", headers=UA, timeout=30).json()[:100]:
        it = httpx.get(f"{api}/item/{i}.json", headers=UA, timeout=30).json() or {}
        title = it.get("title") or ""
        if not re.search(r"design", title, re.I): continue
        m = re.match(r"^(.+?)\s*\(\s*YC\s+\w\d{2}\s*\)", title)
        loc = "Remote" if re.search(r"remote", title, re.I) else "see post"
        out.append(Job("YC (HN jobs)", title, m.group(1) if m else title.split(" is hiring")[0], loc, region_of(loc),
                       seniority(title), dt.datetime.utcfromtimestamp(it.get("time", 0)).strftime("%Y-%m-%d"),
                       it.get("url") or f"https://news.ycombinator.com/item?id={i}"))
    return out  # most weeks have no design posts; that's not a block

# ---------------------------------------------------------------- high-coverage engines (Python 3.10+)
# These need the optional packages in requirements.txt. Missing ones raise
# Blocked, so the rest of the scrape still runs on older Pythons.
INDIA_LOC = re.compile(r"\bindia\b|bengaluru|bangalore|hyderabad|pune|mumbai|chennai|gurugram|gurgaon|noida|"
                       r"delhi|kolkata|ahmedabad|kochi|jaipur|chandigarh|\bIND?\b", re.I)
FRESH_DAYS = int(os.environ.get("FRESH_DAYS", "45"))

def is_fresh(date: str) -> bool:
    """Undated postings count as fresh; dated ones must be within FRESH_DAYS."""
    try: return (dt.datetime.utcnow() - dt.datetime.fromisoformat(str(date)[:10])).days <= FRESH_DAYS
    except ValueError: return True

def t0_jobspy(_) -> list[Job]:
    """Naukri, Indeed India and Glassdoor India via speedyapply/JobSpy (MIT)."""
    try: from jobspy import scrape_jobs
    except ImportError: raise Blocked("pip install python-jobspy (Python 3.10+)")
    out = []
    for site in ("naukri", "indeed", "glassdoor"):
        for term in ("product designer", "ux designer", "ui ux designer", "design systems designer"):
            try:
                df = scrape_jobs(site_name=[site], search_term=term, location="Bengaluru", country_indeed="India",
                                 results_wanted=60, hours_old=24 * FRESH_DAYS, verbose=0)
            except Exception as e:
                print(f"   jobspy {site} '{term}': {type(e).__name__}"); continue
            for r in df.to_dict("records"):
                t = str(r.get("title") or "")
                if is_design(t):
                    loc = str(r.get("location") or "India")
                    out.append(Job(f"JobSpy/{site}", t, str(r.get("company") or ""), loc,
                                   "India" if INDIA_LOC.search(loc) else region_of(loc), seniority(t),
                                   str(r.get("date_posted") or "")[:10], str(r.get("job_url") or "")))
    if not out: raise Blocked("no design rows from naukri/indeed/glassdoor")
    return out

# The kalil0321/ats-scrapers project (MIT) publishes a daily dataset of ~5M postings,
# scraped from ~80k company careers sites across 63 hiring platforms. Reading one
# parquet file per platform covers Workday, SuccessFactors, Oracle, iCIMS, and Keka
# and Darwinbox (used by Indian companies) without a headless browser.
JOBHIVE = "https://storage.stapply.ai/jobhive/v1"
JOBHIVE_ATS = os.environ.get("JOBHIVE_ATS", "keka,darwinbox,workday,successfactors,oracle,icims,smartrecruiters,"
                             "greenhouse,lever,ashby,phenom,eightfold,workable,google,uber,ycombinator").split(",")
def t0_jobhive(_) -> list[Job]:
    try: import pyarrow.parquet as pq
    except ImportError: raise Blocked("pip install pyarrow")
    import tempfile
    cols = ["title", "company", "location", "country_iso", "is_remote", "posted_at", "url"]
    out = []
    def download(ats: str, path: str) -> bool:
        for attempt in range(3):
            try:
                with open(path, "wb") as f, httpx.stream("GET", f"{JOBHIVE}/{ats}/jobs.parquet", headers=UA,
                                                         timeout=300, follow_redirects=True) as r:
                    if r.status_code != 200: print(f"   jobhive {ats}: HTTP {r.status_code}"); return False
                    for chunk in r.iter_bytes(1 << 20): f.write(chunk)
                return True
            except httpx.HTTPError as e:
                print(f"   jobhive {ats}: {type(e).__name__}, retry {attempt + 1}/3"); time.sleep(5)
        return False
    for ats in [a.strip() for a in JOBHIVE_ATS if a.strip()]:
        with tempfile.NamedTemporaryFile(suffix=".parquet") as tmp:
            if not download(ats, tmp.name): continue
            for row in pq.read_table(tmp.name, columns=cols).to_pylist():
                t, loc = row["title"] or "", row["location"] or ""
                india = row["country_iso"] == "IN" or bool(INDIA_LOC.search(loc))
                if india and is_design(t) and is_fresh(row["posted_at"]):
                    out.append(Job(f"ATS/{ats}", t.strip(), row["company"] or "", loc, "India", seniority(t),
                                   str(row["posted_at"] or "")[:10], row["url"] or ""))
    if not out: raise Blocked("no India design rows in the dataset")
    return out

# Company boards on Greenhouse, Lever and Ashby, polled directly through their public
# APIs. Lists come from veresk06/open-ats-feed (MIT, each board checked live) and
# Riley-Dorrington/job-board-aggregator (company lists CC BY-NC 4.0, so they're fetched
# at run time, not copied into this repo). Fresher than the daily dataset, and it
# includes boards the dataset misses.
BOARD_LISTS = {
    "greenhouse": ["https://raw.githubusercontent.com/Riley-Dorrington/job-board-aggregator/main/data/greenhouse_companies.json"],
    "lever":      ["https://raw.githubusercontent.com/Riley-Dorrington/job-board-aggregator/main/data/lever_companies.json"],
    "ashby":      ["https://raw.githubusercontent.com/Riley-Dorrington/job-board-aggregator/main/data/ashby_companies.json"],
}
OPEN_ATS_FEED = "https://raw.githubusercontent.com/veresk06/open-ats-feed/main/actor/data/companies.json"
BOARD_API = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{t}/jobs",
    "lever":      "https://api.lever.co/v0/postings/{t}?mode=json",
    "ashby":      "https://api.ashbyhq.com/posting-api/job-board/{t}",
}

def board_tokens() -> dict[str, set[str]]:
    tokens = {ats: set() for ats in BOARD_API}
    for ats, urls in BOARD_LISTS.items():
        for u in urls:
            try: tokens[ats].update(httpx.get(u, headers=UA, timeout=60).json())
            except Exception as e: print(f"   board list {ats}: {type(e).__name__}")
    try:
        feed = httpx.get(OPEN_ATS_FEED, headers=UA, timeout=60).json().get("providers", {})
        for ats in tokens:
            tokens[ats].update(t for t, _ in feed.get(ats, {}).get("live", []))
    except Exception as e: print(f"   open-ats-feed: {type(e).__name__}")
    return tokens

def parse_board(ats: str, token: str, d) -> list[Job]:
    if ats == "greenhouse":
        rows = [(j.get("title", ""), (j.get("location") or {}).get("name", ""), j.get("updated_at", ""), j.get("absolute_url", ""))
                for j in d.get("jobs", [])]
    elif ats == "lever":
        rows = [(j.get("text", ""), (j.get("categories") or {}).get("location", "") or "",
                 dt.datetime.utcfromtimestamp(j["createdAt"] / 1000).strftime("%Y-%m-%d") if j.get("createdAt") else "",
                 j.get("hostedUrl", "")) for j in (d if isinstance(d, list) else [])]
    else:
        rows = [(j.get("title", ""), " · ".join([j.get("location") or ""] + [a.get("location", "") for a in j.get("secondaryLocations") or []]),
                 j.get("publishedAt", ""), j.get("jobUrl", "")) for j in d.get("jobs", [])]
    return [Job(f"ATS/{ats} board", t.strip(), token, loc, "India", seniority(t), str(date)[:10], url)
            for t, loc, date, url in rows if is_design(t) and INDIA_LOC.search(loc or "") and is_fresh(date)]

def t0_ats_boards(_) -> list[Job]:
    import asyncio
    tokens = board_tokens()
    limit = int(os.environ.get("ATS_BOARDS_LIMIT", "0"))
    work = [(ats, t) for ats, ts in tokens.items() for t in sorted(ts)][: limit or None]
    print(f"   polling {len(work)} boards ({', '.join(f'{a} {len(t)}' for a, t in tokens.items())})")
    out: list[Job] = []
    async def run():
        sem = asyncio.Semaphore(int(os.environ.get("ATS_BOARDS_CONCURRENCY", "40")))
        async with httpx.AsyncClient(headers=UA, timeout=20, follow_redirects=True) as client:
            async def one(ats, token):
                async with sem:
                    try:
                        r = await client.get(BOARD_API[ats].format(t=token))
                        if r.status_code == 200: out.extend(parse_board(ats, token, r.json()))
                    except Exception: pass
            await asyncio.gather(*(one(a, t) for a, t in work))
    asyncio.run(run())
    if not out: raise Blocked("no India design roles on the polled boards")
    return out

def t1_linkedin_guest(_) -> list[Job]:
    """Tier 1: LinkedIn guest HTML cards (no login). India + remote."""
    out, base = [], "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
    for kw in ("product designer", "junior product designer", "UI UX designer"):
        for start in (0, 10):
            r = httpx.get(base, params={"keywords": kw, "location": "India", "f_WT": 2,
                          "sortBy": "DD", "start": start}, headers=UA, timeout=30)
            if r.status_code in (403, 429, 999):
                raise Blocked(f"linkedin {r.status_code}")
            for card in re.findall(r"<li>(.*?)</li>", r.text, re.S):
                title = re.search(r"<h3[^>]*>(.*?)</h3>", card, re.S)
                comp  = re.search(r'hidden-nested-link[^>]*>(.*?)</a>', card, re.S)
                loc   = re.search(r'job-search-card__location[^>]*>(.*?)</span>', card, re.S)
                date  = re.search(r'datetime="([^"]+)"', card)
                link  = re.search(r'href="([^"?]+)', card)
                if title and link:
                    t = re.sub("<.*?>", "", title.group(1)).strip()
                    if is_design(t):
                        out.append(Job("LinkedIn", t, re.sub("<.*?>", "", comp.group(1)).strip() if comp else "",
                                       re.sub("<.*?>", "", loc.group(1)).strip() if loc else "India",
                                       "India", seniority(t), date.group(1) if date else "", link.group(1)))
    if not out: raise Blocked("empty")
    return out

# ---------------------------------------------------------------- higher-tier engine STUBS
# Fill these in with the real libraries. Each must return list[Job] or raise Blocked.
def make_scrapling_stealthy(url: str, parse: Callable[[str], list[Job]]):
    def engine(_):
        from scrapling.fetchers import StealthyFetcher           # Tier 3
        page = StealthyFetcher.fetch(url, headless=True, solve_cloudflare=True)
        if page.status in (403, 429) or not page.html_content:
            raise Blocked("scrapling stealthy blocked")
        jobs = parse(page.html_content)
        if not jobs: raise Blocked("scrapling empty")
        return jobs
    return engine

def make_patchright(url: str, parse: Callable[[str], list[Job]]):
    def engine(_):
        from patchright.sync_api import sync_playwright            # Tier 3
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True); pg = b.new_page()
            pg.goto(url, wait_until="networkidle", timeout=45000)
            content = pg.content(); b.close()
        jobs = parse(content)
        if not jobs: raise Blocked("patchright empty")
        return jobs
    return engine

def make_agentql(url: str, query: str):
    def engine(_):
        import agentql                                            # Tier 4
        with agentql.wrap(__import__("playwright.sync_api", fromlist=["sync_playwright"])):
            pass  # see AgentQL docs: session.query_data(query) -> dict -> map to Job
        raise Blocked("agentql stub - implement mapping")
    return engine

# def make_browser_use(goal): ...   # Tier 4 autonomous agent
# def make_stagehand(url, instruction): ...  # Tier 4 act()/extract()
# def make_camoufox(url, parse): ...  # Tier 3 anti-detect Firefox

# ---------------------------------------------------------------- portal registry (ordered engine chains)
PORTALS: dict[str, list[Callable]] = {
    "RemoteOK":       [t0_remoteok],
    "Remotive":       [t0_remotive],
    "Jobicy":         [t0_jobicy],
    "Arbeitnow":      [t0_arbeitnow],
    "WorkingNomads":  [t0_workingnomads],
    "FreeHire":       [t0_freehire],
    "HN Who is hiring": [t0_hn_whoishiring],
    "YC (HN jobs)":   [t0_yc_jobs],
    "Naukri/Indeed/Glassdoor": [t0_jobspy],
    "Careers sites (dataset)": [t0_jobhive],
    "Company boards (direct)": [t0_ats_boards],
    "LinkedIn":       [t1_linkedin_guest],
    # Example of a full fallback chain for a protected portal:
    # "Wellfound": [t0_try_api, make_scrapling_stealthy(URL, parse), make_patchright(URL, parse),
    #               make_camoufox(URL, parse), make_agentql(URL, QUERY)],
}

CACHE_FILE = "portal_cache.json"
def load_cache(): 
    try: return json.load(open(CACHE_FILE))
    except Exception: return {}
def save_cache(c): json.dump(c, open(CACHE_FILE, "w"), indent=1)

# ---------------------------------------------------------------- the orchestrator
def scrape() -> list[Job]:
    cache, all_jobs, seen = load_cache(), [], set()
    for portal, engines in PORTALS.items():
        # start at the engine that worked last time, if known
        start = cache.get(portal, {}).get("winning_index", 0)
        order = list(range(start, len(engines))) + list(range(0, start))
        for idx in order:
            engine = engines[idx]
            try:
                jobs = engine(portal)
                cache[portal] = {"winning_index": idx, "last_success": dt.datetime.utcnow().isoformat(),
                                 "engine": engine.__name__}
                for j in jobs:
                    if j.url and j.url not in seen:
                        seen.add(j.url); all_jobs.append(j)
                print(f"✅ {portal:14s} via {engine.__name__:22s} → {len(jobs)} jobs")
                break
            except Blocked as e:
                print(f"↻ {portal:14s} {engine.__name__} blocked ({e}); escalating…")
            except Exception as e:
                print(f"↻ {portal:14s} {engine.__name__} error ({type(e).__name__}: {e}); escalating…")
            time.sleep(1)
        else:
            cache[portal] = {**cache.get(portal, {}), "needs_manual_review": True}
            print(f"❌ {portal:14s} all engines exhausted — manual review")
    save_cache(cache)
    # sort India → Worldwide → other, newest first
    rank = {"India": 0, "Worldwide": 1, "Region-locked": 2}
    all_jobs.sort(key=lambda j: (rank.get(j.region, 3), j.date), reverse=False)
    return all_jobs

# ---------------------------------------------------------------- standalone email digest (replaces Aside routine)
# Set these as environment variables (or GitHub Actions secrets):
#   SMTP_HOST (default smtp.gmail.com), SMTP_PORT (default 587),
#   SMTP_USER, SMTP_PASS (Gmail App Password), DIGEST_TO
import os, smtplib
from email.mime.text import MIMEText

# "or" rather than a get() default: GitHub Actions passes an unset secret as an empty string.
SMTP_HOST = os.environ.get("SMTP_HOST") or "smtp.gmail.com"
SMTP_PORT = os.environ.get("SMTP_PORT") or "587"

def email_digest(new_jobs: list[Job]) -> None:
    to = os.environ.get("DIGEST_TO")
    user = os.environ.get("SMTP_USER")
    pw = os.environ.get("SMTP_PASS")
    if not (to and user and pw):
        print("(email skipped - set SMTP_USER, SMTP_PASS, DIGEST_TO to enable)")
        return
    if not new_jobs:
        print("(no new jobs - no email sent)")
        return
    rank = {"India": 0, "Worldwide": 1, "Region-locked": 2}
    new_jobs = sorted(new_jobs, key=lambda j: (rank.get(j.region, 3), j.date), reverse=False)
    rows = "".join(
        f'<tr><td>{j.title}</td><td>{j.company}</td><td>{j.region}</td>'
        f'<td>{j.location}</td><td>{j.level}</td><td>{j.date}</td>'
        f'<td><a href="{j.url}">Apply</a></td></tr>' for j in new_jobs)
    body = (f"<h2>{len(new_jobs)} new remote product designer roles</h2>"
            f"<table border=1 cellpadding=6 cellspacing=0>"
            f"<tr><th>Title</th><th>Company</th><th>Region</th><th>Location</th>"
            f"<th>Level</th><th>Date</th><th></th></tr>{rows}</table>")
    msg = MIMEText(body, "html")
    msg["Subject"] = f"{len(new_jobs)} new remote product designer roles ({dt.date.today()})"
    msg["From"], msg["To"] = user, to
    with smtplib.SMTP(SMTP_HOST, int(SMTP_PORT), timeout=30) as s:
        s.starttls(); s.login(user, pw); s.send_message(msg)
    print(f"✉ emailed {len(new_jobs)} new roles to {to}")

def build_dashboard(jobs: list[Job], path: str = "job-dashboard.html") -> None:
    """Regenerate the standalone HTML dashboard from the latest jobs."""
    data = json.dumps([asdict(j) for j in jobs])
    htmldoc = ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Remote Product Designer Jobs</title><style>"
        "body{font:15px system-ui;background:#0f1115;color:#e7eaf0;margin:0}"
        "header{padding:20px;border-bottom:1px solid #262b36}"
        "input,select{background:#181b22;border:1px solid #262b36;color:#e7eaf0;border-radius:8px;padding:8px}"
        ".wrap{padding:18px;max-width:1100px;margin:0 auto}"
        ".card{background:#181b22;border:1px solid #262b36;border-radius:12px;padding:16px;margin-bottom:12px;display:flex;justify-content:space-between;align-items:center}"
        ".m{color:#9aa3b2;font-size:13px}.apply{background:#2ecc71;color:#06281a;font-weight:700;text-decoration:none;padding:10px 16px;border-radius:9px}"
        "</style></head><body><header><h2>Remote Product Designer Jobs</h2>"
        "<input id=q placeholder='Search...'> <select id=region><option value=''>All regions</option>"
        "<option>India</option><option>Worldwide</option><option>Region-locked</option></select></header>"
        "<div class=wrap><div id=grid></div></div><script>const J=" + data + ";"
        "function r(){const q=document.getElementById('q').value.toLowerCase(),rg=document.getElementById('region').value;"
        "document.getElementById('grid').innerHTML=J.filter(j=>(!q||(j.title+j.company).toLowerCase().includes(q))&&(!rg||j.region===rg))"
        ".map(j=>`<div class=card><div><b>${j.title}</b><div class=m>${j.company} - ${j.location} - ${j.date} - ${j.source}</div></div>`+"
        "`<a class=apply href='${j.url}' target=_blank>Apply</a></div>`).join('')}"
        "['q','region'].forEach(i=>document.getElementById(i).addEventListener('input',r));r();</script></body></html>")
    open(path, "w").write(htmldoc)
    print(f"dashboard -> {path}")

if __name__ == "__main__":
    # load previously seen URLs to compute what's NEW since last run
    try:
        prev = {j["url"] for j in json.load(open("jobs.json"))}
    except Exception:
        prev = set()
    jobs = scrape()
    warn = "::warning::" if os.environ.get("GITHUB_ACTIONS") else "⚠ "  # ::warning:: shows on the Actions run page
    if not jobs:  # every source failed or came back empty: keep the last good list
        print(f"{warn}no jobs from any source, so jobs.json and the dashboard were left as they were.")
        raise SystemExit(0)
    new_jobs = [j for j in jobs if j.url not in prev]
    json.dump([asdict(j) for j in jobs], open("jobs.json", "w"), indent=1)
    build_dashboard(jobs)
    try:
        email_digest(new_jobs)
    except Exception as e:  # the data is already saved; failing here would skip the Action's commit step
        print(f"{warn}email digest of {len(new_jobs)} new roles not sent via {SMTP_HOST}:{SMTP_PORT} ({type(e).__name__}: {e}). "
              "Check SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS and DIGEST_TO. jobs.json and the dashboard were still updated.")
    print(f"\nTotal: {len(jobs)} jobs ({len(new_jobs)} new) -> jobs.json")
