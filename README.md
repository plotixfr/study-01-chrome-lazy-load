# Unlockd Research · Study 01: does "3G" make Chromium download more images before you scroll?

![Study 01 card: lazy-load depth, below-fold lazy images and the top verified 3G increases](results/unlockd_research_01_chrome_3g_vs_4g.png)

**Question.** If Chromium believes the user is on a slower connection (effective connection type
3G instead of 4G), does it speculatively download *more* image bytes before the user scrolls?

**Why it could.** Chromium's native lazy-loading (`<img loading="lazy">`) starts fetching an image
when it comes within a distance threshold of the viewport. That threshold depends on the effective
connection type: a slower type means a larger margin, so more off-screen images load early.

**Answer.** On 100 live recipe pages, 26% downloaded more than 1 KB of extra image data when
Chromium was told the connection is 3G, and 21% did so in all 3 of 3 paired runs. 60% did not change
(within ±1 KB), and 14% downloaded more on 4G. Across all 100 sites the difference in total image
bytes is **not statistically significant** (Wilcoxon signed-rank, p = 0.108). The mechanism itself is
clear: lazy images below the fold were loaded more often on 3G (p = 0.0001), and the farthest loaded
one sat deeper (median 2,181 px vs 1,305 px). Most pages simply do not have enough lazy images in the
band between the two thresholds for it to change their total bytes.

## Results

Source: [`results/stats.json`](results/stats.json). Per-site medians of 3 paired runs; 1 KB = 1,000 bytes.

| Metric | Value |
|---|---|
| Sites (valid, 3 paired runs each) | 100 (600 / 600 runs ok) |
| More image bytes on 3G (> 1 KB) | **26%** |
| … higher on 3G in all 3/3 runs (every 3G run > every 4G run) | 21% |
| Unchanged (within ±1 KB) | 60% |
| More image bytes on 4G (> 1 KB) | 14% |
| More on 3G / more on 4G with no tolerance (> 0 bytes) | 54% / 45% |
| More image requests on 3G / on 4G | 33% / 17% |
| Median difference 3G − 4G, all sites | +7 bytes (bootstrap 95% CI −8 to +226 bytes) |
| Median difference on the sites that were higher on 3G | +23.2 KB (+4.4%) |
| Mean difference, all sites | +1.95 KB |
| Median image bytes per page, 4G / 3G | 374 KB / 394 KB |
| **Wilcoxon signed-rank, image bytes** (two-sided) | **p = 0.108**, not significant (one-sided 3G > 4G: p = 0.054) |
| Sites with more lazy images loaded below the fold, 3G / 4G | 21% / 2% |
| **Wilcoxon signed-rank, lazy images loaded below the fold** (two-sided) | **p = 0.0001** |
| Median depth of the farthest loaded lazy image, 4G / 3G | 1,305 px / 2,181 px |

The 90th percentile of that depth is higher on 4G (10,615 px) than on 3G (5,689 px). It comes from a
handful of very long pages where scripts load lazy images regardless of distance, so read the median.

### Top 10 sites by extra image bytes on 3G

| # | Site | 4G KB | 3G KB | Extra on 3G | Lazy images below the fold, 4G → 3G | Higher in all 3/3 runs |
|---|---|---:|---:|---|---|---|
| 1 | thinlicious.com | 2,529 | 2,758 | +230 KB (+9%) | 0 → 1 | no |
| 2 | number-2-pencil.com | 1,774 | 2,000 | +227 KB (+13%) | 1 → 2 | yes |
| 3 | franzoesischkochen.de | 329 | 528 | +199 KB (+60%) | 0 → 2 | yes |
| 4 | breadtopia.com | 367 | 554 | +187 KB (+51%) | 1 → 3 | yes |
| 5 | cookpad.com | 95 | 229 | +134 KB (+140%) | 8 → 19 | yes |
| 6 | bake-eat-repeat.com | 600 | 694 | +94 KB (+16%) | 2 → 3 | yes |
| 7 | natashaskitchen.com | 634 | 726 | +92 KB (+14%) | 0 → 1 | yes |
| 8 | rutgerbakt.nl | 596 | 671 | +76 KB (+13%) | 1 → 10 | yes |
| 9 | kingarthurbaking.com | 2,063 | 2,136 | +73 KB (+4%) | 0 → 5 | no |
| 10 | kuchnia-domowa.pl | 213 | 281 | +68 KB (+32%) | 0 → 0 | no |

All 100 sites are in [`results/summary_by_domain.csv`](results/summary_by_domain.csv), and every site is plotted
in the diagnostic scatter [`results/unlockd_research_01_scatter.png`](results/unlockd_research_01_scatter.png)
(median 4G vs 3G image KB per site, log scale). On
kuchnia-domowa.pl the extra bytes do not come from `loading="lazy"` images, so another behaviour keyed
off the connection type (for example the page's own JavaScript) is the likely cause.

## Method

| | |
|---|---|
| Sample | 100 live recipe pages from 100 distinct sites, from the [`hhursev/recipe-scrapers`](https://github.com/hhursev/recipe-scrapers) test fixtures at commit `b710f283c374` (2026-12-07). One URL per registrable domain, sites drawn in random order (seed 2026) |
| Inclusion | HTTP 200, HTML, no off-site or homepage redirect, at least 5 `<img>` tags in the served HTML |
| Browser | Chromium **148.0.7778.96** (Chrome for Testing, via Playwright 1.60.0, `channel="chromium"`, new headless mode), macOS 12.7.6 x86_64, Python 3.13 |
| Arms | the same binary launched with `--force-effective-connection-type=4G` or `--force-effective-connection-type=3G`. Nothing else differs |
| Network | the real network, **no bandwidth or latency throttling**. Only the signal changes |
| Device | 390 × 844 CSS px, DPR 2, `is_mobile`, touch, Android Chrome user agent, `en-US` |
| Per run | fresh browser process and fresh incognito context (no shared cache), zero scrolling, 12 s observation window measured from `DOMContentLoaded` |
| Trials | 3 paired trials per site. The 4G/3G order is randomized per pair (seed 2026) |
| Verification | `navigator.connection.effectiveType` is read at document start, at `DOMContentLoaded` and at the end of the window. Any mismatch aborts the experiment. All 600 runs matched |
| Bytes | CDP `Network.loadingFinished.encodedDataLength` (bytes on the wire) for responses of type `Image`, with the CDP session attached before navigation |
| Mechanism | DOM count of `loading="lazy"` images entirely below the 844 px fold that are already loaded, and the depth of the farthest one |
| Statistics | per-site medians per arm; Wilcoxon signed-rank test paired by site; bootstrap 95% CI of the median difference (seed 2026). "More on 3G" needs a difference above 1 KB, so header jitter of a few bytes is not counted |

### The headless-shell gotcha

**Playwright's default headless Chromium cannot run this study.** The `chromium-headless-shell`
binary ignores `--force-effective-connection-type`: forced to 3G, it still reports `effectiveType`
`4g`. The runner therefore launches the full Chromium build (`channel="chromium"`, new headless mode)
for both arms. If you adapt this code, check `effectiveType` before trusting any number.

### Synthetic calibration

Before every session, `02_run_experiment.py` loads a local page with a lazy image every 100 px,
from 100 px above to 5,000 px below the fold, once per arm. It aborts unless both arms report the
expected `effectiveType` **and** load images to different depths. That proves the flag reaches
Blink's lazy-load heuristic, not only `navigator.connection`. The result was the same in all 3 sessions:

| Arm | `effectiveType` | RTT / downlink reported | Lazy images loaded below the fold | Deepest loaded | First not loaded |
|---|---|---|---|---|---|
| 4G | `4g` | 150–200 ms / 1.45–1.7 Mbps | 13 | **1,200 px** | 1,300 px |
| 3G | `3g` | 450 ms / 0.4 Mbps | 25 | **2,400 px** | 2,500 px |

This is consistent with Chromium's lazy-load distance thresholds of 1,250 px (4G) and 2,500 px (3G).
Each session's calibration and full Chromium command line are in `results/run_meta.json`.

## Limitations

- **Cross-site iframes are excluded.** Bytes are counted on the page's main renderer target.
  Cross-site iframes (mostly ads) run in separate targets and are not in `img_bytes`.
  `pw_img_requests_all_frames` in `results/raw_runs.csv` counts image requests across all frames
  for comparison.
- **Sample bias from blocking.** 148 sites were drawn to fill 100 slots. 58 fixture URLs from 31 of
  those sites returned HTTP 403 to the scripted collector, so those sites are not in the sample.
  Every skipped URL and its reason is in `data/skipped_urls.csv`: duplicate site 74, HTTP 403 58,
  host or homepage only 51, fewer than 5 `<img>` 11, request error 5, off-site redirect 4, HTTP 404 3,
  HTTP 401 1, HTTP 429 1. Sites that block scripted clients may be heavier and more ad-driven than the
  ones kept.
- **One vertical, one device, one network.** Recipe pages, one phone viewport, one residential
  connection, one Chromium version. Real Chrome on Android may behave differently.
- **Signal only.** The flag changes the connection *signal*. Anything in Chromium or in the page that
  is keyed off the effective connection type is in play: lazy-load thresholds, but also resource
  scheduling, the `ECT` client hint and scripts reading `navigator.connection`. The DOM metrics
  attribute part of the difference to lazy-loading, not necessarily all of it.
- **No scrolling and a fixed 12 s window.** The study measures what loads before any interaction,
  not bytes over a whole visit.
- **Live web.** Pages change, and ads and rotating images add noise. That is why each site has 3
  paired runs, the 4G/3G order is randomized, and "more" needs more than 1 KB.
- **Run history.** 10 of the 300 pairs (5 sites × 2 trials) come from the smoke-test session, run
  with the same settings. The main session stopped once, when a page blocked its own main thread and a
  `page.evaluate` call waited without end. A 20 s cap per evaluate was added and the run resumed from
  the next pair (see `results/full_run.log`). All 600 runs finished with status `ok`.
- **Hardening after the run.** The published runs used Playwright's default launch, which passes
  `--no-sandbox`. The code now launches Chromium with its sandbox on (`chromium_sandbox=True`); a check
  confirmed that the flag still yields `effectiveType` `4g` and `3g`. `01_collect_urls.py` now refuses
  non-public addresses on every redirect hop and pins the fixture commit by default, and page titles are
  escaped against spreadsheet formula injection in `raw_runs.csv`.

## Reproduce

Tested with Python 3.13 on macOS 12.7.6. The full run takes about 3 hours.

```bash
git clone <this repository> && cd unlockd-research-01-chrome-lazy-load
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python3 -m playwright install chromium        # Chromium 148.0.7778.96 for Playwright 1.60.0

# Recompute the statistics and the chart from the published data (no browser needed):
python3 03_analyze_and_plot.py
python3 04_render_card.py                     # publication card, 2400 × 3000 px

# Optional: rebuild the sample from the live web (it will differ as sites change).
# Skip this to reuse the frozen sample in data/urls.json.
python3 01_collect_urls.py

# Fresh run: move the published raw data away first, or the runner resumes from it.
mv results/raw_runs.csv results/raw_runs.published.csv
python3 02_run_experiment.py --limit 5 --trials 2   # smoke test, ~7 min
python3 02_run_experiment.py                        # full run: 100 sites × 3 pairs, ~3 h, resumable
python3 03_analyze_and_plot.py                      # results/stats.json, summary CSV, diagnostic scatter
python3 04_render_card.py                           # publication card (HTML/CSS rendered by Chromium)
```

`playwright==1.60.0` is pinned on purpose: it ships Chromium 148.0.7778.96, and newer Playwright
drivers do not start on macOS 12. `02_run_experiment.py` appends each finished 4G+3G pair to
`results/raw_runs.csv`; if it is interrupted, run the same command again and it continues where it
stopped.

## Files

| Path | Content |
|---|---|
| `01_collect_urls.py` | builds the sample from the fixtures (sparse git checkout, validation) |
| `02_run_experiment.py` | calibration and the paired 4G/3G runs |
| `03_analyze_and_plot.py` | per-site medians, statistics, diagnostic scatter |
| `04_render_card.py` | the publication card in the Unlockd Research style: reads `stats.json`, `summary_by_domain.csv` and `run_meta.json`, renders HTML/CSS with Chromium at 2× and checks the layout for clipping and overlap |
| `common.py` | shared paths and settings (viewport, window, flags) |
| `data/fixture_candidates.csv` | every fixture JSON and the URL found in it |
| `data/urls.json` | the frozen sample: commit, seed, rules, 100 URLs |
| `data/skipped_urls.csv` | every URL not used, with the reason |
| `results/raw_runs.csv` | one row per run (600 rows) |
| `results/run_meta.json` | per session: versions, Chromium command line, calibration |
| `results/full_run.log` | console output of the full run, including the resume |
| `results/summary_by_domain.csv` | per-site medians and differences |
| `results/stats.json` | headline numbers and detail |
| `results/unlockd_research_01_chrome_3g_vs_4g.png` | the publication card, 2400 × 3000 px (4:5) |
| `results/unlockd_research_01_scatter.png` | diagnostic scatter of all 100 sites, 1600 × 1200 px |
| `assets/fonts/` | Inter (The Inter Project Authors) and Space Grotesk (The Space Grotesk Project Authors), both SIL Open Font License 1.1: `OFL-Inter.txt`, `OFL-SpaceGrotesk.txt` |
| `assets/unlockd-logo.png` | Unlockd logo for the card footer (brand asset) |

---

Unlockd Research · Study 01 · Chromium `--force-effective-connection-type` (no bandwidth throttling)
