# CX Pulse · T4 web app (Orange AI Hackathon 2026 · CX PULSE)

One web app for Orange Tunisie's **customer care, network and marketing teams**. It puts the three
team models on one screen:

- **T1**: churn risk.
- **T2**: the likely reason for the customer's next contact.
- **T3**: the experience (QoE) score and what drives it.

It turns them into **actions**, with the numbers and the formula behind each one.

## Where it runs

| | |
|---|---|
| EC2 instance name | `<fill in: name shown in the EC2 console>` |
| EC2 instance ID | `<fill in: i-…>` |
| Region | eu-north-1 (Amazon Linux 2023, user `ec2-user`) |
| Code folder | `/home/ec2-user/cx-pulse/app` (T3 code it reuses: `/home/ec2-user/cx-pulse/src`) |
| Python env | `~/.venvs/odc-hackathon` |
| Port | **8501**, bound to `127.0.0.1` only. You view it through the SSH tunnel; nothing is exposed publicly |

## Start it (4 commands)

```bash
source ~/.venvs/odc-hackathon/bin/activate
cd ~/cx-pulse
pip install -r app/requirements.txt          # streamlit, pydeck, pandas, pyarrow, duckdb
python app/build_app_data.py                 # ~2-5 min, builds ~/cx-work/app/*.parquet
bash app/run.sh                              # serves http://127.0.0.1:8501
```

On the laptop, VS Code Remote-SSH (host `odc-hackathon`) forwards port 8501. Open `http://localhost:8501`.
If the port does not appear by itself, open the Ports tab, choose Forward a Port, and enter 8501.

`build_app_data.py` must run after the team pipelines, because it reads their outputs:

- `~/cx-work/outputs/out_t1_churn.parquet` (T1: churn score per `msisdn`);
- `~/cx-work/outputs/out_t2_next_contact.parquet` (T2: predicted typology per customer or contact);
- `~/cx-work/outputs/out_t3_qoe.parquet` and the T3 site aggregates in `~/cx-work/t3/`. To rebuild them, run
  `python src/t3_aggregate.py all`, `python src/t3_qoe_formula.py 0` and `python src/t3_qoe_v3.py`.

### S3 inputs (read in place with DuckDB; nothing is downloaded)

The paths below are under `s3://odc-hackathon-tn-2026-assets/Data/lot_teams/`:

- `inventaire/inventaire_sites.csv`: site coordinates (rounded to about 1 km) and governorate.
- `bss/bss_mobile_2026.csv` and `bss/bss_maxbox_2026.csv`: home site, offer and tenure (the latest month per customer).
- `reclamations/reclamations_mobile_2026.csv` and `reclamations/reclamations_maxbox_2026.csv`: contacts in October and November.

The typology labels come from `s3://odc-hackathon-tn-2026-assets/Data/competition/t2_typology/typologies.csv`.
The radio KPIs, incidents and SmartCare sessions reach the app through the T3 aggregates.

## What is in the app

| Tab | For | What it shows |
|---|---|---|
| **Map** | network, management | Site bubbles and governorate bubbles. Size = customers. Colour = churn risk (T1), QoE (T3), raw network quality, radio change vs spring, outage days, technical complaints or fix priority. Hovering a bubble shows its numbers, and a table lists the worst sites. |
| **Customer view** | care | Type a token (MSI_…) to see the churn-risk percentile (T1), the likely next contact as a code and label with its model probability (T2), and the QoE score vs normal (T3). It also shows the 3 drivers of the score, the weakest measured parameters, the home site (radio now and vs spring, outages, contacts) and a recommended action sentence. |
| **Actions** | care, network, marketing | **Who to call first**, **Which sites to fix first** and **Which segments to target**. Each list comes with its formula. |
| **Method** | everyone | The sources, which block comes from which task, and why the QoE score is "vs normal". |

Filters in the sidebar: product (Mobile / Maxbox) and governorates.

### Formulas behind the actions

- **Call priority** = churn-risk percentile (T1) × (100 − QoE (T3)) / 100. It puts customers who are likely to leave and also
  have a bad experience at the top. A missing QoE counts as 50.
- **Fix priority** (per site) = customers at risk × network issue, where:
  - customers at risk = customers in the top 20 % of churn risk or with QoE < 40;
  - network issue = outage days / 10 + radio-quality points lost since spring / 10 + share of bad radio.
- **Segments** = product × governorate × experience band (poor < 40 ≤ normal < 60 ≤ good), sorted by the number of
  customers in the top 10 % of churn risk. The suggested play depends on the band:
  - poor: network fix + retention offer;
  - normal: care call + offer;
  - good: retention offer, because the network is not the issue.
- **QoE (T3)**: explainable formula, no machine learning. 50 = normal for the customer's place. The parts are the customer's own experience vs
  neighbours on the same site, the site vs its own spring level, and outages vs the governorate. Raw quality is higher
  in cities, where competition is also stronger, so raw quality alone ranks churners *higher*. Scoring against what is normal
  for the place turned the public leaderboard score from −0.11 to **+0.04**. The details are in `README_T3.md`.

## Privacy and rules

- Tokens only (MSI_…, Zxx_####). No re-identification.
- The data stays in the team's AWS account. The app runs on the EC2, listens on `127.0.0.1` and is seen only through the
  SSH tunnel.
- It has **no export**: there is no download button, and the table toolbars (CSV download) are hidden.
- The precomputed tables in `~/cx-work/app/` stay on the EC2 and are deleted with the workspace at the end of the event.

## Demo video script (3–5 min)

| Time | Show | Say |
|---|---|---|
| 0:00–0:30 | Header KPI cards | "CX Pulse puts T1 churn risk, T2 next-contact reason and T3 experience on one screen, for care, network and marketing." |
| 0:30–1:30 | Map. Colour by QoE, then churn risk, then outage days. Hover a red site. Switch to Governorates | "Each bubble is a site. Here are the customers, risk, QoE and outages of this one. The worst sites are listed below." |
| 1:30–2:30 | Customer view. Pick a high-priority customer | "Churn risk in the top <X> %, will likely call about <T2 label>, experience <QoE>/100, mostly because <weakest driver>. Recommended action: <action shown>." |
| 2:30–3:30 | Actions. Call list (slider), then Sites to fix, then Segments, opening a "How the list is ranked" expander | "Care calls these 100 first. Network fixes these 20 sites, which carry N customers at risk. Marketing targets this segment with this offer. Every number has its formula." |
| 3:30–4:00 | Method tab | "The QoE is location-neutral, which is why it correlates the right way with churn. Data never leaves the workspace: no export, and tokens only." |
