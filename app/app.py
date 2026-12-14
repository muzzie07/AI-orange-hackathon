"""CX Pulse · one app for Orange Tunisie's care, network and marketing teams.

Brings together T1 (churn risk), T2 (reason of the next contact) and T3 (QoE score) on a map,
a customer view and three action lists. Reads only the small tables built on the EC2 by
app/build_app_data.py (~/cx-work/app/*.parquet). Shows tokens only; no export, no download.

Run (EC2, from ~/cx-pulse):  streamlit run app/app.py --server.address 127.0.0.1 --server.port 8501
then open http://localhost:8501 on the laptop (VS Code forwards the port through SSH).
"""
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pydeck as pdk
import streamlit as st

APP = Path(os.environ.get("CX_WORK", Path.home() / "cx-work")).expanduser() / "app"
ORANGE = "#FF7900"
HIGH_RISK_PCT, LOW_QOE = 90, 40
PARAM = {   # T3 parameters in plain words
    "call_setup": "Calls that connect", "call_retention": "Calls that don't drop",
    "call_setup_delay": "Call set-up time", "latency": "Latency (ping)",
    "throughput": "Download speed vs peers", "transport": "Packet loss / retransmissions",
    "web_success": "Web pages that load", "web_page": "Web page speed", "streaming": "Video streaming",
    "messaging": "Messaging delay", "radio_gen": "Time on 4G/5G", "site_voice": "Home site: voice KPIs",
    "site_access": "Home site: access KPIs", "site_stability": "Home site: stability KPIs",
    "site_speed": "Home site: speed KPIs", "outage": "Home site outages",
}
PARTS = {"r_personal": "Own vs neighbours", "r_trend": "Site vs spring", "r_outage": "Outages vs region"}

st.set_page_config(page_title="CX Pulse · Orange Tunisie", page_icon="📶", layout="wide")
st.markdown(f"""<style>
  .block-container {{padding-top: 2.6rem;}}
  h1, h2, h3 {{letter-spacing: -0.01em;}}
  [data-testid="stMetricValue"] {{font-size: 1.6rem;}}
  .brand {{background:#000; color:#fff; padding:14px 20px; border-left:8px solid {ORANGE}; margin-bottom:12px;}}
  .brand b {{color:{ORANGE};}}
  .card {{border:1px solid #e6e6e6; border-top:4px solid {ORANGE}; padding:12px 14px; border-radius:4px;}}
  .muted {{color:#666; font-size:0.85rem;}}
  /* no export: hide the table toolbar (download CSV / fullscreen) */
  [data-testid="stElementToolbar"] {{display: none !important;}}
</style>""", unsafe_allow_html=True)


@st.cache_data
def load(name):
    p = APP / f"{name}.parquet"
    return pd.read_parquet(p) if p.exists() else pd.DataFrame()


NICE = {"msisdn": "Customer", "product": "Product", "site_code": "Site", "gouvernorat": "Governorate",
        "ville": "Town", "customers": "Customers", "risk_mean": "Churn risk pct", "risk_pct": "Churn risk pct",
        "qoe_mean": "QoE", "qoe": "QoE", "outage_days": "Outage days", "call_priority": "Call priority",
        "next_reason": "Likely next contact (T2)", "weakest": "Weakest parameter (T3)", "contacts_2m": "Contacts Oct–Nov",
        "at_risk": "Customers at risk", "radio_now": "Radio quality", "radio_change": "Radio vs spring (pts)",
        "contacts_RET": "Technical complaints", "network_issue": "Network issue", "fix_priority": "Fix priority",
        "qoe_band": "Experience", "high_risk": "Top-10 % risk", "qoe_raw_mean": "Raw quality",
        "n_incidents": "Incidents", "sites": "Sites"}
PROG = {"Churn risk pct": st.column_config.ProgressColumn("Churn risk pct", min_value=0, max_value=100, format="%.0f"),
        "QoE": st.column_config.ProgressColumn("QoE", min_value=0, max_value=100, format="%.0f")}


def table(df, height=None):
    """Read-only table with plain-English headers (no download button)."""
    d = df.round(1).rename(columns=NICE)
    d = d.loc[:, ~d.columns.duplicated()]
    kw = {"height": height} if height else {}
    st.dataframe(d, hide_index=True, use_container_width=True, column_config=PROG, **kw)


cust, sites, govs, segs, typo = (load(n) for n in ("customers", "sites", "governorates", "segments", "typologies"))
if cust.empty:
    st.error("No app data yet. On the EC2 run:  python app/build_app_data.py")
    st.stop()
LABEL = dict(zip(typo.get("code", []), typo.get("label", [])))


def val(x):
    """None for missing values (NaN, None, empty) so the UI shows a dash, never 'nan'."""
    return None if x is None or (isinstance(x, float) and np.isnan(x)) or x == "" else x


def reason(code):
    if val(code) is None:
        return "—"
    return f"{code} · {LABEL.get(code, '')}".strip(" ·")


def fmt(x, d=0, suffix=""):
    return "—" if val(x) is None else f"{x:,.{d}f}{suffix}"


# --- sidebar filters ---------------------------------------------------------------
st.sidebar.markdown(f"### <span style='color:{ORANGE}'>CX Pulse</span> filters", unsafe_allow_html=True)
product = st.sidebar.radio("Product", ["All", "Mobile", "Maxbox"], horizontal=True)
gov_list = sorted(cust.gouvernorat.dropna().unique())
gov_sel = st.sidebar.multiselect("Governorates", gov_list, placeholder="All governorates")
f = cust
if product != "All":
    f = f[f["product"] == product.lower()]
if gov_sel:
    f = f[f.gouvernorat.isin(gov_sel)]
st.sidebar.caption(f"{len(f):,} customers in view")
st.sidebar.markdown("---")
st.sidebar.caption("Tokens only (MSI_…, Zxx_####). Data stays on the team's EC2 workspace.")

# --- header ------------------------------------------------------------------------------
st.markdown("<div class='brand'><span style='font-size:1.5rem;font-weight:700'>CX <b>Pulse</b></span>"
            " &nbsp;·&nbsp; churn risk (T1) · next contact (T2) · experience (T3), on one screen</div>",
            unsafe_allow_html=True)
k = st.columns(5)
k[0].metric("Customers in view", f"{len(f):,}")
k[1].metric("High churn risk (top 10 %)", f"{int(f.high_risk.sum()):,}")
k[2].metric("Poor experience (QoE < 40)", f"{int(f.poor_qoe.sum()):,}")
k[3].metric("Both at once", f"{int((f.high_risk & f.poor_qoe).sum()):,}")
s_view = sites if not gov_sel else sites[sites.gouvernorat.isin(gov_sel)]
k[4].metric("Sites with a major outage (Oct–Nov)", f"{int((s_view.outage_days > 0).sum()):,}")

tab_map, tab_cust, tab_act, tab_method = st.tabs(
    ["🗺️  Map", "👤  Customer view", "🎯  Actions", "📐  Method"])


# --- helpers for the map -------------------------------------------------------------------
def site_metrics(fc):
    """Customer metrics per site for the filtered customers + network metrics of the site."""
    g = fc.dropna(subset=["site_code"]).groupby("site_code").agg(
        customers=("msisdn", "size"), risk_mean=("risk_pct", "mean"), high_risk=("high_risk", "sum"),
        qoe_mean=("qoe", "mean"), qoe_raw_mean=("qoe_raw", "mean"), poor_qoe=("poor_qoe", "sum"))
    net = [c for c in ("site_code", "lat", "lon", "gouvernorat", "ville", "radio_now", "radio_change", "outage_days",
                       "n_incidents", "contacts_RET", "contacts_REC", "contacts_RES", "contacts_all", "top_contact",
                       "top_next_reason", "fix_priority", "at_risk", "network_issue") if c in sites]
    return sites[net].merge(g.reset_index(), on="site_code", how="inner")


def gov_metrics(sm):
    agg = {"lat": "mean", "lon": "mean", "customers": "sum", "high_risk": "sum", "poor_qoe": "sum",
           "outage_days": "sum", "contacts_RET": "sum", "fix_priority": "sum", "site_code": "size"}
    g = sm.groupby("gouvernorat").agg({k: v for k, v in agg.items() if k in sm}).rename(columns={"site_code": "sites"})
    w = sm.assign(rw=sm.risk_mean * sm.customers, qw=sm.qoe_mean * sm.customers, nw=sm.qoe_raw_mean * sm.customers)
    tot = w.groupby("gouvernorat")[["rw", "qw", "nw"]].sum().div(g.customers, axis=0)
    g["risk_mean"], g["qoe_mean"], g["qoe_raw_mean"] = tot.rw, tot.qw, tot.nw
    if "radio_change" in sm:
        g["radio_change"] = sm.groupby("gouvernorat").radio_change.mean()
    return g.reset_index().assign(site_code=lambda d: d.gouvernorat, ville="")


METRICS = {   # label: (column, worse when high?, decimals, suffix)
    "Churn risk (T1, percentile)": ("risk_mean", True, 0, ""),
    "Experience vs normal (T3 QoE)": ("qoe_mean", False, 0, "/100"),
    "Raw network quality": ("qoe_raw_mean", False, 0, "/100"),
    "Radio quality change vs spring": ("radio_change", False, 1, " pts"),
    "Outage days, Oct–Nov": ("outage_days", True, 0, " d"),
    "Technical complaints, Oct–Nov": ("contacts_RET", True, 0, ""),
    "Fix priority (actions)": ("fix_priority", True, 1, ""),
}


def colour(v, worse_high):
    """Green (good) -> yellow -> red (bad), scaled on the 5th-95th percentile."""
    x = v.astype(float)
    lo, hi = np.nanpercentile(x, 5), np.nanpercentile(x, 95)
    t = ((x - lo) / (hi - lo if hi > lo else 1)).clip(0, 1)
    t = t if worse_high else 1 - t
    r = np.where(t < 0.5, 40 + t * 2 * 215, 255)
    gch = np.where(t < 0.5, 170 + t * 2 * 34, 204 - (t - 0.5) * 2 * 174)
    b = np.where(t < 0.5, 90 - t * 2 * 90, 0)
    rgba = np.stack([r, gch, b, np.full(len(x), 190)], axis=1).astype(int)
    rgba[np.isnan(x)] = [170, 170, 170, 120]
    return rgba.tolist()


with tab_map:
    c1, c2 = st.columns([1, 3])
    with c1:
        metric = st.radio("Colour by", list(METRICS), index=1)
        level = st.radio("Level", ["Sites", "Governorates"], horizontal=True)
        col, worse_high, dec, suf = METRICS[metric]
        st.markdown("<span class='muted'>Bubble size = customers · colour: green good → red bad "
                    "(5th–95th percentile). Hover a bubble for its numbers.</span>", unsafe_allow_html=True)
    sm = site_metrics(f)
    data = gov_metrics(sm) if level == "Governorates" else sm
    if col not in data:
        data[col] = np.nan
    data = data.dropna(subset=["lat", "lon"]).copy()
    data["color"] = colour(data[col], worse_high)
    data["radius"] = (3500 + 260 * np.sqrt(data.customers)) if level == "Governorates" else (250 + 90 * np.sqrt(data.customers))
    data["metric_txt"] = data[col].map(lambda v: fmt(v, dec, suf))
    data["risk_txt"] = data.risk_mean.map(lambda v: fmt(v, 0))
    data["qoe_txt"] = data.qoe_mean.map(lambda v: fmt(v, 0))
    data["out_txt"] = data.outage_days.map(lambda v: fmt(v, 0))
    data["cust_txt"] = data.customers.map(lambda v: fmt(v, 0))
    layer = pdk.Layer("ScatterplotLayer", data=data, get_position="[lon, lat]", get_fill_color="color",
                      get_radius="radius", radius_min_pixels=3, radius_max_pixels=60, pickable=True, stroked=True, get_line_color=[255, 255, 255],
                      line_width_min_pixels=0.5)
    tip = {"html": "<b>{site_code}</b> {ville}<br/>" + metric + ": <b>{metric_txt}</b><br/>Customers: {cust_txt}"
                   "<br/>Churn risk pct: {risk_txt} · QoE: {qoe_txt}<br/>Outage days: {out_txt}",
           "style": {"backgroundColor": "#111", "color": "white", "fontSize": "12px"}}
    with c2:
        st.pydeck_chart(pdk.Deck(layers=[layer], tooltip=tip, map_provider="carto", map_style="light",
                                 initial_view_state=pdk.ViewState(latitude=34.4, longitude=9.6, zoom=5.7)),
                        height=560)
    worst = data.sort_values(col, ascending=not worse_high).head(15)
    st.markdown(f"**Worst {level.lower()} for “{metric}”**")
    show = ["site_code", "gouvernorat", "ville", "customers", col, "risk_mean", "qoe_mean", "outage_days"]
    table(worst[[c for c in dict.fromkeys(show) if c in worst]])


# --- customer view ------------------------------------------------------------------------
def action_for(r):
    risk, qoe = r.get("risk_pct"), r.get("qoe")
    hi = pd.notna(risk) and risk >= 80
    poor = pd.notna(qoe) and qoe < LOW_QOE
    why = f"churn risk higher than {fmt(risk)} % of customers, experience {fmt(qoe)}/100"
    if hi and poor:
        nxt = val(r.get("t2_code")) or val(r.get("last_code"))
        brief = f" and brief the agent on “{reason(nxt)}”" if nxt else ""
        return "error", f"Call now — fix first, then retain: {why}. Open a network ticket for site {r.get('site_code')}{brief}."
    if hi:
        return "warning", f"Retention offer — {why}: the risk is not explained by the network, so lead with the offer."
    if poor:
        return "info", f"Proactive care — {why}: fix the experience before it turns into churn."
    return "success", f"No action needed — {why}."


with tab_cust:
    full = f[f.t2_code.notna() & f.risk_pct.notna() & f.qoe.notna()]
    top = (full if len(full) else f).sort_values("call_priority", ascending=False).head(25).msisdn.tolist()
    a, b = st.columns([2, 2])
    with a:
        token = st.text_input("Customer token", value=st.session_state.get("token", top[0] if top else ""),
                              placeholder="MSI_…").strip()
    with b:
        pick = st.selectbox("…or pick a high-priority customer (full T1 + T2 + T3 profile)", ["—"] + top)
        if pick != "—":
            token = pick
    row = cust[cust.msisdn == token]
    if row.empty:
        st.info("Type a customer token (MSI_…) or pick one from the call list.")
    else:
        r = row.iloc[0].to_dict()
        st.markdown(f"#### {r['msisdn']}  <span class='muted'>· {str(r.get('product') or '').title()} · "
                    f"{val(r.get('gouvernorat')) or '—'} · home site {val(r.get('site_code')) or '—'} · offer "
                    f"{val(r.get('type_offre')) or '—'} · tenure {fmt(r.get('life_time'))}</span>", unsafe_allow_html=True)
        m = st.columns(3)
        m[0].metric("Churn risk (T1)", f"top {fmt(100 - r['risk_pct'], 0)} %" if pd.notna(r.get("risk_pct")) else "—",
                    help="Percentile of the T1 model score among scored customers")
        t2 = val(r.get("t2_code"))
        m[1].metric("Likely reason of next contact (T2)", t2 or "—",
                    help="T2 model prediction for the customer's next contact")
        m[1].caption(f"{LABEL.get(t2, '')}  (model probability {fmt(r.get('t2_prob'), 2)})" if t2 else
                     f"No T2 prediction for this customer · last contact: {reason(r.get('last_code'))}")
        m[2].metric("Experience score (T3)", f"{fmt(r.get('qoe'))}/100",
                    delta=f"{fmt(r.get('qoe') - 50, 0)} vs normal" if pd.notna(r.get("qoe")) else None)
        kind, text = action_for(r)
        getattr(st, kind)(text)
        l, rr = st.columns(2)
        with l:
            st.markdown("**What drives the experience score** <span class='muted'>(points vs what is normal for "
                        "this customer's place; negative = worse)</span>", unsafe_allow_html=True)
            parts = pd.DataFrame({"part": [PARTS[p] for p in PARTS if p in r],
                                  "points": [r[p] for p in PARTS if p in r]}).dropna()
            if len(parts):
                st.bar_chart(parts, x="part", y="points", color=ORANGE, horizontal=True, height=180)
            comps = {PARAM.get(c[2:], c[2:]): r[c] for c in r if c.startswith("c_") and pd.notna(r[c])}
            if comps:
                weak = sorted(comps.items(), key=lambda kv: kv[1])[:4]
                st.markdown("**Weakest measured parameters** (0 = bad, 100 = good)")
                st.dataframe(pd.DataFrame(weak, columns=["parameter", "score"]).round(0), hide_index=True,
                             use_container_width=True,
                             column_config={"score": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f")})
        with rr:
            s = sites[sites.site_code == r.get("site_code")]
            st.markdown(f"**Home site {r.get('site_code') or '—'}**")
            if len(s):
                s = s.iloc[0]
                x = st.columns(3)
                x[0].metric("Radio quality now", f"{fmt(s.get('radio_now'))}/100",
                            delta=f"{fmt(s.get('radio_change'), 1)} pts vs spring")
                x[1].metric("Outage days (Oct–Nov)", fmt(s.get("outage_days")))
                x[2].metric("Customers at risk here", fmt(s.get("at_risk")))
                st.caption(f"Contacts Oct–Nov on this site: {fmt(s.get('contacts_all'))} · most frequent: "
                           f"{reason(s.get('top_contact'))}")
            st.markdown(f"<div class='card'>Contacts in the last 2 months: <b>{fmt(r.get('contacts_2m'))}</b>"
                        f" · last: {reason(r.get('last_code'))}</div>", unsafe_allow_html=True)


# --- actions --------------------------------------------------------------------------------
with tab_act:
    a1, a2, a3 = st.tabs(["📞 Who to call first", "🛠️ Which sites to fix first", "🎯 Which segments to target"])
    with a1:
        n = st.slider("How many calls can care make today?", 20, 500, 100, step=20)
        calls = f.dropna(subset=["call_priority"]).sort_values("call_priority", ascending=False).head(n).copy()
        cc = [c for c in calls if c.startswith("c_")]
        if cc and len(calls):
            calls["weakest"] = calls[cc].idxmin(axis=1, skipna=True).str[2:].map(PARAM)
        calls["next_reason"] = calls.t2_code.map(reason)
        x = st.columns(3)
        x[0].metric("Calls", f"{len(calls):,}")
        x[1].metric("…in the top 10 % churn risk", f"{int(calls.high_risk.sum()):,}")
        x[2].metric("…with a poor experience", f"{int(calls.poor_qoe.sum()):,}")
        table(calls[[c for c in ("msisdn", "product", "gouvernorat", "site_code", "risk_pct", "qoe",
                                 "call_priority", "next_reason", "weakest", "contacts_2m") if c in calls]], height=420)
        with st.expander("How the list is ranked"):
            st.markdown("**call priority = churn-risk percentile (T1) × (100 − QoE score (T3)) / 100**: customers "
                        "likely to leave *and* living a bad experience first, because a network fix plus a call can "
                        "change their mind. Missing QoE counts as 50. `next_reason` (T2) tells the agent what the "
                        "customer will most likely call about; `weakest` is the T3 parameter with the lowest score.")
    with a2:
        fs = site_metrics(f)
        fs = fs.sort_values("fix_priority", ascending=False).head(20)
        x = st.columns(3)
        x[0].metric("Sites", f"{len(fs)}")
        x[1].metric("Customers at risk on them", f"{int(fs.at_risk.sum()):,}")
        x[2].metric("Outage days on them (Oct–Nov)", f"{int(fs.outage_days.sum()):,}")
        table(fs[[c for c in ("site_code", "gouvernorat", "ville", "customers", "at_risk", "outage_days",
                              "radio_now", "radio_change", "contacts_RET", "network_issue", "fix_priority")
                  if c in fs]], height=420)
        with st.expander("How the list is ranked"):
            st.markdown("**fix priority = customers at risk × network issue**, where *customers at risk* = customers "
                        "of the site in the top 20 % churn risk or with QoE < 40, and *network issue* = outage days / 10 "
                        "+ radio-quality points lost since spring / 10 + share of bad radio days. A site with many "
                        "fragile customers and a measurable network problem comes first.")
    with a3:
        sg = segs if product == "All" else segs[segs["product"] == product.lower()]
        sg = sg if not gov_sel else sg[sg.gouvernorat.isin(gov_sel)]
        sg = sg.sort_values("high_risk", ascending=False).head(15).copy()
        sg["next_reason"] = sg.top_next_reason.map(reason)
        for _, s in sg.head(3).iterrows():
            plan = "network fix + retention offer" if s.qoe_band == "poor" else (
                "retention offer (network is fine)" if s.qoe_band == "good" else "care call + offer")
            st.markdown(f"- **{s['product'].title()} · {s.gouvernorat} · {s.qoe_band} experience** — "
                        f"{int(s.customers):,} customers, {int(s.high_risk):,} in the top 10 % churn risk "
                        f"(average risk pct {fmt(s.risk_mean)}), main next reason {s.next_reason} → **{plan}**")
        table(sg[["product", "gouvernorat", "qoe_band", "customers", "high_risk", "risk_mean", "qoe_mean",
                  "contacts_2m", "next_reason"]])
        with st.expander("How segments are built"):
            st.markdown("Product × governorate × experience band (T3 QoE: poor < 40 ≤ normal < 60 ≤ good), "
                        "segments of 30+ customers, sorted by the number of customers in the top 10 % churn risk.")


# --- method ----------------------------------------------------------------------------------
with tab_method:
    st.markdown(f"""
**Sources** (read on the EC2 from `s3://odc-hackathon-tn-2026-assets/Data/…`, never downloaded): BSS (home site,
offer, tenure), complaints (contacts Oct–Nov), radio KPIs 2G–5G (daily), incidents, network inventory (site
coordinates rounded to ~1 km, governorate), SmartCare voice and data sessions.

| Block | What it is | Where it comes from |
|---|---|---|
| Churn risk (T1) | model score of churning, shown as a percentile | `~/cx-work/outputs/out_t1_churn.parquet` |
| Next contact (T2) | most likely typology of the next contact (code + label) | `~/cx-work/outputs/out_t2_next_contact.parquet` |
| Experience (T3) | QoE 0–100, 50 = normal for the customer's place; explainable formula, no ML | `src/t3_qoe_v3.py`, `README_T3.md` |
| Raw network quality | the T3 formula before location-neutral scaling | same |
| Radio change | share of good cell-days Oct–Nov minus the same site Mar–May | `site_kpi_*`, `site_base_*` |

**Why “vs normal”?** Raw network quality is higher in cities, where competition is also stronger, so raw
quality alone ranks churners *higher*. Scoring each customer against what is normal for their place
(neighbours on the same site, the site's own spring level, the governorate's outages) turned the T3
correlation with November churn from −0.11 to **+0.04** on the public leaderboard.

**Privacy:** tokens only (MSI_…, Zxx_####), no export or download button, the app runs on the EC2 and is
viewed through an SSH tunnel.
""")
