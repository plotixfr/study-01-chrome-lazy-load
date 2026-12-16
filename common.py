"""Shared constants for Unlockd Research · Study 01 (Chromium 3G vs 4G lazy-load study).

Every script imports from here so that the sample, the runner and the analysis
agree on paths, device settings and the two experimental conditions.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RESULTS = ROOT / "results"

CANDIDATES_CSV = DATA / "fixture_candidates.csv"
URLS_JSON = DATA / "urls.json"
SKIPPED_CSV = DATA / "skipped_urls.csv"

RAW_CSV = RESULTS / "raw_runs.csv"
RUN_META_JSON = RESULTS / "run_meta.json"
SUMMARY_CSV = RESULTS / "summary_by_domain.csv"
STATS_JSON = RESULTS / "stats.json"
CHART_PNG = RESULTS / "unlockd_research_01_scatter.png"          # 03: diagnostic scatter (matplotlib)
CARD_PNG = RESULTS / "unlockd_research_01_chrome_3g_vs_4g.png"   # 04: publication card (HTML/CSS)

# Device: a 390 x 844 CSS-px phone screen, DPR 2, mobile + touch emulation.
VIEWPORT = {"width": 390, "height": 844}
DEVICE_SCALE_FACTOR = 2
FOLD_PX = 844

# Observation window after DOMContentLoaded, with zero scrolling.
OBSERVE_SECONDS = 12.0
NAV_TIMEOUT_MS = 45_000

# The only difference between the two arms is this one Chromium switch.
# Values are case-sensitive in Chromium: "Slow-2G", "2G", "3G", "4G".
CONDITIONS = {
    "4G": {"flag": "--force-effective-connection-type=4G", "expected": "4g"},
    "3G": {"flag": "--force-effective-connection-type=3G", "expected": "3g"},
}

# Chrome's reduced user-agent string for Android. Used for both the HTTP
# validation in step 1 and the browser runs in step 2 (the runner fills in
# the real major version of the launched Chromium).
MOBILE_UA_TEMPLATE = (
    "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/{major}.0.0.0 Mobile Safari/537.36"
)
# Chromium shipped with the pinned playwright==1.60.0 (revision 1223).
REFERENCE_CHROME_MAJOR = "148"


def mobile_user_agent(major: str = REFERENCE_CHROME_MAJOR) -> str:
    return MOBILE_UA_TEMPLATE.format(major=major)


def utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
