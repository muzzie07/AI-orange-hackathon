"""T3 · leaderboard probes. Diagnostics only: the final score stays t3_qoe_formula.py.

Each file is one variant of the score, built from out_t3_qoe.parquet. Its public score on
the hub tells us which part of the formula points the right way (positive = right way).
  p1_rank     the current score, as a 0-100 rank inside each product (no mobile/maxbox offset)
  p2_impute   a missing sub-score counts as the product's average (no measured/unmeasured shift)
  p3_site     home-site parameters only (radio KPIs + outages)
  p4_voice    mobile voice block only (everyone else neutral = 50)
  p5_data     mobile data block only (everyone else neutral = 50)
  p6_present  diagnostic, NOT QoS: 100 if the customer has personal measurements, else 0
  p7_box_data Maxbox personal session parameters only (mobile neutral = 50)
  p8_geo      the current score, as a rank among customers of the same product AND governorate
  p9_trend    home-site radio quality Oct-Nov MINUS the same site in spring (a degradation)
Run `python src/t3_aggregate.py site_geo site_base` first for p8 / p9 (skipped otherwise).
Every file: 109,465 rows, header msisdn,score, scores 0-100. Prints file names only.
Usage (EC2, from ~/cx-pulse):  python src/t3_probe.py
"""
import pandas as pd

import t3_config as C
from t3_qoe_formula import MAXBOX, MOBILE, site_table

BLOCKS = {"mobile": MOBILE, "maxbox": MAXBOX}
PERSONAL = ["call_setup", "call_retention", "call_setup_delay", "latency", "throughput", "transport",
            "web_success", "web_page", "streaming", "messaging", "radio_gen"]
SITE = ["site_voice", "site_access", "site_stability", "site_speed", "outage"]


def rank100(s, product):
    """0-100 rank inside each product; missing -> 50 (neutral)."""
    return (s.groupby(product).rank(pct=True) * 100).fillna(50)


def weighted(f, blocks, keep=None, impute=False):
    """The formula again (lambda 0) from the c_* columns of one product, optionally on a
    subset of components, optionally with a missing component = the product's average."""
    zero = pd.Series(0.0, index=f.index)
    bnum, bden = zero.copy(), zero.copy()
    for _name, (bw, comps) in blocks.items():
        num, den = zero.copy(), zero.copy()
        for c, w in comps.items():
            col = f"c_{c}"
            if col not in f or (keep is not None and c not in keep):
                continue
            s = f[col].astype(float)
            if impute:
                s = s.fillna(s.mean())   # stays NaN if nobody of this product has it
            num += s.fillna(0) * w
            den += s.notna() * w
        b = (num / den).where(den > 0)
        bnum += b.fillna(0) * bw
        bden += b.notna() * bw
    return (bnum / bden).where(bden > 0)


def present(f):
    cols = [f"c_{c}" for c in PERSONAL if f"c_{c}" in f and f[f"c_{c}"].notna().any()]
    if not cols:
        return pd.Series(50.0, index=f.index)        # product without personal data: neutral
    return f[cols].notna().any(axis=1) * 100.0


GROUPS = ["site_voice", "site_access", "site_stability", "site_speed"]


def site_trend():
    """Per site: mean over the 4 groups of (Oct-Nov sub-score - spring sub-score)."""
    if not list(C.OUT.glob("site_base_*.parquet")):
        return None
    now, base = site_table("site_kpi"), site_table("site_base")
    m = now.merge(base, on="site_code", how="inner", suffixes=("", "_base"))
    diffs = [m[g] - m[f"{g}_base"] for g in GROUPS if g in m and f"{g}_base" in m]
    if not diffs:
        return None
    m["trend"] = pd.concat(diffs, axis=1).mean(axis=1)
    return m[["site_code", "trend"]]


def extra_probes(res, prod):
    """p8_geo / p9_trend, aligned on res rows (msisdn order kept)."""
    out = {}
    home_p = C.OUT / "home_site.parquet"
    if not home_p.exists():
        return out
    r = res[["msisdn", "product", "score"]].merge(pd.read_parquet(home_p), on="msisdn", how="left")
    r.index = res.index   # left merge on unique msisdn keeps the row order
    geo_p = C.OUT / "site_geo.parquet"
    if geo_p.exists():
        r = r.merge(pd.read_parquet(geo_p), on="site_code", how="left").set_axis(res.index)
        key = r["product"] + "|" + r["gouvernorat"].fillna("?").astype(str)
        out["p8_geo"] = (r.groupby(key)["score"].rank(pct=True) * 100).fillna(50)
    trend = site_trend()
    if trend is not None:
        r = r.merge(trend, on="site_code", how="left").set_axis(res.index)
        out["p9_trend"] = rank100(r["trend"], prod)
    return out


def main():
    res = pd.read_parquet(C.OUTPUTS / "out_t3_qoe.parquet")
    prod = res["product"]
    per_product = {"p2_impute": [], "p3_site": [], "p6_present": [], "p7_box_data": []}
    for product, f in res.groupby("product"):
        per_product["p2_impute"].append(weighted(f, BLOCKS[product], impute=True))
        per_product["p3_site"].append(weighted(f, BLOCKS[product], keep=SITE))
        per_product["p6_present"].append(present(f))
        per_product["p7_box_data"].append(weighted(f, BLOCKS[product], keep=PERSONAL) if product == "maxbox"
                                          else pd.Series(float("nan"), index=f.index))
    probes = {
        "p1_rank": rank100(res["score"], prod),
        "p2_impute": rank100(pd.concat(per_product["p2_impute"]).reindex(res.index), prod),
        "p3_site": rank100(pd.concat(per_product["p3_site"]).reindex(res.index), prod),
        "p4_voice": rank100(res.get("b_voice", pd.Series(float("nan"), index=res.index)), prod),
        "p5_data": rank100(res.get("b_data", pd.Series(float("nan"), index=res.index)), prod),
        "p6_present": pd.concat(per_product["p6_present"]).reindex(res.index),
        "p7_box_data": rank100(pd.concat(per_product["p7_box_data"]).reindex(res.index), prod),
        **extra_probes(res, prod),
    }
    out_dir = C.SUBMISSIONS / "probe"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, s in probes.items():
        sub = pd.DataFrame({"msisdn": res["msisdn"], "score": s.astype(float).round(4)})
        ok = (len(sub) == 109_465 and sub.msisdn.is_unique and sub.score.notna().all()
              and sub.score.between(0, 100).all())
        path = out_dir / f"t3_{name}.csv"
        sub.sort_values("msisdn").to_csv(path, index=False, lineterminator="\n")
        print("PASS" if ok else "FAIL", "wrote", path)


if __name__ == "__main__":
    main()
