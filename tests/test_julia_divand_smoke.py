from __future__ import annotations

import csv
import json
import math
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import run_pipeline  # noqa: E402


def _resolve_binary(name: str, env_var: str) -> str | None:
    candidate = run_pipeline.find_executable(name, env_var)
    if Path(candidate).is_file():
        return str(Path(candidate).resolve())
    return shutil.which(candidate)


def _write_synthetic_section_inputs(out_dir: Path, nx: int = 24, ny: int = 20) -> tuple[list[float], list[float], list[list[int]]]:
    xgrid = [121.0 + i * (1.2 / (nx - 1)) for i in range(nx)]
    ygrid = [j * (100.0 / (ny - 1)) for j in range(ny)]
    mask = [[1 if y <= 95.0 else 0 for y in ygrid] for _ in xgrid]

    (out_dir / "diva_xgrid.csv").write_text("\n".join(f"{x:.6f}" for x in xgrid) + "\n", encoding="utf-8")
    (out_dir / "diva_ygrid.csv").write_text("\n".join(f"{y:.6f}" for y in ygrid) + "\n", encoding="utf-8")
    (out_dir / "diva_mask.csv").write_text(
        "\n".join(",".join(str(v) for v in row) for row in mask) + "\n",
        encoding="utf-8",
    )
    (out_dir / "diva_settings.csv").write_text(
        "param,len_x_ratio,len_y_m,epsilon2\n"
        "default,0.24,20.0,0.05\n"
        "temperature,0.24,15.0,0.02\n",
        encoding="utf-8",
    )
    return xgrid, ygrid, mask


def _read_numeric_matrix(csv_path: Path) -> list[list[float]]:
    rows = []
    with csv_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rows.append([float(tok) for tok in line.split(",")])
    return rows


class TestJuliaDivandSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_run_divand_section_combined_contracts(self):
        julia_bin = _resolve_binary("julia", "JULIA_BIN")
        if not julia_bin:
            self.skipTest("Julia executable not found (set JULIA_BIN or add julia to PATH)")

        xgrid, ygrid, mask = _write_synthetic_section_inputs(self.out_dir, nx=24, ny=20)
        obs_rows = []
        for x in (121.1, 121.4, 121.8, 122.1):
            for depth in range(5, 85, 5):
                t_val = 26.0 - 0.1 * depth + 0.8 * (x - 121.0)
                s_val = 35.0 if depth <= 30 else 33.5
                par_val = 500.0 * math.exp(-0.12 * depth)
                obs_rows.append((x, depth, t_val, s_val, par_val))
        with (self.out_dir / "diva_obs.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["X_Coord", "Depth", "temperature", "salinity", "par"])
            w.writerows(obs_rows)

        res = subprocess.run(
            [julia_bin, str(SCRIPTS_DIR / "run_divand_section.jl"), str(self.out_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertEqual(res.returncode, 0, msg=f"Julia DIVAnd failed:\n{res.stdout}\n{res.stderr}")

        for param, lo, hi in [("temperature", 12.0, 32.0), ("salinity", 31.0, 37.5)]:
            int_path = self.out_dir / f"diva_int_{param}.csv"
            err_path = self.out_dir / f"diva_err_{param}.csv"
            self.assertTrue(int_path.is_file(), f"missing {int_path.name}")
            self.assertTrue(err_path.is_file(), f"missing {err_path.name}")
            int_mat = _read_numeric_matrix(int_path)
            err_mat = _read_numeric_matrix(err_path)
            self.assertEqual(len(int_mat), len(xgrid))
            self.assertEqual(len(int_mat[0]), len(ygrid))
            water_vals = [int_mat[i][j] for i in range(len(xgrid)) for j in range(len(ygrid)) if mask[i][j] == 1]
            err_vals = [err_mat[i][j] for i in range(len(xgrid)) for j in range(len(ygrid)) if mask[i][j] == 1]
            self.assertTrue(all(math.isfinite(v) for v in water_vals), f"non-finite values in {int_path.name}")
            self.assertTrue(all(lo <= v <= hi for v in water_vals), f"{param} out of range: [{min(water_vals)}, {max(water_vals)}]")
            self.assertTrue(all(math.isfinite(v) and v >= 0.0 for v in err_vals), f"invalid CPME errors in {err_path.name}")

        diag_path = self.out_dir / "diva_diagnostics.json"
        self.assertTrue(diag_path.is_file(), "missing diva_diagnostics.json")
        diag = json.loads(diag_path.read_text(encoding="utf-8"))
        s_diag = diag["parameters"]["salinity"]
        for key in ("obs_min", "obs_max", "fi_min", "fi_max", "below_obs_count", "above_obs_count", "overshoot_detected"):
            self.assertIn(key, s_diag)
        self.assertTrue(s_diag["overshoot_detected"], f"expected overshoot on sharp step: {s_diag}")
        self.assertGreater(s_diag["below_obs_count"] + s_diag["above_obs_count"], 0)
        self.assertIn("[DIVAnd] WARNING: overshoot", res.stdout)

        p_diag = diag["parameters"]["par"]
        self.assertEqual(p_diag["transform"], "log")
        self.assertFalse(p_diag["physical_violation"])
        self.assertGreaterEqual(p_diag["fi_min"], 0.0)
        par_mat = _read_numeric_matrix(self.out_dir / "diva_int_par.csv")
        par_vals = [par_mat[i][j] for i in range(len(xgrid)) for j in range(len(ygrid)) if mask[i][j] == 1]
        self.assertTrue(all(v >= 0.0 for v in par_vals), f"negative PAR values found: {min(par_vals)}")


if __name__ == "__main__":
    unittest.main()
