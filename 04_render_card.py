#!/usr/bin/env python3
"""Render the publication card for Study 01 (HTML/CSS -> PNG via Playwright, 2x device scale factor).

The card follows the Unlockd Research house style (dark #141416, violet glow, Inter 200 headline,
lavender accent). Every number is read at render time from results/stats.json,
results/summary_by_domain.csv, results/raw_runs.csv and results/run_meta.json; nothing is typed in.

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
from common import (CARD_PNG, FOLD_PX, RAW_CSV, ROOT, RUN_META_JSON, STATS_JSON,  # noqa: E402
                    SUMMARY_CSV)

WIDTH, HEIGHT, DSF = 1200, 1500, 2
TOP_N = 7

FONTS = {  # (family, weight): file in assets/fonts
    ("Inter", 200): "Inter-200.ttf",
    ("Inter", 300): "Inter-300.ttf",
    ("Inter", 400): "Inter-400.ttf",
    ("Inter", 500): "Inter-500.ttf",
    ("Space Grotesk", 600): "SpaceGrotesk-600.ttf",
}
LOGO = ROOT / "assets" / "unlockd-logo.png"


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


def data_uri(path: Path, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def font_faces() -> str:
    out = []
    for (family, weight), fname in FONTS.items():
        path = ROOT / "assets" / "fonts" / fname
        if path.exists():
            out.append(f"@font-face{{font-family:'{family}';font-weight:{weight};font-style:normal;"
                       f"src:url({data_uri(path, 'font/ttf')}) format('truetype');}}")
    return "\n".join(out)


# --------------------------------------------------------------------------- data


def load_data() -> dict:
    st = json.loads(STATS_JSON.read_text(encoding="utf-8"))
    dd = st["detail"]
    s = pd.read_csv(SUMMARY_CSV)
    raw = pd.read_csv(RAW_CSV, usecols=["status", "chromium_version"])
    versions = sorted(raw.loc[raw["status"] == "ok", "chromium_version"].dropna().astype(str).unique())
    sessions = json.loads(RUN_META_JSON.read_text(encoding="utf-8"))["sessions"]
    calib = sessions[-1]["preflight"]["conditions"]

    top = s[s["more_on_3g"] & s["consistently_more_on_3g"]].sort_values("delta_pct", ascending=False).head(TOP_N)
    if top.empty:
        raise SystemExit("No site was higher on 3G in every paired run; nothing to show in the bar chart.")

    runs = sorted(int(k) for k in dd["valid_pairs_per_domain"])
    return {
        "st": st, "dd": dd, "top": top,
        "mech": dd["mechanism_max_loaded_lazy_distance_below_fold_px"],
        "calib": {c: calib[c]["max_loaded_distance_px"] for c in ("4G", "3G")},
        "n": st["valid_domains"],
        "pairs": dd["counts"]["valid_pairs"],
        "runs_ok": dd["counts"]["runs_ok"],
        "trials": runs[0] if len(runs) == 1 else f"{runs[0]}–{runs[-1]}",
        "chromium_major": versions[0].split(".")[0] if len(versions) == 1 else "/".join(versions),
        "p_bytes": st["p_value"],
        "p_lazy": dd["wilcoxon_signed_rank"]["p_value_below_fold_lazy_loaded_two_sided"],
    }


# --------------------------------------------------------------------------- html


def site_rows(top: pd.DataFrame) -> str:
    pmax = float(top["delta_pct"].max())
    rows = []
    for i, (_, r) in enumerate(top.iterrows()):
        cls = "bar top" if i == 0 else "bar"
        kb4, kb3 = r["img_bytes_4g_median"] / 1000, r["img_bytes_3g_median"] / 1000
        rows.append(
            f'<div class="{cls}"><span class="name">{esc(r["domain"])}</span>'
            f'<div class="track"><div class="t" style="--w:{r["delta_pct"] / pmax:.4f}"></div>'
            f'<span class="kb">{num(kb4)} → {num(kb3)} KB</span></div>'
            f'<span class="v">+{r["delta_pct"]:.0f}%</span></div>')
    return "\n ".join(rows)


def build_html(d: dict) -> str:
    st, dd, mech, calib = d["st"], d["dd"], d["mech"], d["calib"]
    tol = dd["tolerance_bytes"] / 1000
    deeper = (mech["p50_3g"] / mech["p50_4g"] - 1) * 100
    headline = (f"Chrome on “3G” loads images<br><em>{deeper:.0f}% deeper</em> before you scroll."
                if deeper > 0 else "Chrome on “3G” did not load<br>images deeper before you scroll.")
    depth_max = max(mech["p50_4g"], mech["p50_3g"])
    sig = "not significant" if d["p_bytes"] >= 0.05 else "significant"
    sample = [
        (f"More on 3G (&gt;{tol:g} KB)", st["pct_more_bytes_on_3g"], True),
        (f"Higher on 3G in all {d['trials']}/{d['trials']} runs", dd["pct_consistently_more_bytes_on_3g"], True),
        (f"Unchanged (±{tol:g} KB)", dd["pct_within_tolerance"], False),
        (f"More on 4G (&gt;{tol:g} KB)", dd["pct_more_bytes_on_4g"], False),
    ]
    sample_rows = "\n ".join(
        f'<div class="m{"" if hi else " base"}"><span>{label}</span><div class="t" style="width:{v:.1f}%"></div>'
        f'<span class="v">{pct(v)}</span></div>' for label, v, hi in sample)
    logo = f'<img src="{data_uri(LOGO, "image/png")}">' if LOGO.exists() else ""

    return f"""<!doctype html><html><head><meta charset="utf-8">
<style>
{font_faces()}
*{{margin:0;padding:0;box-sizing:border-box}}
body{{width:{WIDTH}px;height:{HEIGHT}px;background:#141416;color:#FAF8F4;font-family:Inter,sans-serif;overflow:hidden;position:relative;-webkit-font-smoothing:antialiased}}
body::before{{content:"";position:absolute;inset:0;background:radial-gradient(800px 600px at 95% 0%,rgba(74,30,150,.55),transparent 70%)}}
.w{{position:relative;padding:68px 76px 0}}
.tag{{font-size:24px;color:#B7A4EE}}
h1{{font-weight:200;font-size:76px;line-height:1.06;letter-spacing:-1.2px;margin-top:20px}}
em{{font-style:normal;color:#B7A4EE}}
.sec{{margin-top:54px}}
.lbl{{font-size:19px;color:rgba(250,248,244,.55);text-transform:uppercase;letter-spacing:1.5px;margin-bottom:16px}}
.bar{{display:grid;grid-template-columns:268px 1fr 96px;gap:20px;align-items:center;font-size:23px;margin-bottom:14px}}
.bar .track{{display:flex;align-items:center;gap:14px;min-width:0}}
.bar .t{{height:36px;border-radius:9px;background:#9b85e0;flex:none;width:calc((100% - 196px) * var(--w));min-width:6px}}
.bar.top .t{{background:linear-gradient(90deg,#6a3fd0,#B7A4EE)}}
.bar .kb{{font-size:17px;color:rgba(250,248,244,.5);white-space:nowrap}}
.bar .v{{text-align:right;font-size:30px;font-weight:300}}
.bar.top .v{{color:#B7A4EE}}
.row{{display:flex;gap:28px;margin-top:52px}}
.card{{flex:1;border:1.5px solid rgba(250,248,244,.14);border-radius:24px;padding:28px 30px;background:rgba(250,248,244,.04)}}
.fmt{{display:flex;justify-content:space-between;font-size:22px;margin-top:12px}}
.fmt b{{font-weight:400;color:#B7A4EE}}
.fmt.c b{{color:#FAF8F4}}
.dbar{{height:16px;border-radius:5px;margin-top:8px;background:#B7A4EE}}
.dbar.c{{background:#FAF8F4}}
.small{{font-size:20px;color:rgba(250,248,244,.62);margin-top:18px;line-height:1.35}}
.big{{display:flex;gap:34px;align-items:flex-start;margin-top:4px}}
.num{{font-size:96px;font-weight:200;line-height:1}}
.num.l{{color:#B7A4EE}}
.cap{{font-size:20px;color:rgba(250,248,244,.7);margin-top:8px;line-height:1.3}}
.m{{display:grid;grid-template-columns:300px 1fr 70px;gap:14px;align-items:center;font-size:22px;margin-bottom:14px;white-space:nowrap}}
.m .t{{height:22px;border-radius:6px;background:linear-gradient(90deg,#6a3fd0,#B7A4EE)}}
.m .v{{text-align:right;color:#B7A4EE}}
.m.base .t{{background:rgba(250,248,244,.22)}}
.m.base .v{{color:#FAF8F4}}
.foot{{position:absolute;left:76px;right:76px;bottom:44px;display:flex;justify-content:space-between;align-items:flex-end;gap:40px;font-size:19px;color:rgba(250,248,244,.5);line-height:1.4}}
.logo{{display:flex;align-items:center;gap:10px;font-family:'Space Grotesk';font-weight:600;font-size:28px;color:#FAF8F4;flex:none}}
.logo img{{width:30px;height:30px;filter:brightness(0) invert(1)}}
</style></head><body><div class="w">
<div class="tag">I loaded {d['n']} live recipe sites {num(d['runs_ok'])} times in Chromium {esc(d['chromium_major'])}, without scrolling</div>
<h1>{headline}</h1>

<div class="sec"><div class="lbl">Biggest verified jumps · higher on 3G in all {d['trials']}/{d['trials']} runs · image bytes</div>
 {site_rows(d['top'])}
</div>

<div class="row">
 <div class="card"><div class="lbl">Lazy-load depth · median</div>
  <div class="fmt c"><span>4G</span><b>{num(mech['p50_4g'])} px</b></div><div class="dbar c" style="width:{mech['p50_4g'] / depth_max * 100:.1f}%"></div>
  <div class="fmt"><span>3G</span><b>{num(mech['p50_3g'])} px</b></div><div class="dbar" style="width:{mech['p50_3g'] / depth_max * 100:.1f}%"></div>
  <div class="small">Farthest lazy image already loaded below the {FOLD_PX} px fold. Test page: <span style="white-space:nowrap">{num(calib['4G'])} px on 4G,</span> <span style="white-space:nowrap">{num(calib['3G'])} px on 3G.</span></div></div>
 <div class="card"><div class="lbl">Sites loading more lazy images</div>
  <div class="big">
   <div><div class="num l">{pct(dd['pct_more_below_fold_lazy_on_3g'])}</div><div class="cap">more on 3G</div></div>
   <div><div class="num">{pct(dd['pct_more_below_fold_lazy_on_4g'])}</div><div class="cap">more on 4G</div></div></div>
  <div class="small">Images below the fold, before any scroll. Wilcoxon {fmt_p(d['p_lazy'])}.</div></div>
</div>

<div class="sec"><div class="lbl">All {d['n']} sites · total image bytes, 3G vs 4G</div>
 {sample_rows}
</div></div>
<div class="foot"><span>{d['n']} sites × {d['trials']} paired runs, no throttling. Total image bytes: {fmt_p(d['p_bytes'])}, {sig}.</span><span class="logo">{logo}unlockd</span></div>
</body></html>"""


# --------------------------------------------------------------------------- render


LAYOUT_CHECK_JS = """() => {
  const problems = [];
  const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
  const inside = (r, c) => r.left >= c.left - 0.5 && r.right <= c.right + 0.5 && r.top >= c.top - 0.5 && r.bottom <= c.bottom + 0.5;
  const vis = r => r.width > 0 || r.height > 0;
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (!vis(r)) continue;
    if (!inside(r, {left: 0, top: 0, right: vw, bottom: vh}))
      problems.push(`outside the canvas: <${el.tagName.toLowerCase()} class="${el.className}">`);
    const card = el.closest('.card');
    if (card && card !== el && !inside(r, card.getBoundingClientRect()))
      problems.push(`spills out of its card: <${el.tagName.toLowerCase()} class="${el.className}">`);
    // a single-line text must not be wider than its box
    if (el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflow !== 'visible')
      problems.push(`clipped: <${el.tagName.toLowerCase()} class="${el.className}">`);
  }
  // Leaf text boxes must not overlap each other, and the content must end above the footer.
  const leaves = [...document.querySelectorAll('.w *')].filter(e => e.children.length === 0 && e.textContent.trim());
  const rects = leaves.map(e => e.getBoundingClientRect());
  for (let i = 0; i < rects.length; i++) for (let j = i + 1; j < rects.length; j++) {
    const a = rects[i], b = rects[j];
    if (a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5)
      problems.push(`text overlap: "${leaves[i].textContent.slice(0, 30)}" / "${leaves[j].textContent.slice(0, 30)}"`);
  }
  const contentBottom = Math.max(...[...document.querySelectorAll('.w *')].map(e => e.getBoundingClientRect().bottom));
  const footTop = document.querySelector('.foot').getBoundingClientRect().top;
  if (contentBottom > footTop - 24) problems.push(`content runs into the footer (${Math.round(contentBottom)} > ${Math.round(footTop - 24)})`);
  // bar-row value labels must not be squeezed under the bar
  for (const tr of document.querySelectorAll('.bar .track')) {
    const kb = tr.querySelector('.kb').getBoundingClientRect(), t = tr.getBoundingClientRect();
    if (kb.right > t.right + 0.5) problems.push(`KB label overflows its bar track: ${tr.textContent}`);
  }
  return problems;
}"""


async def render(page_html: str, out: Path) -> list[str]:
    async with async_playwright() as p:
        # The page is our own HTML with inlined fonts and logo; the sandbox stays on anyway.
        browser = await p.chromium.launch(channel="chromium", headless=True, chromium_sandbox=True)
        try:
            page = await browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=DSF)
            await page.set_content(page_html, wait_until="load")
            await page.evaluate("document.fonts.ready")
            missing = await page.evaluate("""() => [["200 16px Inter"], ["600 16px 'Space Grotesk'"]]
                .map(([f]) => f).filter(f => !document.fonts.check(f))""")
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
