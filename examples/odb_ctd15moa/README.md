# Northern Taiwan Shelf-to-Kuroshio Demo (`odb_ctd15moa`)

A self-contained, de-identified 5-station NW→SE hydrographic transect across the East China Sea shelf break into the Kuroshio northeast of Taiwan, encoded into authentic Sea-Bird SBE 911plus `.hex` + `.XMLCON` files for end-to-end verification with `DatCnvW.exe`, `DIVAnd`, and `plot_ctd_section.R`.

## Data Source & Citation

- **Source:** Ocean Data Bank (ODB) `ctd15moa` (0.25° × 0.25° gridded CTD climatology, `time_period = 0` multi-year statistics)
- **URL:** https://www.odb.ntu.edu.tw/ctd/ctd15moa/
- **Citation:** Ocean Data Bank, National Science and Technology Council (https://www.odb.ntu.edu.tw/)

## Transect Stations (NW → SE)

| Station_Cast | Latitude (°N) | Longitude (°E) | Profile Depth (m) | Bottom Depth (m) | Regime |
|---|---:|---:|---:|---:|---|
| `N1-1` | 25.75 | 121.00 | 0–85 | 95 | ECS Inner Shelf |
| `N2-1` | 25.50 | 121.50 | 0–125 | 135 | ECS Outer Shelf |
| `N3-1` | 25.50 | 121.75 | 0–200 | 220 | Shelf Break / Slope |
| `N4-1` | 25.25 | 122.25 | 0–700 | 750 | Kuroshio Western Flank |
| `N5-1` | 25.00 | 122.75 | 0–1550 | 1600 | Kuroshio Core |

## Files

- `ctd/N1-1.hex` + `N1-1.XMLCON` .. `N5-1.hex` + `N5-1.XMLCON`: De-identified Sea-Bird SBE 911plus raw scan files and instrument configurations.
- `ODB-CTD15MOA-CR.docx`: Technician-style 16-column Word CR Table (`.docx`) for testing `scripts/parse_cr_table.py --year 2025`.
- `cr_metadata.csv`: Pre-parsed CR Table metadata CSV referenced by `job_config.json`.
- `job_config.json`: Ready-to-run pipeline configuration (`"x_axis_type": "lon"`, `max_depth: 800`, `station_envelope_mask: true`).

## Quick Run

From the repository root:

```bash
python scripts/run_pipeline.py --config examples/odb_ctd15moa/job_config.json --step all --json-summary
```

To test parsing the Word CR Table directly into a temporary CSV:

```bash
python scripts/parse_cr_table.py --input examples/odb_ctd15moa/ODB-CTD15MOA-CR.docx --year 2025 --output cr_parsed_check.csv
```

Outputs are written to `examples/odb_ctd15moa/output/` (gitignored).

![Northern Taiwan Shelf to Kuroshio Section Preview](./preview_section.png)
