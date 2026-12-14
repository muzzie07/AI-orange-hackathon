# CX Pulse: Orange AI Hackathon 2026 (TSYP14)

Our team's entry for the **CX PULSE: AI for Customer Experience** challenge (Orange Digital Center Tunisia × IEEE Tunisia Section).
The goal is to measure each customer's experience on the Orange Tunisie network, link it to churn and complaints, and say who to act on first.

> **No data in this repository.** The competition data is confidential and stays in the organizers' AWS account (eu-north-1).
> This repo holds code and documentation only. Every script reads S3 in place and writes its outputs to `~/cx-work/` on the EC2 workspace, never into the repo.

## What's here

| Folder | Content |
|---|---|
| `src/` | **T3 · QoE score.** An explainable formula with no ML, from 0 to 100 per customer: DuckDB aggregation of SmartCare calls and sessions, home-site radio KPIs and incidents → sub-scores → a location-neutral final score (v3) |
| `app/` | **T4 · CX Pulse web app** (Streamlit + pydeck): a map of sites and governorates, a customer view (T1 churn risk, T2 next-contact reason, T3 QoE and its drivers), and action lists (who to call, which sites to fix, which segments to target) with their formulas |
| `docs/` | `T3_METHOD.md` (formula, parameters, weights, reasons), `T3_RUNBOOK.md` (run order on EC2), `T3_OUTPUT_FOR_APP.md` (output columns), `APP.md` (how to run the app, action formulas, demo script) |

T1 (churn) and T2 (typology) models were built by teammates on the EC2 workspace. Their code lives there, in `~/cx-pulse/src/`.

## Run it (on the EC2 workspace)

```bash
source ~/.venvs/odc-hackathon/bin/activate
cd ~/cx-pulse
pip install -r requirements.txt

# T3: QoE score
python src/t3_check_access.py            # every S3 source readable (prints column names only)
python src/t3_aggregate.py all           # S3 -> per-customer and per-site counts (~/cx-work/t3)
python src/t3_qoe_formula.py 0           # sub-scores and raw score
python src/t3_qoe_v3.py                  # location-neutral final score
python src/t3_make_submission.py v3      # -> ~/cx-work/submissions/t3_v3.csv (checked against the hub format)

# T4: web app (after T1/T2/T3 outputs exist in ~/cx-work/outputs/)
python app/build_app_data.py
bash app/run.sh                          # http://127.0.0.1:8501, viewed through the SSH tunnel
```

## T3 in one paragraph
Raw network quality turned out to be *higher* for churners. City customers get the best network and also the most competing offers. So the final score measures experience **relative to what is normal for the customer's place**:
- **40%**: the customer's own calls and data sessions vs neighbours on the same site
- **40%**: the home site's radio quality in Oct–Nov vs the same site in spring
- **20%**: outages vs the governorate average

Each part is converted to standard units (z-scores) within the product, then `score = 50 + 15 × weighted z`, clipped to 0–100. On the public leaderboard, this changed the correlation from −0.11 to +0.04. Full details are in [`docs/T3_METHOD.md`](docs/T3_METHOD.md).

## Rules we followed
- Data never left AWS. Nothing was downloaded, nothing was pushed to Git, and no data was shared with external AI tools. AI assistants saw only code, column names from the official dictionary, and error messages.
- The app shows pseudonymized tokens only (`MSI_…`, `Zxx_####`). It listens on localhost and has no export.
