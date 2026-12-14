"""T3 · the QoE formula: counters from t3_aggregate.py -> one 0-100 score per customer.

No model, no fitting. Every parameter becomes a 0-100 sub-score with ONE rule:
    sub = 100 * (good + 0.5 * degraded) / n          (spec example)
smoothed for customers with few events (empirical Bayes):
    sub = (100 * (good + 0.5 * degraded) + k * prior) / (n + k)
    prior = the product's pooled average for that parameter, k = K_VOICE or K_DATA.
Sub-scores are averaged with the weights below, re-weighted over what exists for
that customer; blocks are averaged the same way. Then, optionally ("weakest link"):
    score = (1 - LAMBDA) * weighted_mean + LAMBDA * worst_block
A customer with no measurement at all gets the product median (documented neutral).

Usage (EC2, from ~/cx-pulse):  python src/t3_qoe_formula.py [lambda]     e.g. 0 or 0.4
Writes ~/cx-work/outputs/out_t3_qoe.parquet (msisdn, product, c_* sub-scores,
b_* block scores, score). Prints coverage and PASS/WARN only.
"""
import os
import sys

import pandas as pd

import t3_config as C
from t3_aggregate import KPI_SPECS

LAMBDA = float(sys.argv[1]) if len(sys.argv) > 1 else float(os.environ.get("T3_LAMBDA", "0"))
K_VOICE = 5        # customers make few calls: one failed call must not sink them
K_DATA = 10        # sessions are many; a stronger pull to the average for light users
OUTAGE_DAYS_ZERO = 10  # each day with a major/critical outage on the home site costs 10 points

# {block: (block weight, {component: weight})}. Weights sum to 100 inside each level.
MOBILE = {
    "voice": (30, {"call_setup": 35, "call_retention": 35, "call_setup_delay": 30}),
    "data": (40, {"latency": 15, "throughput": 25, "transport": 10, "web_success": 7.5,
                  "web_page": 7.5, "streaming": 20, "messaging": 5, "radio_gen": 10}),
    "site_radio": (15, {"site_voice": 30, "site_access": 25, "site_stability": 20, "site_speed": 25}),
    "site_outage": (15, {"outage": 100}),
}
# Maxbox (5G fixed-wireless box), spec split: availability 40 / stability 30 / throughput 30
MAXBOX = {
    "availability": (40, {"outage": 50, "site_access": 25, "web_success": 25}),
    "stability": (30, {"transport": 30, "streaming": 30, "site_stability": 20, "latency": 20}),
    "throughput": (30, {"throughput": 50, "site_speed": 30, "radio_gen": 20}),
}
STREAMING_PARTS = {"success": 20, "start": 20, "stalls": 40, "definition": 20}  # spec example


# --- helpers ----------------------------------------------------------------
def rate(good, n, k):
    """Smoothed share of good events (0-100); NaN when the customer has no event."""
    good, n = good.fillna(0).astype(float), n.fillna(0).astype(float)
    prior = 100 * good.sum() / n.sum() if n.sum() > 0 else 50.0
    return ((100 * good + k * prior) / (n + k)).where(n > 0)


def smooth(raw, n, k):
    """Smooth an already 0-100 value measured over n sessions."""
    n = n.fillna(0).astype(float)
    ok = raw.notna() & (n > 0)
    prior = (raw[ok] * n[ok]).sum() / n[ok].sum() if ok.any() else 50.0
    return ((n * raw + k * prior) / (n + k)).where(ok)


def wmean(parts):
    """Weighted mean over the parts that exist (re-weighting). parts: [(Series, w)]."""
    num = sum(s.fillna(0) * w for s, w in parts)
    den = sum(s.notna() * w for s, w in parts)
    return (num / den).where(den > 0)


def share(bad, n):
    """100 * (1 - bad/n), NaN when n == 0."""
    n = n.astype(float)
    return (100 * (1 - (bad / n).clip(upper=1))).where(n > 0)


def opt(name):
    p = C.OUT / name
    return pd.read_parquet(p) if p.exists() else None


# --- site sub-scores --------------------------------------------------------
def site_table(prefix="site_kpi"):
    """One row per site: site_voice / site_access / site_stability / site_speed / outage.
    prefix 'site_base' gives the same sub-scores for the spring baseline."""
    frames = [pd.read_parquet(p) for p in sorted(C.OUT.glob(f"{prefix}_*.parquet"))]
    inc = opt("site_incidents.parquet")
    if not frames and inc is None:
        return None
    site = frames[0] if frames else pd.DataFrame({"site_code": pd.Series(dtype=object)})
    for f in frames[1:]:
        site = site.merge(f, on="site_code", how="outer")
    groups = {}
    for name, _tech, _ex, _rx, _hib, _g, _b, grp in KPI_SPECS:
        if f"{name}_n" in site:
            n = site[f"{name}_n"].astype(float)
            groups.setdefault(grp, []).append(
                (100 * (site[f"{name}_good"] + 0.5 * site[f"{name}_deg"]) / n).where(n > 0))
    for grp, lst in groups.items():
        site[f"site_{grp}"] = pd.concat(lst, axis=1).mean(axis=1)   # equal weights, NaN skipped
    if inc is not None:
        site = site.merge(inc[["site_code", "outage_days"]], on="site_code", how="outer")
    keep = ["site_code"] + [c for c in ("site_voice", "site_access", "site_stability", "site_speed",
                                        "outage_days") if c in site]
    return site[keep]


# --- personal sub-scores ----------------------------------------------------
def voice_components(f):
    if "n_attempts" not in f:
        return
    f["call_setup"] = rate(f.n_attempts - f.n_setup_fail, f.n_attempts, K_VOICE)
    f["call_retention"] = rate(f.n_established - f.n_radio_drop, f.n_established, K_VOICE)
    f["call_setup_delay"] = rate(f.n_delay_good + 0.5 * f.n_delay_deg, f.n_delay, K_VOICE)


def data_components(f, product):
    if "n_sess" not in f:
        return
    f["latency"] = rate(f.n_rtt_good + 0.5 * f.n_rtt_deg, f.n_rtt, K_DATA)
    f["throughput"] = rate(f.n_thr_good + 0.5 * f.n_thr_deg, f.n_thr, K_DATA)
    f["transport"] = rate(f.n_retrans_good + 0.5 * f.n_retrans_deg + f.n_loss_good + 0.5 * f.n_loss_deg,
                          f.n_retrans + f.n_loss, K_DATA)
    f["web_success"] = smooth(100 * f.web_get_ok / f.web_get_req.where(f.web_get_req > 0), f.n_web, K_DATA)
    f["web_page"] = rate(f.n_page_good + 0.5 * f.n_page_deg, f.n_page, K_DATA)
    parts = {
        "success": (100 * f.n_st_ok / f.n_st_known.where(f.n_st_known > 0)),
        "start": (100 * (f.n_buf_good + 0.5 * f.n_buf_deg) / f.n_buf.where(f.n_buf > 0)),
        "stalls": share(f.n_stall_sess + f.n_st_disc, f.n_stall_known),
        "definition": share(f.st_lowdef_ms, f.st_dur_ms),
    }
    f["streaming"] = smooth(wmean([(parts[p], w) for p, w in STREAMING_PARTS.items()]), f.n_stream, K_DATA)
    f["messaging"] = rate(f.n_im_good + 0.5 * f.n_im_deg, f.n_im, K_DATA)
    gens = f.n_gen_5g + f.n_gen_4g + f.n_gen_3g + f.n_gen_2g
    if product == "maxbox":   # a 5G box: 5G good, 4G degraded, 3G/2G bad
        f["radio_gen"] = rate(f.n_gen_5g + 0.5 * f.n_gen_4g, gens, K_DATA)
    else:                     # a phone: 4G/5G good, 3G degraded, 2G bad
        f["radio_gen"] = rate(f.n_gen_5g + f.n_gen_4g + 0.5 * f.n_gen_3g, gens, K_DATA)


def score(f, blocks):
    b = {}
    for name, (_bw, comps) in blocks.items():
        parts = [(f[c], w) for c, w in comps.items() if c in f]
        b[name] = wmean(parts) if parts else pd.Series(float("nan"), index=f.index)
        f[f"b_{name}"] = b[name]
    mean = wmean([(b[name], bw) for name, (bw, _c) in blocks.items()])
    worst = pd.concat(b, axis=1).min(axis=1)
    s = (1 - LAMBDA) * mean + LAMBDA * worst
    f["measured"] = s.notna()
    f["score"] = s.fillna(s.median()).clip(0, 100)   # neutral = product median


def main():
    cust = pd.read_parquet(C.OUT / "customers.parquet")
    home = opt("home_site.parquet")
    site = site_table()
    voice = opt("voice.parquet")
    out = []
    for product, blocks in (("mobile", MOBILE), ("maxbox", MAXBOX)):
        f = cust[cust["product"] == product].copy()
        if home is not None:
            f = f.merge(home, on="msisdn", how="left")
            if site is not None:
                f = f.merge(site, on="site_code", how="left")
                if "outage_days" in f:
                    # Site found in the network data but no outage recorded -> 0 days.
                    # Home site unknown, or not found in the network data -> not measured.
                    known = f.site_code.isin(site.site_code)
                    days = f.outage_days.where(f.outage_days.notna() | ~known, 0)
                    f["outage"] = 100 * (1 - days / OUTAGE_DAYS_ZERO).clip(0, 1)
        if product == "mobile" and voice is not None:
            f = f.merge(voice, on="msisdn", how="left")
            voice_components(f)
        data = opt(f"data_{product}.parquet")
        if data is not None:
            f = f.merge(data, on="msisdn", how="left")
            data_components(f, product)
        score(f, blocks)
        comps = sorted({c for _bw, cs in blocks.values() for c in cs if c in f})
        print(f"{product}: {len(f)} customers, {f.measured.mean():.1%} scored from measurements")
        for c in comps:
            print(f"  coverage {c:<17} {f[c].notna().mean():6.1%}")
        out.append(f[["msisdn", "product"] + comps + [c for c in f if c.startswith("b_")] + ["measured", "score"]]
                   .rename(columns={c: f"c_{c}" for c in comps}))
    res = pd.concat(out, ignore_index=True)
    C.OUTPUTS.mkdir(parents=True, exist_ok=True)
    res.to_parquet(C.OUTPUTS / "out_t3_qoe.parquet", index=False)
    print(f"lambda={LAMBDA}  rows={len(res)}")
    print("check every customer scored:", "PASS" if res.score.notna().all() and len(res) == 109_465 else "FAIL")
    print("check score spread:         ", "PASS" if res.score.std() > 3 else "WARN scores nearly constant")


if __name__ == "__main__":
    main()
