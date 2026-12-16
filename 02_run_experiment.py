#!/usr/bin/env python3
"""Step 2 — paired benchmark: the same Chromium told "4G" vs "3G", real network.

For every site in data/urls.json and every trial, the two conditions run back to
back in a random (seeded) order. Each run is a fresh browser process + fresh
incognito context, 390 x 844 CSS px, DPR 2, mobile + touch, zero scrolling.
The two arms differ only in --force-effective-connection-type; bandwidth and
latency are NOT throttled.

Per run:
  * navigator.connection.effectiveType is read at document start (init script)
    and at DOMContentLoaded; any mismatch aborts the whole experiment.
  * A CDP Network session attached before navigation records every request;
    image bytes = sum of Network.loadingFinished.encodedDataLength for requests
    whose Network.responseReceived type is "Image" (main renderer target, i.e.
    the page and its same-process frames).
  * After DOMContentLoaded the page is observed for exactly 12 s, then a DOM
    script counts <img>, lazy <img>, lazy <img> fully below the 844 px fold
    that are already loaded, and the farthest such image.

Before any site is visited, a preflight runs both launch configs on a local
synthetic page (lazy images every 100 px below the fold) and aborts unless the
two configs report the expected effectiveType AND load to different depths.

Pairs are appended to results/raw_runs.csv only when both runs finished, so an
interrupted run resumes cleanly: rerun the same command.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import http.server
import json
import platform
import random
import sys
import threading
import time
from importlib import metadata
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright

from common import (CONDITIONS, DEVICE_SCALE_FACTOR, FOLD_PX, NAV_TIMEOUT_MS, OBSERVE_SECONDS, RAW_CSV,
                    RESULTS, RUN_META_JSON, URLS_JSON, VIEWPORT, mobile_user_agent, utc_now)

FIELDS = [
    "run_utc", "site", "domain", "url", "trial", "condition", "flag", "order_in_pair", "status", "error",
    "main_status", "final_url", "page_title",
    "ect_at_doc_start", "ect_at_dcl", "ect_at_end", "rtt_at_dcl", "downlink_at_dcl",
    "dcl_s", "window_s",
    "img_requests", "img_requests_started", "img_requests_finished", "img_requests_failed",
    "img_requests_inflight_end", "img_bytes", "img_bytes_incl_partial", "img_from_cache",
    "all_requests", "all_bytes", "pw_img_requests_all_frames",
    "dom_img_total", "dom_img_lazy", "dom_lazy_below_fold", "dom_lazy_below_fold_loaded",
    "dom_max_loaded_lazy_dist_px", "dom_eager_below_fold_loaded", "dom_img_loaded_network",
    "inner_width", "inner_height", "scroll_y", "doc_height",
    "chromium_version", "playwright_version", "seed",
]

# Runs in every document before any page script: records what Blink reports
# at the very start of the document, when lazy-load observers are created.
INIT_SCRIPT = """
(() => {
  try {
    const c = navigator.connection;
    Object.defineProperty(window, '__unlockdEctAtStart', {
      value: c ? c.effectiveType : null, enumerable: false, configurable: true });
  } catch (e) {}
})();
"""

CONN_JS = """
() => {
  const c = navigator.connection;
  return {
    start: (typeof window.__unlockdEctAtStart === 'undefined') ? null : window.__unlockdEctAtStart,
    now: c ? c.effectiveType : null,
    rtt: c ? c.rtt : null,
    downlink: c ? c.downlink : null,
  };
}
"""

DOM_JS = """
(fold) => {
  const sy = window.scrollY || 0;
  const out = {
    img_total: 0, img_lazy: 0, lazy_below_fold: 0, lazy_below_fold_loaded: 0,
    max_loaded_lazy_dist_px: null, eager_below_fold_loaded: 0, img_loaded_network: 0,
    inner_width: window.innerWidth, inner_height: window.innerHeight, scroll_y: sy,
    doc_height: Math.max(document.documentElement ? document.documentElement.scrollHeight : 0,
                         document.body ? document.body.scrollHeight : 0),
    title: (document.title || '').slice(0, 120),
  };
  for (const img of Array.from(document.images)) {
    out.img_total++;
    const src = img.currentSrc || img.src || '';
    // data:/blob: placeholders report naturalWidth > 0 without any download.
    const loaded = img.complete && img.naturalWidth > 0 && /^https?:/i.test(src);
    if (loaded) out.img_loaded_network++;
    const top = img.getBoundingClientRect().top + sy;   // document y of the top edge
    const below = top > fold;                            // entirely below the first screen
    if (img.loading === 'lazy') {
      out.img_lazy++;
      if (below) {
        out.lazy_below_fold++;
        if (loaded) {
          out.lazy_below_fold_loaded++;
          const d = Math.round(top - fold);
          if (out.max_loaded_lazy_dist_px === null || d > out.max_loaded_lazy_dist_px) out.max_loaded_lazy_dist_px = d;
        }
      }
    } else if (below && loaded) {
      out.eager_below_fold_loaded++;
    }
  }
  return out;
}
"""


class FlagNotEffective(RuntimeError):
    pass


def abort_flag(cond: str, reported, where: str, version: str) -> FlagNotEffective:
    flag = CONDITIONS[cond]["flag"]
    return FlagNotEffective(
        f"\nABORT: the Chromium flag did not take effect ({where}).\n"
        f"  condition {cond}: navigator.connection.effectiveType = {reported!r}, expected "
        f"{CONDITIONS[cond]['expected']!r}\n"
        f"  browser: Chromium {version}\n"
        f"  The exact flag needed is:  {flag}\n"
        f"  (values are case-sensitive: Slow-2G, 2G, 3G, 4G). It must reach the network service, which\n"
        f"  Playwright's headless *shell* does not do: launch the full build (channel='chromium').\n"
        f"  Field-trial fallback: --force-fieldtrials=NetworkQualityEstimator/Forced "
        f"--force-fieldtrial-params=NetworkQualityEstimator.Forced:force_effective_connection_type/{cond}\n"
    )


# --------------------------------------------------------------------------- network capture


class NetTally:
    """Per-request bookkeeping from CDP Network events (main renderer target)."""

    def __init__(self) -> None:
        self.req: dict[str, dict] = {}

    def _r(self, rid: str) -> dict:
        return self.req.setdefault(rid, {"type": None, "url": "", "responded": False, "finished": False,
                                         "failed": False, "bytes": 0, "partial": 0, "cached": False})

    def will_be_sent(self, e: dict) -> None:
        r = self._r(e["requestId"])
        r["url"] = e.get("request", {}).get("url", r["url"])
        r["type"] = e.get("type") or r["type"]

    def response(self, e: dict) -> None:
        r = self._r(e["requestId"])
        resp = e.get("response", {})
        r["type"] = e.get("type") or r["type"]
        r["url"] = r["url"] or resp.get("url", "")
        r["responded"] = True
        r["cached"] = r["cached"] or bool(resp.get("fromDiskCache") or resp.get("fromPrefetchCache")
                                          or resp.get("fromServiceWorker"))

    def data(self, e: dict) -> None:
        self._r(e["requestId"])["partial"] += int(e.get("encodedDataLength") or 0)

    def finished(self, e: dict) -> None:
        r = self._r(e["requestId"])
        r["finished"] = True
        r["bytes"] = int(e.get("encodedDataLength") or 0)

    def failed(self, e: dict) -> None:
        r = self._r(e["requestId"])
        r["failed"] = True
        r["type"] = e.get("type") or r["type"]

    def from_cache(self, e: dict) -> None:
        self._r(e["requestId"])["cached"] = True

    def attach(self, cdp) -> None:
        cdp.on("Network.requestWillBeSent", self.will_be_sent)
        cdp.on("Network.responseReceived", self.response)
        cdp.on("Network.dataReceived", self.data)
        cdp.on("Network.loadingFinished", self.finished)
        cdp.on("Network.loadingFailed", self.failed)
        cdp.on("Network.requestServedFromCache", self.from_cache)

    def summary(self) -> dict:
        reqs = [dict(r) for r in self.req.values() if r["url"].startswith(("http://", "https://"))]
        imgs = [r for r in reqs if r["type"] == "Image"]
        inflight = [r for r in imgs if not r["finished"] and not r["failed"]]
        return {
            "img_requests": sum(r["responded"] for r in imgs),
            "img_requests_started": len(imgs),
            "img_requests_finished": sum(r["finished"] for r in imgs),
            "img_requests_failed": sum(r["failed"] for r in imgs),
            "img_requests_inflight_end": len(inflight),
            "img_bytes": sum(r["bytes"] for r in imgs if r["finished"]),
            "img_bytes_incl_partial": sum(r["bytes"] if r["finished"] else r["partial"] for r in imgs),
            "img_from_cache": sum(r["cached"] for r in imgs),
            "all_requests": len(reqs),
            "all_bytes": sum(r["bytes"] for r in reqs if r["finished"]),
        }


# --------------------------------------------------------------------------- browser helpers


UNTRUSTED_TEXT_FIELDS = ("page_title", "error", "final_url")


def csv_safe(row: dict) -> dict:
    """Neutralise spreadsheet formula injection in text that comes from web pages."""
    out = dict(row)
    for k in UNTRUSTED_TEXT_FIELDS:
        v = out.get(k)
        if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
            out[k] = "'" + v
    return out


async def launch(p, cond: str):
    # channel="chromium" = the full Chromium build in new-headless mode. Playwright's default
    # headless shell ignores --force-effective-connection-type (verified: it reports 4g on 3G).
    # chromium_sandbox=True: these are untrusted live pages with ads; Playwright passes --no-sandbox by default.
    return await p.chromium.launch(channel="chromium", headless=True, chromium_sandbox=True,
                                   args=[CONDITIONS[cond]["flag"]])


async def new_context(browser, user_agent: str):
    ctx = await browser.new_context(
        viewport=VIEWPORT, screen=VIEWPORT, device_scale_factor=DEVICE_SCALE_FACTOR,
        is_mobile=True, has_touch=True, user_agent=user_agent, locale="en-US",
    )
    await ctx.add_init_script(INIT_SCRIPT)
    return ctx


EVAL_TIMEOUT_S = 20.0    # hard cap per page.evaluate (main-thread-blocking pages)
CLOSE_TIMEOUT_S = 15.0


async def evaluate_retry(page, js: str, arg=None):
    """page.evaluate, retried once if the page navigated in the meantime."""
    # page.evaluate has no timeout of its own: a page that blocks its main thread would hang forever.
    try:
        return await asyncio.wait_for(page.evaluate(js, arg), EVAL_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise
    except Exception:  # noqa: BLE001
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception:  # noqa: BLE001
            pass
        return await asyncio.wait_for(page.evaluate(js, arg), EVAL_TIMEOUT_S)


# --------------------------------------------------------------------------- one run


async def run_one(p, cond: str, site: dict, trial: int, order_in_pair: int, seed: int, pw_version: str) -> dict:
    row = {k: "" for k in FIELDS}
    row.update(run_utc=utc_now(), site=site["site"], domain=site["domain"], url=site["url"], trial=trial,
               condition=cond, flag=CONDITIONS[cond]["flag"], order_in_pair=order_in_pair, seed=seed,
               playwright_version=pw_version)
    browser = await launch(p, cond)
    version = browser.version
    row["chromium_version"] = version
    try:
        ctx = await new_context(browser, mobile_user_agent(version.split(".")[0]))
        page = await ctx.new_page()
        cdp = await ctx.new_cdp_session(page)
        tally = NetTally()
        tally.attach(cdp)
        await cdp.send("Network.enable")
        pw_imgs = {"n": 0, "open": True}

        def on_finished(req):
            if pw_imgs["open"] and req.resource_type == "image" and req.url.startswith(("http://", "https://")):
                pw_imgs["n"] += 1

        page.on("requestfinished", on_finished)

        t0 = time.monotonic()
        try:
            resp = await page.goto(site["url"], wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
        except Exception as exc:  # noqa: BLE001
            row.update(status="nav_error", error=f"{type(exc).__name__}: {exc}"[:300])
            row.update(tally.summary())
            return row
        t_dcl = time.monotonic()
        row["dcl_s"] = round(t_dcl - t0, 3)
        row["main_status"] = resp.status if resp else ""

        try:
            conn = await evaluate_retry(page, CONN_JS)
        except Exception as exc:  # noqa: BLE001
            conn = None
            row["error"] = f"connection check failed: {type(exc).__name__}: {exc}"[:300]
        if conn:
            row.update(ect_at_doc_start=conn["start"] or "", ect_at_dcl=conn["now"] or "",
                       rtt_at_dcl=conn["rtt"], downlink_at_dcl=conn["downlink"])
            expected = CONDITIONS[cond]["expected"]
            for where, value in (("document start", conn["start"]), ("DOMContentLoaded", conn["now"])):
                if value is not None and value != expected:
                    raise abort_flag(cond, value, f"{where} on {site['url']}", version)
            if conn["now"] is None:
                raise abort_flag(cond, None, f"navigator.connection missing on {site['url']}", version)

        # Fixed observation window measured from DOMContentLoaded. No scrolling, no input.
        await asyncio.sleep(max(0.0, OBSERVE_SECONDS - (time.monotonic() - t_dcl)))
        row["window_s"] = round(time.monotonic() - t_dcl, 3)
        row.update(tally.summary())                # network snapshot at the end of the window
        pw_imgs["open"] = False
        row["pw_img_requests_all_frames"] = pw_imgs["n"]

        try:
            dom = await evaluate_retry(page, DOM_JS, FOLD_PX)
            conn_end = await evaluate_retry(page, CONN_JS)
        except Exception as exc:  # noqa: BLE001
            row.update(status="eval_error", error=f"{type(exc).__name__}: {exc}"[:300], final_url=page.url)
            return row
        row.update(
            ect_at_end=conn_end["now"] or "", final_url=page.url, page_title=dom["title"],
            dom_img_total=dom["img_total"], dom_img_lazy=dom["img_lazy"],
            dom_lazy_below_fold=dom["lazy_below_fold"], dom_lazy_below_fold_loaded=dom["lazy_below_fold_loaded"],
            dom_max_loaded_lazy_dist_px="" if dom["max_loaded_lazy_dist_px"] is None else dom["max_loaded_lazy_dist_px"],
            dom_eager_below_fold_loaded=dom["eager_below_fold_loaded"], dom_img_loaded_network=dom["img_loaded_network"],
            inner_width=dom["inner_width"], inner_height=dom["inner_height"], scroll_y=dom["scroll_y"],
            doc_height=dom["doc_height"],
        )
        if conn_end["now"] != CONDITIONS[cond]["expected"]:
            raise abort_flag(cond, conn_end["now"], f"end of window on {site['url']}", version)
        status = row["main_status"]
        row["status"] = "http_error" if isinstance(status, int) and status >= 400 else "ok"
        return row
    finally:
        try:
            await asyncio.wait_for(browser.close(), CLOSE_TIMEOUT_S)
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- preflight calibration

CALIB_DISTANCES = list(range(-100, 5001, 100))   # px below the fold (top edge); -100 = visible control
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4830000000049454e44ae426082"
)


def calib_html(run: str) -> str:
    imgs = "\n".join(
        f'<img loading="lazy" alt="" src="/img/{run}/{d}.png" style="top:{FOLD_PX + d}px">' for d in CALIB_DISTANCES
    )
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<style>html,body{margin:0}body{position:relative;height:%dpx}"
        "img{position:absolute;left:0;width:390px;height:40px;display:block}</style>"
        "</head><body>%s</body></html>" % (FOLD_PX + max(CALIB_DISTANCES) + 2000, imgs)
    )


class CalibServer:
    """Tiny local HTTP server: one synthetic page, logs which lazy images get requested."""

    def __init__(self) -> None:
        hits: list[str] = []
        self.hits = hits

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                parts = urlsplit(self.path)
                if parts.path == "/calib.html":
                    run = parse_qs(parts.query).get("run", ["x"])[0]
                    body, ctype = calib_html(run).encode(), "text/html; charset=utf-8"
                elif parts.path.startswith("/img/"):
                    hits.append(parts.path)
                    body, ctype = PNG_1X1, "image/png"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # silence
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def depths(self, run: str) -> list[int]:
        prefix = f"/img/{run}/"
        return sorted(int(h[len(prefix):-4]) for h in self.hits if h.startswith(prefix))

    def close(self) -> None:
        self.httpd.shutdown()


async def preflight(p) -> dict:
    server = CalibServer()
    out: dict = {"page": "local synthetic page, lazy <img> every 100 px from -100 to 5000 px below the fold",
                 "conditions": {}}
    try:
        for cond in CONDITIONS:
            browser = await launch(p, cond)
            try:
                version = browser.version
                ctx = await new_context(browser, mobile_user_agent(version.split(".")[0]))
                page = await ctx.new_page()
                run = f"{cond}-{int(time.time() * 1000)}"
                await page.goto(f"http://127.0.0.1:{server.port}/calib.html?run={run}", wait_until="load")
                await asyncio.sleep(3.0)
                conn = await page.evaluate(CONN_JS)
                cmdline = ""
                try:
                    await page.goto("chrome://version", wait_until="load")
                    cmdline = (await page.inner_text("#command_line")).strip()
                except Exception:  # noqa: BLE001
                    pass
            finally:
                await browser.close()
            depths = server.depths(run)
            loaded_below = [d for d in depths if d >= 0]
            out["conditions"][cond] = {
                "flag": CONDITIONS[cond]["flag"], "chromium_version": version,
                "effective_type_at_start": conn["start"], "effective_type": conn["now"],
                "rtt_ms": conn["rtt"], "downlink_mbps": conn["downlink"],
                "lazy_images_loaded_below_fold": len(loaded_below),
                "max_loaded_distance_px": max(loaded_below) if loaded_below else None,
                "first_not_loaded_distance_px": next((d for d in CALIB_DISTANCES if d >= 0 and d not in depths), None),
                "chromium_command_line": cmdline,
            }
            for where, value in (("calibration page, document start", conn["start"]),
                                 ("calibration page", conn["now"])):
                if value != CONDITIONS[cond]["expected"]:
                    raise abort_flag(cond, value, where, version)
    finally:
        server.close()
    c4, c3 = out["conditions"]["4G"], out["conditions"]["3G"]
    if (c3["max_loaded_distance_px"] or -1) <= (c4["max_loaded_distance_px"] or -1):
        raise FlagNotEffective(
            "\nABORT: navigator.connection reports 4g/3g correctly, but Chromium's lazy-load distance did not "
            f"change (4G loaded to {c4['max_loaded_distance_px']} px, 3G to {c3['max_loaded_distance_px']} px "
            "below the fold on the calibration page). The experiment would measure nothing; not starting.\n"
        )
    return out


# --------------------------------------------------------------------------- main loop


def load_done(path: Path) -> set[tuple[str, int]]:
    if not path.exists() or path.stat().st_size == 0:
        return set()
    with path.open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if reader.fieldnames != FIELDS:
            sys.exit(f"{path} was written with a different column layout; move it away to start a new run.")
        rows = list(reader)
    by_trial: dict[tuple[str, int], set[str]] = {}
    for r in rows:
        by_trial.setdefault((r["site"], int(r["trial"])), set()).add(r["condition"])
    return {k for k, v in by_trial.items() if v >= set(CONDITIONS)}


def append_rows(path: Path, rows: list[dict]) -> None:
    new = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerows([csv_safe(r) for r in rows])
        fh.flush()


def kb(v) -> str:
    return f"{v / 1000:,.0f} KB" if isinstance(v, (int, float)) else "—"


def save_meta(entry: dict) -> None:
    sessions = []
    if RUN_META_JSON.exists():
        try:
            sessions = json.loads(RUN_META_JSON.read_text(encoding="utf-8")).get("sessions", [])
        except json.JSONDecodeError:
            sessions = []
    sessions = [s for s in sessions if s.get("started_utc") != entry["started_utc"]] + [entry]
    text = json.dumps({"sessions": sessions}, indent=2) + "\n"
    text = text.replace(str(Path(__file__).resolve().parent), ".").replace(str(Path.home()), "~")  # no local paths
    RUN_META_JSON.write_text(text, encoding="utf-8")


async def main_async(args) -> int:
    RESULTS.mkdir(parents=True, exist_ok=True)
    sample = json.loads(URLS_JSON.read_text(encoding="utf-8"))
    sites = sample["urls"][: args.limit] if args.limit else sample["urls"]
    out_path = Path(args.out)
    done = load_done(out_path)
    pw_version = metadata.version("playwright")
    meta = {
        "started_utc": utc_now(), "args": vars(args), "playwright_version": pw_version,
        "python": platform.python_version(), "platform": platform.platform(),
        "sample_commit": sample["source"]["commit"], "sites": len(sites), "trials": args.trials,
        "observe_seconds": OBSERVE_SECONDS, "viewport": VIEWPORT, "device_scale_factor": DEVICE_SCALE_FACTOR,
        "fold_px": FOLD_PX, "conditions": CONDITIONS,
    }
    session_rows: list[dict] = []
    async with async_playwright() as p:
        meta["executable_path"] = p.chromium.executable_path
        if not args.skip_preflight:
            print("Preflight: both launch configs on a local calibration page …")
            cal = await preflight(p)
            meta["preflight"] = cal
            for cond, c in cal["conditions"].items():
                print(f"  {cond}: effectiveType={c['effective_type']!r} (doc start {c['effective_type_at_start']!r}), "
                      f"rtt={c['rtt_ms']} ms, downlink={c['downlink_mbps']} Mbps -> lazy images loaded down to "
                      f"{c['max_loaded_distance_px']} px below the fold ({c['lazy_images_loaded_below_fold']} images)")
            meta["chromium_version"] = cal["conditions"]["4G"]["chromium_version"]
            save_meta(meta)

        jobs = [(t, s) for t in range(1, args.trials + 1) for s in sites if (s["site"], t) not in done]
        total = len(jobs)
        print(f"\n{len(sites)} sites x {args.trials} trials = {len(sites) * args.trials} pairs; "
              f"{len(sites) * args.trials - total} already in {out_path.name}, {total} to run "
              f"(~{total * 2 * (OBSERVE_SECONDS + 5) / 60:.0f} min)\n")
        for i, (trial, site) in enumerate(jobs, 1):
            order = ["4G", "3G"]
            random.Random(f"{args.seed}|{site['site']}|{trial}").shuffle(order)
            pair = []
            for pos, cond in enumerate(order, 1):
                pair.append(await run_one(p, cond, site, trial, pos, args.seed, pw_version))
            append_rows(out_path, pair)
            session_rows.extend(pair)
            by = {r["condition"]: r for r in pair}
            line = "  ".join(
                f"{c}: {r['status']:<9} ect={r['ect_at_dcl'] or '—'}/{r['ect_at_end'] or '—'} "
                f"img={kb(r['img_bytes']):>9} req={r['img_requests']!s:>3} lazy↓loaded={r['dom_lazy_below_fold_loaded']!s:>3}"
                for c, r in ((c, by[c]) for c in ("4G", "3G"))
            )
            print(f"[{i:>3}/{total}] t{trial} {site['site'][:22]:<22} {'→'.join(order):<6} {line}", flush=True)
    meta["finished_utc"] = utc_now()
    meta["pairs_written"] = len(session_rows) // 2
    save_meta(meta)

    if session_rows:
        print("\nVerification + sample byte counts (this session):")
        print(f"  {'site':<24}{'trial':>5}  {'cond':<4} {'doc-start':>9} {'DCL':>5} {'end':>5} {'rtt':>5}  "
              f"{'image KB':>9} {'img req':>7} {'lazy↓ loaded/total':>18} {'max dist px':>11}")
        for r in session_rows:
            print(f"  {r['site'][:23]:<24}{r['trial']:>5}  {r['condition']:<4} {r['ect_at_doc_start'] or '—':>9} "
                  f"{r['ect_at_dcl'] or '—':>5} {r['ect_at_end'] or '—':>5} {r['rtt_at_dcl']!s:>5}  "
                  f"{(r['img_bytes'] / 1000 if isinstance(r['img_bytes'], int) else 0):>9,.0f} {r['img_requests']!s:>7} "
                  f"{str(r['dom_lazy_below_fold_loaded']) + '/' + str(r['dom_lazy_below_fold']):>18} "
                  f"{r['dom_max_loaded_lazy_dist_px']!s:>11}")
        ok = [r for r in session_rows if r["status"] == "ok"]
        print(f"\n  {len(ok)}/{len(session_rows)} runs ok; every verified effectiveType matched its flag.")
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--limit", type=int, default=None, help="only the first N sites of data/urls.json")
    ap.add_argument("--trials", type=int, default=3, help="paired trials per site (default 3)")
    ap.add_argument("--seed", type=int, default=2026, help="seed for the 4G/3G order of each pair (default 2026)")
    ap.add_argument("--out", default=str(RAW_CSV), help="raw CSV (appended; resume-safe)")
    ap.add_argument("--skip-preflight", action="store_true", help="skip the local calibration check")
    args = ap.parse_args()
    try:
        sys.exit(asyncio.run(main_async(args)))
    except FlagNotEffective as exc:
        print(exc, file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        print("\nInterrupted. Completed pairs are saved; rerun the same command to resume.", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
