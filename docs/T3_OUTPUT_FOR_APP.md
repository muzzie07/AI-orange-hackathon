# T3 → T4 hand-off: the QoE score file for the app

**File (on EC2):** `~/cx-work/outputs/out_t3_qoe.parquet`. It has one row per customer (109,465 rows)
and is rewritten each time `python src/t3_qoe_formula.py` runs. To freeze the version we submitted,
copy it, e.g. `cp out_t3_qoe.parquet out_t3_qoe_v2.parquet`.

```python
import pandas as pd
qoe = pd.read_parquet("~/cx-work/outputs/out_t3_qoe.parquet")
```

Everything stays on EC2. The app shows tokens (`MSI_…`) only, never tries to re-identify anyone,
and is never fed to a public AI service.

## Columns

All scores run from 0 (very bad) to 100 (very good). **Empty (NaN) means not measured for this
customer**, which is not the same as bad. Leave those out of the "what drives it" view.

| Column | Meaning |
|---|---|
| `msisdn` | Customer token |
| `product` | `mobile` or `maxbox` |
| `score` | **Final QoE score (v3, location-neutral)**, the one submitted: 50 = normal for the customer's place, below 50 = worse than normal |
| `score_raw` | The raw quality level (v2 formula), before making it location-neutral: good for a "network quality" map, not for churn |
| `r_personal`, `r_trend`, `r_outage` | The three v3 parts, in points vs. normal (negative = worse than normal; NaN = not measured): own experience vs. same-site neighbours, site Oct–Nov vs. spring, outages vs. governorate. Best "why" for a low score |
| `measured` | `True` if the score comes from measurements. `False` means nothing was measured, so the score is the product median: show it as "no data" rather than "average" |
| `b_*` | Block scores, the level to show first |
| `c_*` | Parameter scores, the level for drill-down ("why") |

### Blocks (`b_*`)

| Column | Product | Label EN | Label FR | Weight |
|---|---|---|---|---|
| `b_voice` | mobile | Calls | Appels | 30 |
| `b_data` | mobile | Mobile internet | Internet mobile | 40 |
| `b_site_radio` | mobile | Network quality at home site | Qualité réseau du site | 15 |
| `b_site_outage` | mobile | Outages at home site | Pannes sur le site | 15 |
| `b_availability` | maxbox | Availability | Disponibilité | 40 |
| `b_stability` | maxbox | Stability | Stabilité | 30 |
| `b_throughput` | maxbox | Speed | Débit | 30 |

### Parameters (`c_*`)

A column is empty for products that don't use it: Maxbox has no call parameters.

| Column | Label EN | Label FR | Built from |
|---|---|---|---|
| `c_call_setup` | Calls connect | Appels aboutis | voice CDR |
| `c_call_retention` | Calls not dropped | Appels non coupés | voice CDR |
| `c_call_setup_delay` | Time to ring | Délai de sonnerie | voice CDR |
| `c_latency` | Responsiveness | Réactivité | data sessions |
| `c_throughput` | Speed vs network norm | Débit vs normal | data sessions |
| `c_transport` | Clean connection (retransmissions, loss) | Connexion propre | data sessions |
| `c_web_success` | Web pages load | Pages web réussies | data sessions |
| `c_web_page` | Web page speed | Rapidité des pages | data sessions |
| `c_streaming` | Video (start, stalls, definition) | Vidéo | data sessions |
| `c_messaging` | Messaging delay | Messagerie | data sessions |
| `c_radio_gen` | Network type (4G/5G vs 2G/3G) | Type de réseau | data sessions |
| `c_site_voice` | Voice quality at home site | Voix sur le site | 2G/3G/4G daily KPIs |
| `c_site_access` | Can connect at home site | Accès au réseau | 4G/5G daily KPIs |
| `c_site_stability` | Connection holds at home site | Stabilité du site | 4G/5G daily KPIs |
| `c_site_speed` | Speed and load at home site | Débit du site | 3G/4G/5G daily KPIs |
| `c_outage` | No major outages (Oct–Nov) | Pas de panne majeure | incidents |

## Suggested app views

* **Customer card:** the score, then the blocks as bars, then the **two lowest `c_*`** (skipping NaN)
  labelled "what hurts most". That last piece is the "explainable" part the jury asks for.
* **Bands:** use percentiles within each product (e.g. bottom 10% = "at risk"), not fixed cut-offs.
  Mobile and Maxbox scores are built from different parameters.
* **Site view:** group by home site to show where the network causes low scores. The home site is
  not in this file; ask T3 for `~/cx-work/t3/home_site.parquet` (msisdn, site_code) if you need it.
* The weights and the reasons for them are in the T3 section of the README. Link to it from the app.
