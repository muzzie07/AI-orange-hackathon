"""T3 · aggregation with DuckDB, reading S3 in place.

Every stage turns millions of events (calls, sessions, cell-days, incidents) into
a few COUNTERS: how many events, how many good / degraded / bad. Counters are
exactly what the formula needs  (sub = 100 * (good + 0.5*degraded) / n)  and are
tiny in memory. No volume is ever used as quality: the hidden pairs are matched
on traffic, so counts only serve as denominators.

Usage (EC2, from ~/cx-pulse, venv active):
    python src/t3_aggregate.py all                       # every stage, fast ones first
    python src/t3_aggregate.py site_kpi incidents        # some stages
    python src/t3_aggregate.py data_mobile=2026-12-02    # one day only (smoke test)
Outputs: Parquet in ~/cx-work/t3. Printed: timings, row counts of OUR outputs,
column NAMES, PASS/WARN. Never data values.
"""
import sys
import time

import t3_config as C

# --- Thresholds (named so the README can quote them) ------------------------
# Spec example (S), data dictionary (D) or team choice (T).
SETUP_DELAY_GOOD_MS, SETUP_DELAY_BAD_MS = 3_000, 6_000   # S: <=3 s / 3-6 s / >6 s
RTT_GOOD_MS, RTT_BAD_MS = 50, 100                        # S: <=50 / 50-100 / >100 ms
THR_GOOD_RATIO, THR_BAD_RATIO = 0.8, 0.5                 # S: >=80% / 50-80% / <50% of reference
MIN_KB_FOR_THR = 1_000                                   # T: <1 MB is too short to measure speed
RETRANS_GOOD_PCT, RETRANS_BAD_PCT = 2, 5                 # T: TCP retransmissions %
LOSS_GOOD_PCT, LOSS_BAD_PCT = 1, 3                       # T: packet loss %
PAGE_GOOD_MS, PAGE_BAD_MS = 1_000, 3_000                 # T: page response
BUFFER_GOOD_MS, BUFFER_BAD_MS = 2_000, 5_000             # T: video start
IM_GOOD_MS, IM_BAD_MS = 1_000, 3_000                     # T: messaging delay
# Reference throughput = median speed of measurable sessions on one FULL day, per rat.
REF_DAY = {"mobile": "2026-12-02", "maxbox": "2026-12-05"}
TRUE_VALUES = ("('1', 'true', 'yes', 'y', 'success', 'successful', 'ok', 't', "
               "'vrai', 'oui', 'succes', 'succès', 'reussi', 'réussi')")

# Radio KPIs per cell-day (D: dictionary thresholds; 4G throughput in Mbit/s, 5G daily
# in kbit/s per the organisers' notes). (name, tech, exact column names, regex fallback,
# higher_is_better, good, bad, group). Groups feed the formula:
#   voice (calls), access (can I connect), stability (does it hold), speed (is it fast)
KPI_SPECS = [
    ("cssr_2g",    "2g", ["cssr_speech_pct"], None, True, 98, 97, "voice"),
    ("drop_2g",    "2g", ["drop_rate_speech_pct"], None, False, 2, 3, "voice"),
    ("tchblk_2g",  "2g", ["tch_blocking_pct"], None, False, 1, 2, "voice"),
    ("cssr_3g",    "3g", ["cssr_cs_pct", "cs_cssr_pct", "cssr_speech_pct", "cssr_pct"],
                         r"cssr.*cs|call_setup.*cs", True, 98, 97, "voice"),
    ("drop_3g",    "3g", ["drop_rate_cs_pct", "cs_drop_rate_pct", "drop_call_cs_pct", "drop_rate_speech_pct"],
                         r"drop.*cs|cs.*drop", False, 1.5, 2, "voice"),
    ("thr_3g",     "3g", ["hsdpa_user_thr_kbps"], None, True, 1200, 1000, "speed"),
    ("csfb_4g",    "4g", ["csfb_sr_pct"], None, True, 98, 95, "voice"),
    ("thr_4g",     "4g", ["dl_user_thr_mbps"], None, True, 5, 4, "speed"),
    ("prb_4g",     "4g", ["dl_prb_load_pct"], None, False, 78, 80, "speed"),
    ("delay_4g",   "4g", ["dl_radio_delay_ms"], None, False, 190, 200, "speed"),
    ("erab_4g",    "4g", ["erab_sr_pct"], None, True, 98, 96, "access"),
    ("rrc_4g",     "4g", ["rrc_sr_pct"], None, True, 98, 97, "access"),
    ("drop_4g",    "4g", ["drop_rate_pct"], None, False, 1.5, 2, "stability"),
    ("cqi_4g",     "4g", ["avg_cqi"], None, True, 7.5, 7, "stability"),
    ("thr_5g",     "5g", ["dl_user_thr_kbps"], None, True, 15_000, 10_000, "speed"),
    ("prb_5g",     "5g", ["dl_prb_load_pct"], None, False, 80, 85, "speed"),
    ("sgnb_5g",    "5g", ["sgnb_add_sr_pct"], None, True, 98, 97, "access"),
    ("drbsr_5g",   "5g", ["drb_setup_sr_pct"], None, True, 98, 97, "access"),
    ("drbdrop_5g", "5g", ["drb_drop_rate_pct"], None, False, 8, 10, "stability"),
    ("cqi_5g",     "5g", ["avg_cqi"], None, True, 10, 9, "stability"),
]
OUTAGE_CRITICITY = "('majeur', 'critique')"   # D: incidents that cut service


def _num(col):
    """Text -> number, tolerating a decimal comma."""
    return f"TRY_CAST(replace(CAST({col} AS VARCHAR), ',', '.') AS DOUBLE)"


def _true(col):
    """Yes/no flag as text -> true for a yes word OR a number >= 0.5 (a flag saved
    with missing values is often written 1.0 / 0.0)."""
    return f"(trim({col}) IN {TRUE_VALUES} OR {_num(col)} >= 0.5)"


def _day(col):
    """Text -> DATE for 'YYYY-MM-DD[ hh:mm:ss]' or 'DD/MM/YYYY'."""
    return (f"coalesce(TRY_CAST(left(CAST({col} AS VARCHAR), 10) AS DATE), "
            f"CAST(TRY_STRPTIME(left(CAST({col} AS VARCHAR), 10), '%d/%m/%Y') AS DATE))")


def _ts(col):
    """Text -> TIMESTAMP for ISO or 'DD/MM/YYYY hh:mm[:ss]'."""
    return (f"coalesce(TRY_CAST({col} AS TIMESTAMP), "
            f"TRY_STRPTIME(CAST({col} AS VARCHAR), '%d/%m/%Y %H:%M:%S'), "
            f"TRY_STRPTIME(CAST({col} AS VARCHAR), '%d/%m/%Y %H:%M'))")


_MONTHS = [("jan", 1), ("f[eé]v|feb", 2), ("mar", 3), ("avr|apr", 4), ("mai|may", 5), ("juin|jun", 6),
           ("juil|jul", 7), ("ao[uû]|aug", 8), ("sep", 9), ("oct", 10), ("nov", 11), ("d[eé]c", 12)]


def _month_key(col="month"):
    """BSS month -> sortable integer, whatever the format: 10, '2026-10', '2026-10-01',
    or a French/English month name ('Octobre')."""
    v = f"lower(CAST({col} AS VARCHAR))"
    names = " ".join(f"WHEN regexp_matches({v}, '{rx}') THEN {m}" for rx, m in _MONTHS)
    return (f"coalesce(TRY_CAST({col} AS INTEGER), "
            f"TRY_CAST(replace(left(CAST({col} AS VARCHAR), 7), '-', '') AS INTEGER), "
            f"CASE {names} END)")


def _ok(flag, label, hint):
    print(f"check {label:<28}", "PASS" if flag else f"WARN {hint}", flush=True)


CUST = C.OUT / "customers.parquet"


# ---------------------------------------------------------------------------
# Customers and home site
# ---------------------------------------------------------------------------
def customers(con):
    """customers.csv -> customers.parquet (msisdn, product). Every stage keeps only
    these 109,465 customers (SEMI JOIN: fewer rows to group)."""
    con.execute(f"""
        COPY (SELECT DISTINCT msisdn, lower(trim(product)) AS product FROM {C.csv(C.CUSTOMERS)})
        TO '{CUST}' (FORMAT parquet)""")
    n, known = con.execute(f"""SELECT count(*), count(*) FILTER (WHERE product IN ('mobile', 'maxbox'))
                               FROM '{CUST}'""").fetchone()
    print(f"customers.parquet: {n} rows")
    _ok(n == 109_465, "109,465 customers", "row count differs")
    _ok(known == n, "products are mobile/maxbox", "product names differ: tell Claude the 2 names")


def home_site(con):
    """BSS 'site' (most-used site of the month), latest month available per customer
    (BSS runs to October) -> home_site.parquet (msisdn, site_code)."""
    out = C.OUT / "home_site.parquet"
    month_key = _month_key()
    con.execute(f"""
        COPY (
          WITH b AS (
            SELECT msisdn, trim(site) AS site, {month_key} AS mkey FROM {C.csv(C.BSS_MOBILE)}
            UNION ALL
            SELECT msisdn, trim(site) AS site, {month_key} AS mkey FROM {C.csv(C.BSS_MAXBOX)}
          )
          SELECT msisdn, arg_max(site, mkey) AS site_code
          FROM b
          WHERE msisdn IN (SELECT msisdn FROM '{CUST}')
            AND site IS NOT NULL AND site <> '' AND mkey IS NOT NULL
          GROUP BY msisdn
        ) TO '{out}' (FORMAT parquet)""")
    n, share8 = con.execute(f"SELECT count(*), avg((length(site_code) = 8)::INT) FROM '{out}'").fetchone()
    print(f"home_site.parquet: {n} customers with a home site")
    _ok(n > 0.5 * 109_465, "home site coverage > 50%", "BSS 'month' format not understood")
    _ok(share8 is not None and share8 > 0.9, "site codes look like Zxx_####", "site code format differs")


# ---------------------------------------------------------------------------
# Site level: radio KPIs per cell-day, and outages
# ---------------------------------------------------------------------------
def site_kpi(con, start=C.SITE_START, end=C.SITE_END, prefix="site_kpi"):
    """Daily radio KPIs, October + November, every cell of a site -> one row per site
    per technology: site_kpi_<tech>.parquet with <kpi>_n / _good / _deg counters
    (a cell-day is good / degraded / bad by the dictionary thresholds).
    Stage site_base: the same in spring -> site_base_<tech>.parquet."""
    for tech, path in C.KPI_DAILY.items():
        t = time.time()
        cols = C.columns(con, path)
        cell = C.pick(cols, ["cell", "cell_name"], r"cell")
        date = C.pick(cols, ["date", "day", "jour"], r"date")
        if not cell or not date:
            print(f"{tech}: WARN no cell/date column; columns are {cols}")
            continue
        parts, used = [], []
        for name, tch, exact, rx, hib, good, bad, _grp in KPI_SPECS:
            if tch != tech:
                continue
            col = C.pick(cols, exact, rx)
            if not col:
                print(f"  {name}: WARN column not found (skipped)")
                continue
            used.append(f"{name}<-{col}")
            x = _num(f'"{col}"')
            if hib:
                g, d = f"{x} >= {good}", f"{x} >= {bad} AND {x} < {good}"
            else:
                g, d = f"{x} <= {good}", f"{x} > {good} AND {x} <= {bad}"
            parts.append(f"count({x}) AS {name}_n, "
                         f"count(*) FILTER (WHERE {g}) AS {name}_good, "
                         f"count(*) FILTER (WHERE {d}) AS {name}_deg")
        if not parts:
            continue
        dcol = _day(f'"{date}"')
        out = C.OUT / f"{prefix}_{tech}.parquet"
        con.execute(f"""
            COPY (
              SELECT left(trim("{cell}"), 8) AS site_code, count(*) AS celldays_{tech}, {', '.join(parts)}
              FROM {C.csv(path)}
              WHERE {dcol} >= DATE '{start}' AND {dcol} < DATE '{end}'
              GROUP BY 1
            ) TO '{out}' (FORMAT parquet)""")
        n = con.execute(f"SELECT count(*) FROM '{out}'").fetchone()[0]
        print(f"{out.name}: {n} sites, KPIs {used} ({time.time() - t:.0f}s)", flush=True)
        _ok(n > 100, f"{tech} sites in window", "date format not understood or window empty")


def site_geo(con):
    """Inventory -> site_geo.parquet (site_code, gouvernorat): to compare a customer with
    the other customers of the same governorate."""
    cols = C.columns(con, C.INV_SITES)
    site = C.pick(cols, ["site_code", "code_site", "site"], r"site")
    gov = C.pick(cols, ["gouvernorat", "governorate"], r"gouv")
    if not site or not gov:
        print(f"WARN site_geo: columns are {cols}")
        return
    out = C.OUT / "site_geo.parquet"
    con.execute(f"""
        COPY (SELECT left(trim("{site}"), 8) AS site_code, any_value(trim("{gov}")) AS gouvernorat
              FROM {C.csv(C.INV_SITES)} WHERE "{gov}" IS NOT NULL GROUP BY 1
        ) TO '{out}' (FORMAT parquet)""")
    n, ng = con.execute(f"SELECT count(*), count(DISTINCT gouvernorat) FROM '{out}'").fetchone()
    hit = con.execute(f"""SELECT avg((g.site_code IS NOT NULL)::INT) FROM '{C.OUT / "home_site.parquet"}' h
                          LEFT JOIN '{out}' g USING (site_code)""").fetchone()[0]
    print(f"site_geo.parquet: {n} sites, {ng} governorates")
    _ok(n > 1000 and 10 <= ng <= 30, "inventory sites/governorates", "site or gouvernorat column differs")
    _ok(hit is not None and hit > 0.8, "home sites found in inventory", "site codes don't match")


def incidents(con):
    """Major/critical outages touching each site, clipped to the window ->
    site_incidents.parquet (site_code, outage_days, n_incidents, minutes_down)."""
    ic = C.columns(con, C.INCIDENTS)
    sc = C.columns(con, C.INCIDENTS_SITES)
    iid = C.pick(ic, ["incident_id"], r"incident")
    sid = C.pick(sc, ["incident_id"], r"incident")
    site = C.pick(sc, ["site_code", "site", "code_site", "site_id"], r"^site|site$")
    if not (iid and sid and site):
        print(f"WARN incident columns not found: incidents={ic} sites={sc}")
        return
    start, end = f"TIMESTAMP '{C.SITE_START}'", f"TIMESTAMP '{C.SITE_END}'"
    out = C.OUT / "site_incidents.parquet"
    con.execute(f"""
        COPY (
          WITH i AS (
            SELECT "{iid}" AS id, lower(trim(criticite)) AS crit,
                   {_ts('date_debut')} AS t0, {_ts('date_fin')} AS t1,
                   {_num('duree_min')} AS dur, TRY_CAST(en_cours AS INTEGER) AS ongoing
            FROM {C.csv(C.INCIDENTS)}
          ),
          e AS (
            SELECT id, t0,
                   CASE WHEN t1 IS NOT NULL THEN t1
                        WHEN ongoing = 1 OR dur IS NULL THEN {end}
                        ELSE t0 + to_minutes(CAST(dur AS BIGINT)) END AS t1
            FROM i WHERE crit IN {OUTAGE_CRITICITY} AND t0 IS NOT NULL
          ),
          w AS (
            SELECT left(trim(s."{site}"), 8) AS site_code, e.id,
                   greatest(e.t0, {start}) AS a, least(e.t1, {end}) AS b
            FROM {C.csv(C.INCIDENTS_SITES)} s JOIN e ON s."{sid}" = e.id
            WHERE e.t0 < {end} AND e.t1 > {start}
          ),
          per_site AS (
            SELECT site_code, count(DISTINCT id) AS n_incidents,
                   CAST(sum(date_diff('minute', a, b)) AS DOUBLE) AS minutes_down
            FROM w GROUP BY 1
          ),
          days AS (
            SELECT site_code, count(DISTINCT d) AS outage_days FROM (
              SELECT site_code, unnest(generate_series(date_trunc('day', a), date_trunc('day', b - INTERVAL 1 SECOND), INTERVAL 1 DAY)) AS d
              FROM w WHERE b > a)
            GROUP BY 1
          )
          SELECT p.site_code, coalesce(d.outage_days, 0) AS outage_days, p.n_incidents, p.minutes_down
          FROM per_site p LEFT JOIN days d USING (site_code)
        ) TO '{out}' (FORMAT parquet)""")
    n = con.execute(f"SELECT count(*) FROM '{out}'").fetchone()[0]
    parsed = con.execute(f"SELECT avg(({_ts('date_debut')} IS NOT NULL)::INT) FROM {C.csv(C.INCIDENTS)}").fetchone()[0]
    print(f"site_incidents.parquet: {n} sites with a major/critical outage in the window")
    _ok(parsed is not None and parsed > 0.9, "incident dates parsed", "date_debut format not understood")
    _ok(n > 0, "outages found", "criticite values differ from Majeur/Critique")


# ---------------------------------------------------------------------------
# Voice (SmartCare CDR, one call per row, 12/11 -> 09/12)
# ---------------------------------------------------------------------------
def voice(con):
    """-> voice.parquet. n_attempts = calls the NETWORK had to set up (success, failure,
    handover_out; user_failure is the customer's doing). n_radio_drop = established
    calls with a radio drop time. n_delay_* = MO calls by ring (alerting) time."""
    out = C.OUT / "voice.parquet"
    con.execute(f"""
        COPY (
          WITH calls AS (
            SELECT v.msisdn,
                   lower(v.connection_status) AS cs,
                   lower(v.cdr_status)        AS cdr,
                   upper(v.direction)         AS dir,
                   {_num('v.wireless_drop_time_ms')} AS drop_ms,
                   {_num('v.alerting_time_ms')}      AS alert_ms
            FROM {C.csv(C.VOICE_CDR)} v
            WHERE v.msisdn IN (SELECT msisdn FROM '{CUST}')
          ),
          f AS (SELECT *, cs IN ('success', 'failure', 'handover_out') AS att,
                          cs IN ('success', 'handover_out') AS est FROM calls)
          SELECT msisdn,
                 count(*)                                         AS n_calls,
                 count(*) FILTER (WHERE att)                      AS n_attempts,
                 count(*) FILTER (WHERE cs = 'failure')           AS n_setup_fail,
                 count(*) FILTER (WHERE est)                      AS n_established,
                 count(*) FILTER (WHERE est AND drop_ms IS NOT NULL) AS n_radio_drop,
                 count(*) FILTER (WHERE est AND cdr = 'timeout')  AS n_timeout,
                 count(*) FILTER (WHERE dir = 'MO' AND alert_ms > 0) AS n_delay,
                 count(*) FILTER (WHERE dir = 'MO' AND alert_ms > 0 AND alert_ms <= {SETUP_DELAY_GOOD_MS}) AS n_delay_good,
                 count(*) FILTER (WHERE dir = 'MO' AND alert_ms > {SETUP_DELAY_GOOD_MS}
                                                   AND alert_ms <= {SETUP_DELAY_BAD_MS}) AS n_delay_deg
          FROM f GROUP BY msisdn
        ) TO '{out}' (FORMAT parquet)""")
    n, att, dbad, drop = con.execute(f"""
        SELECT count(*), sum(n_attempts) / sum(n_calls),
               1 - (sum(n_delay_good) + sum(n_delay_deg)) / nullif(sum(n_delay), 0),
               sum(n_radio_drop) / nullif(sum(n_established), 0)
        FROM '{out}'""").fetchone()
    print(f"voice.parquet: {n} customers with calls")
    _ok(att and att > 0.5, "attempts found", "connection_status values differ")
    _ok(dbad is not None and dbad < 0.5, "ring time is a delay", "alerting_time_ms may not be a setup delay")
    _ok(drop is not None and drop < 0.05, "radio drops rare", "drop definition catches too many calls")


# ---------------------------------------------------------------------------
# Data sessions (SmartCare User Plane): same code for mobile and Maxbox.
# Day-files are processed in batches (one per CPU, read in parallel); each batch
# is saved before the next starts, so a crash only loses the current batch.
# ---------------------------------------------------------------------------
def _glob(product):
    return C.UP_MOBILE if product == "mobile" else C.UP_MAXBOX


def _day_of(path):
    return path.rsplit("_", 1)[-1].replace(".csv.gz", "")


def reference_throughput(con, product):
    """Median download speed per rat on REF_DAY -> ref_thr_<product>.parquet
    (+ an 'ALL' row for unknown rats). Written to disk only, never printed."""
    path = _glob(product).replace("*", REF_DAY[product])
    out = C.OUT / f"ref_thr_{product}.parquet"
    con.execute(f"""
        COPY (
          WITH s AS (SELECT coalesce(upper(rat), 'ALL') AS rat, {_num('dl_thr_kbps')} AS thr,
                            {_num('dl_traffic_kb')} AS dl_kb FROM {C.csv(path)}),
          m AS (SELECT * FROM s WHERE dl_kb >= {MIN_KB_FOR_THR} AND thr > 0)
          SELECT rat, approx_quantile(thr, 0.5) AS ref_thr FROM m GROUP BY rat
          UNION ALL SELECT 'ALL', approx_quantile(thr, 0.5) FROM m
        ) TO '{out}' (FORMAT parquet)""")
    n = con.execute(f"SELECT count(*) FROM '{out}' WHERE ref_thr > 0").fetchone()[0]
    _ok(n >= 2, f"{product} reference speeds", "no measurable sessions on REF_DAY")


SESSION_SQL = """
WITH s AS (
  SELECT u.msisdn,
         coalesce(upper(u.rat), 'ALL')       AS rat,
         lower(u.xdr_type)                   AS xdr,
         {n_rtt} / 1000                      AS rtt_ms,   -- NOT dl_delay_ms
         {n_thr}                             AS thr,
         {n_kb}                              AS dl_kb,
         {n_re}                              AS retrans,
         {n_lo}                              AS loss,
         {n_gr}                              AS get_req,
         {n_go}                              AS get_ok,
         {n_pg}                              AS page_ms,
         lower(u.streaming_success)          AS st_ok,
         {n_bu}                              AS buf_ms,
         {n_st}                              AS stalls,
         lower(u.streaming_disconnect)       AS st_disc,
         {n_ld}                              AS lowdef_ms,
         date_diff('millisecond', TRY_CAST(u.start_time AS TIMESTAMP), TRY_CAST(u.end_time AS TIMESTAMP)) AS dur_ms,
         {n_im}                              AS im_ms
  FROM {src} u
  WHERE u.msisdn IN (SELECT msisdn FROM '{customers}')
),
r AS (
  SELECT s.*,
         CASE WHEN regexp_matches(s.rat, '5G|NR') THEN '5g'
              WHEN regexp_matches(s.rat, '4G|LTE|EUTRAN') THEN '4g'
              WHEN regexp_matches(s.rat, '3G|UMTS|WCDMA|UTRAN|HSPA') THEN '3g'
              WHEN regexp_matches(s.rat, '2G|GSM|GERAN|EDGE|GPRS') THEN '2g' END AS gen,
         CASE WHEN s.dl_kb >= {min_kb} AND s.thr > 0
              THEN s.thr / coalesce(ref.ref_thr, (SELECT ref_thr FROM '{ref}' WHERE rat = 'ALL'))
         END AS thr_ratio
  FROM s LEFT JOIN '{ref}' ref ON s.rat = ref.rat
)
SELECT msisdn,
  count(*) AS n_sess,
  count(*) FILTER (WHERE gen = '5g') AS n_gen_5g,
  count(*) FILTER (WHERE gen = '4g') AS n_gen_4g,
  count(*) FILTER (WHERE gen = '3g') AS n_gen_3g,
  count(*) FILTER (WHERE gen = '2g') AS n_gen_2g,
  count(*) FILTER (WHERE rtt_ms > 0)                                     AS n_rtt,
  count(*) FILTER (WHERE rtt_ms > 0 AND rtt_ms <= {rtt_g})               AS n_rtt_good,
  count(*) FILTER (WHERE rtt_ms > {rtt_g} AND rtt_ms <= {rtt_b})         AS n_rtt_deg,
  count(*) FILTER (WHERE thr_ratio IS NOT NULL)                          AS n_thr,
  count(*) FILTER (WHERE thr_ratio >= {thr_g})                           AS n_thr_good,
  count(*) FILTER (WHERE thr_ratio >= {thr_b} AND thr_ratio < {thr_g})   AS n_thr_deg,
  count(*) FILTER (WHERE retrans >= 0)                                   AS n_retrans,
  count(*) FILTER (WHERE retrans >= 0 AND retrans <= {re_g})             AS n_retrans_good,
  count(*) FILTER (WHERE retrans > {re_g} AND retrans <= {re_b})         AS n_retrans_deg,
  count(*) FILTER (WHERE loss >= 0)                                      AS n_loss,
  count(*) FILTER (WHERE loss >= 0 AND loss <= {lo_g})                   AS n_loss_good,
  count(*) FILTER (WHERE loss > {lo_g} AND loss <= {lo_b})               AS n_loss_deg,
  coalesce(sum(get_req) FILTER (WHERE xdr = 'web' AND get_req > 0 AND get_ok >= 0), 0)              AS web_get_req,
  coalesce(sum(least(get_ok, get_req)) FILTER (WHERE xdr = 'web' AND get_req > 0 AND get_ok >= 0), 0) AS web_get_ok,
  count(*) FILTER (WHERE xdr = 'web' AND get_req > 0 AND get_ok >= 0)   AS n_web,
  count(*) FILTER (WHERE xdr = 'web' AND page_ms > 0)                    AS n_page,
  count(*) FILTER (WHERE xdr = 'web' AND page_ms > 0 AND page_ms <= {pg_g}) AS n_page_good,
  count(*) FILTER (WHERE xdr = 'web' AND page_ms > {pg_g} AND page_ms <= {pg_b}) AS n_page_deg,
  count(*) FILTER (WHERE xdr = 'streaming')                              AS n_stream,
  count(*) FILTER (WHERE xdr = 'streaming' AND st_ok IS NOT NULL)        AS n_st_known,
  count(*) FILTER (WHERE xdr = 'streaming' AND {ok_true})               AS n_st_ok,
  count(*) FILTER (WHERE xdr = 'streaming' AND buf_ms > 0)               AS n_buf,
  count(*) FILTER (WHERE xdr = 'streaming' AND buf_ms > 0 AND buf_ms <= {bu_g}) AS n_buf_good,
  count(*) FILTER (WHERE xdr = 'streaming' AND buf_ms > {bu_g} AND buf_ms <= {bu_b}) AS n_buf_deg,
  count(*) FILTER (WHERE xdr = 'streaming' AND stalls >= 0)              AS n_stall_known,
  count(*) FILTER (WHERE xdr = 'streaming' AND stalls > 0)               AS n_stall_sess,
  count(*) FILTER (WHERE xdr = 'streaming' AND {disc_true})             AS n_st_disc,
  coalesce(sum(least(lowdef_ms, dur_ms)) FILTER (WHERE xdr = 'streaming' AND dur_ms > 0 AND lowdef_ms >= 0), 0) AS st_lowdef_ms,
  coalesce(sum(dur_ms) FILTER (WHERE xdr = 'streaming' AND dur_ms > 0 AND lowdef_ms >= 0), 0) AS st_dur_ms,
  count(*) FILTER (WHERE xdr = 'im' AND im_ms > 0)                       AS n_im,
  count(*) FILTER (WHERE xdr = 'im' AND im_ms > 0 AND im_ms <= {im_g})   AS n_im_good,
  count(*) FILTER (WHERE xdr = 'im' AND im_ms > {im_g} AND im_ms <= {im_b}) AS n_im_deg
FROM r GROUP BY msisdn
"""


def sessions_batch(con, product, paths):
    """Several day-files read in parallel -> sessions_<product>/<d1+d2+..>.parquet."""
    out_dir = C.OUT / f"sessions_{product}"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / ("+".join(_day_of(p) for p in paths) + ".parquet")
    tmp = out.with_suffix(".partial")
    sql = SESSION_SQL.format(
        src=C.csv(paths), customers=CUST, ref=C.OUT / f"ref_thr_{product}.parquet",
        n_rtt=_num("u.dl_rtt_us"), n_thr=_num("u.dl_thr_kbps"), n_kb=_num("u.dl_traffic_kb"),
        n_re=_num("u.dl_tcp_retrans_pct"), n_lo=_num("u.dl_packet_loss_pct"),
        n_gr=_num("u.get_requests"), n_go=_num("u.get_success"), n_pg=_num("u.page_response_delay_ms"),
        n_bu=_num("u.initial_buffer_delay_ms"), n_st=_num("u.stall_count"),
        n_ld=_num("u.low_def_duration_ms"), n_im=_num("u.interactive_delay_ms"),
        min_kb=MIN_KB_FOR_THR, ok_true=_true("st_ok"), disc_true=_true("st_disc"),
        rtt_g=RTT_GOOD_MS, rtt_b=RTT_BAD_MS, thr_g=THR_GOOD_RATIO, thr_b=THR_BAD_RATIO,
        re_g=RETRANS_GOOD_PCT, re_b=RETRANS_BAD_PCT, lo_g=LOSS_GOOD_PCT, lo_b=LOSS_BAD_PCT,
        pg_g=PAGE_GOOD_MS, pg_b=PAGE_BAD_MS, bu_g=BUFFER_GOOD_MS, bu_b=BUFFER_BAD_MS,
        im_g=IM_GOOD_MS, im_b=IM_BAD_MS)
    con.execute(f"COPY ({sql}) TO '{tmp}' (FORMAT parquet)")
    tmp.rename(out)  # only a finished batch gets its final name


def sessions(con, product, only_day=None):
    if not (C.OUT / f"ref_thr_{product}.parquet").exists():
        reference_throughput(con, product)
    out_dir = C.OUT / f"sessions_{product}"
    done = {d for p in out_dir.glob("*.parquet") for d in p.stem.split("+")} if out_dir.exists() else set()
    files = [r[0] for r in con.execute(f"SELECT file FROM glob('{_glob(product)}') ORDER BY file").fetchall()]
    if only_day:
        files = [f for f in files if _day_of(f) == only_day]
    todo = [f for f in files if _day_of(f) not in done]
    batch = max(1, min(C.THREADS, 4))
    print(f"{product}: {len(files)} day-files, {len(files) - len(todo)} already done, batches of {batch}", flush=True)
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        t = time.time()
        sessions_batch(con, product, part)
        print(f"  {'+'.join(_day_of(p) for p in part)}: {time.time() - t:.0f}s", flush=True)
    if not only_day:
        merge_sessions(con, product)


def merge_sessions(con, product):
    """Sum the batch counters -> data_<product>.parquet (every column is a count or
    a sum, so adding days is exact)."""
    src = C.OUT / f"sessions_{product}" / "*.parquet"
    cols = [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM '{src}'").fetchall() if r[0] != "msisdn"]
    out = C.OUT / f"data_{product}.parquet"
    # DOUBLE: a SUM of integers is a 128-bit integer in DuckDB, which pandas would read as
    # slow Python Decimals that break arithmetic in the formula.
    sums = ", ".join(f"CAST(sum({c}) AS DOUBLE) AS {c}" for c in cols)
    con.execute(f"COPY (SELECT msisdn, {sums} FROM '{src}' GROUP BY msisdn) TO '{out}' (FORMAT parquet)")
    n, rtt, thr, reg, stk, sto, web, gen = con.execute(f"""
        SELECT count(*), sum(n_rtt) / sum(n_sess), sum(n_thr) / sum(n_sess),
               sum(n_retrans_good) / nullif(sum(n_retrans), 0),
               sum(n_st_known) / nullif(sum(n_stream), 0), sum(n_st_ok) / nullif(sum(n_st_known), 0),
               sum(web_get_ok) / nullif(sum(web_get_req), 0),
               (sum(n_gen_5g) + sum(n_gen_4g) + sum(n_gen_3g) + sum(n_gen_2g)) / sum(n_sess)
        FROM '{out}'""").fetchone()
    print(f"{out.name}: {n} customers with sessions")
    _ok(rtt and rtt > 0.3, "RTT present", "dl_rtt_us mostly empty")
    _ok(thr and thr > 0.05, "throughput measurable", "few sessions >= MIN_KB_FOR_THR")
    _ok(reg is not None and reg < 0.995, "retrans looks like %", "column may be a 0-1 fraction")
    _ok(stk and stk > 0.5, "streaming_success filled", "mostly empty on streaming sessions")
    _ok(sto and sto > 0.2, "streaming_success values", "values not recognised as yes")
    _ok(web is not None and 0.2 < web <= 1, "web get_success ratio", "ratio odd")
    _ok(gen and gen > 0.5, "rat names recognised", "rat values not matched (gen counters empty)")


# Fast, small stages first: the formula can run on them while sessions are still going.
STAGES = {
    "customers": customers,
    "home_site": home_site,
    "site_kpi": site_kpi,
    "site_base": lambda con: site_kpi(con, C.BASE_START, C.BASE_END, "site_base"),
    "site_geo": site_geo,
    "incidents": incidents,
    "voice": voice,
    "data_mobile": lambda con, day=None: sessions(con, "mobile", day),
    "data_maxbox": lambda con, day=None: sessions(con, "maxbox", day),
}


def main(args):
    con = C.connect()
    names = list(STAGES) if args == ["all"] else args
    for arg in names:
        name, _, day = arg.partition("=")
        if name not in STAGES:
            sys.exit(f"unknown stage {name!r}; choose from {list(STAGES)} or 'all'")
        if name != "customers" and not CUST.exists():
            customers(con)
        t = time.time()
        print(f"--- {arg}", flush=True)
        STAGES[name](con, day) if day else STAGES[name](con)
        print(f"--- {arg} done in {time.time() - t:.0f}s", flush=True)


if __name__ == "__main__":
    main(sys.argv[1:] or ["all"])
