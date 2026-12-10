"""Build Tableau-ready CSVs from the per-sensor pipeline outputs.

Usage (from the repository root):
    python dashboard/prepare_tableau_data.py <filled_outputs_dir> results dashboard/data

Inputs
    <filled_outputs_dir>/sensor_<id>_filled.csv   one development-pipeline output per sensor
    <results_dir>/model_selection_report.csv      tournament results (sensor 216)
    <results_dir>/evaluation_report.csv           synthetic-gap evaluation (sensor 216)

Outputs (in <out_dir>)
    slots.csv               one row per sensor per 5-minute slot
    sensor_summary.csv      one row per sensor
    model_selection_report.csv, evaluation_report.csv   copied unchanged
"""
import glob
import os
import re
import shutil
import sys

import pandas as pd

VARIABLES = [
    "CurrentTemperature", "CorrectedTemp", "CurrentHumidity", "CorrectedHumidity",
    "AtmPressure", "WindSpeed", "RainfallHourly",
]
METHODS = ["original", "interpolation", "model", "neighbor", "unresolved"]
METHOD_LABEL = {
    "original": "Original reading",
    "interpolation": "Interpolation",
    "model": "ML model",
    "neighbor": "Neighbour sensor",
    "unresolved": "Unresolved",
}
GAP_TYPE_LABEL = {
    "original": "No gap",
    "isolated": "Isolated (1 slot)",
    "medium": "Medium (2-5 slots)",
    "long": "Long (>5 slots)",
}
SLOT_MINUTES = 5


def load_sensor(path: str) -> pd.DataFrame:
    sensor = int(re.search(r"sensor_(\d+)_filled", os.path.basename(path)).group(1))
    df = pd.read_csv(path, low_memory=False)
    ts = pd.to_datetime(df["TimeStamp"], format="%Y-%m-%d %H:%M:%S", errors="coerce")
    if ts.isna().any():
        raise ValueError(f"{path}: {ts.isna().sum()} timestamps did not parse as ISO")
    if ts.duplicated().any():
        raise ValueError(f"{path}: duplicate timestamps")
    bad = set(df["imputation_method"].unique()) - set(METHODS)
    if bad:
        raise ValueError(f"{path}: unexpected imputation_method values {bad}")

    out = pd.DataFrame({
        "sensor_id": f"Sensor {sensor}",
        "timestamp": ts.dt.strftime("%Y-%m-%d %H:%M:%S"),
        "date": ts.dt.strftime("%Y-%m-%d"),
        "hour": ts.dt.hour,
        "weekday": ts.dt.day_name(),
        "imputation_method": df["imputation_method"],
        "method_label": df["imputation_method"].map(METHOD_LABEL),
        "confidence_level": df["confidence_level"].str.capitalize(),
        "gap_type": df["gap_type"].map(GAP_TYPE_LABEL),
        "gap_id": df["gap_id"].astype(int),
        "gap_size_slots": df["gap_size"].astype(int),
        "gap_minutes": df["gap_size"].astype(int) * SLOT_MINUTES,
        "is_missing_in_raw": (df["imputation_method"] != "original").astype(int),
    })
    for var in VARIABLES:
        out[var] = pd.to_numeric(df[var], errors="coerce").round(3)
    return out


def summarise(slots: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for sensor, g in slots.groupby("sensor_id", sort=False):
        counts = g["imputation_method"].value_counts()
        total = len(g)
        gaps = g[g["gap_id"] > 0].drop_duplicates("gap_id")
        row = {
            "sensor_id": sensor,
            "start": g["timestamp"].min(),
            "end": g["timestamp"].max(),
            "days_covered": round(total * SLOT_MINUTES / 1440, 1),
            "total_slots": total,
        }
        for m in METHODS:
            row[f"{m}_slots"] = int(counts.get(m, 0))
        missing = total - row["original_slots"]
        row["missing_slots"] = missing
        row["pct_missing"] = round(100 * missing / total, 2)
        row["pct_filled_of_missing"] = (
            round(100 * (missing - row["unresolved_slots"]) / missing, 2) if missing else None
        )
        row["n_gaps"] = len(gaps)
        for t, label in [("isolated", "Isolated (1 slot)"), ("medium", "Medium (2-5 slots)"),
                         ("long", "Long (>5 slots)")]:
            row[f"n_{t}_gaps"] = int((gaps["gap_type"] == label).sum())
        row["largest_gap_minutes"] = int(gaps["gap_minutes"].max()) if len(gaps) else 0
        rows.append(row)
    return pd.DataFrame(rows)


def main(filled_dir: str, results_dir: str, out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    paths = sorted(glob.glob(os.path.join(filled_dir, "sensor_*_filled.csv")))
    if not paths:
        raise SystemExit(f"No sensor_*_filled.csv files in {filled_dir}")
    slots = pd.concat([load_sensor(p) for p in paths], ignore_index=True)
    summary = summarise(slots)  # gap_id is still numbered per sensor here
    # Make gap_id unique across sensors, e.g. "216-57"; empty for original slots
    num = slots["sensor_id"].str.split().str[-1]
    slots["gap_id"] = (num + "-" + slots["gap_id"].astype(str)).where(slots["gap_id"] > 0, "")

    slots.to_csv(os.path.join(out_dir, "slots.csv"), index=False)
    summary.to_csv(os.path.join(out_dir, "sensor_summary.csv"), index=False)
    for name in ("model_selection_report.csv", "evaluation_report.csv"):
        shutil.copy(os.path.join(results_dir, name), os.path.join(out_dir, name))
    print(f"slots.csv: {len(slots):,} rows from {len(paths)} sensors")
    print(summary.to_string(index=False))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    main(*sys.argv[1:])
