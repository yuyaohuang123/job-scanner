"""Turn a fingerprint hit into the config an adapter needs.

    python tools/extract_config.py ats_audit.json out.json

fingerprint_ats.py says "this firm runs SuccessFactors". That isn't enough
to scan it: the adapter also needs the tenant path, the site id, the search
prefix -- whatever that platform keys on. This reads the careers page (and,
where the landing page is only marketing, one page deeper) and pulls those
out, so a supported-but-unconfigured firm becomes a config block.

Anything it cannot pin down is reported rather than guessed: a wrong site id
produces a firm that silently returns nothing every morning, which is worse
than a firm that is openly missing.
"""

import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor

import requests

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 job-tracker/1.0"),
    "Accept": "text/html,*/*;q=0.8",
}
TIMEOUT = 25

PATTERNS = {
    "workday": re.compile(
        r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_\-]+)"),
    # Two shapes in the wild: a tenant path (Muller's /Mueller_UK/search/)
    # and search at the root (Reckitt's /search/). The second group is empty
    # for the rootless kind.
    "successfactors": re.compile(
        r"https?://([a-z0-9.\-]+)/(?:([A-Za-z0-9_\-]{2,40})/)?(?:search|go)/"),
    "oracle": re.compile(
        r"https?://([a-z0-9.\-]+)/hcm[A-Za-z]*/(?:CandidateExperience/)?[^/]*/?sites/([A-Za-z0-9_\-]+)"),
    "avature": re.compile(
        r"https?://([a-z0-9.\-]+)/([A-Za-z0-9_/\-]{2,40})/SearchJobs"),
    "eightfold": re.compile(r"[?&]domain=([a-z0-9.\-]+)"),
    "smartrecruiters": re.compile(
        r"https?://careers\.smartrecruiters\.com/([A-Za-z0-9_\-]+)"),
}
# Phenom and Radancy key on the locale path rather than a site id.
PHENOM_PATH = re.compile(r"https?://[a-z0-9.\-]+/((?:[a-z]{2,8}/){1,2})(?:search-results|jobs)")
RADANCY_PREFIX = re.compile(r"https?://[a-z0-9.\-]+/([a-z]{2}(?:_[A-Z]{2})?)/search-jobs")


def _get(session, url):
    try:
        r = session.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
        return r if r.status_code < 400 else None
    except requests.RequestException:
        return None


def _deeper_pages(html, base_host):
    """Links that plausibly lead from a marketing page to the real board."""
    out = []
    for href in re.findall(r'href="([^"]+)"', html or "")[:400]:
        low = href.lower()
        if any(k in low for k in ("search-results", "search-jobs", "/searchjobs",
                                  "/jobs", "/search/", "job-search", "vacanc",
                                  "myworkdayjobs", "/go/")):
            if href.startswith("//"):
                href = "https:" + href
            elif href.startswith("/"):
                href = f"https://{base_host}{href}"
            if href.startswith("http"):
                out.append(href)
    seen, keep = set(), []
    for u in out:
        if u not in seen:
            seen.add(u); keep.append(u)
    return keep[:6]


def extract(entry):
    name, platform, url = entry["name"], entry.get("platform"), entry.get("url")
    if entry.get("status") != "supported" or not url:
        return None
    session = requests.Session()
    r = _get(session, url)
    if r is None:
        return {"name": name, "platform": platform, "error": "careers page unreachable"}

    pages = [(r.url, r.text or "")]
    host = r.url.split("//", 1)[-1].split("/", 1)[0]
    for link in _deeper_pages(r.text, host):
        rr = _get(session, link)
        if rr is not None:
            pages.append((rr.url, rr.text or ""))
        if len(pages) >= 4:
            break

    for page_url, html in pages:
        hay = page_url + "\n" + html[:400_000]
        if platform == "workday":
            m = PATTERNS["workday"].search(hay)
            if m and m.group(3).lower() not in ("en-us", "job", "jobs"):
                return {"name": name, "platform": "workday",
                        "host": f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com",
                        "tenant": m.group(1), "site": m.group(3)}
        elif platform == "successfactors":
            m = PATTERNS["successfactors"].search(hay)
            if m:
                site = m.group(2) or ""
                if site.lower() in ("search", "go", "content", "job", "jobs"):
                    site = ""
                return {"name": name, "platform": "successfactors",
                        "host": m.group(1), "site": site}
        elif platform == "oracle":
            m = PATTERNS["oracle"].search(hay)
            if m:
                return {"name": name, "platform": "oracle",
                        "host": m.group(1), "site": m.group(2)}
        elif platform == "avature":
            m = PATTERNS["avature"].search(hay)
            if m:
                return {"name": name, "platform": "avature",
                        "host": m.group(1), "portal": m.group(2)}
        elif platform == "eightfold":
            m = PATTERNS["eightfold"].search(hay)
            if m:
                return {"name": name, "platform": "eightfold",
                        "host": page_url.split("//", 1)[-1].split("/", 1)[0],
                        "domain": m.group(1)}
        elif platform == "smartrecruiters":
            m = PATTERNS["smartrecruiters"].search(hay)
            if m:
                return {"name": name, "platform": "smartrecruiters", "board": m.group(1)}
        elif platform == "phenom":
            m = PHENOM_PATH.search(hay)
            path = m.group(1).strip("/") if m else None
            if not path:
                # Landing pages are usually /<country>/<lang>.
                p = [s for s in page_url.split("//", 1)[-1].split("/")[1:] if s]
                path = "/".join(p[:2]) if len(p) >= 2 else None
            if path:
                return {"name": name, "platform": "phenom",
                        "host": page_url.split("//", 1)[-1].split("/", 1)[0],
                        "search_path": f"{path}/search-results"}
        elif platform == "radancy":
            m = RADANCY_PREFIX.search(hay)
            return {"name": name, "platform": "radancy",
                    "host": page_url.split("//", 1)[-1].split("/", 1)[0],
                    "path_prefix": m.group(1) if m else ""}

    return {"name": name, "platform": platform, "error": "could not locate board parameters"}


def run(entries, out_path=None, workers=6):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = [r for r in pool.map(extract, entries) if r]
    ok = [r for r in results if "error" not in r]
    bad = [r for r in results if "error" in r]
    for r in sorted(ok, key=lambda r: (r["platform"], r["name"])):
        bits = " ".join(f"{k}={v}" for k, v in r.items() if k not in ("name", "platform"))
        print(f"OK   {r['platform']:<16} {r['name']:<28} {bits}"[:170], flush=True)
    for r in sorted(bad, key=lambda r: r["name"]):
        print(f"MISS {r['platform']:<16} {r['name']:<28} {r['error']}", flush=True)
    print(f"\n=== extracted {len(ok)}, could not pin down {len(bad)} ===")
    if out_path:
        json.dump(ok, open(out_path, "w"), indent=2)
    return ok


if __name__ == "__main__":
    data = json.load(open(sys.argv[1]))
    run(data, sys.argv[2] if len(sys.argv) > 2 else None)
