"""T3 · out_t3_qoe.parquet -> ~/cx-work/submissions/t3_<version>.csv (msisdn,score).

Refuses to write a file the hub would reject. Usage:  python src/t3_make_submission.py v1
"""
import sys

import pandas as pd

import t3_config as C


def main(version):
    sub = pd.read_parquet(C.OUTPUTS / "out_t3_qoe.parquet", columns=["msisdn", "score"])
    ids = pd.read_parquet(C.OUT / "customers.parquet", columns=["msisdn"]).msisdn
    assert len(sub) == 109_465, "row count is not 109,465"
    assert sub.msisdn.is_unique, "duplicate msisdn"
    assert set(sub.msisdn) == set(ids), "ids differ from customers.csv"
    assert sub.score.notna().all(), "missing scores"
    assert sub.score.between(0, 100).all(), "score outside 0-100"
    C.SUBMISSIONS.mkdir(parents=True, exist_ok=True)
    path = C.SUBMISSIONS / f"t3_{version}.csv"
    (sub.assign(score=sub.score.round(4)).sort_values("msisdn")
        .to_csv(path, index=False, encoding="utf-8", lineterminator="\n"))
    print(f"PASS wrote {path} ({len(sub)} rows, header msisdn,score)")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "v1")
