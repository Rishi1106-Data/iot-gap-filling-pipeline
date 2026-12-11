# IoT Weather-Sensor Gap-Filling Pipeline

Detects missing observations in IoT weather-sensor time series and reconstructs them,
choosing the method by gap length — with every filled value labelled by method and
confidence. Built during an internship at **ANNAM AI**, in two forms that live in this one repository:

| | Where | What it is |
|---|---|---|
| **A. Development / research pipeline** | `src/`, `run_pipeline.py`, `config/` | CSV in → CSV out. Model tournament, synthetic-gap accuracy evaluation, full audit reports. |
| **B. AWS production implementation** | `aws/production/` | Scheduled batch job: reads sensors from **DynamoDB**, reconstructs gaps, writes the filled rows back to DynamoDB. Docker + ECS Fargate + EventBridge Scheduler + Terraform. |

**Status:** Part B was deployed in production on ANNAM AI's AWS account during the internship.
Account-specific configuration has been removed from this public version.

> Earlier-generation AWS material (S3 CSV + Step Functions design) is retained under `aws/`,
> `infrastructure/`, `terraform/` and `Docs/`, clearly labelled as superseded — see
> [Legacy material](#legacy-material).

## Contents

- [1. Problem statement](#1-problem-statement)
- [2. How reconstruction works](#2-how-reconstruction-works)
- [3. Validation and auditability](#3-validation-and-auditability)
- [Results on the sample data](#results-on-the-sample-data)
  - [What was missing and how it was handled](#what-was-missing-and-how-it-was-handled)
  - [Model tournament (cross-validated MAE, lower is better)](#model-tournament-cross-validated-mae-lower-is-better)
  - [Accuracy on hidden gaps (synthetic-gap evaluation)](#accuracy-on-hidden-gaps-synthetic-gap-evaluation)
  - [Example: a long gap rebuilt from a neighbouring sensor](#example-a-long-gap-rebuilt-from-a-neighbouring-sensor)
- [Interactive dashboard](#interactive-dashboard)
- [4. Evolution of the project](#4-evolution-of-the-project)
- [5. AWS production architecture](#5-aws-production-architecture)
- [6. Repository structure](#6-repository-structure)
- [7. Local setup (development pipeline)](#7-local-setup-development-pipeline)
- [8. AWS production setup](#8-aws-production-setup)
- [9. Testing](#9-testing)
- [10. Limitations](#10-limitations)
- [11. Future improvements](#11-future-improvements)
- [Legacy material](#legacy-material)

---

## 1. Problem statement

Weather stations should report every 5 minutes, but readings go missing because of
connectivity loss, power cuts, hardware faults, or firmware issues. Downstream analytics,
dashboards and models need a complete, regularly spaced series — but silently inventing
data is worse than having holes. This project fills what can be filled defensibly,
**marks every filled value**, and leaves the rest unresolved.

## 2. How reconstruction works

**Gap detection.** Timestamps are rounded to the sampling interval (auto-detected as the
modal spacing; 5 min by default), de-duplicated, and placed on a complete regular grid.
A slot is *missing* when the reference variable is empty (`CorrectedTemp` in the local
config, `CurrentTemperature` in production).

**Gap classification** (by consecutive missing slots; local thresholds are configurable in
`config/*.yaml → gaps`, production uses the same 1 / 5 split in code):

| Gap | Size | Method | Confidence label |
|---|---|---|---|
| Isolated | 1 slot | Time interpolation (limit 1) | High |
| Medium | 2–5 slots | ML regression, filled iteratively | Medium |
| Long | > 5 slots | Blend of nearby-sensor trajectories, anchored to the target's own values either side of the gap; weighted by neighbour reliability, distance and coverage | Medium if exactly two neighbours contributed, otherwise Low |
| Not enough information | any | **Left empty**: marked `unresolved` in the local output; in production counted in the metadata and **not written** to the sensor table | unknown |

**ML approach.** Features per variable: calendar (hour, weekday, month), lagged and
rolling statistics built only from *original* readings (no leakage from filled values) and
the neighbours' concurrent readings. Candidate models: **XGBoost, LightGBM, Random Forest, KNN**.

- *Development pipeline:* a tournament picks the best model per variable using
  `TimeSeriesSplit` cross-validation; winners are saved (`train_mode: true`) or re-loaded (`false`).
- *Production:* the tournament is skipped. A predetermined model per variable
  (`PRODUCTION_MODEL_MAP` in `aws/production/config.py`: temperature → XGBoost,
  humidity & pressure → LightGBM, wind speed → Random Forest) is fitted once per sensor, and only
  for variables that actually have medium gaps. Setting `PRODUCTION_MODE=false` /
  `CV_ENABLED=true` restores the tournament + cross-validation path.

**Rainfall** is handled conservatively. In production a missing value is set to 0 only when there is
observed evidence of a dry period — at least one genuinely observed value within ±3 slots of the
target series or from a neighbour at the same slot — and no observed value is positive. Missing
values are never read as "dry", zeros the rule assigns are not reused as evidence for later slots,
and slots that could not be reconstructed never receive a rainfall value.

**Post-processing.** Values are clipped to physically plausible ranges and a continuity
correction pulls filled values that jump too far from their neighbours back toward them
(thresholds in the config files).

## 3. Validation and auditability

Every output row carries `gap_type`, `gap_id`, `gap_size`, `filled_flag`,
`imputation_method` (`original` / `interpolation` / `model` / `neighbor` / `unresolved`)
and `confidence_level`. Original readings are never overwritten.

**What production persists.** Original sensor observations are the source of truth. Only
*successfully reconstructed* rows (`imputation_method` of `interpolation`, `model` or `neighbor`
**and** a non-null reference value) are written to the sensor table, each flagged `filled_flag = 1`.
Unresolved slots are never written; they are counted in the reconstruction metadata instead
(`GapCount` = all gap slots, `FilledCount`, `UnresolvedCount`) and logged to CloudWatch.
`filled_flag` itself keeps its meaning (0 = original, 1 = non-original); the production writer decides
what to persist from the reconstruction method and the reference value. On every read, rows this
pipeline wrote earlier (`filled_flag = 1`, or a reconstruction/`unresolved` `imputation_method`) are
excluded from the target and neighbour series, so a later run never trains on, or reconstructs from,
its own earlier output. The incremental "new data?" check likewise looks only at the newest original
item. (The optional S3 debug dump, off by default, contains the full in-memory frame including
unresolved rows; it is never the sensor table.)

- **Development pipeline** additionally runs a *synthetic-gap evaluation*: it trains on the first
  80 % of the timeline, masks artificial gaps (sizes 1, 2, 3, 5) in the held-out tail, and reports
  MAE / RMSE / R² / bias per variable and gap size, plus an MAE-vs-gap-size plot.
- **Production** does **not** run that evaluation (the `RUN_EVALUATION` flag in `config.py` is
  defined but not wired to any code). Its safeguards are clipping, continuity correction, the
  provenance columns, and the offline evaluation done with the development pipeline.

## Results on the sample data

All numbers in this section come from one run of the **development pipeline** on the sample data
(`python run_pipeline.py --config config/config_sample.yaml`): target sensor **216**, neighbour
sensor **255**, 2026-04-04 to 2026-06-01, 5-minute grid. The raw reports are saved in
[`results/`](results/). They show how the method behaves on one sensor; they are **not**
live production performance and not an average over all 183 sensors. A re-run can differ slightly in
the last decimal place (library versions, model randomness).

### What was missing and how it was handled

Of 16,666 slots on the 5-minute grid, 10,260 were observed and **6,406 (38.4 %) were missing**, in
3,920 separate gaps (largest gap: 12 slots = 1 hour). **6,377 (99.5 %) were filled and labelled;
29 were left unresolved on purpose** and not written.

| Gap type | Size | Gaps | Slots | Method | Confidence |
|---|---|---|---|---|---|
| Isolated | 1 slot (5 min) | 2,389 | 2,389 | Time interpolation | High |
| Medium | 2–5 slots (10–25 min) | 1,494 | 3,747 | Machine learning | Medium |
| Long | > 5 slots | 37 | 270 → 241 filled | Neighbouring sensor | Low |
| Not enough information | any | – | 29 | Left empty | unknown |

![How the missing slots were handled](results/figures/slots_by_method.png)

### Model tournament (cross-validated MAE, lower is better)

Four candidates per variable (XGBoost, LightGBM, Random Forest, KNN), compared with time-ordered
cross-validation (`TimeSeriesSplit`, 5 splits) so a model is never tested on data older than what it
trained on. In this run **Random Forest had the lowest MAE for all six variables**; XGBoost was close
behind and KNN was clearly the weakest.

| Variable | Random Forest | XGBoost | LightGBM | KNN |
|---|---|---|---|---|
| CurrentTemperature | **0.279** | 0.299 | 0.362 | 1.193 |
| CorrectedTemp | **0.367** | 0.387 | 0.427 | 1.136 |
| CurrentHumidity | **0.745** | 0.785 | 0.874 | 1.720 |
| CorrectedHumidity | **0.731** | 0.768 | 0.839 | 1.648 |
| AtmPressure | **0.232** | 0.243 | 0.377 | 1.188 |
| WindSpeed | **5.199** | 5.290 | 5.260 | 5.301 |

![Model tournament](results/figures/model_comparison_mae.png)

The production job does not repeat this tournament; it uses one fixed model per variable
(`PRODUCTION_MODEL_MAP` in `aws/production/config.py`: temperature → XGBoost, humidity and pressure →
LightGBM, wind speed → Random Forest). In this sample run the tournament winners are not the same as that map
(the gaps between the top models are small).

### Accuracy on hidden gaps (synthetic-gap evaluation)

The pipeline trains each variable's selected model on the first 80 % of the timeline, hides up to
150 randomly placed artificial gaps of each size (1, 2, 3 and 5 slots; seed 42) in the held-out last 20 %,
predicts them and compares with the true values. This scores the **machine-learning model** at every
gap size, including size 1, which the full pipeline would fill by interpolation. The number of hidden
readings scored per gap size is in the `n_samples` column of
[`evaluation_report.csv`](results/evaluation_report.csv) (98 to 481 depending on gap size).

| Variable | MAE (gap 1 → 5 slots) | RMSE (gap 1 → 5) | R² (range) |
|---|---|---|---|
| CurrentTemperature (°C) | 0.16 → 0.37 | 0.23 → 0.57 | 0.992 – 0.999 |
| CorrectedTemp (°C) | 0.28 → 0.37 | 0.43 → 0.53 | 0.989 – 0.993 |
| CurrentHumidity | 0.65 → 1.29 | 0.89 → 1.84 | 0.990 – 0.997 |
| CorrectedHumidity | 0.55 → 1.25 | 0.74 → 1.84 | 0.990 – 0.998 |
| AtmPressure | 0.09 → 0.18 | 0.22 → 0.38 | 0.983 – 0.992 |
| WindSpeed | 5.4 → 5.2 | 7.1 → 6.7 | −0.10 – −0.08 |

![Temperature error by gap size](results/figures/temperature_mae_by_gap_size.png)

**Temperature, humidity and pressure are reconstructed well (R² above 0.98). Wind speed is not:**
its R² is below zero, meaning the model does no better than predicting the average, so wind speed
cannot be predicted reliably from the other variables, and its reconstructed values should not be trusted.
The evaluation only covers gaps up to 25 minutes; it does not score the neighbour-based method
for long gaps, which is why those rows carry a Low confidence label.

### Example: a long gap rebuilt from a neighbouring sensor

A 12-slot (1-hour) gap on 2026-04-10, 04:00–04:55, filled from sensor 255 and anchored to the
target's own readings either side. It is labelled `neighbor` with `Low` confidence.

![Neighbour reconstruction example](results/figures/neighbour_gap_example.png)

## Interactive dashboard

**[Open the dashboard on Tableau Public](https://public.tableau.com/app/profile/rishiraj.karn/viz/IoTWeather-SensorGap-FillingDashboard/1_SensorNetworkOverview)**

A four-page Tableau dashboard built from development-pipeline runs on **8 sensors**
(201, 203, 204, 205, 206, 216, 255, 256; April to early June 2026, 5-minute grid).
These are not live production figures and not the full 183-sensor fleet.

| Page | What it shows |
|---|---|
| 1. Sensor Network Overview | % of slots missing per sensor, the fill-method mix per sensor, and a sensor × day heatmap of missing slots |
| 2. What Was Missing | Gap-length distribution and an hour × weekday heatmap of missing slots, for one sensor or all |
| 3. Reconstruction Explorer | Any of 7 variables over time for one sensor, with every reading coloured by how it was filled |
| 4. Model Performance | MAE by gap size, R² per variable and the model tournament (sensor 216 only) |

Colours are the same on every page: grey = original reading, blue = interpolation,
orange = ML model, purple = neighbour sensor, red = unresolved.

### Page 1: Sensor Network Overview

![Dashboard page 1: Sensor Network Overview](dashboard/dashboard_overview.png)

### Page 2: What Was Missing

Shown for sensor 216; the *Select Sensor* dropdown switches to any sensor or to all 8.

![Dashboard page 2: What Was Missing](dashboard/dashboard_what_was_missing.png)

### Page 3: Reconstruction Explorer

Current temperature for sensor 216; the dropdowns switch the variable and the sensor.

![Dashboard page 3: Reconstruction Explorer](dashboard/dashboard_reconstruction_explorer.png)

### Page 4: Model Performance

![Dashboard page 4: Model Performance](dashboard/dashboard_model_performance.png)

The workbook (`dashboard/IoT_Gap_Filling_Dashboard.twbx`) and its data are in
[`dashboard/`](dashboard/). The sensor 216 figures there come from an earlier run than the
results section above, so a few counts differ slightly (for example, 23 unresolved slots
there and 29 here).

## 4. Evolution of the project

```
Development pipeline (CSV → CSV)
        ↓
Gap detection + reconstruction (interpolation / ML / neighbours)
        ↓
Model & strategy validation (tournament, synthetic-gap evaluation)
        ↓
Production optimisation (fixed model per variable, neighbour cache,
incremental watermarks, bounded look-back window, thread pool)
        ↓
DynamoDB integration (source and destination)
        ↓
Dockerisation
        ↓
AWS infrastructure as code (Terraform)
        ↓
Scheduled weekly production processing
```

## 5. AWS production architecture

Everything below is taken from the code in `aws/production/`.

```
EventBridge Scheduler  (cron(0 2 ? * MON *), UTC)
        │  ecs:RunTask
        ▼
ECS Fargate — ONE task (image from ECR, ENTRYPOINT run_batch.py, 2 vCPU / 8 GB)
        │
        ├─ Sensor discovery ........ scan WS_Spatial_Neighbors (list_sensors.py)
        │
        └─ per sensor (ThreadPoolExecutor, MAX_WORKERS=4):
              1. incremental check ........ WS_Reconstruction_Metadata watermark vs newest source timestamp
                                            → skip if nothing new
              2. read target series ....... DynamoDB Query on the table resolved from the sensor's MQTT topic
                                            (last LOOKBACK_DAYS=60 days); previously reconstructed rows are dropped
              3. fast gap check ........... skip if no missing slots / rainfall NaNs
              4. read neighbours .......... up to 3 from WS_Spatial_Neighbors, cached per batch run
                                            (original observations only)
              5. reconstruct .............. interpolation → ML → neighbour blending → clip / continuity
              6. write-back ............... ONLY successfully reconstructed rows, into the SAME source table, as
                                            conditional PutItems (a real reading is never overwritten);
                                            unresolved slots are counted, not written
              7. update metadata .......... WS_Reconstruction_Metadata: watermark + GapCount / FilledCount / UnresolvedCount
        │
        ▼
   DynamoDB (reconstructed rows, flagged filled_flag=1)      CloudWatch Logs (/ecs/annam-recon, 14 days:
                                                              per-sensor filled / unresolved lines)
                                                              └ metric filter + alarm when a run has "0 ok"
```

**AWS services actually used**

| Service | Role in this repo |
|---|---|
| **DynamoDB** | Primary store: reads sensor tables and the neighbour table; writes successfully reconstructed rows back (conditional `PutItem`); holds the per-sensor metadata table (watermark + filled/unresolved counts, created by Terraform). |
| **Docker / ECR** | `aws/production/Dockerfile` (python:3.11-slim); Terraform creates the ECR repository (scan-on-push, keep last 5 images). |
| **ECS Fargate** | Runs one task per scheduled run (`run_batch.py` loops over all sensors in a single process). |
| **EventBridge Scheduler** | Weekly trigger (Mondays 02:00 UTC) that launches the Fargate task directly. |
| **CloudWatch** | Container logs (`awslogs`, 14-day retention), per-sensor timing/status lines, a log metric filter and an alarm for fully failed runs (optional SNS action). |
| **IAM** | Terraform creates execution, task and scheduler roles; the task policy is scoped to `WS_*` / `SSMet_*` tables, the watermark table and the optional debug bucket (`iam_task_policy.json` is a reference copy). |
| **S3** | *Optional only.* A debug dump of the full filled dataset/reports when `S3_REPORT_ENABLED=true` (off by default). Terraform also applies public-access block, encryption and lifecycle rules to an **existing** bucket. |
| **Terraform** | `aws/production/main.tf` defines all of the above in one file. |

**Not used by production:** Step Functions and Lambda. `run_sensor.py` (single-sensor
debugging) and `list_sensors.py` (sensor discovery) are plain Python scripts; the
`lambda_handler` left in `list_sensors.py` is not deployed. Step Functions exists only in the
[legacy material](#legacy-material).

## 6. Repository structure

```
iot-gap-filling-pipeline/
├── README.md
├── requirements.txt            runtime deps — development pipeline
├── requirements-dev.txt        + AWS deps, pytest, moto (full test suite)
├── run_pipeline.py             CLI for the development pipeline
├── config/
│   ├── config_sample.yaml      runnable against sample_data/
│   └── config_1.yaml           template with placeholder paths
├── src/                        development pipeline (gap_analysis, interpolation, model_selection,
│                               neighbor_reconstruction, validation, main)
├── sample_data/                two real sensor exports (216 = target, 255 = neighbour)
├── results/                    result reports (CSV) and figures from the sample run
├── dashboard/                  Tableau workbook, its data (8 sensors) and the script that builds the data
├── tests/                      pytest suite (pipeline + AWS layers, AWS mocked with moto)
├── aws/
│   ├── production/             ★ current production implementation
│   │   ├── DEPLOY.md  Dockerfile  main.tf  iam_task_policy.json  requirements.txt
│   │   └── config.py  io_dynamo.py  list_sensors.py  reconstruct.py  run_batch.py  run_sensor.py
│   └── *.py, *.json, *.md      legacy S3 + Step Functions layer (superseded)
├── infrastructure/             legacy CLI deployment scripts (superseded)
├── terraform/                  legacy modular Terraform (superseded)
├── Docs/                       legacy design/runbook documents (superseded)
└── .github/workflows/deploy.yml  CI (tests on push/PR); legacy deploy job is manual-only
```

## 7. Local setup (development pipeline)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run_pipeline.py --config config/config_sample.yaml   # ~5 minutes on the sample data
```

Outputs are written to `outputs/sample/` (filled dataset, audit, evaluation,
neighbour-quality and model-selection reports, and the MAE-vs-gap-size plot); trained models go to
`models/sample/`. To run on your own sensor, copy `config/config_1.yaml` and set
`input_paths`, `neighbor_distances` (neighbour ids and distances in km), and `output_paths`.
Expected CSV columns include `TimeStamp` plus the variables listed under `continuous_variables`.

## 8. AWS production setup

Prerequisites: AWS CLI configured, Docker, Terraform ≥ 1.5, existing DynamoDB source tables
and neighbour table, and an existing S3 bucket (see limitations). Full walkthrough:
**[`aws/production/DEPLOY.md`](aws/production/DEPLOY.md)**.

**Configuration** — edit `aws/production/config.py` (table names, `TOPIC_TO_TABLE`, key names,
model map) and the `locals` block in `main.tf` (`subnet_ids`, `security_groups`, `output_bucket`;
the AWS account id is resolved automatically). Values marked `# CONFIRM` in `config.py` are inferred
table names that must be verified for your environment. Runtime overrides are environment variables:

| Variable | Default | Meaning |
|---|---|---|
| `AWS_REGION` | `us-east-1` | Region |
| `LOOKBACK_DAYS` / `START_DATE` | `60` / unset | Read window (`START_DATE` wins; `LOOKBACK_DAYS=0` = full history) |
| `INCREMENTAL_ENABLED` / `METADATA_TABLE` | `true` / `WS_Reconstruction_Metadata` | Skip sensors with no new data |
| `MAX_WORKERS` | `4` | Sensors processed in parallel |
| `NEIGHBOR_CACHE_ENABLED` | `true` | Reuse neighbour frames within a run |
| `PRODUCTION_MODE` / `CV_ENABLED` | `true` / `false` | Fixed model per variable vs. tournament + CV |
| `PERSIST_MODELS_ENABLED` / `MODEL_STORE_DIR` | `false` / `/tmp/annam_models` | Optional model reuse |
| `S3_REPORT_ENABLED` / `OUTPUT_BUCKET` | `false` / `annam-reconstructed` | Optional S3 debug dump |

**Docker** (the build context is `aws/production/`):

```bash
docker build -t annam-recon-worker aws/production
# Arguments go to run_batch.py. WARNING: with real credentials this reads AND WRITES your DynamoDB tables.
docker run --rm -e AWS_REGION=us-east-1 -e AWS_PROFILE=<profile> -v ~/.aws:/root/.aws:ro \
  annam-recon-worker --limit 1
```

Without Docker: `cd aws/production && pip install -r requirements.txt && python run_batch.py --limit 5`
(or `--keys "<id>#<topic>"`; `python run_sensor.py --device-key "<id>#<topic>"` for one sensor).

**Terraform** (creates real AWS resources — review the plan first):

```bash
cd aws/production
terraform init && terraform plan      # then: terraform apply
# build/push the image to the ECR URL from `terraform output ecr_repository_url`, run once manually, then let the schedule run
```

## 9. Testing

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
```

Includes `tests/test_aws_production.py`, which seeds a moto-mocked DynamoDB with synthetic sensors and
checks the production path: isolated → interpolation, medium → model, long → neighbours; unresolved
slots are not written and are counted separately (a sensor with only unresolved gaps is not counted
as reconstructed); reconstructed rows are excluded from later target/neighbour inputs; real readings
are never overwritten (including one arriving mid-run); rainfall is not zero-filled without evidence;
incremental skip and batch exit codes.
Nothing in the tests touches a real AWS account. The suite takes a few minutes (it trains models).

## 10. Limitations

- Reconstructed rows live in the same tables as raw readings (separation is by `filled_flag = 1` /
  `imputation_method`); consumers of those tables must filter on them. Unresolved slots are not stored
  at all — only counted in `WS_Reconstruction_Metadata` — and are retried only when new data arrives.
- Reconstructed rows are written one conditional `PutItem` at a time (batch writes cannot carry
  conditions), which is slower for very large gaps. If a real reading appears at a reconstructed
  slot's exact key it is kept and the slot is skipped. A real reading arriving with a *different*
  timestamp inside the same 5-minute slot leaves the earlier reconstructed row in the table (it is
  ignored by later runs, which only read original observations).
- Reconstructed rows are re-fitted from scratch on each run that sees new data, because earlier
  reconstructions are deliberately not reused as inputs.
- Rows written by older versions of this job (including `unresolved` placeholders) are excluded on
  read but are not deleted automatically.
- A missing rainfall value on an *original* row can still be zero-filled in memory when evidence exists, but
  only reconstructed rows are persisted, so that value is not written.
- No accuracy evaluation in the production path; a retry re-runs the whole batch (no checkpoint, mitigated by watermarks).
- Terraform looks up an existing S3 bucket even though S3 is only used for the optional debug dump.
- Table names for some stations in `config.py` are marked `# CONFIRM` and must be verified.
- Gap thresholds (1 / 5 slots) are hard-coded in the production path; reference variable differs between the two pipelines.
- The production job was deployed in ANNAM AI's own AWS account, not a personal one. This public copy uses
  placeholders for company-specific values (subnet and security-group IDs, and some table names marked
  `# CONFIRM`), so it will not deploy as-is to another account. The Dockerfile and Terraform in this copy
  were not re-applied after preparing it for publication.

## 11. Future improvements

Separate offline model training from the scheduled job (persisted models are scaffolded but off by
default); optionally write reconstructed rows to a dedicated table and clean up legacy placeholder rows; wire up the
production evaluation flag; checkpoint/resume; CI-built images pushed to ECR; remove or archive the
legacy layer once no longer needed.

## Legacy material

`aws/*.py`, `aws/Dockerfile`, `aws/stepfunctions_definition.json`, `infrastructure/`, `terraform/`
and `Docs/` describe the **first** AWS design: CSVs in S3, DynamoDB metadata/results tables and a
Step Functions fan-out around `src/`. It is kept for reference (and `tests/test_aws_layer.py` still
covers it) but is **not** the production path. The GitHub Actions deploy job for it runs only when triggered manually.
