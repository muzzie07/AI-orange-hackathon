"""T3 · sanity check against two PROXIES of the hidden target (numbers only, safe to share):
  stayed_oct    1 - churn flag of the latest BSS month (October)
  no_contact    1 if the customer has no contact in reclamations during November
Prints Pearson / Spearman of the score and of each block with each proxy, per product.
Positive = the score points the right way (better QoE, fewer churners / contacts).
The weights are NOT fitted on this: it only checks directions and compares versions.
Usage:  python src/t3_check.py
"""
import pandas as pd

import t3_config as C
from t3_aggregate import _month_key


def corr(x, y, spearman=False):
    """Pearson, or Spearman (= Pearson of ranks), on rows where both exist. No scipy needed."""
    m = x.notna() & y.notna()
    x, y = x[m].astype(float), y[m].astype(float)
    if spearman:
        x, y = x.rank(), y.rank()
    return x.corr(y)


def proxies(con):
    month_key = _month_key()
    churn = con.execute(f"""
        SELECT msisdn, 1 - arg_max(TRY_CAST(churn AS INTEGER), mkey) AS stayed_oct FROM (
          SELECT msisdn, churn_mobile AS churn, {month_key} AS mkey FROM {C.csv(C.BSS_MOBILE)}
          UNION ALL
          SELECT msisdn, churn_max AS churn, {month_key} AS mkey FROM {C.csv(C.BSS_MAXBOX)})
        WHERE mkey IS NOT NULL GROUP BY msisdn""").df()
    contacted = []
    for path in (C.RECLA_MOBILE, C.RECLA_MAXBOX):
        cols = C.columns(con, path)
        d = C.pick(cols, ["creation_date", "date_creation", "date"], r"date")
        contacted.append(con.execute(f"""
            SELECT DISTINCT msisdn FROM {C.csv(path)}
            WHERE left(CAST("{d}" AS VARCHAR), 7) = '2026-11'
               OR CAST("{d}" AS VARCHAR) LIKE '__/11/2026%'""").df())
    contacted = pd.concat(contacted).drop_duplicates()
    return churn, set(contacted.msisdn)


def main():
    res = pd.read_parquet(C.OUTPUTS / "out_t3_qoe.parquet")
    churn, contacted = proxies(C.connect())
    res = res.merge(churn, on="msisdn", how="left")
    res["no_contact"] = (~res.msisdn.isin(contacted)).astype(int)
    cols = ["score"] + [c for c in res if c.startswith("b_")]
    for product, f in res.groupby("product"):
        print(f"\n{product}: {len(f)} customers, stayed_oct known for {f.stayed_oct.notna().mean():.0%}")
        print(f"  {'':<16} {'stayed P':>9} {'stayed S':>9} {'nocont P':>9} {'nocont S':>9}")
        for c in cols:
            if f[c].notna().sum() < 100:
                continue
            r = [corr(f[c], f[t], sp) for t in ("stayed_oct", "no_contact") for sp in (False, True)]
            print(f"  {c:<16} " + " ".join(f"{x:9.4f}" for x in r))


if __name__ == "__main__":
    main()
