## T3 · QoE score (0–100), method note

**What it is:** a weighted formula built from network quality only (QoS and QoE parameters). It has
no model and fits nothing. Rerun it with:

```bash
python src/t3_aggregate.py all          # S3 -> counters (Parquet in ~/cx-work/t3)
python src/t3_qoe_formula.py 0          # counters -> score (~/cx-work/outputs/out_t3_qoe.parquet)
python src/t3_make_submission.py v1     # -> ~/cx-work/submissions/t3_v1.csv
```

Every step is deterministic: the same inputs produce the same CSV.

### 1. One rule turns each parameter into a 0–100 sub-score

Each event (call, data session, cell-day) is classed **good**, **degraded** or **bad** using the
data dictionary's thresholds, or the challenge's example thresholds where the dictionary has none. Then:

`sub = 100 × (good + 0.5 × degraded) / n`

A customer with few events is pulled toward the product's average (empirical Bayes):
`(100 × (good + 0.5 × degraded) + k × prior) / (n + k)`, with k = 5 for calls and k = 10 for data sessions.
This way, one failed call does not drop a customer to 0.

**Why rates and never volumes:** the hidden pairs are matched on traffic, so how much someone uses
the network says nothing about their experience. Counts serve only as denominators.

### 2. Parameters and weights

**Mobile.** Blocks: voice 30 · data 40 · home-site radio 15 · home-site outages 15

| Block | Parameter (source) | Weight | Good / degraded / bad | Why |
|---|---|---|---|---|
| Voice | Call setup success (CDR `connection_status`; `user_failure` excluded) | 35 | success / – / failure | A call that won't connect is the most visible failure |
| Voice | Call retention (CDR `wireless_drop_time_ms`) | 35 | no drop / – / radio drop | Dropped calls drive complaints |
| Voice | Setup delay (MO `alerting_time_ms`) | 30 | ≤3 s / 3–6 s / >6 s | Waiting for the ring is felt directly |
| Data | Latency (`dl_rtt_us`/1000; `dl_delay_ms` is not latency) | 15 | ≤50 / 50–100 / >100 ms | Responsiveness |
| Data | Throughput relative to the median of the same radio tech (sessions ≥1 MB) | 25 | ≥80 % / 50–80 % / <50 % | Speed compared with what the network normally gives |
| Data | TCP retransmission + packet loss | 10 | ≤2/1 % · ≤5/3 % · above | Hidden cause of slowness |
| Data | Web success (`get_success/get_requests`) | 7.5 | ratio | Pages that fail |
| Data | Page response | 7.5 | ≤1 s / 1–3 s / >3 s | |
| Data | Streaming: success 20 · start-up 20 · stalls 40 · low definition 20 | 20 | start-up ≤2 s / 2–5 s / >5 s | Weights from the challenge's example |
| Data | Messaging delay | 5 | ≤1 s / 1–3 s / >3 s | |
| Data | Radio technology used | 10 | 4G/5G / 3G / 2G | Being pushed down to 2G/3G is a coverage problem |
| Site radio | Home site (BSS `site`), every cell, every day in Oct–Nov, dictionary thresholds: voice (2G/3G CSSR and drop, TCH blocking, CSFB) 30 · access (E-RAB, RRC, SgNB, DRB setup) 25 · stability (drop rates, CQI) 20 · speed (user throughput, PRB load, radio delay) 25 | 100 | per KPI, from the dictionary | Covers customers with few personal measurements |
| Site outages | Days with a major or critical incident on the home site, Oct–Nov | 100 | each day costs 10 points | Outages are what customers remember |

**Maxbox (5G fixed-wireless box).** Split from the challenge: availability 40 · stability 30 · throughput 30

| Block | Parameters (weights) |
|---|---|
| Availability | home-site outage days 50 · site access KPIs 25 · web success 25 |
| Stability | retransmission + loss 30 · streaming 30 · site stability KPIs 20 · latency 20 |
| Throughput | relative throughput 50 · site speed KPIs 30 · radio technology (5G good, 4G degraded) 20 |

### 3. Combining

* Inside a block, the weighted mean uses only the parameters this customer has, re-weighted to sum
  to 100%. Blocks are combined the same way.
* **Weakest link** (version with λ > 0): `score = (1 − λ) × weighted mean + λ × worst block`. One
  broken service ruins the experience even when the others are fine.
* Fallback chain: personal measurements → home-site KPIs and outages → a documented neutral value
  (the product's median score) when nothing at all is measured.

### 4. Windows and data notes

* The hidden churners left in **November**, so site KPIs and outages cover **Oct 1 → Nov 30**.
  Calls cover 12/11 → 09/12. Mobile sessions cover 22/11 → 10/12. Maxbox sessions are only available
  for 01/12 and 03 → 08/12.
* Home site = the BSS `site` of the latest month. Cells are mapped to sites by the first 8
  characters of the cell name.
* `degradation_flag` is not used: it is a label, not a measure.
* The 4G daily throughput is in Mbit/s and the 5G daily throughput is in kbit/s; the thresholds
  are converted to match.

### 5. Checks (aggregate numbers only)

`t3_check.py` reports Pearson and Spearman correlations of the score and of each block against two
proxies: the October churn flag and November complaint contacts. The weights were set by hand,
with the reasons above. The proxies only confirm that each block points the right way.

## v3, the final score: location-neutral QoE (`src/t3_qoe_v3.py`)

**What we learned.** The raw formula above (v1/v2) came out *higher* for churners, both on the
leaderboard and against October churn. Customers in cities get the best network **and** the most
competing offers, and the hidden pairs are matched on product, offer, tenure and traffic, not on
place. A raw quality level therefore partly measures "lives in a city". A customer judges their
experience against what is normal where they live and against what they are used to, so v3
scores exactly that:

| Part | Weight | What it measures | Why |
|---|---:|---|---|
| personal | 40 | the customer's own voice + data sub-scores (same weights as above) minus those of the other customers of the same product on the same home site (leave-one-out, pulled to the governorate average with weight 10) | a phone or box that does worse than its neighbours: indoor coverage, device, placement |
| trend | 40 | home-site radio quality in Oct–Nov minus the **same site in spring** (Mar–May), KPI by KPI with the dictionary thresholds, minus the governorate's average change | "my network got worse than usual" (the experience gap that makes people leave); cancels everything fixed about the place |
| outage | 20 | home-site outage sub-score (major/critical incidents, Oct–Nov) minus the governorate average | outages that neighbours elsewhere in the region did not have |

Each part is put in standard units inside the product (z-score), a missing part counts as normal (0):

```
score = 50 + 15 × Σ (w × z) / Σ w        clipped to 0–100
```

**Safety rule (a direction check, nothing is fitted):** a part is kept for a product only if it
moves the right way with October churn (Pearson with "stayed in October" > 0). The script prints
the check and which parts were kept.

Reproduce: `python src/t3_aggregate.py all` (every stage, site_base and site_geo included),
`python src/t3_qoe_formula.py 0`, `python src/t3_qoe_v3.py`, `python src/t3_make_submission.py v3`.
