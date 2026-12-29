# ctd-section-pipeline

**English** | [繁體中文](./README.zh-TW.md) | [Official Website](https://ethanchen-ai.github.io/ctd-section-pipeline/)

An agent skill and CLI pipeline that turns raw Sea-Bird CTD casts and CR Table metadata into publication-ready ocean section plots and T–S diagrams.

## Why it matters

It lets AI agents orchestrate Sea-Bird SBE Data Processing end-to-end and replaces manual Ocean Data View (ODV) gridding and plotting with a reproducible Python + Julia ([`DIVAnd`](docs/divand_algorithm.md)) workflow.

## How it works

![CTD Section Pipeline End-to-End Workflow](./docs/images/CTD-section-workflow.en.png)

## Installation

Requires Python 3.8+ and Julia 1.9+, or Docker via [`compose.yml`](./compose.yml). `.docx` CR Tables parse natively across Windows, macOS, Linux, and Docker without Word COM; only legacy `.doc` files require Windows, desktop Microsoft Word, and `pywin32` (`pip install pywin32`).

For raw `.hex` conversion (`.cnv` files do not need this), install Windows **Sea-Bird SBE Data Processing** from the [official download page](https://www.seabird.com/software#software-listing) and verify with:

```bash
python scripts/ensure_seabird_cli.py --check
```

- `sbe_processing_mode: "standard_sbe"` (default, per [Sea-Bird SBE Data Processing 7.26.8 Manual](https://242648281.fs1.hubspotusercontent-na2.net/hubfs/242648281/Product%20Assets/SBE%2049/Manuals/manual-Seassoft_DataProcessing_7268.pdf); see [`docs/sbe_processing.md`](./docs/sbe_processing.md)): runs the 7-step CLI chain (`DatCnvW` -> `FilterW` -> `AlignCTDW` -> `CellTMW` -> `LoopEditW` -> `DeriveW` -> `BinAvgW`) using built-in `templates/psa/` or custom `sbe_psa_dir`.
- `sbe_processing_mode: "datcnv_only"`: legacy/quick-look single-step `DatCnvW.exe` conversion (used by pre-averaged datasets such as `examples/odb_ctd15moa/job_config.json`).

### As an Agent Skill

```bash
git clone https://github.com/ethanchen-ai/ctd-section-pipeline.git ~/.gemini/config/skills/ctd-section-pipeline
```

Copy [`.env.example`](./.env.example) to `.env` if `julia` or Sea-Bird SBE Data Processing are not on `PATH`.

## Quick Usage

### 1. Put cruise files in one folder

Create a folder (for example `./cruise_data`) containing:
- Technician CR Table (`.doc` or `.docx`)
- Raw CTD files (`.hex`/`.XMLCON` or `.cnv`)
- Optional local GEBCO bathymetry GeoTIFF (`.tif`) or NetCDF (`.nc`) via `gebco_nc` / `gebco_tif` / `BATHYMETRY_CACHE_DIR` (otherwise auto-downloaded at 15 arc-second resolution from NOAA CoastWatch `GEBCO_2020.nc` / `srtm15plus.nc`, with coarse 1 arc-min ETOPO1 fallback)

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

Outputs are written to `./cruise_data/output/` (`station_map.png`, `section_ALL_combined.png`, per-parameter `section_<param>.png`, and `ts_diagram.png` via `scripts/plot_ts_diagram.py`, sharing unified `St.<N>` station labels, clean degree ticks, and journal styling from `scripts/plot_style.py`, combining T–S upstream water-mass reference envelopes, $\sigma_\theta$ isopycnals, and an automatic location inset map; see [`templates/job_config_template.json`](./templates/job_config_template.json) for config keys and [`examples/odb_ctd15moa/README.md`](./examples/odb_ctd15moa/README.md) for end-member details). The default upstream envelope automatically guards to NE Taiwan (`23.5–27.5°N`, `119.5–124.5°E`) and Summer (`Jun–Aug`, ODB `ctd15moa` `time_period=15`), auto-disabling outside that scope unless overridden via `ts_upstream_ref_csv` or `ts_upstream_envelope: true`. `run_divand_section.jl` automatically uses log-space `DIVAnd` for `par` and `fluorescence` and reports `physical_violation` vs `mild_overshoot` severity in `diva_diagnostics.json`. You can also set `bottle_list_xlsx` in `job_config.json` to auto-extract `bottle_points.csv` before plotting, or run `scripts/fill_bottle_list.py --allow-partial` for partially completed cruises.

### Public Demo Dataset (ODB `ctd15moa` Summer Climatology)

A de-identified 5-station Northern Taiwan Shelf-to-Kuroshio `.hex` + `.XMLCON` demo dataset derived from Ocean Data Bank `ctd15moa` Summer Climatology (`time_period = 15`, Jun–Aug) is included under [`examples/odb_ctd15moa/`](./examples/odb_ctd15moa/README.md):

```bash
python scripts/run_pipeline.py --config examples/odb_ctd15moa/job_config.json --step all --json-summary
```

Note: This demo includes only a small local subset (5 stations and a few upstream reference grid points); download the full dataset from ODB (https://www.odb.ntu.edu.tw/ctd/ctd15moa/). Citation: Ocean Data Bank, National Science and Technology Council (https://www.odb.ntu.edu.tw/), DOI: https://doi.org/10.5281/zenodo.7512112.

To re-render plots without re-running CTD conversion or `DIVAnd`:

```bash
python scripts/run_pipeline.py --config ./job_config.json --step plot
```

### Running Tests

```bash
# Fast pure-Python unit & plot smoke suite (< 10s, no Julia required)
python -m unittest tests.test_plot_smoke tests.test_process_ctd_cnv tests.test_run_pipeline tests.test_parse_cr_table tests.test_fill_bottle_list

# Julia DIVAnd variational interpolation contract test (requires Julia + DIVAnd.jl)
python -m unittest tests.test_julia_divand_smoke
```

### Docker (No local Python or Julia setup)

```bash
docker compose up --build
```

The Docker container runs Linux: `.docx` CR Tables parse natively without Word COM, while legacy `.doc` files require pre-converting to `.docx` or generating `cr_metadata.csv` on Windows first (`python scripts/parse_cr_table.py --input <cr_doc> --output <work_dir>/cr_metadata.csv`, then setting `cr_table_csv` in `./job_config.json`). Because Sea-Bird `DatCnvW.exe` is Windows-only, provide pre-converted `.cnv` files instead of raw `.hex` files when running in Docker.

## Privacy & Data Safety

All CTD data parsing, interpolation, and plotting execute locally or inside your local Docker container. Raw oceanographic observations are never uploaded to external services.

## License

MIT License. See [LICENSE](./LICENSE).
