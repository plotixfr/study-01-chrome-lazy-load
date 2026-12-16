#!/usr/bin/env python3
"""Step 3 — paired statistics per domain + the dark-mode chart.

Input:  results/raw_runs.csv (from 02_run_experiment.py)
Output: results/summary_by_domain.csv, results/stats.json,
        results/unlockd_research_01_chrome_3g_vs_4g.png (1600 x 1200 px, 200 DPI)

A run is valid if status == "ok" (page loaded, HTTP < 400, DOM measured, the
reported effectiveType matched its flag). A pair is valid if both its 4G and
its 3G run are valid. A domain enters the analysis with >= --min-pairs valid
pairs; its value per condition is the median over those runs.

"More on 3G" means the domain's median 3G image bytes exceed its median 4G
image bytes by more than --tolerance-kb (default 1 KB = 1,000 bytes), so that
byte-level header jitter is not counted as an effect. The strict (> 0 bytes)
share is reported too, and so is the share that went the other way.
"""
from __future__ import annotations

import argparse
import json
import textwrap
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.ticker import FixedLocator, FuncFormatter, NullLocator  # noqa: E402
from scipy import stats  # noqa: E402

from common import CHART_PNG, CONDITIONS, RAW_CSV, ROOT, STATS_JSON, SUMMARY_CSV, VIEWPORT, utc_now  # noqa: E402

BG = "#0A0B0E"
GRID = "#1B1F27"
LIME = "#C8FF00"
SLATE = "#525B6B"
INK = "#E8EAEE"      # primary text
INK_2 = "#9AA1AD"    # secondary text
INK_3 = "#646B78"    # tertiary text (footer)

NUMERIC = ["trial", "main_status", "img_bytes", "img_requests", "dom_lazy_below_fold_loaded", "dom_lazy_below_fold",
           "dom_max_loaded_lazy_dist_px", "dom_img_total", "dom_img_lazy", "doc_height", "inner_height", "scroll_y",
           "dcl_s", "all_bytes"]


# --------------------------------------------------------------------------- data


def load_valid(raw_path: Path, min_pairs: int) -> tuple[pd.DataFrame, dict]:
    df = pd.read_csv(raw_path)
    for col in NUMERIC:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.drop_duplicates(["site", "trial", "condition"], keep="last")
    expected = df["condition"].map({c: v["expected"] for c, v in CONDITIONS.items()})
    ok = df[(df["status"] == "ok") & (df["ect_at_dcl"] == expected)]
    conds = ok.groupby(["site", "trial"])["condition"].nunique()
    good = conds[conds == len(CONDITIONS)].index
    paired = ok.set_index(["site", "trial"]).loc[good].reset_index()
    n_pairs = paired.groupby("site")["trial"].nunique()
    keep = n_pairs[n_pairs >= min_pairs].index
    valid = paired[paired["site"].isin(keep)].copy()
    counts = {
        "runs_total": int(len(df)),
        "runs_ok": int(len(ok)),
        "runs_by_status": {k: int(v) for k, v in df["status"].value_counts().items()},
        "domains_attempted": int(df["site"].nunique()),
        "valid_pairs": int(len(good)),
        "domains_with_min_pairs": int(len(keep)),
    }
    return valid, counts


def per_domain(valid: pd.DataFrame, tol_bytes: float) -> pd.DataFrame:
    def by(cond: str, col: str, fn="median") -> pd.Series:
        return valid[valid["condition"] == cond].groupby("site")[col].agg(fn)

    first = valid.groupby("site").first()
    s = pd.DataFrame(index=sorted(valid["site"].unique()))
    s["domain"] = first["domain"]
    s["url"] = first["url"]
    s["valid_pairs"] = valid.groupby("site")["trial"].nunique()
    s["img_bytes_4g_median"] = by("4G", "img_bytes")
    s["img_bytes_3g_median"] = by("3G", "img_bytes")
    s["delta_bytes"] = s["img_bytes_3g_median"] - s["img_bytes_4g_median"]
    s["delta_pct"] = 100 * s["delta_bytes"] / s["img_bytes_4g_median"].replace(0, np.nan)
    s["img_requests_4g_median"] = by("4G", "img_requests")
    s["img_requests_3g_median"] = by("3G", "img_requests")
    s["lazy_below_fold_loaded_4g_median"] = by("4G", "dom_lazy_below_fold_loaded")
    s["lazy_below_fold_loaded_3g_median"] = by("3G", "dom_lazy_below_fold_loaded")
    s["lazy_below_fold_total_median"] = valid.groupby("site")["dom_lazy_below_fold"].median()
    s["max_loaded_lazy_dist_px_4g_median"] = by("4G", "dom_max_loaded_lazy_dist_px")
    s["max_loaded_lazy_dist_px_3g_median"] = by("3G", "dom_max_loaded_lazy_dist_px")
    s["img_total_median"] = valid.groupby("site")["dom_img_total"].median()
    s["img_lazy_median"] = valid.groupby("site")["dom_img_lazy"].median()
    s["doc_height_median"] = valid.groupby("site")["doc_height"].median()
    s["inner_height_median"] = valid.groupby("site")["inner_height"].median()
    # Exact separation: every 3G run above every 4G run (with 3 + 3 runs, p = 1/20 per domain under H0).
    s["consistently_more_on_3g"] = by("3G", "img_bytes", "min") > by("4G", "img_bytes", "max")
    s["consistently_more_on_4g"] = by("4G", "img_bytes", "min") > by("3G", "img_bytes", "max")
    s["more_on_3g"] = s["delta_bytes"] > tol_bytes
    s["img_bytes_4g_runs"] = valid[valid["condition"] == "4G"].groupby("site")["img_bytes"].apply(
        lambda v: ";".join(str(int(x)) for x in v))
    s["img_bytes_3g_runs"] = valid[valid["condition"] == "3G"].groupby("site")["img_bytes"].apply(
        lambda v: ";".join(str(int(x)) for x in v))
    s.index.name = "site"
    return s.sort_values("delta_bytes", ascending=False)


def pct(mask: pd.Series) -> float:
    return round(100.0 * float(mask.mean()), 1) if len(mask) else float("nan")


def num(x, nd: int = 1):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return None
    return round(float(x), nd)


def wilcoxon(a: pd.Series, b: pd.Series, alternative: str = "two-sided"):
    d = (a - b).dropna()
    if (d != 0).sum() == 0:
        return None, None
    res = stats.wilcoxon(a, b, zero_method="wilcox", alternative=alternative)
    return float(res.statistic), float(res.pvalue)


def build_stats(s: pd.DataFrame, valid: pd.DataFrame, counts: dict, args) -> dict:
    d = s["delta_bytes"]
    tol = args.tolerance_kb * 1000
    higher = d[d > tol]
    rng = np.random.default_rng(args.seed)
    idx = rng.integers(0, len(d), size=(10_000, len(d)))
    boot = np.median(d.to_numpy()[idx], axis=1)
    w_stat, p_two = wilcoxon(s["img_bytes_3g_median"], s["img_bytes_4g_median"])
    _, p_greater = wilcoxon(s["img_bytes_3g_median"], s["img_bytes_4g_median"], "greater")
    _, p_lazy = wilcoxon(s["lazy_below_fold_loaded_3g_median"], s["lazy_below_fold_loaded_4g_median"])
    pairs_per_domain = s["valid_pairs"].value_counts().sort_index()

    def run_q(cond: str, q: float):
        v = valid.loc[valid["condition"] == cond, "dom_max_loaded_lazy_dist_px"].dropna()
        return num(v.quantile(q), 0) if len(v) else None

    return {
        "study": "Unlockd Research · Study 01 — Chromium effective connection type (3G vs 4G) vs image bytes before scroll",
        "generated_utc": utc_now(),
        "valid_domains": int(len(s)),
        "pct_more_bytes_on_3g": pct(d > tol),
        "pct_more_requests_on_3g": pct(s["img_requests_3g_median"] > s["img_requests_4g_median"]),
        "median_delta_bytes_all": num(d.median(), 0),
        "median_delta_bytes_when_higher": num(higher.median(), 0) if len(higher) else None,
        "median_below_fold_lazy_4g": num(s["lazy_below_fold_loaded_4g_median"].median()),
        "median_below_fold_lazy_3g": num(s["lazy_below_fold_loaded_3g_median"].median()),
        "p_value": num(p_two, 8) if p_two is not None else None,
        "detail": {
            "definition_more_on_3g": f"median 3G image bytes - median 4G image bytes > {tol:.0f} bytes",
            "tolerance_bytes": tol,
            "pct_more_bytes_on_4g": pct(d < -tol),
            "pct_within_tolerance": pct(d.abs() <= tol),
            "pct_more_bytes_on_3g_strict": pct(d > 0),
            "pct_more_bytes_on_4g_strict": pct(d < 0),
            "pct_consistently_more_bytes_on_3g": pct(s["consistently_more_on_3g"]),
            "pct_consistently_more_bytes_on_4g": pct(s["consistently_more_on_4g"]),
            "pct_more_requests_on_4g": pct(s["img_requests_4g_median"] > s["img_requests_3g_median"]),
            "pct_more_below_fold_lazy_on_3g": pct(s["lazy_below_fold_loaded_3g_median"] > s["lazy_below_fold_loaded_4g_median"]),
            "pct_more_below_fold_lazy_on_4g": pct(s["lazy_below_fold_loaded_4g_median"] > s["lazy_below_fold_loaded_3g_median"]),
            "median_delta_bytes_all_ci95_bootstrap": [num(np.percentile(boot, 2.5), 0), num(np.percentile(boot, 97.5), 0)],
            "mean_delta_bytes_all": num(d.mean(), 0),
            "sum_delta_bytes_all_domains": num(d.sum(), 0),
            "median_delta_pct_when_higher": num(s.loc[d > tol, "delta_pct"].median()) if len(higher) else None,
            "median_img_bytes_4g": num(s["img_bytes_4g_median"].median(), 0),
            "median_img_bytes_3g": num(s["img_bytes_3g_median"].median(), 0),
            "median_img_requests_4g": num(s["img_requests_4g_median"].median()),
            "median_img_requests_3g": num(s["img_requests_3g_median"].median()),
            "wilcoxon_signed_rank": {
                "on": "per-domain median image bytes, 3G vs 4G (zero differences dropped)",
                "statistic": w_stat,
                "p_value_two_sided": p_two,
                "p_value_one_sided_3g_greater": p_greater,
                "n_nonzero_differences": int((d != 0).sum()),
                "p_value_below_fold_lazy_loaded_two_sided": p_lazy,
            },
            "mechanism_max_loaded_lazy_distance_below_fold_px": {
                "note": "per run: farthest loaded <img loading=lazy> whose top edge is below the 844 px fold",
                "p50_4g": run_q("4G", 0.5), "p90_4g": run_q("4G", 0.9), "max_4g": run_q("4G", 1.0),
                "p50_3g": run_q("3G", 0.5), "p90_3g": run_q("3G", 0.9), "max_3g": run_q("3G", 1.0),
            },
            "domains_with_inner_height_not_844": int((s["inner_height_median"] != VIEWPORT["height"]).sum()),
            "valid_pairs_per_domain": {str(k): int(v) for k, v in pairs_per_domain.items()},
            "min_pairs_required": args.min_pairs,
            "kb_definition": "1 KB = 1,000 bytes",
            "byte_source": "CDP Network.loadingFinished.encodedDataLength for Network.responseReceived type Image "
                           "(main renderer target; cross-site iframes not included)",
            "counts": counts,
        },
    }


# --------------------------------------------------------------------------- chart


def load_fonts() -> str:
    fonts = sorted((ROOT / "assets" / "fonts").glob("*.ttf"))
    for f in fonts:
        font_manager.fontManager.addfont(str(f))
    if fonts:
        return "Inter"
    available = {f.name for f in font_manager.fontManager.ttflist}
    return next((n for n in ("Helvetica Neue", "Arial", "DejaVu Sans") if n in available), "DejaVu Sans")


def tick_label(v: float, _pos=None) -> str:
    if v >= 1_000:
        return f"{v / 1000:,.0f}K"
    return f"{v:,.0f}" if v >= 1 else f"{v:g}"


def nice_ticks(lo: float, hi: float) -> list[float]:
    ticks = []
    for e in range(int(np.floor(np.log10(lo))) - 1, int(np.ceil(np.log10(hi))) + 1):
        for m in (1, 2, 5):
            v = m * 10.0 ** e
            if lo <= v <= hi:
                ticks.append(v)
    return ticks


def fmt_p(p) -> str:
    if p is None:
        return "n/a"
    if p < 0.0001:
        return "p < 0.0001"
    return f"p = {p:.1g}" if p < 0.001 else f"p = {p:.3f}"


def plot(s: pd.DataFrame, st: dict, args, out_path: Path) -> None:
    family = load_fonts()
    plt.rcParams.update({
        "font.family": family, "font.size": 8, "text.color": INK,
        "axes.edgecolor": GRID, "axes.labelcolor": INK_2, "xtick.color": INK_2, "ytick.color": INK_2,
        "svg.fonttype": "none",
    })
    x = (s["img_bytes_4g_median"] / 1000).clip(lower=1)
    y = (s["img_bytes_3g_median"] / 1000).clip(lower=1)
    up = s["more_on_3g"].to_numpy()

    fig = plt.figure(figsize=(8, 6), dpi=200, facecolor=BG)
    side = 3.55  # inches, square plot
    ax = fig.add_axes([0.105, 0.125, side / 8, side / 6], facecolor=BG)

    lo = float(min(x.min(), y.min())) / 1.5
    hi = float(max(x.max(), y.max())) * 1.5
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(lo, hi)
    ax.set_ylim(lo, hi)
    ax.set_aspect("equal", adjustable="box")
    ticks = nice_ticks(lo, hi)
    for axis in (ax.xaxis, ax.yaxis):
        axis.set_major_locator(FixedLocator(ticks))
        axis.set_major_formatter(FuncFormatter(tick_label))
        axis.set_minor_locator(NullLocator())
    ax.grid(True, color=GRID, linewidth=0.6, linestyle="-", zorder=0)
    for side_name, spine in ax.spines.items():
        spine.set_visible(side_name in ("left", "bottom"))
        spine.set_color(GRID)
        spine.set_linewidth(0.8)
    ax.tick_params(length=0, pad=5, labelsize=8)

    # Parity line 3G = 4G (reference line: dashed, secondary ink, named at its end).
    ax.plot([lo, hi], [lo, hi], linestyle=(0, (6, 4)), color=INK_2, linewidth=1.0, zorder=1)
    ax.annotate("3G = 4G", xy=(hi / 1.12, hi / 1.12), xytext=(2, -14), textcoords="offset points",
                ha="right", va="top", color=INK_2, fontsize=7, rotation=45, rotation_mode="anchor")

    ax.scatter(x[~up], y[~up], s=30, color=SLATE, edgecolors=BG, linewidths=0.8, zorder=2)
    ax.scatter(x[up], y[up], s=34, color=LIME, edgecolors=BG, linewidths=0.8, zorder=3)

    # Selective direct labels: the clearest outliers that were higher on 3G in every run (largest 3G/4G
    # ratio), placed in the empty area above the diagonal and tied to their exact dot with a leader line.
    cand = s[s["more_on_3g"] & s["consistently_more_on_3g"]].copy()
    cand["ratio"] = cand["img_bytes_3g_median"] / cand["img_bytes_4g_median"].clip(lower=1)
    picks = cand.sort_values("ratio", ascending=False).head(args.label_top)
    picks = picks.sort_values("img_bytes_3g_median")          # stack labels bottom-up in point order
    # All labels go up-left of their dot except the highest one, which goes down-right (below the diagonal,
    # where the space is empty), so leader lines of near-neighbour dots never cross.
    prev_ty = 0.0
    for i, (_, row) in enumerate(picks.iterrows()):
        px, py = row["img_bytes_4g_median"] / 1000, row["img_bytes_3g_median"] / 1000
        if i == len(picks) - 1 and len(picks) > 1:
            tx, ty, ha = px * 2.6, py / 3.4, "left"
        else:
            ty = max(py * 3.0, prev_ty * 2.2)
            prev_ty = ty
            tx, ha = px / 1.2, "right"
        ax.scatter([px], [py], s=95, facecolors="none", edgecolors=INK, linewidths=0.8, zorder=4)
        ax.annotate(f"{row['domain']}\n+{row['delta_bytes'] / 1000:,.0f} KB  (+{row['delta_pct']:.0f}%)",
                    xy=(px, py), xytext=(tx, ty), textcoords="data", ha=ha, va="center",
                    fontsize=7.5, color=INK, linespacing=1.3, zorder=5,
                    arrowprops=dict(arrowstyle="-", color=INK_2, linewidth=0.6, shrinkA=3, shrinkB=4.5,
                                    connectionstyle="arc3,rad=0"))

    ax.set_xlabel("Median image KB downloaded on 4G (no scroll, 390×844)", fontsize=8, labelpad=8)
    ax.set_ylabel("Median image KB downloaded on 3G (no scroll, 390×844)", fontsize=8, labelpad=8)

    # Header.
    n = st["valid_domains"]
    runs = sorted(int(k) for k in st["detail"]["valid_pairs_per_domain"])
    runs_txt = f"{runs[0]}" if len(runs) == 1 else f"{runs[0]}–{runs[-1]}"
    extra = st["median_delta_bytes_when_higher"]
    extra_txt = f"+{extra / 1000:,.0f} KB" if extra is not None else "n/a"
    fig.text(0.045, 0.952, "UNLOCKD RESEARCH  ·  STUDY 01", fontsize=7, color=INK_2, weight="semibold")
    dd = st["detail"]
    tol = args.tolerance_kb
    p_lazy = dd["wilcoxon_signed_rank"]["p_value_below_fold_lazy_loaded_two_sided"]
    fig.text(0.045, 0.905,
             f"{st['pct_more_bytes_on_3g']:.0f}% of sites downloaded >{tol:g} KB more image data on 3G",
             fontsize=15, color=INK, weight="semibold")
    fig.text(0.045, 0.862,
             "Same Chromium, same real network, zero scrolling. Only the connection signal changed: 4G → 3G.",
             fontsize=8.5, color=INK_2)
    fig.text(0.045, 0.822,
             f"{dd['pct_consistently_more_bytes_on_3g']:.0f}% higher on 3G in all {runs_txt}/{runs_txt} runs   ·   "
             f"{dd['pct_within_tolerance']:.0f}% unchanged (±{tol:g} KB)   ·   "
             f"{dd['pct_more_bytes_on_4g']:.0f}% more on 4G   ·   median extra {extra_txt}",
             fontsize=8.5, color=INK)
    fig.text(0.045, 0.787,
             f"Image bytes: {fmt_p(st['p_value'])} (not significant)   ·   "
             f"Lazy images loaded below the fold: {fmt_p(p_lazy)}   ·   Wilcoxon, n = {n} sites × {runs_txt} pairs",
             fontsize=8.5, color=INK)

    # Right column: legend + reading guide + mechanism.
    rx = 0.64
    n_up, n_rest = int(up.sum()), int((~up).sum())
    tol_kb = args.tolerance_kb
    handles = [
        Line2D([], [], marker="o", linestyle="", markersize=6.5, markerfacecolor=LIME, markeredgecolor=BG),
        Line2D([], [], marker="o", linestyle="", markersize=6.5, markerfacecolor=SLATE, markeredgecolor=BG),
    ]
    labels = [f"More on 3G, > {tol_kb:g} KB  ({n_up})", f"Same (±{tol_kb:g} KB) or less  ({n_rest})"]
    leg = fig.legend(handles, labels, loc="upper left", bbox_to_anchor=(rx - 0.012, 0.715), frameon=False,
                     fontsize=8.5, labelcolor=INK, handletextpad=0.5, borderaxespad=0, labelspacing=0.8)
    for t in leg.get_texts():
        t.set_color(INK)

    guide = (f"Each dot is one site: the median of its runs per condition. Above the dashed line = more image "
             f"bytes when Chromium was told the connection is 3G (difference > {tol_kb:g} KB).")
    fig.text(rx, 0.575, textwrap.fill(guide, 40), fontsize=7.8, color=INK_2, va="top", linespacing=1.45)

    mech = st["detail"]["mechanism_max_loaded_lazy_distance_below_fold_px"]
    fig.text(rx, 0.375, "Mechanism: lazy images below the fold", fontsize=8.2, color=INK, weight="semibold",
             va="top")
    fig.text(rx, 0.335,
             f"more loaded on 3G   {dd['pct_more_below_fold_lazy_on_3g']:.0f}% of sites\n"
             f"more loaded on 4G   {dd['pct_more_below_fold_lazy_on_4g']:.0f}% of sites\n"
             f"Wilcoxon   {fmt_p(p_lazy)}",
             fontsize=7.8, color=INK_2, va="top", linespacing=1.55)
    if mech["p50_4g"] is not None and mech["p50_3g"] is not None:
        fig.text(rx, 0.215, f"median depth of farthest loaded one\n4G  {mech['p50_4g']:,.0f} px   ·   "
                 f"3G  {mech['p50_3g']:,.0f} px", fontsize=7.8, color=INK_2, va="top", linespacing=1.55)

    fig.text(0.045, 0.022,
             "Unlockd Research · Study 01 · Chromium --force-effective-connection-type (no bandwidth throttling)",
             fontsize=7, color=INK_3)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=200, facecolor=BG)
    plt.close(fig)


# --------------------------------------------------------------------------- main


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--raw", default=str(RAW_CSV), help="raw runs CSV (default results/raw_runs.csv)")
    ap.add_argument("--out-dir", default=None, help="write outputs here instead of results/")
    ap.add_argument("--min-pairs", type=int, default=2, help="valid 4G+3G pairs a domain needs (default 2)")
    ap.add_argument("--tolerance-kb", type=float, default=1.0, help="noise tolerance for 'more on 3G' (default 1 KB)")
    ap.add_argument("--label-top", type=int, default=3, help="direct-label the N largest 3G excesses (default 3)")
    ap.add_argument("--seed", type=int, default=2026, help="bootstrap seed (default 2026)")
    args = ap.parse_args()

    out_dir = Path(args.out_dir) if args.out_dir else None
    summary_path = out_dir / SUMMARY_CSV.name if out_dir else SUMMARY_CSV
    stats_path = out_dir / STATS_JSON.name if out_dir else STATS_JSON
    chart_path = out_dir / CHART_PNG.name if out_dir else CHART_PNG

    valid, counts = load_valid(Path(args.raw), args.min_pairs)
    if valid.empty:
        raise SystemExit("No domain has enough valid 4G+3G pairs yet.")
    s = per_domain(valid, args.tolerance_kb * 1000)
    st = build_stats(s, valid, counts, args)

    summary_path.parent.mkdir(parents=True, exist_ok=True)
    s.to_csv(summary_path)
    stats_path.write_text(json.dumps(st, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    plot(s, st, args, chart_path)

    dd = st["detail"]
    print(f"valid domains: {st['valid_domains']}  (runs ok {counts['runs_ok']}/{counts['runs_total']})")
    print(f"more image bytes on 3G: {st['pct_more_bytes_on_3g']}%  |  on 4G: {dd['pct_more_bytes_on_4g']}%  |  "
          f"within ±{args.tolerance_kb:g} KB: {dd['pct_within_tolerance']}%")
    print(f"consistently more on 3G (every 3G run > every 4G run): {dd['pct_consistently_more_bytes_on_3g']}%")
    print(f"more image requests on 3G: {st['pct_more_requests_on_3g']}%")
    print(f"median delta (3G-4G): {st['median_delta_bytes_all']} B, 95% CI {dd['median_delta_bytes_all_ci95_bootstrap']}"
          f"  |  when higher: {st['median_delta_bytes_when_higher']} B")
    print(f"lazy below fold loaded (median per site): 4G {st['median_below_fold_lazy_4g']}  3G {st['median_below_fold_lazy_3g']}")
    print(f"Wilcoxon signed-rank p (two-sided): {st['p_value']}")
    for path in (summary_path, stats_path, chart_path):
        try:
            path = path.resolve().relative_to(Path.cwd().resolve())
        except ValueError:
            pass
        print(f"-> {path}")


if __name__ == "__main__":
    main()
