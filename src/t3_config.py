"""T3 · QoE score: shared settings (paths, windows, DuckDB connection).

Runs on the EC2 workspace only. Data is read from S3 in place; only small
per-customer / per-site Parquet aggregates are written to OUT (EC2 disk).

Resources adapt to the machine (any instance size): DuckDB gets ~60 % of the
RAM, every CPU, and a spill cap that can never fill the disk. Override with
    export T3_MEMORY_LIMIT=6GB  T3_THREADS=4  T3_MAX_TEMP=20GB
(lower T3_MEMORY_LIMIT when a teammate's job runs on the same instance).
"""
import os
import re
import shutil
from pathlib import Path

import duckdb

# --- Where things are -------------------------------------------------------
BUCKET = "s3://odc-hackathon-tn-2026-assets/Data"
LOT = f"{BUCKET}/lot_teams"
T3 = f"{BUCKET}/competition/t3_segmentation"

CUSTOMERS = f"{T3}/customers.csv"              # msisdn, product
SAMPLE_SUB = f"{T3}/sample_submission.csv"     # msisdn, score

BSS_MOBILE = f"{LOT}/bss/bss_mobile_2026.csv"
BSS_MAXBOX = f"{LOT}/bss/bss_maxbox_2026.csv"
RECLA_MOBILE = f"{LOT}/reclamations/reclamations_mobile_2026.csv"   # t3_check.py only
RECLA_MAXBOX = f"{LOT}/reclamations/reclamations_maxbox_2026.csv"   # t3_check.py only

VOICE_CDR = f"{LOT}/smartcare/smartcare_voix_cdr.csv"

UP_MOBILE = f"{LOT}/smartcare_userplane/mobile/up_mobile_*.csv.gz"
UP_MAXBOX = f"{LOT}/smartcare_userplane/maxbox/up_maxbox_*.csv.gz"

KPI_DAILY = {
    "2g": f"{LOT}/kpi_radio/kpi_radio_2g_daily.csv",
    "3g": f"{LOT}/kpi_radio/kpi_radio_3g_daily.csv",
    "4g": f"{LOT}/kpi_radio/kpi_radio_4g_daily.csv",
    "5g": f"{LOT}/kpi_radio/kpi_radio_5g_daily.csv",
}

INCIDENTS = f"{LOT}/incidents/incidents_2026.csv"
INCIDENTS_SITES = f"{LOT}/incidents/incidents_sites_2026.csv"
INV_SITES = f"{LOT}/inventaire/inventaire_sites.csv"   # site -> gouvernorat

# --- Time windows (inclusive start, exclusive end) --------------------------
# The hidden churners left in NOVEMBER, so the network experience that matters is
# the one they lived through just before and during it: October + November.
# Maxbox sessions only start 01/12, so a box suspended in November is scored from
# its home site (KPIs + outages) over this window.
SITE_START, SITE_END = "2026-10-01", "2026-12-01"
# The same site in spring (same mild season, before the summer peak): its usual level.
# "Recent minus usual" measures a degradation the customer actually noticed, and cancels
# what is fixed about a place (city vs countryside, competition), which the pairs don't match.
BASE_START, BASE_END = "2026-03-01", "2026-06-01"

# --- Output -----------------------------------------------------------------
# Team layout: code in ~/cx-pulse/src, derived data in ~/cx-work (never in the code
# folder). Override with  export CX_WORK=/other/path
WORK = Path(os.environ.get("CX_WORK", Path.home() / "cx-work")).expanduser()
OUT = WORK / "t3"                    # T3 aggregates (Parquet)
TMP = WORK / "t3" / "tmp"            # DuckDB spill files
SUBMISSIONS = WORK / "submissions"   # t3_vN.csv
OUTPUTS = WORK / "outputs"           # out_t3_qoe.parquet, read by the app (T4)


# --- Resources --------------------------------------------------------------
def _ram_gb() -> float:
    try:
        with open("/proc/meminfo") as f:
            kb = int(re.search(r"MemTotal:\s+(\d+)", f.read()).group(1))
        return kb / 1024 / 1024
    except (OSError, AttributeError):
        return 4.0


def _free_disk_gb(path: Path) -> float:
    path.mkdir(parents=True, exist_ok=True)
    return shutil.disk_usage(path).free / 1024**3


MEMORY_LIMIT = os.environ.get("T3_MEMORY_LIMIT", f"{max(1024, int(_ram_gb() * 0.6 * 1024))}MB")
THREADS = int(os.environ.get("T3_THREADS", os.cpu_count() or 2))
# Spill cap: never more than half the free disk (a full root disk can hang the instance).
MAX_TEMP_SIZE = os.environ.get("T3_MAX_TEMP", f"{max(2, int(min(30, _free_disk_gb(WORK) * 0.5)))}GB")


def connect(memory_limit: str = MEMORY_LIMIT, threads: int = THREADS) -> duckdb.DuckDBPyConnection:
    """DuckDB connection that reads S3 with the instance's IAM role, spilling to disk."""
    OUT.mkdir(parents=True, exist_ok=True)
    TMP.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{memory_limit}'")
    con.execute(f"SET threads={threads}")
    con.execute(f"SET temp_directory='{TMP}'")
    con.execute(f"SET max_temp_directory_size='{MAX_TEMP_SIZE}'")
    con.execute("SET preserve_insertion_order=false")  # big scans stream without buffering
    for ext in ("httpfs", "aws"):
        con.execute(f"INSTALL {ext}")
        con.execute(f"LOAD {ext}")
    con.execute("CREATE OR REPLACE SECRET s3_role "
                "(TYPE s3, PROVIDER credential_chain, REGION 'eu-north-1')")
    print(f"[duckdb] memory_limit={memory_limit} threads={threads} spill_cap={MAX_TEMP_SIZE}", flush=True)
    return con


def csv(path) -> str:
    """SQL snippet reading one CSV / .csv.gz / glob / list of files from S3.

    all_varchar: every column is read as text and cast where used (TRY_CAST).
    This skips type guessing, so a rare odd value deep in a 2 GB file can never
    stop a 1-hour run with "Could not convert ..."."""
    if isinstance(path, (list, tuple)):
        path = "[" + ", ".join(f"'{p}'" for p in path) + "]"
    else:
        path = f"'{path}'"
    return f"read_csv({path}, header=true, all_varchar=true, union_by_name=true)"


def columns(con, path: str) -> list:
    """Column names of a source (header only; no values)."""
    return [r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {csv(path)}").fetchall()]


def pick(cols, exact=(), pattern=None):
    """First column found by exact name (case-insensitive), else by regex. None if absent."""
    low = {c.lower(): c for c in cols}
    for name in exact:
        if name.lower() in low:
            return low[name.lower()]
    if pattern:
        for c in cols:
            if re.search(pattern, c, re.IGNORECASE):
                return c
    return None
