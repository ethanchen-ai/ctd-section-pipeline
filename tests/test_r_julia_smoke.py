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

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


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
        "default,0.25,20.0,0.05\n"
        "temperature,0.25,18.0,0.05\n",
        encoding="utf-8",
    )

    stations = [
        ("1-1", "1", "1", 121.1, 25.0, 90.0, 80.0),
        ("2-1", "2", "1", 121.4, 25.05, 92.0, 82.0),
        ("3-1", "3", "1", 121.8, 25.1, 95.0, 85.0),
        ("4-1", "4", "1", 122.1, 25.15, 95.0, 85.0),
    ]
    with (out_dir / "station_summary.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Station_Cast", "Station", "Cast", "Date", "Start_Time", "Latitude", "Longitude", "Bottom_Depth", "Max_Cast_Depth", "X_Coord", "Label"])
        for cid, stn, cst, lon, lat, bdep, mdep in stations:
            w.writerow([cid, stn, cst, "2026-03-01", "0800", lat, lon, bdep, mdep, lon, f"St.{stn}"])

    obs_rows = []
    prof_rows = []
    for cid, stn, cst, lon, lat, bdep, mdep in stations:
        for depth in range(5, 85, 10):
            temp = 26.0 - 0.1 * depth + (lon - 121.0) * 0.8
            sal = 34.0 + 0.01 * depth - (lon - 121.0) * 0.15
            obs_rows.append((lon, depth, temp, sal))
            prof_rows.append((cid, stn, cst, lat, lon, depth, temp, sal, lon, bdep, mdep))

    with (out_dir / "diva_obs.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["X_Coord", "Depth", "temperature", "salinity"])
        w.writerows(obs_rows)

    with (out_dir / "ctd_1m_profiles.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Station_Cast", "Station", "Cast", "Latitude", "Longitude", "Depth", "temperature", "salinity", "X_Coord", "Bottom_Depth", "Max_Cast_Depth"])
        w.writerows(prof_rows)

    param_ranges = {
        "temperature": {"obs_min": 18.0, "obs_max": 27.0, "recommended_bm": [27.0, 18.0, 1.0, 0.25]},
        "salinity": {"obs_min": 33.8, "obs_max": 34.9, "recommended_bm": [35.0, 33.8, 0.2, 0.05]},
    }
    (out_dir / "param_ranges.json").write_text(json.dumps(param_ranges, indent=2), encoding="utf-8")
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


class TestRJuliaSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_run_divand_section_produces_finite_matrices(self):
        julia_bin = _resolve_binary("julia", "JULIA_BIN")
        if not julia_bin:
            self.skipTest("Julia executable not found (set JULIA_BIN or add julia to PATH)")

        xgrid, ygrid, mask = _write_synthetic_section_inputs(self.out_dir, nx=20, ny=16)
        res = subprocess.run(
            [julia_bin, str(SCRIPTS_DIR / "run_divand_section.jl"), str(self.out_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertEqual(res.returncode, 0, msg=f"Julia DIVAnd failed:\n{res.stdout}\n{res.stderr}")

        for param, lo, hi in [("temperature", 12.0, 32.0), ("salinity", 32.0, 36.5)]:
            int_path = self.out_dir / f"diva_int_{param}.csv"
            err_path = self.out_dir / f"diva_err_{param}.csv"
            self.assertTrue(int_path.is_file(), f"missing {int_path.name}")
            self.assertTrue(err_path.is_file(), f"missing {err_path.name}")

            int_mat = _read_numeric_matrix(int_path)
            err_mat = _read_numeric_matrix(err_path)
            self.assertEqual(len(int_mat), len(xgrid))
            self.assertEqual(len(int_mat[0]), len(ygrid))
            self.assertEqual(len(err_mat), len(xgrid))
            self.assertEqual(len(err_mat[0]), len(ygrid))

            water_vals = [
                int_mat[i][j]
                for i in range(len(xgrid))
                for j in range(len(ygrid))
                if mask[i][j] == 1
            ]
            err_vals = [
                err_mat[i][j]
                for i in range(len(xgrid))
                for j in range(len(ygrid))
                if mask[i][j] == 1
            ]
            self.assertTrue(all(math.isfinite(v) for v in water_vals), f"non-finite values in {int_path.name}")
            self.assertTrue(all(lo <= v <= hi for v in water_vals), f"{param} out of range: [{min(water_vals)}, {max(water_vals)}]")
            self.assertTrue(all(math.isfinite(v) and v >= 0.0 for v in err_vals), f"invalid CPME errors in {err_path.name}")

    def test_plot_ctd_section_renders_single_and_combined_pngs(self):
        rscript_bin = _resolve_binary("Rscript", "RSCRIPT_BIN")
        if not rscript_bin:
            self.skipTest("Rscript executable not found (set RSCRIPT_BIN or add Rscript to PATH)")

        xgrid, ygrid, _ = _write_synthetic_section_inputs(self.out_dir, nx=20, ny=16)
        for param, base, slope_z, slope_x in [
            ("temperature", 26.0, -0.1, 0.8),
            ("salinity", 34.0, 0.01, -0.15),
        ]:
            int_rows = [
                ",".join(f"{base + slope_z * y + slope_x * (x - 121.0):.4f}" for y in ygrid)
                for x in xgrid
            ]
            err_rows = [",".join("0.05" for _ in ygrid) for _ in xgrid]
            (self.out_dir / f"diva_int_{param}.csv").write_text("\n".join(int_rows) + "\n", encoding="utf-8")
            (self.out_dir / f"diva_err_{param}.csv").write_text("\n".join(err_rows) + "\n", encoding="utf-8")

        cfg_path = self.out_dir / "job_config.json"
        cfg_path.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "section_mode": "spatial",
                "x_axis_type": "lon",
                "combined_ncol": 2,
                "plot_title": "Smoke Test Section",
            }),
            encoding="utf-8",
        )

        res = subprocess.run(
            [rscript_bin, str(SCRIPTS_DIR / "plot_ctd_section.R"), "--config", str(cfg_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res.returncode, 0, msg=f"plot_ctd_section.R failed:\n{res.stdout}\n{res.stderr}")

        for name in ["section_temperature.png", "section_salinity.png", "section_ALL_combined.png"]:
            png_path = self.out_dir / name
            self.assertTrue(png_path.is_file(), f"missing {name}")
            header = png_path.read_bytes()[:8]
            self.assertEqual(header, PNG_SIGNATURE, f"{name} is not a valid PNG")
            self.assertGreater(png_path.stat().st_size, 1000, f"{name} unexpectedly small")

    def test_build_bottom_polygon_dist_haversine_and_steep_slope_bounds(self):
        rscript_bin = _resolve_binary("Rscript", "RSCRIPT_BIN")
        if not rscript_bin:
            self.skipTest("Rscript executable not found (set RSCRIPT_BIN or add Rscript to PATH)")

        probe_r = self.out_dir / "probe_bathy.R"
        tif_path = (self.out_dir / "synth_bathy.tif").as_posix()
        proc_path = (SCRIPTS_DIR / "process_ctd_cnv.R").as_posix()
        plot_path = (SCRIPTS_DIR / "plot_ctd_section.R").as_posix()

        probe_r.write_text(
            f"""
suppressPackageStartupMessages(library(terra))
r <- terra::rast(xmin = 120.5, xmax = 122.5, ymin = 24.5, ymax = 26.5, ncols = 80, nrows = 80, crs = "EPSG:4326")
xy_cells <- terra::crds(r, df = TRUE)
vals <- ifelse(xy_cells$y < 25.5 & xy_cells$x < 121.3, -40, ifelse(xy_cells$x < 121.7, -450, -1200))
terra::values(r) <- vals
terra::writeRaster(r, "{tif_path}", overwrite = TRUE)

check_script <- function(path) {{
  env <- new.env(parent = globalenv())
  capture.output(sys.source(path, envir = env))

  st_steep <- data.frame(
    Longitude = c(121.0, 121.1, 121.2, 121.3, 121.45, 121.65),
    Latitude = rep(25.0, 6),
    X_Coord = c(0, 10, 20, 30, 45, 65),
    Bottom_Depth = c(20, 25, 30, 120, 650, 1400)
  )
  poly_cr <- env$build_bottom_polygon(st_steep, "dist", "spatial", 1500, bathy_tif = NULL)
  stopifnot(all(is.finite(poly_cr$depth_smooth)))
  stopifnot(min(poly_cr$depth_smooth) >= 20 - 1e-6)
  stopifnot(max(poly_cr$depth_smooth) <= 1400 + 1e-6)

  st_l <- data.frame(
    Longitude = c(121.0, 121.0, 122.0),
    Latitude = c(25.0, 26.0, 26.0),
    Bottom_Depth = c(45, 420, 1180)
  )
  d12 <- env$haversine_km(121.0, 25.0, 121.0, 26.0)
  d23 <- env$haversine_km(121.0, 26.0, 122.0, 26.0)
  st_l$X_Coord <- c(0, round(d12, 3), round(d12 + d23, 3))

  poly_dist <- env$build_bottom_polygon(st_l, "dist", "spatial", 1500, bathy_tif = "{tif_path}")
  stopifnot(nrow(poly_dist) == 500)
  stopifnot(all(diff(poly_dist$X_Coord) >= 0))
  stopifnot(poly_dist$X_Coord[1] > 0 && poly_dist$X_Coord[1] < 1.0)
  stopifnot(abs(tail(poly_dist$X_Coord, 1) - (d12 + d23)) < 1.0)
  stopifnot(min(poly_dist$depth_smooth) >= 40 - 1e-6)
  stopifnot(max(poly_dist$depth_smooth) <= 1200 + 1e-6)
}}

check_script("{proc_path}")
check_script("{plot_path}")
cat("BATHY_OK\\n")
""",
            encoding="utf-8",
        )

        res = subprocess.run(
            [rscript_bin, str(probe_r)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        self.assertEqual(res.returncode, 0, msg=f"Bathymetry probe failed:\n{res.stdout}\n{res.stderr}")
        self.assertIn("BATHY_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
