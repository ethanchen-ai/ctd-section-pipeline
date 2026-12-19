from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
EXAMPLES_DIR = REPO_ROOT / "examples" / "odb_ctd15moa"
sys.path.insert(0, str(SCRIPTS_DIR))

import run_pipeline  # noqa: E402

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _resolve_binary(name: str, env_var: str) -> str | None:
    candidate = run_pipeline.find_executable(name, env_var)
    if Path(candidate).is_file():
        return str(Path(candidate).resolve())
    return shutil.which(candidate)


def _resolve_datcnv() -> str | None:
    candidates: list[Path] = []
    for env_var in ("SEABIRD_DIR", "SBE_CLI_DIR"):
        env_dir = os.environ.get(env_var, "").strip()
        if env_dir:
            candidates.append(Path(env_dir) / "DatCnvW.exe")
    candidates.extend(
        [
            Path(r"C:\Program Files (x86)\Sea-Bird\SBEDataProcessing-Win32\DatCnvW.exe"),
            Path(r"C:\Program Files\Sea-Bird\SBEDataProcessing-Win32\DatCnvW.exe"),
        ]
    )
    which_hit = shutil.which("DatCnvW.exe")
    if which_hit:
        candidates.append(Path(which_hit))
    for path in candidates:
        if path.is_file():
            return str(path.resolve())
    return None


def _build_example_job_config(
    cr_table_csv: Path,
    out_dir: Path,
    datcnv_bin: str | None,
    selected_casts: list[str] | None = None,
) -> dict:
    cfg = json.loads((EXAMPLES_DIR / "job_config.json").read_text(encoding="utf-8"))
    cfg["cr_table_csv"] = str(cr_table_csv)
    cfg["ctd_dir"] = str(EXAMPLES_DIR / "ctd")
    cfg["output_dir"] = str(out_dir)
    if datcnv_bin:
        cfg["sbe_cli_dir"] = str(Path(datcnv_bin).parent)
    if selected_casts is not None:
        cfg["selected_casts"] = selected_casts
    return cfg


_DATCNV_BIN = _resolve_datcnv()
_RSCRIPT_BIN = _resolve_binary("Rscript", "RSCRIPT_BIN")
_JULIA_BIN = _resolve_binary("julia", "JULIA_BIN")
_RUN_EXAMPLES_E2E = os.environ.get("CTD_RUN_EXAMPLES_E2E") == "1"
_MISSING_TOOLS = [
    name
    for name, path in [
        ("DatCnvW.exe", _DATCNV_BIN),
        ("Rscript", _RSCRIPT_BIN),
        ("julia", _JULIA_BIN),
    ]
    if not path
]
_E2E_SKIP_REASON = (
    "Set CTD_RUN_EXAMPLES_E2E=1 to run full examples E2E tests"
    if not _RUN_EXAMPLES_E2E
    else f"Missing required executables for full E2E: {', '.join(_MISSING_TOOLS)}"
)
_NEGATIVE_MISSING = [
    name
    for name, path in [("DatCnvW.exe", _DATCNV_BIN), ("Rscript", _RSCRIPT_BIN)]
    if not path
]
_NEGATIVE_SKIP_REASON = (
    "Set CTD_RUN_EXAMPLES_E2E=1 to run heavy examples E2E tests"
    if not _RUN_EXAMPLES_E2E
    else f"Missing required executables: {', '.join(_NEGATIVE_MISSING)}"
)


def _examples_sha256() -> dict[str, str]:
    raw = subprocess.check_output(
        ["git", "ls-files", "examples/odb_ctd15moa"],
        cwd=REPO_ROOT,
        text=True,
        encoding="utf-8",
    )
    hashes: dict[str, str] = {}
    for rel_path in raw.splitlines():
        rel_path = rel_path.strip()
        if not rel_path:
            continue
        hashes[rel_path] = hashlib.sha256((REPO_ROOT / rel_path).read_bytes()).hexdigest()
    return hashes


def _read_png_ihdr_size(png_path: Path) -> tuple[int, int]:
    header = png_path.read_bytes()[:24]
    if header[:8] != PNG_SIGNATURE or header[12:16] != b"IHDR":
        raise AssertionError(f"Invalid PNG header in {png_path}")
    return struct.unpack(">II", header[16:24])


def _run_parse_cr(docx_path: Path, output_csv: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(SCRIPTS_DIR / "parse_cr_table.py"),
            "--input",
            str(docx_path),
            "--year",
            "2025",
            "--output",
            str(output_csv),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )


class TestExamplesE2E(unittest.TestCase):
    def test_parse_example_word_cr_table_matches_metadata(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            docx_copy = tmp_path / "ODB-CTD15MOA-CR.docx"
            shutil.copy2(EXAMPLES_DIR / "ODB-CTD15MOA-CR.docx", docx_copy)
            (tmp_path / "~$B-CTD15MOA-CR.docx").write_bytes(b"lock")
            parsed_csv = tmp_path / "cr_parsed.csv"

            res = _run_parse_cr(docx_copy, parsed_csv)
            self.assertEqual(res.returncode, 0, msg=f"parse_cr_table failed:\n{res.stdout}\n{res.stderr}")

            with parsed_csv.open("r", encoding="utf-8", newline="") as f:
                parsed_rows = list(csv.DictReader(f))

            expected_rows = [
                {"Station_Cast": "N1-1", "Date": "2025-07-01", "Latitude": 26.00, "Longitude": 121.00, "Bottom_Depth": 90.0},
                {"Station_Cast": "N2-1", "Date": "2025-07-01", "Latitude": 25.75, "Longitude": 121.50, "Bottom_Depth": 110.0},
                {"Station_Cast": "N3-1", "Date": "2025-07-01", "Latitude": 25.50, "Longitude": 122.00, "Bottom_Depth": 270.0},
                {"Station_Cast": "N4-1", "Date": "2025-07-01", "Latitude": 25.25, "Longitude": 122.50, "Bottom_Depth": 1100.0},
                {"Station_Cast": "N5-1", "Date": "2025-07-01", "Latitude": 25.00, "Longitude": 123.00, "Bottom_Depth": 1650.0},
            ]

            self.assertEqual(len(parsed_rows), 5)
            self.assertEqual(
                [row["Station_Cast"] for row in parsed_rows],
                [row["Station_Cast"] for row in expected_rows],
            )
            for actual, expected in zip(parsed_rows, expected_rows):
                self.assertEqual(actual["Date"], expected["Date"])
                for col in ("Latitude", "Longitude", "Bottom_Depth"):
                    self.assertAlmostEqual(
                        float(actual[col]),
                        float(expected[col]),
                        places=4,
                        msg=f"Mismatch on {actual['Station_Cast']} {col}",
                    )

    @unittest.skipUnless(_RUN_EXAMPLES_E2E and not _MISSING_TOOLS, _E2E_SKIP_REASON)
    def test_examples_full_pipeline_e2e_and_idempotent_resume(self):
        hashes_before = _examples_sha256()
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            parsed_csv = tmp_path / "cr_parsed.csv"
            parse_res = _run_parse_cr(EXAMPLES_DIR / "ODB-CTD15MOA-CR.docx", parsed_csv)
            self.assertEqual(
                parse_res.returncode,
                0,
                msg=f"parse_cr_table failed:\n{parse_res.stdout}\n{parse_res.stderr}",
            )

            out_dir = tmp_path / "output"
            cfg = _build_example_job_config(parsed_csv, out_dir, _DATCNV_BIN)
            cfg_path = tmp_path / "job_config.json"
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "run_pipeline.py"),
                    "--config",
                    str(cfg_path),
                    "--step",
                    "all",
                    "--json-summary",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=360,
            )
            self.assertEqual(res.returncode, 0, msg=f"run_pipeline failed:\n{res.stdout}\n{res.stderr}")
            summary = json.loads(res.stdout)
            self.assertEqual(summary["status"], "ok")

            cnv_files = sorted((out_dir / "cnv").glob("*.cnv"))
            self.assertEqual(len(cnv_files), 5)
            for cnv_file in cnv_files:
                self.assertGreater(cnv_file.stat().st_size, 0, msg=f"Empty CNV: {cnv_file.name}")

            with (out_dir / "station_summary.csv").open("r", encoding="utf-8", newline="") as f:
                stations = list(csv.DictReader(f))
            self.assertEqual(len(stations), 5)
            lons = [float(row["Longitude"]) for row in stations]
            bdeps = [float(row["Bottom_Depth"]) for row in stations]
            self.assertTrue(all(121.0 <= lon <= 123.0 for lon in lons), msg=f"Unexpected longitudes: {lons}")
            self.assertTrue(all(90.0 <= d <= 1650.0 for d in bdeps), msg=f"Unexpected bottom depths: {bdeps}")

            diag = json.loads((out_dir / "diva_diagnostics.json").read_text(encoding="utf-8"))
            self.assertFalse(diag["any_physical_violation"])
            bounds = {
                "temperature": (-2.0, 35.0),
                "salinity": (0.0, 42.0),
                "sigmaTheta": (15.0, 35.0),
            }
            for param, (lo, hi) in bounds.items():
                pdiag = diag["parameters"][param]
                self.assertFalse(pdiag["physical_violation"], msg=f"Physical violation on {param}")
                for key in ("obs_min", "obs_max", "fi_min", "fi_max"):
                    val = float(pdiag[key])
                    self.assertTrue(math.isfinite(val), msg=f"Non-finite {param}.{key}: {val}")
                    self.assertTrue(lo <= val <= hi, msg=f"{param}.{key}={val} outside [{lo}, {hi}]")

            combined_png = out_dir / "section_ALL_combined.png"
            self.assertTrue(combined_png.is_file(), "Missing section_ALL_combined.png")
            self.assertGreater(combined_png.stat().st_size, 50_000)
            width, height = _read_png_ihdr_size(combined_png)
            self.assertGreaterEqual(width, 800)
            self.assertGreaterEqual(height, 800)

            state = json.loads((out_dir / "pipeline_state.json").read_text(encoding="utf-8"))
            for step_name in ("bathy", "cnv", "divand", "plot"):
                self.assertEqual(state["steps"][step_name]["status"], "ok")

            resume_res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "run_pipeline.py"),
                    "--config",
                    str(cfg_path),
                    "--step",
                    "all",
                    "--skip-completed",
                    "--json-summary",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            self.assertEqual(
                resume_res.returncode,
                0,
                msg=f"Resume failed:\n{resume_res.stdout}\n{resume_res.stderr}",
            )
            resume_summary = json.loads(resume_res.stdout)
            self.assertEqual(resume_summary["status"], "ok")
            for step_entry in resume_summary["steps"]:
                self.assertEqual(step_entry["status"], "skipped")

        self.assertEqual(_examples_sha256(), hashes_before)

    @unittest.skipUnless(_RUN_EXAMPLES_E2E and not _NEGATIVE_MISSING, _NEGATIVE_SKIP_REASON)
    def test_examples_pipeline_fails_on_missing_cast(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            cfg = _build_example_job_config(
                EXAMPLES_DIR / "ODB-CTD15MOA-CR.docx",
                tmp_path / "output",
                _DATCNV_BIN,
                selected_casts=["N1-1", "NONEXISTENT-99"],
            )
            cfg_path = tmp_path / "job_config_missing_cast.json"
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            res = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "run_pipeline.py"),
                    "--config",
                    str(cfg_path),
                    "--step",
                    "cnv",
                    "--json-summary",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            self.assertNotEqual(res.returncode, 0)
            summary = json.loads(res.stdout)
            self.assertEqual(summary.get("status"), "failed")
            self.assertEqual(summary.get("failed_step"), "cnv")
            log_tail = "\n".join(summary["steps"][0].get("log_tail", []))
            self.assertIn("NONEXISTENT-99", log_tail)

    def test_resolve_datcnv_precedence_and_config_sbe_cli_dir(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            seabird_dir = tmp_path / "seabird_custom"
            sbe_cli_dir = tmp_path / "sbe_cli_custom"
            path_dir = tmp_path / "path_custom"
            for d in (seabird_dir, sbe_cli_dir, path_dir):
                d.mkdir()
                (d / "DatCnvW.exe").write_bytes(b"stub")

            with mock.patch.dict(
                os.environ,
                {"SEABIRD_DIR": str(seabird_dir), "SBE_CLI_DIR": str(sbe_cli_dir)},
                clear=False,
            ), mock.patch.object(shutil, "which", return_value=str(path_dir / "DatCnvW.exe")):
                resolved = _resolve_datcnv()
                self.assertEqual(resolved, str((seabird_dir / "DatCnvW.exe").resolve()))

            with mock.patch.dict(
                os.environ,
                {"SEABIRD_DIR": "", "SBE_CLI_DIR": str(sbe_cli_dir)},
                clear=False,
            ), mock.patch.object(shutil, "which", return_value=str(path_dir / "DatCnvW.exe")):
                resolved = _resolve_datcnv()
                self.assertEqual(resolved, str((sbe_cli_dir / "DatCnvW.exe").resolve()))

            cfg = _build_example_job_config(
                EXAMPLES_DIR / "ODB-CTD15MOA-CR.docx",
                tmp_path / "output",
                resolved,
            )
            self.assertEqual(cfg["sbe_cli_dir"], str(sbe_cli_dir.resolve()))


if __name__ == "__main__":
    unittest.main()
