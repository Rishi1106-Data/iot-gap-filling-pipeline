# Result reports

Raw outputs of one run of the development pipeline on the sample data
(`python run_pipeline.py --config config/config_sample.yaml`): target sensor 216,
neighbour sensor 255, 2026-04-04 to 2026-06-01.

- `evaluation_report.csv`: MAE, RMSE, R2 and bias per variable and artificial gap size
- `model_selection_report.csv`: cross-validated MAE of each candidate model per variable
- `neighbor_quality_report.csv`: coverage and reliability of the neighbour sensor

These describe one sample sensor, not live production performance.
