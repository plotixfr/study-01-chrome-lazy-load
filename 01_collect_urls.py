#!/usr/bin/env python3
"""Step 1 — build a frozen sample of live recipe pages, one per site.

Source: the test fixtures of github.com/hhursev/recipe-scrapers
(tests/test_data/<host>/<name>.json, field "canonical_url"), pinned to one
commit that is recorded in data/urls.json.

Selection, in order:
  1. Every fixture JSON is read; its canonical_url becomes a candidate page URL
     (host-only values are not recipe pages and are skipped; relative paths are
     joined to the fixture's host).
  2. Candidates are grouped by site: the registrable domain's label, so
     hellofresh.com and hellofresh.fr (same site, different country) count once.
  3. Sites are shuffled with a fixed seed and validated in that order with one
     HTTP GET (10 s budget, mobile Chrome user agent). A site whose first URL
     fails falls back to its next fixture URL.
  4. A URL passes if: final status 200, HTML, no redirect to another site or to
     the homepage, and at least 5 <img> tags in the served HTML.
  5. The first --target passing sites (in shuffled order) form the sample.

Outputs: data/urls.json, data/skipped_urls.csv, data/fixture_candidates.csv.
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import csv
import json
import random
import ipaddress
import re
import socket
import subprocess
import sys
import tempfile
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
import tldextract

from common import CANDIDATES_CSV, DATA, SKIPPED_CSV, URLS_JSON, mobile_user_agent, utc_now

REPO = "hhursev/recipe-scrapers"
REPO_GIT = f"https://github.com/{REPO}.git"
FIXTURE_PREFIX = "tests/test_data/"

GET_BUDGET_S = 10.0          # total wall-clock budget per validation GET
MAX_HTML_BYTES = 10_000_000  # stop reading after 10 MB of (decoded) HTML
MIN_IMG_TAGS = 5
IMG_TAG = re.compile(rb"<img\b", re.IGNORECASE)

# Offline public-suffix snapshot (no network fetch), private suffixes included
# so that e.g. foo.blogspot.com and bar.blogspot.com are different sites.
EXTRACT = tldextract.TLDExtract(suffix_list_urls=(), include_psl_private_domains=True, cache_dir=None)


def site_key(url_or_host: str) -> tuple[str, str]:
    """Return (site, registrable_domain) for a URL or host."""
    host = urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    host = (host or "").lower().strip(".")
    ext = EXTRACT(host)
    if not ext.suffix:
        return host, host
    return ext.domain.lower(), f"{ext.domain}.{ext.suffix}".lower()


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def checkout_fixtures(ref: str, dest: Path) -> tuple[str, str]:
    """Shallow, blobless fetch of one commit; check out only the fixture JSON files.

    Uses plain git over HTTPS (no GitHub REST API, so no API rate limit).
    """
    git("init", "-q", str(dest))
    git("remote", "add", "origin", REPO_GIT, cwd=dest)
    git("fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", ref, cwd=dest)
    sha = git("rev-parse", "FETCH_HEAD", cwd=dest)
    date = git("show", "-s", "--format=%cI", "FETCH_HEAD", cwd=dest)
    git("config", "core.sparseCheckout", "true", cwd=dest)
    (dest / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (dest / ".git" / "info" / "sparse-checkout").write_text(f"/{FIXTURE_PREFIX}*/*.json\n")
    git("checkout", "-q", sha, cwd=dest)
    return sha, date


def read_fixture(root: Path, path: str) -> dict:
    host_folder = path[len(FIXTURE_PREFIX):].split("/", 1)[0]
    row = {"fixture_path": path, "host_folder": host_folder, "canonical_url_raw": "", "url": "", "url_status": ""}
    try:
        data = json.loads((root / path).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — logged, never fatal
        row["url_status"] = f"fixture_read_error: {type(exc).__name__}"
        return row
    raw = str(data.get("canonical_url") or "").strip()
    host = str(data.get("host") or host_folder).strip()
    row["canonical_url_raw"] = raw
    if raw.startswith(("http://", "https://")) and (urlsplit(raw).path or "/") != "/":
        row["url"], row["url_status"] = raw, "ok"
    elif raw.startswith("/") and len(raw) > 1:
        row["url"], row["url_status"] = f"https://{host}{raw}", "relative_joined_to_host"
    elif not raw:
        row["url_status"] = "no_canonical_url"
    else:
        row["url_status"] = "not_a_page_url (host or homepage only)"
    return row


import urllib3.util.connection as _u3conn  # noqa: E402

_create_connection = _u3conn.create_connection


def _public_only_connection(*args, **kwargs):
    """Check the address the socket actually connected to (closes the DNS-rebinding gap between the
    pre-request check and urllib3's own lookup)."""
    sock = _create_connection(*args, **kwargs)
    peer = ipaddress.ip_address(sock.getpeername()[0].split("%")[0])
    if not peer.is_global:
        sock.close()
        raise ConnectionRefusedError(f"refused non-public peer address {peer}")
    return sock


_u3conn.create_connection = _public_only_connection   # urllib3 2.x resolves it at call time

PINNED_REF = "b710f283c374cb60768b6e680145c300f54f724b"   # reviewed fixture commit used for the published sample
MAX_REDIRECTS = 10


def assert_public_url(url: str) -> None:
    """Refuse anything but http(s) to hosts whose every address is public (no loopback/private/link-local)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"refused non-http(s) URL: {url[:80]}")
    infos = socket.getaddrinfo(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80))
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global:
            raise ValueError(f"refused non-public address {ip} for {parts.hostname}")


def check_url(url: str, user_agent: str) -> dict:
    """One GET with a hard 10 s wall-clock budget. Never raises."""
    t0 = time.monotonic()
    rec = {"final_url": "", "http_status": "", "content_type": "", "img_tags": "", "html_bytes": "", "error": ""}
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        # Follow redirects by hand so every hop is checked before it is requested (SSRF guard).
        current = url
        for _ in range(MAX_REDIRECTS + 1):
            assert_public_url(current)
            r = requests.get(current, headers=headers, timeout=GET_BUDGET_S, allow_redirects=False, stream=True)
            if r.is_redirect and r.headers.get("Location"):
                current = urljoin(current, r.headers["Location"])
                r.close()
                if time.monotonic() - t0 > GET_BUDGET_S:
                    raise TimeoutError(f"GET exceeded {GET_BUDGET_S:.0f} s")
                continue
            break
        else:
            raise ValueError(f"more than {MAX_REDIRECTS} redirects")
        with r:
            rec["http_status"] = r.status_code
            rec["final_url"] = r.url
            rec["content_type"] = r.headers.get("Content-Type", "")
            body = bytearray()
            for chunk in r.iter_content(chunk_size=65536):
                body += chunk
                if len(body) >= MAX_HTML_BYTES:
                    break
                if time.monotonic() - t0 > GET_BUDGET_S:
                    raise TimeoutError(f"GET exceeded {GET_BUDGET_S:.0f} s")
            rec["html_bytes"] = len(body)
            rec["img_tags"] = len(IMG_TAG.findall(body))
    except Exception as exc:  # noqa: BLE001
        rec["error"] = f"{type(exc).__name__}: {exc}"[:240]
    rec["elapsed_s"] = round(time.monotonic() - t0, 2)
    rec["checked_utc"] = utc_now()
    return rec


def judge(url: str, site: str, rec: dict) -> str:
    """Return '' if the URL passes, else the skip reason."""
    if rec["error"]:
        return "request_error"
    if rec["http_status"] != 200:
        return f"http_{rec['http_status']}"
    final_site, _ = site_key(rec["final_url"])
    if final_site != site:
        return f"redirected_offsite ({final_site})"
    if (urlsplit(rec["final_url"]).path or "/") == "/" and (urlsplit(url).path or "/") != "/":
        return "redirected_to_homepage"
    if "html" not in rec["content_type"].lower():
        return "not_html"
    if rec["img_tags"] < MIN_IMG_TAGS:
        return f"fewer_than_{MIN_IMG_TAGS}_img_tags ({rec['img_tags']})"
    return ""


def validate_site(site: str, urls: list[dict], user_agent: str) -> tuple[dict | None, list[dict]]:
    """Try a site's URLs in order; return (accepted_record, failed_attempts)."""
    failed = []
    for cand in urls:
        rec = check_url(cand["url"], user_agent)
        reason = judge(cand["url"], site, rec)
        attempt = {**cand, **rec, "site": site, "reason": reason}
        if not reason:
            return attempt, failed
        failed.append(attempt)
    return None, failed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", type=int, default=100, help="number of sites to accept (default 100)")
    ap.add_argument("--seed", type=int, default=2026, help="shuffle seed for the site order (default 2026)")
    ap.add_argument("--ref", default=PINNED_REF,
                    help=f"recipe-scrapers git ref (default: the reviewed commit {PINNED_REF[:12]} used in Study 01)")
    ap.add_argument("--workers", type=int, default=16, help="parallel GETs per batch (default 16)")
    args = ap.parse_args()

    DATA.mkdir(parents=True, exist_ok=True)
    user_agent = mobile_user_agent()

    print(f"Fetching fixture JSON files of {REPO}@{args.ref} (shallow git checkout) …")
    with tempfile.TemporaryDirectory(prefix="recipe-scrapers-") as tmp:
        root = Path(tmp) / "repo"
        sha, commit_date = checkout_fixtures(args.ref, root)
        paths = sorted(p.relative_to(root).as_posix() for p in (root / FIXTURE_PREFIX).glob("*/*.json"))
        fixtures = [read_fixture(root, p) for p in paths]
    print(f"  commit {sha[:12]} ({commit_date}), {len(paths)} fixture JSON files")
    if not fixtures:
        sys.exit("No fixture JSON files found; the repository layout may have changed.")
    for f in fixtures:
        f["site"], f["registrable_domain"] = site_key(f["url"]) if f["url"] else ("", "")
    with CANDIDATES_CSV.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(fixtures[0].keys()))
        w.writeheader()
        w.writerows(fixtures)
    usable = [f for f in fixtures if f["url"]]
    print(f"  {len(usable)} fixtures carry a page URL ({len(fixtures) - len(usable)} do not)")

    skipped: list[dict] = []
    for f in fixtures:
        if not f["url"]:
            skipped.append({**f, "reason": f["url_status"], "url": f["canonical_url_raw"]})

    # Group by site (one URL per site), deterministic order inside each site.
    sites: "OrderedDict[str, list[dict]]" = OrderedDict()
    for f in sorted(usable, key=lambda x: x["fixture_path"]):
        bucket = sites.setdefault(f["site"], [])
        if f["url"] not in {b["url"] for b in bucket}:
            bucket.append(f)
    order = sorted(sites)
    random.Random(args.seed).shuffle(order)
    print(f"  {len(order)} distinct sites; validating in seeded order (seed={args.seed}) until {args.target} pass")

    accepted: list[dict] = []
    drawn = 0
    validated_not_needed = 0
    for start in range(0, len(order), args.workers):
        if len(accepted) >= args.target:
            break
        batch = order[start:start + args.workers]
        with cf.ThreadPoolExecutor(len(batch)) as pool:
            results = list(pool.map(lambda s: validate_site(s, sites[s], user_agent), batch))
        for site, (ok, failed) in zip(batch, results):
            if len(accepted) >= args.target:
                validated_not_needed += 1
                continue
            drawn += 1
            skipped.extend(failed)
            if ok:
                accepted.append(ok)
                tried = {f["url"] for f in failed} | {ok["url"]}
                for c in sites[site]:
                    if c["url"] not in tried:
                        skipped.append({**c, "site": site, "reason": "duplicate_site (one URL per site)"})
        print(f"  … drawn {drawn:>3} sites, accepted {len(accepted):>3}")

    if len(accepted) < args.target:
        print(f"WARNING: only {len(accepted)} sites passed; the fixture pool is exhausted.", file=sys.stderr)

    urls = []
    for rank, a in enumerate(accepted, 1):
        urls.append({
            "rank": rank,
            "site": a["site"],
            "domain": site_key(a["final_url"])[1],
            "url": a["final_url"],
            "fixture_url": a["url"],
            "fixture_path": a["fixture_path"],
            "http_status": a["http_status"],
            "img_tags_in_html": a["img_tags"],
            "html_bytes": a["html_bytes"],
            "checked_utc": a["checked_utc"],
        })
    domains = [u["domain"] for u in urls]
    assert len(set(domains)) == len(domains), "duplicate domains in sample"
    assert len({u["site"] for u in urls}) == len(urls), "duplicate sites in sample"

    out = {
        "study": "Unlockd Research · Study 01 — Chromium effective connection type vs speculative image loading",
        "created_utc": utc_now(),
        "source": {
            "repository": f"https://github.com/{REPO}",
            "commit": sha,
            "commit_date": commit_date,
            "fixtures": f"{FIXTURE_PREFIX}<host>/<name>.json, field canonical_url",
        },
        "selection": {
            "target": args.target,
            "accepted": len(urls),
            "seed": args.seed,
            "fixtures_total": len(fixtures),
            "fixtures_with_page_url": len(usable),
            "distinct_sites_in_pool": len(order),
            "sites_drawn": drawn,
            "sites_validated_after_quota_filled": validated_not_needed,
            "one_url_per": "site = registrable-domain label (hellofresh.com and hellofresh.fr count once)",
            "pass_rule": f"HTTP 200, HTML, no off-site or homepage redirect, >= {MIN_IMG_TAGS} <img> tags in served HTML",
            "get_budget_seconds": GET_BUDGET_S,
            "user_agent": user_agent,
        },
        "urls": urls,
    }
    URLS_JSON.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    skip_fields = ["site", "registrable_domain", "host_folder", "fixture_path", "url", "reason",
                   "http_status", "final_url", "content_type", "img_tags", "html_bytes", "error",
                   "elapsed_s", "checked_utc"]
    with SKIPPED_CSV.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=skip_fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(skipped)

    reasons: dict[str, int] = {}
    for s in skipped:
        key = s["reason"].split(" (")[0]
        reasons[key] = reasons.get(key, 0) + 1
    print(f"\nAccepted {len(urls)} URLs from {len(urls)} distinct sites/domains -> {URLS_JSON.relative_to(DATA.parent)}")
    print(f"Skipped {len(skipped)} URLs -> {SKIPPED_CSV.relative_to(DATA.parent)}")
    for k, v in sorted(reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {v:>5}  {k}")


if __name__ == "__main__":
    main()
