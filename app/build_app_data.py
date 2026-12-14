"""T4 · CX Pulse app: build the small tables the web app reads -> ~/cx-work/app/*.parquet

Runs on the EC2 workspace only. Reads S3 in place (inventory, BSS, complaints, T2 files) and the
team's outputs in ~/cx-work/outputs (T1 churn risk, T2 next contact, T3 QoE) + T3 site aggregates.
Prints counts, coverage and the column names it picked; never data values.

Usage (from ~/cx-pulse):  python app/build_app_data.py
Writes: sites.parquet, governorates.parquet, customers.parquet, segments.parquet, typologies.parquet
"""
import sys
from pathlib import Path

import pandas as pd

for _src in (Path(__file__).resolve().parents[1] / "src", Path.home() / "cx-pulse" / "src", Path.home() / "t3" / "src"):
    if (_src / "t3_config.py").exists():   # the T3 code (config, aggregates, formula) is reused
        sys.path.insert(0, str(_src))
        break
import t3_config as C  # noqa: E402
from t3_aggregate import KPI_SPECS, _month_key, _num  # noqa: E402
from t3_qoe_formula import site_table  # noqa: E402

APP = C.WORK / "app"
T1_OUT = C.OUTPUTS / "out_t1_churn.parquet"
T2_OUT = C.OUTPUTS / "out_t2_next_contact.parquet"
T3_OUT = C.OUTPUTS / "out_t3_qoe.parquet"
T2_DIR = f"{C.BUCKET}/competition/t2_typology"
CONTACT_FROM, CONTACT_TO = "2026-10-01", "2026-12-01"   # contacts of the last 2 months
HIGH_RISK_PCT = 90     # top 10 % churn risk = "high risk"
LOW_QOE = 40           # v3 QoE below 40 = "poor experience"
GROUPS = ["site_voice", "site_access", "site_stability", "site_speed"]


def ok(flag, label, hint=""):
    print(f"check {label:<34}", "PASS" if flag else f"WARN {hint}", flush=True)


def pick(cols, exact, pattern=None):
    return C.pick(list(cols), exact, pattern)


# --- inputs -------------------------------------------------------------------------
def inventory(con):
    cols = C.columns(con, C.INV_SITES)
    site = pick(cols, ["site_code", "code_site", "site"], r"site")
    lat = pick(cols, ["latitude", "lat"], r"^lat")
    lon = pick(cols, ["longitude", "lon", "lng"], r"^lon|lng")
    gov = pick(cols, ["gouvernorat", "governorate"], r"gouv")
    ville = pick(cols, ["ville", "city", "town"], r"ville")
    print(f"inventory columns used: site={site} lat={lat} lon={lon} gov={gov} ville={ville}")
    v = f'trim("{ville}")' if ville else "NULL"
    inv = con.execute(f"""
        SELECT left(trim("{site}"), 8) AS site_code, avg({_num(f'"{lat}"')}) AS lat, avg({_num(f'"{lon}"')}) AS lon,
               any_value(trim("{gov}")) AS gouvernorat, any_value({v}) AS ville
        FROM {C.csv(C.INV_SITES)} GROUP BY 1""").df()
    ok(len(inv) > 100 and inv.lat.notna().mean() > 0.9, "inventory sites with coordinates", "lat/lon columns differ")
    return inv


def bss_last(con):
    """Latest BSS month per customer (mobile + maxbox): home site, governorate, offer, tenure."""
    rows = []
    for path, prod in ((C.BSS_MOBILE, "mobile"), (C.BSS_MAXBOX, "maxbox")):
        cols = C.columns(con, path)
        get = {k: pick(cols, ex, rx) for k, ex, rx in (
            ("site", ["site"], None), ("localisation", ["localisation"], None),
            ("offer_name", ["offer_name"], None), ("type_offre", ["type_offre"], None),
            ("life_time", ["life_time"], None), ("status", ["contract_status"], None))}
        sel = ", ".join(f'{k} := trim("{c}")' if c else f"{k} := NULL::VARCHAR" for k, c in get.items())
        rows.append(con.execute(f"""
            SELECT msisdn, '{prod}' AS product_bss, arg_max(struct_pack({sel}), {_month_key()}) AS s
            FROM {C.csv(path)} WHERE {_month_key()} IS NOT NULL GROUP BY msisdn""").df())
    b = pd.concat(rows, ignore_index=True)
    b = pd.concat([b.drop(columns="s"), pd.json_normalize(b.s)], axis=1)
    b["site_code"] = b.pop("site").str[:8]
    b["life_time"] = pd.to_numeric(b.life_time, errors="coerce")
    b = b.drop_duplicates("msisdn", keep="last")
    print(f"bss: {len(b)} customers (latest month)")
    return b


def contacts(con):
    """Contacts (complaints) of the last two months: per customer count, last typology, family."""
    out = []
    for path in (C.RECLA_MOBILE, C.RECLA_MAXBOX):
        cols = C.columns(con, path)
        d = pick(cols, ["creation_date", "date_creation", "date"], r"date")
        t = pick(cols, ["typologie", "typology"], r"typo")
        f = pick(cols, ["type_reclamation"], r"type_rec")
        dd = f'TRY_CAST(left(CAST("{d}" AS VARCHAR), 10) AS DATE)'
        dfr = f"coalesce({dd}, TRY_STRPTIME(left(CAST(\"{d}\" AS VARCHAR), 10), '%d/%m/%Y')::DATE)"
        out.append(con.execute(f"""
            SELECT msisdn, {dfr} AS day, {f'trim("{t}")' if t else 'NULL'} AS typologie,
                   {f'trim("{f}")' if f else 'NULL'} AS famille
            FROM {C.csv(path)}""").df())
    c = pd.concat(out, ignore_index=True)
    c["day"] = pd.to_datetime(c.day, errors="coerce")
    c = c[(c.day >= pd.Timestamp(CONTACT_FROM)) & (c.day < pd.Timestamp(CONTACT_TO))].copy()
    c["code"] = c.typologie.str.split("-").str[0].str.strip()
    c["family"] = c.code.str[:3].where(c.code.str[:3].isin(["RET", "REC", "RES"]))
    print(f"contacts Oct-Nov: {len(c)} contacts, {c.msisdn.nunique()} customers, typology known {c.code.notna().mean():.0%}")
    return c


def typologies(con):
    try:
        t = con.execute(f"SELECT * FROM {C.csv(f'{T2_DIR}/typologies.csv')}").df()
    except Exception as e:  # noqa: BLE001
        print("WARN typologies.csv:", (str(e).splitlines() or [""])[0][:150])
        return pd.DataFrame(columns=["code", "label"])
    full = None
    for col in t.columns:
        if t[col].astype(str).str.match(r"^[A-Z]{3}\d+\s*-").mean() > 0.5:
            full = t[col].astype(str)
    if full is not None:
        lab = pd.DataFrame({"code": full.str.split("-").str[0].str.strip(),
                            "label": full.str.split("-", n=1).str[1].str.strip()})
    else:
        lab = pd.DataFrame({"code": t.iloc[:, 0].astype(str).str.strip(),
                            "label": t.iloc[:, 1].astype(str).str.strip() if t.shape[1] > 1 else ""})
    lab = lab.drop_duplicates("code")
    print(f"typologies: {len(lab)} codes (columns {list(t.columns)})")
    return lab


def t1_risk():
    if not T1_OUT.exists():
        print("WARN out_t1_churn.parquet not found: churn risk not available")
        return None
    t = pd.read_parquet(T1_OUT)
    key = pick(t.columns, ["msisdn"], r"msisdn")
    num = [c for c in t.columns if c != key and pd.api.types.is_numeric_dtype(t[c])]
    score = pick(num, ["score", "churn_score", "proba", "churn_proba", "risk", "pred", "prediction"],
                 r"score|prob|risk|pred") or (num[0] if num else None)
    print(f"T1 columns: {list(t.columns)} -> key={key} risk={score}")
    if not key or not score:
        print("WARN T1: no msisdn or score column")
        return None
    r = t[[key, score]].rename(columns={key: "msisdn", score: "churn_risk"}).dropna()
    r = r.groupby("msisdn", as_index=False).churn_risk.max()
    r["risk_pct"] = (r.churn_risk.rank(pct=True) * 100).round(1)
    ok(len(r) > 1000, f"T1 risk for {len(r)} customers")
    return r


def t2_next(con, labels):
    if not T2_OUT.exists():
        print("WARN out_t2_next_contact.parquet not found: next-contact reason not available")
        return None
    t = pd.read_parquet(T2_OUT)
    cols = list(t.columns)
    msisdn = pick(cols, ["msisdn"], r"msisdn")
    contact = pick(cols, ["contact_id"], r"contact")
    typo = pick(cols, ["typologie", "typology", "pred_typologie", "predicted_typologie", "prediction", "label"],
                r"typo|pred|label")
    prob = pick([c for c in cols if pd.api.types.is_numeric_dtype(t[c])],
                ["proba", "prob", "probability", "confidence", "score"], r"prob|conf|score")
    date = pick(cols, ["creation_date", "date"], r"date")
    print(f"T2 columns: {cols} -> msisdn={msisdn} contact={contact} typology={typo} prob={prob}")
    if not typo or not (msisdn or contact):
        print("WARN T2: no typology or key column")
        return None
    if not msisdn:   # predictions per contact -> attach the customer from the T2 contact files
        ids = con.execute(f"""SELECT contact_id, msisdn, creation_date FROM {C.csv(f'{T2_DIR}/test.csv')}
                              UNION ALL
                              SELECT contact_id, msisdn, creation_date FROM {C.csv(f'{T2_DIR}/train.csv')}""").df()
        t = t.merge(ids, left_on=contact, right_on="contact_id", how="left")
        msisdn, date = "msisdn", date or "creation_date"
    t = t.sort_values(date) if date and date in t else t
    t = t.dropna(subset=[msisdn]).drop_duplicates(msisdn, keep="last")
    out = pd.DataFrame({"msisdn": t[msisdn].values,
                        "t2_code": t[typo].astype(str).str.split("-").str[0].str.strip().values,
                        "t2_prob": t[prob].astype(float).values if prob else float("nan")})
    out = out.merge(labels.rename(columns={"code": "t2_code", "label": "t2_label"}), on="t2_code", how="left")
    ok(len(out) > 100, f"T2 next reason for {len(out)} customers")
    return out


def site_radio():
    """Radio group sub-scores (Oct-Nov) and their change vs spring, per site (T3 aggregates)."""
    now = site_table("site_kpi")
    if now is None:
        return pd.DataFrame(columns=["site_code"])
    now = now.copy()
    have = [g for g in GROUPS if g in now]
    now["radio_now"] = now[have].mean(axis=1)
    rows = []
    for tech in ("2g", "3g", "4g", "5g"):
        a, b = C.OUT / f"site_kpi_{tech}.parquet", C.OUT / f"site_base_{tech}.parquet"
        if not (a.exists() and b.exists()):
            continue
        m = pd.read_parquet(a).merge(pd.read_parquet(b), on="site_code", suffixes=("", "_b"))
        for name, tch, *_r, grp in KPI_SPECS:
            if tch == tech and f"{name}_n" in m and f"{name}_n_b" in m:
                n, nb = m[f"{name}_n"].astype(float), m[f"{name}_n_b"].astype(float)
                d = (100 * (m[f"{name}_good"] + 0.5 * m[f"{name}_deg"]) / n
                     - 100 * (m[f"{name}_good_b"] + 0.5 * m[f"{name}_deg_b"]) / nb).where((n >= 7) & (nb >= 7))
                rows.append(pd.DataFrame({"site_code": m.site_code, "grp": grp, "d": d}))
    if rows:
        ch = pd.concat(rows).dropna().groupby(["site_code", "grp"]).d.mean().groupby("site_code").mean()
        now = now.merge(ch.rename("radio_change").reset_index(), on="site_code", how="left")
    inc = C.OUT / "site_incidents.parquet"
    if inc.exists():
        i = pd.read_parquet(inc)
        now = now.drop(columns=[c for c in ("outage_days",) if c in now]).merge(
            i[[c for c in ("site_code", "outage_days", "n_incidents", "minutes_down") if c in i]],
            on="site_code", how="left")
    return now


# --- build ----------------------------------------------------------------------------
def main():
    APP.mkdir(parents=True, exist_ok=True)
    con = C.connect()
    inv = inventory(con)
    bss = bss_last(con)
    con_c = contacts(con)
    labels = typologies(con)
    t1 = t1_risk()
    t2 = t2_next(con, labels)
    t3 = pd.read_parquet(T3_OUT) if T3_OUT.exists() else None
    if t3 is None:
        print("WARN out_t3_qoe.parquet not found")

    # customers: T3 universe + T1 + T2 customers, enriched with BSS
    ids = [pd.DataFrame({"msisdn": d.msisdn}) for d in (t3, t1, t2) if d is not None]
    cust = pd.concat(ids).drop_duplicates("msisdn")
    cust = cust.merge(bss, on="msisdn", how="left")
    if t3 is not None:
        keep = ["msisdn", "product", "score", "score_raw"] + [c for c in t3 if c.startswith(("r_", "c_"))]
        cust = cust.merge(t3[[c for c in keep if c in t3]].rename(columns={"score": "qoe", "score_raw": "qoe_raw"}),
                          on="msisdn", how="left")
    else:
        cust["product"], cust["qoe"], cust["qoe_raw"] = None, float("nan"), float("nan")
    cust["product"] = cust["product"].fillna(cust.product_bss)
    home = C.OUT / "home_site.parquet"
    if home.exists():   # T3 home site (same rule) where BSS has none
        h = pd.read_parquet(home).rename(columns={"site_code": "site_t3"})
        cust = cust.merge(h, on="msisdn", how="left")
        cust["site_code"] = cust.site_code.fillna(cust.pop("site_t3"))
    cust = cust.merge(inv[["site_code", "gouvernorat", "ville"]], on="site_code", how="left")
    cust["gouvernorat"] = cust.gouvernorat.fillna(cust.localisation)
    for d in (t1, t2):
        if d is not None:
            cust = cust.merge(d, on="msisdn", how="left")
    for c in ("churn_risk", "risk_pct", "t2_code", "t2_label", "t2_prob"):
        if c not in cust:
            cust[c] = float("nan") if c != "t2_code" and c != "t2_label" else None
    per = con_c.sort_values("day").groupby("msisdn").agg(
        contacts_2m=("day", "size"), last_contact=("day", "max"), last_code=("code", "last"))
    cust = cust.merge(per.reset_index(), on="msisdn", how="left")
    cust["contacts_2m"] = cust.contacts_2m.fillna(0).astype(int)
    q = cust.qoe.fillna(50)
    cust["call_priority"] = (cust.risk_pct * (100 - q) / 100).round(1)
    cust["qoe_band"] = pd.cut(cust.qoe, [-0.1, LOW_QOE, 60, 100.1], labels=["poor", "normal", "good"]).astype(str)
    cust.loc[cust.qoe.isna(), "qoe_band"] = "unknown"
    cust["high_risk"] = cust.risk_pct >= HIGH_RISK_PCT
    cust["poor_qoe"] = cust.qoe < LOW_QOE

    # sites
    radio = site_radio()
    g = cust.dropna(subset=["site_code"]).groupby("site_code")
    con_site = con_c.merge(cust[["msisdn", "site_code"]], on="msisdn", how="inner")
    fam = pd.DataFrame(index=pd.Index(con_site.site_code.unique(), name="site_code"))
    if con_site.family.notna().any():
        fam = fam.join(con_site.dropna(subset=["family"]).groupby(["site_code", "family"]).size().unstack())
    fam = fam.reindex(columns=["RET", "REC", "RES"]).fillna(0).add_prefix("contacts_")
    fam["contacts_all"] = con_site.groupby("site_code").size()
    top_code = con_site.dropna(subset=["code"]).groupby("site_code").code.agg(lambda s: s.value_counts().index[0])
    top_t2 = cust.dropna(subset=["t2_code"]).groupby("site_code").t2_code.agg(lambda s: s.value_counts().index[0])
    site = inv.merge(pd.DataFrame({
        "customers": g.size(),
        "mobile": g["product"].apply(lambda s: (s == "mobile").sum()),
        "maxbox": g["product"].apply(lambda s: (s == "maxbox").sum()),
        "risk_mean": g.risk_pct.mean(),
        "high_risk": g.high_risk.sum(),
        "qoe_mean": g.qoe.mean(),
        "qoe_raw_mean": g.qoe_raw.mean(),
        "poor_qoe": g.poor_qoe.sum(),
    }).reset_index(), on="site_code", how="left")
    site = site.merge(radio, on="site_code", how="left").merge(fam.reset_index(), on="site_code", how="left")
    site = site.merge(top_code.rename("top_contact").reset_index(), on="site_code", how="left")
    site = site.merge(top_t2.rename("top_next_reason").reset_index(), on="site_code", how="left")
    for c in ("customers", "mobile", "maxbox", "high_risk", "poor_qoe", "contacts_RET", "contacts_REC",
              "contacts_RES", "contacts_all", "outage_days", "n_incidents"):
        if c not in site:
            site[c] = 0
        site[c] = site[c].fillna(0)
    at_risk = cust[(cust.risk_pct >= 80) | (cust.qoe < LOW_QOE)].groupby("site_code").size()
    site = site.merge(at_risk.rename("at_risk").reset_index(), on="site_code", how="left")
    site["at_risk"] = site.at_risk.fillna(0)
    zero = pd.Series(0.0, index=site.index)
    rch = site["radio_change"].astype(float) if "radio_change" in site else zero
    rnow = site["radio_now"].astype(float) if "radio_now" in site else zero + 100
    # network issue = outage days / 10 + points of radio quality lost since spring / 10 + share of bad radio
    issue = site.outage_days / 10 + (-rch).clip(lower=0).fillna(0) / 10 + (100 - rnow).fillna(0) / 100
    site["network_issue"] = issue.round(2)
    site["fix_priority"] = (site.at_risk * site.network_issue).round(1)
    site = site[site.customers > 0].copy() if (site.customers > 0).any() else site

    # governorates
    w = site.dropna(subset=["gouvernorat"])
    gov = w.groupby("gouvernorat").agg(
        lat=("lat", "mean"), lon=("lon", "mean"), sites=("site_code", "size"), customers=("customers", "sum"),
        high_risk=("high_risk", "sum"), poor_qoe=("poor_qoe", "sum"), outage_days=("outage_days", "sum"),
        sites_with_outage=("outage_days", lambda s: (s > 0).sum()), contacts_RET=("contacts_RET", "sum"),
        contacts_REC=("contacts_REC", "sum"), contacts_RES=("contacts_RES", "sum"),
        fix_priority=("fix_priority", "sum")).reset_index()
    cg = cust.groupby("gouvernorat").agg(risk_mean=("risk_pct", "mean"), qoe_mean=("qoe", "mean"),
                                         qoe_raw_mean=("qoe_raw", "mean"))
    gov = gov.merge(cg.reset_index(), on="gouvernorat", how="left")
    if "radio_change" in site:
        gov = gov.merge(w.groupby("gouvernorat").radio_change.mean().reset_index(), on="gouvernorat", how="left")

    # segments: product x governorate x QoE band
    seg = cust.dropna(subset=["gouvernorat"]).groupby(["product", "gouvernorat", "qoe_band"]).agg(
        customers=("msisdn", "size"), risk_mean=("risk_pct", "mean"), high_risk=("high_risk", "sum"),
        qoe_mean=("qoe", "mean"), contacts_2m=("contacts_2m", "sum"),
        top_next_reason=("t2_code", lambda s: s.value_counts().index[0] if s.notna().any() else None)).reset_index()
    seg = seg[seg.customers >= 30]

    keep_c = ["msisdn", "product", "site_code", "gouvernorat", "ville", "offer_name", "type_offre", "life_time",
              "status", "churn_risk", "risk_pct", "high_risk", "t2_code", "t2_label", "t2_prob", "qoe", "qoe_raw",
              "qoe_band", "poor_qoe", "call_priority", "contacts_2m", "last_contact", "last_code"] + \
             [c for c in cust if c.startswith(("r_", "c_"))]
    cust[[c for c in keep_c if c in cust]].to_parquet(APP / "customers.parquet", index=False)
    site.to_parquet(APP / "sites.parquet", index=False)
    gov.to_parquet(APP / "governorates.parquet", index=False)
    seg.to_parquet(APP / "segments.parquet", index=False)
    labels.to_parquet(APP / "typologies.parquet", index=False)
    print(f"customers.parquet: {len(cust)} rows | sites.parquet: {len(site)} | governorates: {len(gov)} | "
          f"segments: {len(seg)}")
    ok(cust.site_code.notna().mean() > 0.8, "customers with a home site", "BSS site missing")
    ok(cust.gouvernorat.notna().mean() > 0.8, "customers with a governorate", "inventory join failed")
    ok(site.lat.notna().mean() > 0.9, "sites with coordinates")
    ok(cust.risk_pct.notna().any(), "churn risk present (T1)")
    ok(cust.t2_code.notna().any(), "next-contact reason present (T2)")
    ok(cust.qoe.notna().sum() >= 109_000, "QoE present (T3)")
    print("DONE: now  streamlit run app/app.py --server.address 127.0.0.1 --server.port 8501")


if __name__ == "__main__":
    main()
