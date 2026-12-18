# ctd-section-pipeline

**English** | [繁體中文](./README.zh-TW.md)

An agent skill and multi-runtime CLI pipeline to convert raw Sea-Bird CTD casts (`.hex`/`.XMLCON` or `.cnv`) with technician CR Table Word metadata (`.doc`/`.docx`) into 1 m depth-binned profiles, run Julia `DIVAnd` 2D variational interpolation, and plot publication-quality ODV-style ocean section maps.

## Installation

Requires Python 3.8+, R 4.2.0+, and Julia 1.9+, or Docker via [`compose.yml`](./compose.yml). Parsing Word CR Tables (`.doc`/`.docx`) requires Windows, desktop Microsoft Word, and `pywin32` (`pip install pywin32`).

### As an Agent Skill

```bash
git clone https://github.com/ethanchen-ai/ctd-section-pipeline.git ~/.gemini/config/skills/ctd-section-pipeline
```

Copy [`.env.example`](./.env.example) to `.env` if `Rscript`, `julia`, or Sea-Bird SBE Data Processing are not on `PATH`.

## Quick Usage

### 1. Put cruise files in one folder

Create a folder (for example `./cruise_data`) containing:
- Technician CR Table (`.doc` or `.docx`)
- Raw CTD files (`.hex`/`.XMLCON` or `.cnv`)
- Optional local GEBCO bathymetry GeoTIFF or NetCDF (otherwise downloaded automatically)

### 2. Create `job_config.json`

```json
{
  "data_dir": "./cruise_data",
  "selected_casts": ["6-2", "7-2", "8-2", "9-3", "10-2"]
}
```

### 3. Run the pipeline

```bash
python scripts/run_pipeline.py --config ./job_config.json
```

Outputs are written to `./cruise_data/output/` (`station_map.png`, `section_ALL_combined.png`, per-parameter `section_<param>.png`, and `ts_diagram.png` via `scripts/plot_ts_diagram.R` when both `temperature` and `salinity` are present). The dual-panel `ts_diagram.png` combines a T–S diagram with multi-water-mass summer upstream envelopes (`Kuroshio`, `SCSW`, `CDW` in `references/ne_taiwan_upstream_summer_ts.csv`) and an orthogonal Isopycnal Spiciness ($\pi$ vs. $\sigma_\theta$) panel (`enable_ts_diagram`, `ts_water_masses`, `ts_season_overlay`, `ts_upstream_envelope`, `ts_upstream_ref_csv`, `enable_spiciness_panel`). `run_divand_section.jl` automatically uses log-space `DIVAnd` for `par` and `fluorescence` and reports `physical_violation` vs `mild_overshoot` severity in `diva_diagnostics.json`. You can also set `bottle_list_xlsx` in `job_config.json` to auto-extract `bottle_points.csv` before plotting, or run `scripts/fill_bottle_list.py --allow-partial` for partially completed cruises.

### Public Demo Dataset (ODB `ctd15moa` Summer Climatology)

A de-identified 5-station Northern Taiwan Shelf-to-Kuroshio `.hex` + `.XMLCON` demo dataset derived from Ocean Data Bank `ctd15moa` Summer Climatology (`time_period = 15`, Jun–Aug) is included under [`examples/odb_ctd15moa/`](./examples/odb_ctd15moa/README.md):

```bash
python scripts/run_pipeline.py --config examples/odb_ctd15moa/job_config.json --step all --json-summary
```

To re-render plots without re-running CTD conversion or `DIVAnd`:

```bash
python scripts/run_pipeline.py --config ./job_config.json --step plot
```

### Docker (No local R, Julia, or GDAL setup)

```bash
docker compose up --build
```

The Docker container runs Linux and cannot invoke Word COM or the Windows Sea-Bird `DatCnvW.exe` converter. When using Docker, generate `cr_metadata.csv` on Windows first (`python scripts/parse_cr_table.py --input <cr_doc> --output <work_dir>/cr_metadata.csv`), set `cr_table_csv` in `./job_config.json`, and provide pre-converted `.cnv` files instead of raw `.hex` files.

## Privacy & Data Safety

All CTD data parsing, interpolation, and plotting execute locally or inside your local Docker container. Raw oceanographic observations are never uploaded to external services.

## License

MIT License. See [LICENSE](./LICENSE).
