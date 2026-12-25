# Northern Taiwan Shelf-to-Kuroshio Demo (`odb_ctd15moa`)

A self-contained, de-identified 5-station NW→SE hydrographic transect across the East China Sea shelf break into the Kuroshio northeast of Taiwan, encoded into authentic Sea-Bird SBE 911plus `.hex` + `.XMLCON` files for end-to-end verification with `DatCnvW.exe`, `DIVAnd`, `plot_ctd_section.py`, and `plot_ts_diagram.py`.

## Data Source & Citation

- **Source:** Ocean Data Bank (ODB) `ctd15moa` (0.25° × 0.25° gridded CTD climatology, Summer Climatology `time_period = 15`, Jun–Aug)
- **URL:** https://www.odb.ntu.edu.tw/ctd/ctd15moa/
- **DOI:** https://doi.org/10.5281/zenodo.7512112
- **Citation:** Ocean Data Bank, National Science and Technology Council (https://www.odb.ntu.edu.tw/)
- **License & Usage Note:** This example extracts only 5 representative grid points (a small local subset) for pipeline testing and demonstration without redistributing the full ODB database. Download the full CSV dataset from ODB (https://www.odb.ntu.edu.tw/ctd/ctd15moa/) and follow the ODB Data Use Regulations (https://www.odb.ntu.edu.tw/regulation/).
- **Circulation & Multi-Stage Mixing Context:** Summer upstream reference envelopes in `references/ne_taiwan_upstream_summer_ts.csv` follow the SW-monsoon circulation (`Kuroshio` east of Taiwan 22.0–23.5°N, 122.0–122.25°E; `TSW` northern Taiwan Strait outflow 24.50–25.00°N, 120.00–120.50°E; conditional `CDW` Yangtze plume 30.5–31.75°N, plotted only when min observed salinity < 33.2 psu). Regional frontal mixing context follows Hsu et al. (2021, *JGR: Oceans*, `10.1029/2021JC017373`).

## Transect Stations (NW → SE, Equidistant $\Delta\text{lon}=+0.50^\circ$, $\Delta\text{lat}=-0.25^\circ$, ~57.3 km/step)

| Station_Cast | Latitude (°N) | Longitude (°E) | Profile Depth (m) | Bottom Depth (m) | Regime |
|---|---:|---:|---:|---:|---|
| `N1-1` | 26.00 | 121.00 | 0–80 | 90 | ECS Inner Shelf |
| `N2-1` | 25.75 | 121.50 | 0–100 | 110 | ECS Outer Shelf |
| `N3-1` | 25.50 | 122.00 | 0–200 | 270 | Shelf Break / Slope |
| `N4-1` | 25.25 | 122.50 | 0–1000 | 1100 | Kuroshio Western Flank |
| `N5-1` | 25.00 | 123.00 | 0–1600 | 1650 | Kuroshio Core |

## Files

- `ctd/N1-1.hex` + `N1-1.XMLCON` .. `N5-1.hex` + `N5-1.XMLCON`: De-identified Sea-Bird SBE 911plus raw scan files and instrument configurations.
- `ODB-CTD15MOA-CR.docx`: Technician-style 16-column Word CR Table (`.docx`), used directly as `cr_table_csv` in `job_config.json` and auto-parsed to `output/cr_metadata.csv` during pipeline execution.
- `job_config.json`: Ready-to-run pipeline configuration (`cr_table_csv` pointing to `ODB-CTD15MOA-CR.docx`, `cr_year: 2025`, `"x_axis_type": "lon"`, `max_depth: 800`, `station_envelope_mask: false`).

## Quick Run

From the repository root:

```bash
python scripts/run_pipeline.py --config examples/odb_ctd15moa/job_config.json --step all --json-summary
```

To test parsing the Word CR Table directly into a temporary CSV:

```bash
python scripts/parse_cr_table.py --input examples/odb_ctd15moa/ODB-CTD15MOA-CR.docx --year 2025 --output cr_parsed_check.csv
```

Outputs are written to `examples/odb_ctd15moa/output/` (gitignored). The previews below show the unified `St.1`–`St.5` journal styling, 15 arc-second GEBCO bathymetry, ODV-style section contours (`Temperature`, `Salinity`, $\sigma_\theta$), and single-panel station-colored T–S diagram with upstream reference envelopes and location inset map:

![Northern Taiwan Shelf to Kuroshio Station Map Preview](./preview_station_map.png)

![Northern Taiwan Shelf to Kuroshio Section Preview](./preview_section.png)

![Northern Taiwan Shelf to Kuroshio T-S Preview](./preview_ts_diagram.png)
