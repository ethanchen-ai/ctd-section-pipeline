# Sea-Bird SBE Data Processing Integration

**English** | [繁體中文](sbe_processing.zh-TW.md)

This document describes how `ctd-section-pipeline` automates Windows **Sea-Bird SBE Data Processing** CLI modules from Python, the two supported processing modes (`standard_sbe` and `datcnv_only`), and the built-in quality-control and fail-fast guards.

---

## 1. Python CLI Orchestration & Safety Guards

### Entry Points
- **`scripts/run_pipeline.py`**: Master orchestrator that invokes `scripts/process_ctd_cnv.py --config <resolved_config.json>` during Step 1 (`cnv`).
- **`scripts/ensure_seabird_cli.py --check`**: Verifies that the Sea-Bird SBE Data Processing directory (`SEABIRD_DIR`, `SBE_CLI_DIR`, `sbe_cli_dir`, or default `Program Files` install paths) contains the required Windows `.exe` modules before conversion starts.

### Command-Line Switches (No Colons)
Every SBE module is invoked non-interactively with switches **without colons**:

```powershell
<ModuleW.exe> /p"<psa_path>" /c"<xmlcon_path>" /i"<input_path>" /o"<out_dir>" /f"<out_name>" /s
```

- `/p`: Program Setup File (`.psa`)
- `/c`: Instrument configuration file (`.XMLCON` / `.con`)
- `/i`: Input file (`.hex` for `DatCnvW.exe`, or upstream `.cnv` for subsequent modules)
- `/o`: Output directory
- `/f`: Output filename
- `/s`: Start processing immediately and exit

Using `/c:"..."` or `/p:"..."` with colons causes Sea-Bird to treat the colon as part of the filename and block on a modal error dialog.

### Pure-Python `ctypes` Win32 Modal Dialog Capture & Timeout Protection
Sea-Bird GUI-backed CLI tools can still raise modal Windows dialogs (for example, malformed `.psa` XML or missing sensor channels) instead of writing to `stderr`. `scripts/process_ctd_cnv.py` wraps every SBE subprocess call with:
1. **Per-step timeout protection** so a stalled GUI process cannot hang the pipeline indefinitely.
2. **Pure-Python `ctypes.windll.user32` window enumeration** (`EnumWindows`, `GetWindowThreadProcessId`, `GetClassNameW`, `GetWindowTextW`) that detects `#32770` modal dialogs owned by the child PID, extracts their dialog title and text controls, terminates the hung process, and surfaces the exact dialog message as a Python error.

---

## 2. Processing Modes: `standard_sbe` vs. `datcnv_only`

Set `sbe_processing_mode` in `job_config.json`:

### `standard_sbe` (Default — 7-Step Processing Chain)
Runs the standard Sea-Bird SBE Data Processing 7-step chain using built-in templates in `templates/psa/` (or a custom directory via `sbe_psa_dir`):

| Step | Executable | Purpose |
|---|---|---|
| 1 | `DatCnvW.exe` | Convert raw `.hex` + `.XMLCON` scans to engineering units (`.cnv`) |
| 2 | `FilterW.exe` | Low-pass filter pressure/temperature/conductivity to reduce high-frequency noise |
| 3 | `AlignCTDW.exe` | Advance/align temperature, conductivity, and oxygen channels relative to pressure |
| 4 | `CellTMW.exe` | Correct conductivity sensor thermal mass effects |
| 5 | `LoopEditW.exe` | Flag pressure reversals (ship heave/upcast loops) as `bad_flag` |
| 6 | `DeriveW.exe` | Compute derived oceanographic variables (salinity, potential density $\sigma_\theta$, dissolved oxygen) |
| 7 | `BinAvgW.exe` | Average valid downcast scans into 1 m depth bins (`BinType = 2`, meters) |

**`.XMLCON`-Aware Dynamic Sensor Detection**:
Before running `AlignCTDW`, `DeriveW`, and related steps, `process_ctd_cnv.py` inspects each cast's `.XMLCON` sensor list. Casts that lack an SBE 43 dissolved oxygen sensor automatically omit oxygen-specific alignment/derivation entries from the runtime `.psa` so they complete cleanly without failing.

### `datcnv_only` (Legacy / Quick-Look / Pre-Averaged Climatology)
Runs only Step 1 (`DatCnvW.exe`) and performs downcast extraction and 1 m depth binning in Python. Use this mode for quick-look checks or pre-averaged/synthetic `.hex` datasets (such as `examples/odb_ctd15moa/job_config.json`).

---

## 3. Automated Checks & Fail-Fast Guards

1. **7-Executable Pre-Check**: In `standard_sbe` mode, `process_ctd_cnv.py` verifies all 7 executables (`DatCnvW.exe`, `FilterW.exe`, `AlignCTDW.exe`, `CellTMW.exe`, `LoopEditW.exe`, `DeriveW.exe`, `BinAvgW.exe`) exist before launching any cast.
2. **Input & Output Non-Empty Checks**: Every stage verifies that input `.hex`/`.XMLCON` (or `.cnv`) files exist and that each intermediate `.cnv` output is non-empty and contains valid scan rows before advancing.
3. **`# bad_flag` Filtering**: Reads `# bad_flag = ...` from each `.cnv` header (for example `-9.99e-29`) and converts matching sentinel values to `NaN` prior to binning and `DIVAnd` export.
4. **`# binavg_` Header Detection**: Inspects `# binavg_bintype` and `# binavg_binsize` in `.cnv` headers. When the file is already binned to `1` meter (`binavg_bintype=meters`, `binavg_binsize=1`), Python preserves the exact 1 m bins instead of double-binning; if binned in decibars (`binavg_bintype=decibars`), Python still performs pressure-to-depth 1 m binning.
5. **Minimum Station Coverage Guard (`< 2` Valid Stations Abort)**: After binning, any parameter with fewer than 2 valid stations is excluded from 2D `DIVAnd` interpolation (with a warning), and if fewer than 2 valid stations remain overall, the step aborts fail-fast before calling Julia `DIVAnd`.

---

## 4. Official Reference

- **Sea-Bird Scientific — Seasoft V2: SBE Data Processing Manual (Version 7.26.8)**: [manual-Seassoft_DataProcessing_7268.pdf](https://242648281.fs1.hubspotusercontent-na2.net/hubfs/242648281/Product%20Assets/SBE%2049/Manuals/manual-Seassoft_DataProcessing_7268.pdf)
