"""T3 · step 0: can we read every source from S3? Prints column NAMES and PASS/FAIL only
(no values, safe to share). Usage, from ~/cx-pulse with the venv active:
    python src/t3_check_access.py
"""
import time

import t3_config as C

SOURCES = {
    "customers": C.CUSTOMERS,
    "bss_mobile": C.BSS_MOBILE,
    "bss_maxbox": C.BSS_MAXBOX,
    "voice_cdr": C.VOICE_CDR,
    "up_mobile (1 day)": C.UP_MOBILE.replace("*", "2026-12-02"),
    "up_maxbox (1 day)": C.UP_MAXBOX.replace("*", "2026-12-05"),
    **{f"kpi_{t}_daily": p for t, p in C.KPI_DAILY.items()},
    "incidents": C.INCIDENTS,
    "incidents_sites": C.INCIDENTS_SITES,
    "reclamations_mobile": C.RECLA_MOBILE,
    "reclamations_maxbox": C.RECLA_MAXBOX,
}


def main():
    con = C.connect()
    failed = 0
    for name, path in SOURCES.items():
        t = time.time()
        try:
            cols = C.columns(con, path)
            print(f"PASS {name} ({time.time() - t:.0f}s): {', '.join(cols)}", flush=True)
        except Exception as e:  # noqa: BLE001 - report and keep going
            failed += 1
            first = (str(e).splitlines() or [""])[0][:200]
            print(f"FAIL {name}: {type(e).__name__}: {first}", flush=True)
    n, nd = con.execute(f"SELECT count(*), count(DISTINCT msisdn) FROM {C.csv(C.CUSTOMERS)}").fetchone()
    print("PASS customers 109,465 unique" if (n, nd) == (109_465, 109_465) else "FAIL customers count differs")
    print("ALL SOURCES READABLE" if not failed else f"{failed} source(s) failed")


if __name__ == "__main__":
    main()
