"""Work out which applicant-tracking system a company's careers site runs on.

    python tools/fingerprint_ats.py names.txt out.json

The discovery tools answer "is this firm on a platform I support?". This one
answers the question behind it -- "what is this firm actually on?" -- so a
miss can be reported as a reason rather than a silence. Muller, for example,
looked like a miss until its careers site turned out to point at
SuccessFactors under a different hostname.

It tries the usual careers hostnames for a company name, follows redirects,
and matches the page against platform fingerprints. Output separates:

  supported   -- a platform this scanner already has an adapter for
  unsupported -- a real ATS, but one nothing here can read yet
  blocked     -- the site refuses non-browser clients (BMW, McKinsey)
  not found   -- no careers site located from the guessed hostnames

A "not found" means the guess list missed, not that the company has no
careers site: treat it as "look by hand", never as "no vacancies".
"""

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 job-tracker/1.0"),
    "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
    "Accept-Language": "en-GB,en;q=0.9",
}
TIMEOUT = 20

# Platform markers, as they appear in page source. Order matters: the first
# match wins, so put the distinctive ones first.
FINGERPRINTS = [
    ("workday",         ["myworkdayjobs.com", "wday/cxs"]),
    ("successfactors",  ["successfactors", "/go/", "jobTitle-link", "careersection"]),
    ("phenom",          ["phenompeople", "phenom", "ddoKey", "/widgets"]),
    ("eightfold",       ["eightfold", "api/apply/v2", "pcsx"]),
    ("radancy",         ["radancy", "search-jobs/results", "sr-job-item"]),
    ("avature",         ["avature", "SearchJobs/?jobRecordsPerPage", "PipelineDetail"]),
    ("greenhouse",      ["greenhouse.io", "boards.greenhouse"]),
    ("lever",           ["jobs.lever.co", "api.lever.co"]),
    ("smartrecruiters", ["smartrecruiters"]),
    ("ashby",           ["ashbyhq"]),
    ("workable",        ["workable.com"]),
    ("icims",           ["icims"]),
    ("taleo",           ["taleo", "TGnewUI", "tgnewui"]),
    ("oracle",          ["oraclecloud.com", "recruitingCEJobRequisitions"]),
    ("oleeo",           ["oleeo", "tal.net"]),
    ("tribepad",        ["tribepad"]),
    ("eploy",           ["eploy"]),
    ("jobtrain",        ["jobtrain"]),
    ("hireserve",       ["hireserve"]),
    ("networx",         ["networxrecruitment", "networx"]),
    ("teamtailor",      ["teamtailor"]),
    ("recruitee",       ["recruitee"]),
    ("pinpoint",        ["pinpointhq"]),
    ("applied",         ["beapplied"]),
]

SUPPORTED = {"workday", "successfactors", "phenom", "eightfold", "radancy",
             "avature", "greenhouse", "lever", "smartrecruiters", "ashby",
             "workable", "oracle", "taleo"}

STOP = {"the", "and", "group", "plc", "ltd", "limited", "inc", "co", "company",
        "holdings", "international", "uk", "ireland", "global", "corporation"}


def slugs(name):
    base = re.sub(r"[^a-z0-9 ]", "", name.lower())
    words = [w for w in base.split() if w]
    core = [w for w in words if w not in STOP] or words
    out = []
    for v in ("".join(core), "-".join(core), core[0] if core else "", "".join(words)):
        if v and v not in out:
            out.append(v)
    return out[:3]


def candidate_urls(name):
    urls = []
    for slug in slugs(name):
        for tld in (".com", ".co.uk"):
            urls += [f"https://careers.{slug}{tld}", f"https://jobs.{slug}{tld}",
                     f"https://www.{slug}{tld}/careers"]
    return urls


def identify(url, session):
    try:
        r = session.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
    except requests.exceptions.SSLError:
        return None
    except requests.exceptions.ConnectionError:
        return None
    except requests.exceptions.ReadTimeout:
        # A hang on a live host is how bot walls behave (BMW, McKinsey).
        return {"status": "blocked", "platform": None, "url": url}
    except requests.RequestException:
        return None
    if r.status_code >= 400:
        return None
    body = (r.text or "")[:400_000]
    hay = body.lower() + " " + r.url.lower()
    for platform, markers in FINGERPRINTS:
        if any(m.lower() in hay for m in markers):
            return {"status": "supported" if platform in SUPPORTED else "unsupported",
                    "platform": platform, "url": r.url}
    return {"status": "unknown-platform", "platform": None, "url": r.url}


def probe(name):
    session = requests.Session()
    for url in candidate_urls(name):
        hit = identify(url, session)
        if hit:
            return {"name": name, **hit}
        time.sleep(0.1)
    return {"name": name, "status": "not-found", "platform": None, "url": None}


def run(names, out_path=None, workers=6):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(probe, names))
    for r in sorted(results, key=lambda r: (r["status"], r["name"])):
        print(f"{r['status']:<16} {str(r['platform']):<16} {r['name']:<28} {r['url'] or ''}"[:150],
              flush=True)
    counts = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    print("\n=== " + ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) + " ===")
    if out_path:
        json.dump(results, open(out_path, "w"), indent=2)
    return results


if __name__ == "__main__":
    names = [l.strip() for l in open(sys.argv[1], encoding="utf-8")
             if l.strip() and not l.startswith("#")]
    run(names, sys.argv[2] if len(sys.argv) > 2 else None)
