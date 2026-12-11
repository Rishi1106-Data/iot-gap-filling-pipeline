# Dashboard data

Tableau-ready data for a dashboard of the gap-filling results across 8 weather sensors.

- **Live dashboard:** [Tableau Public](https://public.tableau.com/app/profile/rishiraj.karn/viz/IoTWeather-SensorGap-FillingDashboard/1_SensorNetworkOverview)
- **Workbook:** `IoT_Gap_Filling_Dashboard.twbx` (Tableau packaged workbook, data included as extracts; opens in Tableau Desktop or Tableau Public)
- **Screenshots:** `dashboard_overview.png`, `dashboard_what_was_missing.png`, `dashboard_reconstruction_explorer.png`, `dashboard_model_performance.png` (pages 1–4)
- **Controls:** *Select Sensor* (pages 2 and 3, including "All sensors") and *Select Variable* (page 3)

> **Scope:** outputs of the **development pipeline**, run on 8 sensors in June 2026
> (data from April to early June 2026). These are not live production figures, and they are
> not the full fleet of 183 sensors. The sensor 216 figures come from an earlier run than the
> one in the main README's results section, so a few counts differ slightly
> (for example, 23 unresolved slots here and 29 there).

## Files

| File | Rows | Contents |
|---|---|---|
| `data/slots.csv` | 135,925 | One row per sensor per 5-minute slot: fill method, confidence, gap type, gap size, gap ID, date/hour/weekday, and 7 variables |
| `data/sensor_summary.csv` | 8 | One row per sensor: period covered, % missing, slots by fill method, gaps by type, largest gap |
| `data/model_selection_report.csv` | 6 | Model tournament results for sensor 216 (copied from `results/`) |
| `data/evaluation_report.csv` | 24 | Synthetic-gap evaluation for sensor 216 (copied from `results/`) |

### `slots.csv` columns

| Column | Meaning |
|---|---|
| `sensor_id` | e.g. `Sensor 216` |
| `timestamp`, `date`, `hour`, `weekday` | Slot time and calendar parts |
| `imputation_method` / `method_label` | `original`, `interpolation`, `model`, `neighbor`, `unresolved` (and readable labels) |
| `confidence_level` | High, Medium, Low, Unknown |
| `gap_type` | No gap, Isolated (1 slot), Medium (2-5 slots), Long (>5 slots) |
| `gap_id` | Unique across sensors, e.g. `216-57`; empty for original readings |
| `gap_size_slots`, `gap_minutes` | Length of the gap the slot belongs to |
| `is_missing_in_raw` | 1 if the slot had no reading in the raw data |
| `CurrentTemperature`, `CorrectedTemp`, `CurrentHumidity`, `CorrectedHumidity`, `AtmPressure`, `WindSpeed`, `RainfallHourly` | Values (empty for unresolved slots) |

## Sensors

| Sensor | Period | % missing in raw data |
|---|---|---|
| 201 | 1 Apr – 1 Jun | 3.0 |
| 203 | 1 Apr – 3 Jun | 5.9 |
| 204 | 22 Apr – 3 Jun | 0.3 |
| 205 | 1 Apr – 3 Jun | 1.2 |
| 206 | 1 Apr – 3 Jun | 3.1 |
| 216 | 4 Apr – 1 Jun | 38.2 |
| 255 | 7 Apr – 1 Jun | 35.4 |
| 256 | 1 Apr – 1 Jun | 55.5 |

## Rebuilding the data

`prepare_tableau_data.py` builds these files from one pipeline output per sensor
(`sensor_<id>_filled.csv`, the `filled_dataset.csv` the pipeline writes for that sensor):

```bash
python dashboard/prepare_tableau_data.py <folder with sensor_*_filled.csv> results dashboard/data
```

The per-sensor pipeline outputs are not stored in this repository.
