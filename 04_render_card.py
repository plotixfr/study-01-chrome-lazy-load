#!/usr/bin/env python3
"""Render the publication card for Study 01 (HTML/CSS -> PNG via Playwright, 2x device scale factor).

Every number on the card is read from results/stats.json, results/summary_by_domain.csv and
results/raw_runs.csv at render time; nothing is typed in by hand.

Usage:
    python3 04_render_card.py                     # -> results/unlockd_research_01_chrome_3g_vs_4g.png
    python3 04_render_card.py --html card.html    # also write the HTML for inspection
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import html
import json
import sys
from pathlib import Path

import pandas as pd
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import CARD_PNG, RAW_CSV, ROOT, STATS_JSON, SUMMARY_CSV, VIEWPORT  # noqa: E402

WIDTH, HEIGHT, DSF = 1400, 1200, 2
TOP_N = 7

BG, SURFACE, BORDER = "#090A0F", "#11131A", "#1F2430"
INK, INK_2 = "#F5F7FA", "#8B94A6"
LIME, STEEL = "#C8FF00", "#4B5565"

FONTS = {  # family, weight, file
    ("Inter", 400): "Inter-400.ttf",
    ("Inter", 600): "Inter-600.ttf",
    ("JetBrains Mono", 400): "JetBrainsMono-Regular.ttf",
    ("JetBrains Mono", 500): "JetBrainsMono-Medium.ttf",
    ("JetBrains Mono", 600): "JetBrainsMono-SemiBold.ttf",
}


# --------------------------------------------------------------------------- formatting


def esc(v) -> str:
    return html.escape(str(v))


def num(v: float, nd: int = 0) -> str:
    return f"{v:,.{nd}f}"


def pct(v: float) -> str:
    return f"{v:.0f}%"


def fmt_p(p: float) -> str:
    if p < 0.0001:
        return "p < 0.0001"
    return f"p = {p:.1g}" if p < 0.001 else f"p = {p:.3f}"


def font_faces() -> str:
    out = []
    for (family, weight), fname in FONTS.items():
        path = ROOT / "assets" / "fonts" / fname
        if not path.exists():
            continue
        b64 = base64.b64encode(path.read_bytes()).decode()
        out.append(f"@font-face{{font-family:'{family}';font-weight:{weight};font-style:normal;"
                   f"src:url(data:font/ttf;base64,{b64}) format('truetype');}}")
    return "\n".join(out)


# --------------------------------------------------------------------------- data


def load_data() -> dict:
    st = json.loads(STATS_JSON.read_text(encoding="utf-8"))
    dd = st["detail"]
    s = pd.read_csv(SUMMARY_CSV)
    raw = pd.read_csv(RAW_CSV, usecols=["status", "chromium_version"])
    versions = sorted(raw.loc[raw["status"] == "ok", "chromium_version"].dropna().astype(str).unique())

    top = s[s["more_on_3g"] & s["consistently_more_on_3g"]].sort_values("delta_pct", ascending=False).head(TOP_N)
    if top.empty:
        raise SystemExit("No site was higher on 3G in every paired run; nothing to show in the bar chart.")

    runs = sorted(int(k) for k in dd["valid_pairs_per_domain"])
    mech = dd["mechanism_max_loaded_lazy_distance_below_fold_px"]
    return {
        "st": st, "dd": dd, "top": top, "mech": mech,
        "n": st["valid_domains"],
        "pairs": dd["counts"]["valid_pairs"],
        "runs_ok": dd["counts"]["runs_ok"],
        "trials": runs[0] if len(runs) == 1 else f"{runs[0]}–{runs[-1]}",
        "chromium_major": versions[0].split(".")[0] if len(versions) == 1 else "/".join(versions),
        "chromium_full": ", ".join(versions),
        "p_bytes": st["p_value"],
        "p_lazy": dd["wilcoxon_signed_rank"]["p_value_below_fold_lazy_loaded_two_sided"],
    }


# --------------------------------------------------------------------------- html


def bar_rows(top: pd.DataFrame) -> tuple[str, float]:
    kb4 = top["img_bytes_4g_median"] / 1000
    kb3 = top["img_bytes_3g_median"] / 1000
    scale_max = float(max(kb4.max(), kb3.max()))
    rows = []
    for (_, r), a, b in zip(top.iterrows(), kb4, kb3):
        l4, l3 = r["lazy_below_fold_loaded_4g_median"], r["lazy_below_fold_loaded_3g_median"]
        rows.append(f"""
        <div class="row">
          <div class="who">
            <div class="domain">{esc(r['domain'])}</div>
            <div class="pill mono">{l4:g} <span class="arrow">→</span> <b>{l3:g}</b> lazy imgs below fold</div>
          </div>
          <div class="bars">
            <div class="bar-line"><div class="bar b4" style="--w:{a / scale_max:.4f}"></div>
              <span class="val mono">{num(a)} KB</span></div>
            <div class="bar-line"><div class="bar b3" style="--w:{b / scale_max:.4f}"></div>
              <span class="val mono strong">{num(b)} KB</span></div>
          </div>
          <div class="delta">
            <div class="badge mono">+{r['delta_pct']:.0f}%</div>
            <div class="kb mono">+{num(r['delta_bytes'] / 1000)} KB</div>
          </div>
        </div>""")
    return "".join(rows), scale_max


def build_html(d: dict) -> str:
    st, dd, mech = d["st"], d["dd"], d["mech"]
    rows, scale_max = bar_rows(d["top"])
    tol = dd["tolerance_bytes"] / 1000
    deeper = mech["p50_3g"] > mech["p50_4g"]
    headline = ("When Chrome thinks you’re on 3G, it loads images <em>deeper</em> before you scroll" if deeper else
                "Telling Chrome you’re on 3G did not make it load images deeper before you scroll")
    p_bytes_note = "not significant" if d["p_bytes"] >= 0.05 else "significant"

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<style>
{font_faces()}
:root {{ --bg:{BG}; --surface:{SURFACE}; --border:{BORDER}; --ink:{INK}; --ink2:{INK_2};
         --lime:{LIME}; --steel:{STEEL}; }}
* {{ box-sizing:border-box; margin:0; padding:0; }}
html, body {{ width:{WIDTH}px; height:{HEIGHT}px; background:var(--bg); overflow:hidden; }}
body {{
  font-family:'Inter', system-ui, -apple-system, 'Segoe UI', sans-serif; color:var(--ink);
  -webkit-font-smoothing:antialiased; font-feature-settings:'cv11','ss01';
  padding:48px 64px 40px; display:flex; flex-direction:column; gap:17px;
  background:
    radial-gradient(900px 520px at 100% 0%, rgba(200,255,0,0.055), transparent 60%),
    radial-gradient(700px 500px at 0% 100%, rgba(75,85,101,0.10), transparent 65%), var(--bg);
}}
.mono {{ font-family:'JetBrains Mono', ui-monospace, 'SF Mono', Menlo, Consolas, monospace;
         font-variant-numeric:tabular-nums; }}
.card {{ background:var(--surface); border:1px solid var(--border); border-radius:16px; }}

/* header */
.eyebrow {{ display:inline-flex; align-items:center; gap:10px; align-self:flex-start;
  padding:7px 14px 7px 12px; border:1px solid var(--border); border-radius:999px; background:rgba(17,19,26,.8);
  font-size:12.5px; letter-spacing:.14em; color:var(--ink2); text-transform:uppercase; }}
.dot {{ width:8px; height:8px; border-radius:50%; background:var(--lime); box-shadow:0 0 10px rgba(200,255,0,.55); }}
h1 {{ font-weight:600; font-size:45px; line-height:1.08; letter-spacing:-0.025em; max-width:1180px; margin-top:4px; }}
h1 em {{ font-style:normal; color:var(--lime); }}
.sub {{ font-size:17px; color:var(--ink2); margin-top:-4px; }}
.sub .sep {{ color:#3A4150; margin:0 9px; }}
.sub .mono {{ color:var(--ink); font-size:15.5px; }}

/* KPIs */
.kpis {{ display:grid; grid-template-columns:repeat(3, 1fr); gap:18px; margin-top:6px; }}
.kpi {{ padding:20px 26px 21px; display:flex; flex-direction:column; gap:10px; }}
.kpi .tag {{ font-size:11.5px; letter-spacing:.14em; text-transform:uppercase; color:var(--ink2); }}
.kpi .value {{ font-size:33px; font-weight:600; letter-spacing:-0.02em; white-space:nowrap; }}
.kpi .value .muted {{ color:var(--ink2); font-weight:400; }}
.kpi .value .small {{ font-size:20px; }}
.kpi .value .lime {{ color:var(--lime); }}
.kpi .label {{ font-size:15px; line-height:1.42; color:var(--ink2); }}
.kpi .label b {{ color:var(--ink); font-weight:400; }}

/* main chart */
.main {{ padding:20px 28px 8px; flex:1; display:flex; flex-direction:column; min-height:0; }}
.main-head {{ display:flex; justify-content:space-between; align-items:baseline; gap:24px; margin-bottom:4px; }}
.main-head h2 {{ font-size:19px; font-weight:600; letter-spacing:-0.01em; }}
.main-head h2 span {{ color:var(--ink2); font-weight:400; }}
.legend {{ display:flex; gap:18px; align-items:center; font-size:13px; color:var(--ink2); white-space:nowrap; }}
.legend i {{ display:inline-block; width:12px; height:12px; border-radius:3px; margin-right:7px; vertical-align:-1px; }}
.rows {{ display:flex; flex-direction:column; flex:1; justify-content:space-evenly; }}
.row {{ display:grid; grid-template-columns:290px 1fr 112px; align-items:center; gap:24px;
        padding:6px 0; border-top:1px solid var(--border); }}
.row:first-child {{ border-top:none; }}
.domain {{ font-size:17px; font-weight:600; letter-spacing:-0.005em; }}
.pill {{ display:inline-block; margin-top:5px; padding:2px 9px; border:1px solid var(--border); border-radius:999px;
         font-size:11.5px; color:var(--ink2); }}
.pill b {{ color:var(--lime); font-weight:500; }}
.pill .arrow {{ color:#5A6273; }}
.bars {{ display:flex; flex-direction:column; gap:5px; }}
.bar-line {{ display:flex; align-items:center; gap:10px; }}
.bar {{ height:13px; width:calc((100% - 96px) * var(--w)); min-width:3px; border-radius:2px 4px 4px 2px; }}
.b4 {{ background:var(--steel); }}
.b3 {{ background:var(--lime); }}
.val {{ font-size:12.5px; color:var(--ink2); white-space:nowrap; }}
.val.strong {{ color:var(--ink); }}
.delta {{ text-align:right; }}
.badge {{ display:inline-block; padding:5px 11px; border-radius:8px; font-size:18px; font-weight:600;
          color:var(--lime); background:rgba(200,255,0,.09); border:1px solid rgba(200,255,0,.28); }}
.kb {{ font-size:12px; color:var(--ink2); margin-top:4px; }}

/* honesty strip + footer */
.strip {{ padding:13px 22px; display:flex; align-items:center; gap:18px; }}
.strip .tag {{ font-size:11.5px; letter-spacing:.14em; text-transform:uppercase; color:var(--ink2); white-space:nowrap;
               padding-right:18px; border-right:1px solid var(--border); }}
.strip .items {{ display:flex; flex-wrap:wrap; column-gap:8px; row-gap:4px; font-size:14px; color:var(--ink2); }}
.strip .items .sep {{ color:#3A4150; }}
.strip .items .mono {{ color:var(--ink); font-size:13.5px; }}
.strip .items .lime {{ color:var(--lime); }}
.footer {{ display:flex; justify-content:space-between; align-items:center; font-size:12.5px; color:#5F6779; }}
.brand {{ display:flex; align-items:center; gap:10px; }}
.brand b {{ color:var(--ink); font-weight:600; letter-spacing:.22em; font-size:13px; }}
.brand .sep {{ color:#3A4150; }}
</style></head>
<body>
  <div class="eyebrow mono"><span class="dot"></span>Unlockd Research · Study 01</div>
  <h1>{headline}</h1>
  <div class="sub"><span class="mono">{d['n']}</span> live domains<span class="sep">·</span><span class="mono">{num(d['runs_ok'])}</span> Chromium {esc(d['chromium_major'])} runs in <span class="mono">{num(d['pairs'])}</span> 4G/3G pairs<span class="sep">·</span><span class="mono">{VIEWPORT['width']}×{VIEWPORT['height']}</span> mobile viewport<span class="sep">·</span>zero scrolling<span class="sep">·</span>no bandwidth throttling</div>

  <div class="kpis">
    <div class="card kpi">
      <div class="tag mono">Lazy-load depth</div>
      <div class="value mono">{num(mech['p50_4g'])}<span class="small muted"> px</span> <span class="muted">→</span> <span class="lime">{num(mech['p50_3g'])}<span class="small"> px</span></span></div>
      <div class="label">Median farthest lazy image loaded below the fold <b>(4G vs 3G)</b></div>
    </div>
    <div class="card kpi">
      <div class="tag mono">Below-fold lazy images</div>
      <div class="value mono"><span class="lime">{pct(dd['pct_more_below_fold_lazy_on_3g'])}</span> <span class="muted small">vs</span> {pct(dd['pct_more_below_fold_lazy_on_4g'])}</div>
      <div class="label">Sites loading more of them on 3G vs on 4G <b class="mono">(Wilcoxon {fmt_p(d['p_lazy'])})</b></div>
    </div>
    <div class="card kpi">
      <div class="tag mono">Consistent byte increase</div>
      <div class="value mono"><span class="lime">{pct(dd['pct_consistently_more_bytes_on_3g'])}</span> <span class="muted small">({d['trials']}/{d['trials']} runs)</span></div>
      <div class="label">Sites downloading more image bytes on 3G in <b>every single paired run</b></div>
    </div>
  </div>

  <div class="card main">
    <div class="main-head">
      <h2>Top verified increases on 3G <span>(higher in all {d['trials']}/{d['trials']} paired runs)</span></h2>
      <div class="legend"><span><i style="background:{STEEL}"></i>4G</span><span><i style="background:{LIME}"></i>3G</span>
        <span class="mono">median image KB · shared scale 0–{num(scale_max)} KB</span></div>
    </div>
    <div class="rows">{rows}
    </div>
  </div>

  <div class="card strip">
    <div class="tag mono">Full {d['n']}-site sample</div>
    <div class="items">
      <span><span class="mono lime">{pct(st['pct_more_bytes_on_3g'])}</span> downloaded &gt;{tol:g} KB more on 3G</span><span class="sep">·</span>
      <span><span class="mono">{pct(dd['pct_within_tolerance'])}</span> unchanged (±{tol:g} KB)</span><span class="sep">·</span>
      <span><span class="mono">{pct(dd['pct_more_bytes_on_4g'])}</span> more on 4G</span><span class="sep">·</span>
      <span>Overall bytes <span class="mono">{fmt_p(d['p_bytes'])}</span> ({p_bytes_note})</span><span class="sep">·</span>
      <span>Below-fold lazy mechanism <span class="mono lime">{fmt_p(d['p_lazy'])}</span></span>
    </div>
  </div>

  <div class="footer">
    <span class="mono">Chromium {esc(d['chromium_full'])} · --force-effective-connection-type · bytes = CDP encodedDataLength, main frame</span>
    <span class="brand"><b>UNLOCKD</b><span class="sep">·</span><span class="mono">unlockd.art</span></span>
  </div>
</body></html>"""


# --------------------------------------------------------------------------- render


LAYOUT_CHECK_JS = """() => {
  const problems = [];
  const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
  if (document.body.scrollHeight > vh) problems.push(`page overflows: ${document.body.scrollHeight}px > ${vh}px`);
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    if (r.right > vw + 0.5 || r.bottom > vh + 0.5 || r.left < -0.5 || r.top < -0.5)
      problems.push(`outside the canvas: <${el.tagName.toLowerCase()} class="${el.className}">`);
    if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== 'visible')
      problems.push(`clipped: <${el.tagName.toLowerCase()} class="${el.className}">`);
  }
  // Everything inside a card must stay inside that card.
  for (const el of document.querySelectorAll('.card *')) {
    const card = el.closest('.card'), r = el.getBoundingClientRect(), c = card.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    if (r.bottom > c.bottom + 0.5 || r.right > c.right + 0.5 || r.top < c.top - 0.5 || r.left < c.left - 0.5)
      problems.push(`spills out of its card: <${el.tagName.toLowerCase()} class="${el.className}">`);
  }
  // Sibling cards and blocks must not overlap.
  const top = [...document.body.children];
  for (let i = 0; i + 1 < top.length; i++) {
    const a = top[i].getBoundingClientRect(), b = top[i + 1].getBoundingClientRect();
    if (a.bottom > b.top + 0.5) problems.push(`overlap: .${top[i].className} / .${top[i + 1].className}`);
  }
  // Sibling text blocks must not overlap.
  const blocks = [...document.querySelectorAll('h1,.sub,.eyebrow,.kpi > *,.main-head > *,.row > *,.strip > *,.footer > *')];
  for (let i = 0; i < blocks.length; i++) for (let j = i + 1; j < blocks.length; j++) {
    const a = blocks[i], b = blocks[j];
    if (a.parentElement !== b.parentElement) continue;
    const r1 = a.getBoundingClientRect(), r2 = b.getBoundingClientRect();
    if (r1.left < r2.right - 0.5 && r2.left < r1.right - 0.5 && r1.top < r2.bottom - 0.5 && r2.top < r1.bottom - 0.5)
      problems.push(`overlap: .${a.className} / .${b.className}`);
  }
  return problems;
}"""


async def render(page_html: str, out: Path) -> list[str]:
    async with async_playwright() as p:
        # The page is our own HTML with inlined fonts; the sandbox stays on anyway.
        browser = await p.chromium.launch(channel="chromium", headless=True, chromium_sandbox=True)
        try:
            page = await browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=DSF)
            await page.set_content(page_html, wait_until="load")
            await page.evaluate("document.fonts.ready")
            missing = await page.evaluate("""() => ['Inter', 'JetBrains Mono']
                .filter(f => !document.fonts.check(`16px '${f}'`))""")
            problems = await page.evaluate(LAYOUT_CHECK_JS)
            problems += [f"font not loaded: {f}" for f in missing]
            out.parent.mkdir(parents=True, exist_ok=True)
            await page.screenshot(path=str(out), full_page=False)
            return problems
        finally:
            await browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(CARD_PNG), help="PNG path (default results/unlockd_research_01_chrome_3g_vs_4g.png)")
    ap.add_argument("--html", default=None, help="also write the card HTML to this path")
    args = ap.parse_args()

    page_html = build_html(load_data())
    if args.html:
        Path(args.html).write_text(page_html, encoding="utf-8")
    out = Path(args.out)
    problems = asyncio.run(render(page_html, out))
    for msg in problems:
        print(f"LAYOUT: {msg}")
    try:
        shown = out.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        shown = out
    print(f"-> {shown}  ({WIDTH * DSF} x {HEIGHT * DSF} px)")
    if problems:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
