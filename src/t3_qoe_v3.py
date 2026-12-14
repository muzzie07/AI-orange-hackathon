"""T3 · v3, the final score: the QoE formula made LOCATION-NEUTRAL.

Why: the raw quality score (v1/v2) came out HIGHER for churners, on the hub and against
October churn. Customers in cities get the best network AND the most competing offers,
and the hidden pairs are matched on product, offer, tenure and traffic, not on place.
So v3 scores what a customer lives through compared with what is normal for their place:

  personal (40)  the customer's own measured experience (the voice + data sub-scores of
                 t3_qoe_formula.py, same weights) minus that of the other customers of
                 the same product on the same home site (leave-one-out; pulled to the
                 governorate average when the site has few customers: SHRINK)
  trend    (40)  home-site radio quality in Oct-Nov minus the SAME site in spring
                 (Mar-May), KPI by KPI with the dictionary thresholds, minus the average
                 change of the governorate: "did my network get worse than usual?"
  outage   (20)  home-site outage sub-score (major/critical, Oct-Nov) minus the average
                 of the same product in the same governorate

Each part is put in standard units inside the product (z-score); missing = 0 (= normal):
    score = 50 + SPREAD * sum(w * z) / sum(w)          clipped to 0-100
Safety rule (a direction check, nothing is fitted): a part is kept for a product only if
it moves the right way with October churn (Pearson with "stayed in October" > 0).

Usage (EC2, from ~/cx-pulse), after  t3_aggregate.py site_geo site_base  and
t3_qoe_formula.py 0:
    python src/t3_qoe_v3.py && python src/t3_make_submission.py v3
Rewrites out_t3_qoe.parquet: score = v3 (old one kept as score_raw), plus r_* parts.
Prints correlations and PASS/WARN only.
"""
import pandas as pd

import t3_config as C
from t3_aggregate import KPI_SPECS
from t3_qoe_formula import MAXBOX, MOBILE

WEIGHTS = {"personal": 40, "trend": 40, "outage": 20}
SPREAD = 15      # one standard unit better than normal = +15 points
SHRINK = 10      # a site's neighbour average counts like 10 extra customers at the governorate average
MIN_DAYS = 7     # a KPI needs >= 7 cell-days in each period to measure a change
BLOCKS = {"mobile": MOBILE, "maxbox": MAXBOX}
PERSONAL = ["call_setup", "call_retention", "call_setup_delay", "latency", "throughput", "transport",
            "web_success", "web_page", "streaming", "messaging", "radio_gen"]


# --- part 1: personal experience vs. the neighbours ----------------------------
def personal_score(f, blocks):
    """Weighted mean of the personal sub-scores that exist (weights of the formula)."""
    num = pd.Series(0.0, index=f.index)
    den = pd.Series(0.0, index=f.index)
    for _b, (bw, comps) in blocks.items():
        tot = sum(comps.values())
        for c, w in comps.items():
            if c in PERSONAL and f"c_{c}" in f:
                s = f[f"c_{c}"].astype(float)
                num += s.fillna(0) * bw * w / tot
                den += s.notna() * bw * w / tot
    return (num / den).where(den > 0)


def vs_neighbours(x, site, gov):
    """x minus the leave-one-out mean of the same site, pulled to the governorate mean."""
    ok = x.notna()
    site = site.where(site.notna(), pd.Series("row" + x.index.astype(str), index=x.index))  # unknown: alone
    gmean = x.groupby(gov).transform("mean")
    loo_sum = x.groupby(site).transform("sum") - x.fillna(0)
    loo_cnt = ok.groupby(site).transform("sum") - ok.astype(int)
    ref = (loo_sum + SHRINK * gmean) / (loo_cnt + SHRINK)
    return (x - ref).where(ok)


# --- part 2: site change, Oct-Nov vs. spring -----------------------------------
def site_trend(geo):
    """Per site: mean over groups (voice/access/stability/speed) of the mean change of
    the share of good cell-days, KPI by KPI, minus the governorate's average change."""
    rows = []
    for tech in ("2g", "3g", "4g", "5g"):
        now_p, base_p = C.OUT / f"site_kpi_{tech}.parquet", C.OUT / f"site_base_{tech}.parquet"
        if not (now_p.exists() and base_p.exists()):
            continue
        m = pd.read_parquet(now_p).merge(pd.read_parquet(base_p), on="site_code", suffixes=("", "_b"))
        for name, tch, _ex, _rx, _hib, _g, _bd, grp in KPI_SPECS:
            if tch != tech or f"{name}_n" not in m or f"{name}_n_b" not in m:
                continue
            n, nb = m[f"{name}_n"].astype(float), m[f"{name}_n_b"].astype(float)
            now = 100 * (m[f"{name}_good"] + 0.5 * m[f"{name}_deg"]) / n
            base = 100 * (m[f"{name}_good_b"] + 0.5 * m[f"{name}_deg_b"]) / nb
            d = (now - base).where((n >= MIN_DAYS) & (nb >= MIN_DAYS))
            rows.append(pd.DataFrame({"site_code": m.site_code, "grp": grp, "d": d}))
    if not rows:
        return None
    t = pd.concat(rows).dropna()
    t = t.groupby(["site_code", "grp"]).d.mean().groupby("site_code").mean().rename("trend").reset_index()
    if geo is not None:
        t = t.merge(geo, on="site_code", how="left")
        t["trend"] = t.trend - t.groupby(t.gouvernorat.fillna("?")).trend.transform("mean")
    else:
        t["trend"] = t.trend - t.trend.mean()
    return t[["site_code", "trend"]]


# --- safety rule: direction against October churn ----------------------------------
def october_stayed():
    from t3_check import proxies      # reads BSS from S3 (aggregate numbers only)
    churn, _contacted = proxies(C.connect())
    return churn[["msisdn", "stayed_oct"]]


def main():
    res = pd.read_parquet(C.OUTPUTS / "out_t3_qoe.parquet")
    if "score_raw" in res:            # rerun: start again from the raw formula
        res["score"] = res.pop("score_raw")
    home = pd.read_parquet(C.OUT / "home_site.parquet")
    geo_p = C.OUT / "site_geo.parquet"
    geo = pd.read_parquet(geo_p) if geo_p.exists() else None
    f = res[["msisdn", "product"] + [c for c in res if c.startswith("c_")]].merge(home, on="msisdn", how="left")
    if geo is not None:
        f = f.merge(geo, on="site_code", how="left")
    else:
        f["gouvernorat"] = None
    trend = site_trend(geo)
    if trend is not None:
        f = f.merge(trend, on="site_code", how="left")
    else:
        f["trend"] = float("nan")
        print("WARN no site_base files: run  python src/t3_aggregate.py site_base")
    f = f.set_index("msisdn").reindex(res.msisdn)          # same rows, same order as res
    gov = f["product"] + "|" + f["gouvernorat"].fillna("?").astype(str)

    parts = pd.DataFrame(index=f.index)
    parts["personal"] = pd.concat([vs_neighbours(personal_score(g, BLOCKS[p]), g.site_code, gov[g.index])
                                   for p, g in f.groupby("product")]).reindex(f.index)
    parts["trend"] = f["trend"]
    out = f["c_outage"].astype(float) if "c_outage" in f else pd.Series(float("nan"), index=f.index)
    parts["outage"] = out - out.groupby(gov).transform("mean")

    stayed = october_stayed().set_index("msisdn").stayed_oct.reindex(f.index)
    score = pd.Series(50.0, index=f.index)
    print(f"\n{'':<8} {'part':<9} {'coverage':>8} {'P stayed_oct':>13}  kept")
    for p, g in f.groupby("product"):
        idx = g.index
        num, den = pd.Series(0.0, index=idx), 0
        for part, w in WEIGHTS.items():
            x = parts.loc[idx, part]
            m = x.notna() & stayed[idx].notna()
            r = x[m].corr(stayed[idx][m].astype(float)) if m.sum() > 100 and x[m].std() > 0 else float("nan")
            keep = bool(r > 0)
            print(f"{p:<8} {part:<9} {x.notna().mean():8.1%} {r:13.4f}  {'yes' if keep else 'no'}")
            if keep:
                z = ((x - x.mean()) / x.std()).fillna(0)
                num += w * z
                den += w
        if den:
            score[idx] = (50 + SPREAD * num / den).clip(0, 100)
        else:
            print(f"WARN {p}: no part agrees with October churn; this product stays neutral (50)")
        pr = score[idx][stayed[idx].notna()].corr(stayed[idx].dropna().astype(float))
        print(f"{p:<8} {'v3 score':<9} {'':>8} {pr:13.4f}")

    res["score_raw"] = res["score"]
    res["score"] = score.values
    for part in WEIGHTS:
        res[f"r_{part}"] = parts[part].values
    res.to_parquet(C.OUTPUTS / "out_t3_qoe.parquet", index=False)
    print("\ncheck every customer scored:", "PASS" if res.score.notna().all() and len(res) == 109_465 else "FAIL")
    print("check score spread:         ", "PASS" if res.score.std() > 3 else "WARN scores nearly constant")


if __name__ == "__main__":
    main()
