# T3 · run list on EC2

Run from `~/cx-pulse` with the venv active. Paste back **only** PASS / WARN / FAIL lines, column
names, timings, correlation numbers and error messages. Never data values or rows.

## Setup (once per new instance)

```bash
cd ~/cx-pulse
source ~/.venvs/odc-hackathon/bin/activate
pip install -U duckdb pyarrow pandas
ls src/t3_*            # 6 files: config, check_access, aggregate, qoe_formula, make_submission, check
free -h; nproc; df -h ~
```

Settings adapt to the machine. The first line of each run prints `[duckdb] memory_limit=… threads=… spill_cap=…`.
If T1 is running a job at the same time: `export T3_MEMORY_LIMIT=4GB` (about half of what's free).

## Order (fast stages first, so v1 can go out before the long session runs finish)

| # | Command | Expect | Time |
|---|---------|--------|------|
| 1 | `python src/t3_check_access.py` | `ALL SOURCES READABLE`, 109,465 unique | 1–3 min |
| 2 | `python src/t3_aggregate.py customers home_site site_kpi incidents voice` | PASS lines; site_kpi prints which column each KPI used | 10–25 min |
| 3 | `nohup python src/t3_aggregate.py data_mobile data_maxbox > ~/cx-work/t3/sessions.log 2>&1 &` | starts in background; follow with `tail -f ~/cx-work/t3/sessions.log` | 30–90 min |
| 4 | `python src/t3_qoe_formula.py 0` | coverage per component, `every customer scored: PASS` | <1 min |
| 5 | `python src/t3_make_submission.py v1` | `PASS wrote …/t3_v1.csv` → **upload v1** (site + voice only) | <1 min |
| 6 | `python src/t3_check.py` | table of correlations (send it to Claude) | 1–2 min |
| 7 | when the sessions log says `data_maxbox done`: rerun 4 → 5 with `v2`, then 6 | | |
| 8 | `python src/t3_qoe_formula.py 0.4` → `make_submission v3` | weakest-link version | |

Steps 4–5 work at any time. The formula uses whatever aggregates exist so far and re-weights over the rest.
Step 3 can start right after step 1 if the machine has room (both write different files).

## If something fails

* A session run stopped (crash or disconnect): rerun the same command. Finished batches are kept in
  `~/cx-work/t3/sessions_<product>/` and skipped.
* A WARN on a column: send the line (it contains column names only).
* `Out of Memory`: `export T3_MEMORY_LIMIT=…` lower, and/or `export T3_THREADS=2`, then rerun.
* Disk: `df -h ~`. Spill files are in `~/cx-work/t3/tmp` and can be deleted when nothing is running.
* Never stop the instance while step 3 runs.

## Morning plan (14 Dec). Final pick on the hub by 11:30. Start by 8:00 at the latest.

Rule from the 2 a.m. freeze: **only ONE heavy T3 job at a time**, capped at 45% of RAM.

| Time | Do | Command |
|---|---|---|
| ~7:30 | Reboot the instance (tell T1), reconnect VS Code | AWS console → EC2 → Reboot |
| | Set up the terminal | `cd ~/cx-pulse && source ~/.venvs/odc-hackathon/bin/activate` |
| | Cap memory (45% of RAM, automatic) | `export T3_MEMORY_LIMIT=$(awk '/MemTotal/{printf "%dMB", $2/1024*0.45}' /proc/meminfo)` |
| | See what survived | `ls ~/cx-work/t3/` |
| | Redo the fast stages only if a file is missing | `python src/t3_aggregate.py customers home_site site_kpi incidents voice` |
| ~8:00 | **v1**, then upload it | `python src/t3_qoe_formula.py 0 && python src/t3_make_submission.py v1` |
| | Long job, alone, in the background | `nohup python src/t3_aggregate.py data_mobile data_maxbox > ~/cx-work/t3/sessions.log 2>&1 &` |
| | Check on it every 15 min | `tail -n 5 ~/cx-work/t3/sessions.log` |
| when it says `data_maxbox done` | **v2**, upload, then check | `python src/t3_qoe_formula.py 0 && python src/t3_make_submission.py v2 && python src/t3_check.py` |
| next | **v3** (weakest link), upload | `python src/t3_qoe_formula.py 0.4 && python src/t3_make_submission.py v3` |
| 11:00–11:30 | Select the best version on the hub; add README_T3.md to the team README | |

If the reboot doesn't bring SSH back within 5 min: launch a new workspace (Service Catalog, as before),
copy the six files again and start from the top of this table.
