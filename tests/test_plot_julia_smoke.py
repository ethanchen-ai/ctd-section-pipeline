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


class TestPlotJuliaSmoke(unittest.TestCase):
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
            [sys.executable, str(SCRIPTS_DIR / "plot_ctd_section.py"), "--config", str(cfg_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res.returncode, 0, msg=f"plot_ctd_section.py failed:\n{res.stdout}\n{res.stderr}")

        for name in ["section_temperature.png", "section_salinity.png", "section_ALL_combined.png"]:
            png_path = self.out_dir / name
            self.assertTrue(png_path.is_file(), f"missing {name}")
            header = png_path.read_bytes()[:8]
            self.assertEqual(header, PNG_SIGNATURE, f"{name} is not a valid PNG")
            self.assertGreater(png_path.stat().st_size, 1000, f"{name} unexpectedly small")

    def test_build_bottom_polygon_dist_haversine_and_steep_slope_bounds(self):
        import numpy as np  # noqa: E402
        import pandas as pd  # noqa: E402
        import download_bathymetry  # noqa: E402
        import plot_ctd_section  # noqa: E402

        tif_path = self.out_dir / "synth_bathy.tif"
        glon = np.linspace(120.5, 122.5, 80)
        glat = np.linspace(24.5, 26.5, 80)
        lon_g, lat_g = np.meshgrid(glon, glat)
        z_grid = np.where((lat_g < 25.5) & (lon_g < 121.3), -40.0, np.where(lon_g < 121.7, -450.0, -1200.0))
        download_bathymetry.write_geotiff_grid(tif_path, glon, glat, z_grid.astype(np.float32))

        st_steep = pd.DataFrame({
            "Longitude": [121.0, 121.1, 121.2, 121.3, 121.45, 121.65],
            "Latitude": [25.0] * 6,
            "X_Coord": [0.0, 10.0, 20.0, 30.0, 45.0, 65.0],
            "Bottom_Depth": [20.0, 25.0, 30.0, 120.0, 650.0, 1400.0],
        })
        poly_cr = plot_ctd_section.build_bottom_polygon(st_steep, "dist", "spatial", 1500.0, bathy_tif=None)
        self.assertTrue(np.all(np.isfinite(poly_cr["depth_smooth"])))
        self.assertGreaterEqual(float(poly_cr["depth_smooth"].min()), 20.0 - 1e-6)
        self.assertLessEqual(float(poly_cr["depth_smooth"].max()), 1400.0 + 1e-6)

        d12 = plot_ctd_section.haversine_km(121.0, 25.0, 121.0, 26.0)
        d23 = plot_ctd_section.haversine_km(121.0, 26.0, 122.0, 26.0)
        st_l = pd.DataFrame({
            "Longitude": [121.0, 121.0, 122.0],
            "Latitude": [25.0, 26.0, 26.0],
            "Bottom_Depth": [45.0, 420.0, 1180.0],
            "X_Coord": [0.0, round(d12, 3), round(d12 + d23, 3)],
        })
        poly_dist = plot_ctd_section.build_bottom_polygon(st_l, "dist", "spatial", 1500.0, bathy_tif=str(tif_path))
        self.assertEqual(len(poly_dist), 500)
        self.assertTrue(np.all(np.diff(poly_dist["X_Coord"]) >= 0.0))
        self.assertGreaterEqual(float(poly_dist["X_Coord"].iloc[0]), 0.0)
        self.assertLess(float(poly_dist["X_Coord"].iloc[0]), 1.0)
        self.assertLess(abs(float(poly_dist["X_Coord"].iloc[-1]) - (d12 + d23)), 1.0)
        self.assertGreaterEqual(float(poly_dist["depth_smooth"].min()), 40.0 - 1e-6)
        self.assertLessEqual(float(poly_dist["depth_smooth"].max()), 1200.0 + 1e-6)

    def test_run_divand_writes_diagnostics_and_warns_on_overshoot(self):
        julia_bin = _resolve_binary("julia", "JULIA_BIN")
        if not julia_bin:
            self.skipTest("Julia executable not found (set JULIA_BIN or add julia to PATH)")

        xgrid, ygrid, _ = _write_synthetic_section_inputs(self.out_dir, nx=24, ny=20)
        # Sharp vertical step induces variational Gibbs overshoot in DIVAnd
        step_rows = []
        for x in (121.1, 121.4, 121.8, 122.1):
            for depth in range(5, 85, 5):
                val = 28.0 if depth <= 30 else 18.0
                step_rows.append((x, depth, val))
        with (self.out_dir / "diva_obs.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["X_Coord", "Depth", "temperature"])
            w.writerows(step_rows)

        res = subprocess.run(
            [julia_bin, str(SCRIPTS_DIR / "run_divand_section.jl"), str(self.out_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertEqual(res.returncode, 0, msg=f"Julia DIVAnd failed:\n{res.stdout}\n{res.stderr}")

        diag_path = self.out_dir / "diva_diagnostics.json"
        self.assertTrue(diag_path.is_file(), "missing diva_diagnostics.json")
        diag = json.loads(diag_path.read_text(encoding="utf-8"))
        self.assertIn("parameters", diag)
        self.assertIn("temperature", diag["parameters"])
        t_diag = diag["parameters"]["temperature"]
        for key in ("obs_min", "obs_max", "fi_min", "fi_max", "below_obs_count", "above_obs_count", "overshoot_detected"):
            self.assertIn(key, t_diag)
        self.assertAlmostEqual(t_diag["obs_min"], 18.0, places=6)
        self.assertAlmostEqual(t_diag["obs_max"], 28.0, places=6)
        self.assertTrue(t_diag["overshoot_detected"], f"expected overshoot on sharp step: {t_diag}")
        self.assertGreater(t_diag["below_obs_count"] + t_diag["above_obs_count"], 0)
        self.assertIn("[DIVAnd] WARNING: overshoot", res.stdout)

    def test_run_divand_log_transform_for_par_avoids_negative_values(self):
        julia_bin = _resolve_binary("julia", "JULIA_BIN")
        if not julia_bin:
            self.skipTest("Julia executable not found (set JULIA_BIN or add julia to PATH)")

        xgrid, ygrid, mask = _write_synthetic_section_inputs(self.out_dir, nx=24, ny=20)
        par_rows = []
        for x in (121.1, 121.4, 121.8, 122.1):
            for depth in range(5, 85, 5):
                par_val = 500.0 * math.exp(-0.12 * depth)
                par_rows.append((x, depth, par_val))
        with (self.out_dir / "diva_obs.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["X_Coord", "Depth", "par"])
            w.writerows(par_rows)

        res = subprocess.run(
            [julia_bin, str(SCRIPTS_DIR / "run_divand_section.jl"), str(self.out_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        self.assertEqual(res.returncode, 0, msg=f"Julia DIVAnd failed:\n{res.stdout}\n{res.stderr}")

        diag = json.loads((self.out_dir / "diva_diagnostics.json").read_text(encoding="utf-8"))
        self.assertFalse(diag["any_physical_violation"])
        p_diag = diag["parameters"]["par"]
        self.assertEqual(p_diag["transform"], "log")
        self.assertFalse(p_diag["physical_violation"])
        self.assertGreaterEqual(p_diag["fi_min"], 0.0)

        int_mat = _read_numeric_matrix(self.out_dir / "diva_int_par.csv")
        water_vals = [
            int_mat[i][j]
            for i in range(len(xgrid))
            for j in range(len(ygrid))
            if mask[i][j] == 1
        ]
        self.assertTrue(all(v >= 0.0 for v in water_vals), f"negative PAR values found: {min(water_vals)}")

    def test_tight_param_ranges_envelope_mask_and_plot_parity(self):
        import numpy as np  # noqa: E402
        import pandas as pd  # noqa: E402
        import plot_ctd_section  # noqa: E402
        import process_ctd_cnv  # noqa: E402

        oxy_bm = process_ctd_cnv.compute_recommended_bm("oxygen", 5.253, 6.843)
        self.assertAlmostEqual(oxy_bm[0], 6.85, places=6)
        self.assertAlmostEqual(oxy_bm[1], 5.25, places=6)
        self.assertAlmostEqual(oxy_bm[2], 0.5, places=6)
        self.assertAlmostEqual(oxy_bm[3], 0.1, places=6)

        tr_bm = process_ctd_cnv.compute_recommended_bm("beamTransmission", 77.78, 92.12)
        self.assertLessEqual(tr_bm[0], 100.0)
        self.assertAlmostEqual(tr_bm[0], 93.0, places=6)
        self.assertAlmostEqual(tr_bm[1], 77.0, places=6)

        fl_bm = process_ctd_cnv.compute_recommended_bm("fluorescence", 0.01, 0.58)
        self.assertAlmostEqual(fl_bm[0], 0.6, places=6)
        self.assertAlmostEqual(fl_bm[1], 0.0, places=6)

        opts_150 = plot_ctd_section.resolve_plot_options({}, "spatial", 150)
        self.assertFalse(opts_150["station_envelope_mask"])
        self.assertEqual(opts_150["depth_breaks"], [0, 25, 50, 75, 100, 125, 150])
        self.assertEqual(opts_150["station_label_color"], "#b91c1c")
        self.assertIsNone(opts_150["x_decimals"])

        opts_300 = plot_ctd_section.resolve_plot_options({"x_decimals": 2, "station_envelope_mask": True}, "spatial", 300)
        self.assertTrue(opts_300["station_envelope_mask"])
        self.assertEqual(opts_300["depth_breaks"], [0, 50, 100, 150, 200, 250, 300])
        self.assertEqual(opts_300["x_decimals"], 2)

        for dmax, expected_tick in [(20, 5), (40, 10), (50, 25), (200, 25), (500, 50), (800, 100), (1500, 200), (3000, 500), (6000, 1000)]:
            self.assertEqual(plot_ctd_section.resolve_plot_options({}, "spatial", dmax)["depth_tick_by"], expected_tick)

        opts_temp = plot_ctd_section.resolve_plot_options({}, "temporal", 150)
        self.assertFalse(opts_temp["station_envelope_mask"])

        prof_path = self.out_dir / "envelope_profiles.csv"
        pd.DataFrame({
            "Station_Cast": ["A-1", "A-1", "B-1", "B-1"],
            "Depth": [5, 40, 5, 120],
        }).to_csv(prof_path, index=False)
        st_meta = pd.DataFrame({
            "Station_Cast": ["A-1", "B-1"],
            "X_Coord": [121.0, 122.0],
            "Max_Cast_Depth": [40, 120],
        })
        env_y = plot_ctd_section.compute_station_depth_envelope(prof_path, st_meta, [121.0, 121.5, 122.0])
        self.assertIsNotNone(env_y)
        self.assertEqual(len(env_y), 3)
        self.assertAlmostEqual(float(env_y[0]), 40.0, places=6)
        self.assertAlmostEqual(float(env_y[1]), 80.0, places=6)
        self.assertAlmostEqual(float(env_y[2]), 120.0, places=6)

        vals_masked = np.array([20.0, 20.0, 20.0])
        depths_test = np.array([60.0, 90.0, 110.0])
        vals_masked[depths_test > (env_y + 1.0)] = np.nan
        self.assertTrue(np.isnan(vals_masked[0]) and np.isnan(vals_masked[1]) and not np.isnan(vals_masked[2]))

        # Render full PNG: default omits envelope mask; explicit TRUE enables it
        xgrid, ygrid, _ = _write_synthetic_section_inputs(self.out_dir, nx=20, ny=16)
        for param, base, slope_z in [("temperature", 26.0, -0.1), ("oxygen", 6.8, -0.015)]:
            int_rows = [",".join(f"{base + slope_z * y:.4f}" for y in ygrid) for _ in xgrid]
            err_rows = [",".join("0.05" for _ in ygrid) for _ in xgrid]
            (self.out_dir / f"diva_int_{param}.csv").write_text("\n".join(int_rows) + "\n", encoding="utf-8")
            (self.out_dir / f"diva_err_{param}.csv").write_text("\n".join(err_rows) + "\n", encoding="utf-8")
        pr = json.loads((self.out_dir / "param_ranges.json").read_text(encoding="utf-8"))
        pr["oxygen"] = {"obs_min": 5.253, "obs_max": 6.843, "recommended_bm": [6.85, 5.25, 0.5, 0.1]}
        (self.out_dir / "param_ranges.json").write_text(json.dumps(pr, indent=2), encoding="utf-8")

        cfg_default = self.out_dir / "job_config_parity_default.json"
        cfg_default.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "oxygen"],
                "section_mode": "spatial",
                "x_axis_type": "lon",
                "x_decimals": 2,
                "combined_ncol": 2,
                "plot_title": "Parity Default Smoke Test",
            }),
            encoding="utf-8",
        )
        res_default = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ctd_section.py"), "--config", str(cfg_default)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_default.returncode, 0, msg=f"plot_ctd_section.py (default) failed:\n{res_default.stdout}\n{res_default.stderr}")
        self.assertNotIn("Station depth envelope mask enabled", res_default.stderr + res_default.stdout)

        cfg_masked = self.out_dir / "job_config_parity_masked.json"
        cfg_masked.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "oxygen"],
                "section_mode": "spatial",
                "x_axis_type": "lon",
                "x_decimals": 2,
                "station_envelope_mask": True,
                "combined_ncol": 2,
                "plot_title": "Parity Envelope Smoke Test",
            }),
            encoding="utf-8",
        )
        res_plot = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ctd_section.py"), "--config", str(cfg_masked)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_plot.returncode, 0, msg=f"plot_ctd_section.py (masked) failed:\n{res_plot.stdout}\n{res_plot.stderr}")
        self.assertIn("Station depth envelope mask enabled", res_plot.stderr + res_plot.stdout)
        out_png = self.out_dir / "section_oxygen.png"
        self.assertTrue(out_png.is_file())
        self.assertEqual(out_png.read_bytes()[:8], PNG_SIGNATURE)

    def test_plot_ts_diagram_renders_and_skips_when_missing_salinity(self):
        _write_synthetic_section_inputs(self.out_dir, nx=20, ny=16)
        cfg_ts = self.out_dir / "job_config_ts.json"
        cfg_ts.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "enable_ts_diagram": True,
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_season_overlay": "both",
                "plot_title": "T-S Smoke Test",
            }),
            encoding="utf-8",
        )
        res = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_ts)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res.returncode, 0, msg=f"plot_ts_diagram.py failed:\n{res.stdout}\n{res.stderr}")
        ts_png = self.out_dir / "ts_diagram.png"
        self.assertTrue(ts_png.is_file())
        self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

        # Negative test: missing salinity column should exit 0 cleanly without creating ts_diagram.png
        ts_png.unlink()
        (self.out_dir / "ctd_1m_profiles.csv").write_text(
            "Station_Cast,Depth,temperature\n"
            "1-1,5,25.5\n"
            "1-1,15,24.5\n",
            encoding="utf-8",
        )
        res_neg = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_ts)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_neg.returncode, 0, msg=f"plot_ts_diagram.py negative test failed:\n{res_neg.stdout}\n{res_neg.stderr}")
        self.assertFalse(ts_png.exists())

    def test_plot_ts_diagram_upstream_envelope_modes_and_missing_ref(self):
        _write_synthetic_section_inputs(self.out_dir, nx=20, ny=16)
        with (self.out_dir / "ctd_1m_profiles.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Station_Cast", "Depth", "temperature", "salinity"])
            for d in range(10, 210, 20):
                w.writerow(["N5-1", d, 28.0 - 0.05 * d, 34.5 + 0.002 * d])
                w.writerow(["N1-1", d, 26.0 - 0.04 * d, 33.8 + 0.001 * d])

        cfg_on = self.out_dir / "job_ts_env_on.json"
        cfg_on.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_upstream_envelope": True,
            }),
            encoding="utf-8",
        )
        res_on = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_on)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_on.returncode, 0, msg=res_on.stderr)
        self.assertIn("Continuous Anomaly Summary", res_on.stdout + res_on.stderr)
        ts_png = self.out_dir / "ts_diagram.png"
        self.assertTrue(ts_png.is_file())
        self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)
        metrics_csv = self.out_dir / "ts_spiciness_metrics.csv"
        self.assertTrue(metrics_csv.is_file())
        with metrics_csv.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            self.assertEqual(
                reader.fieldnames,
                ["Station_Cast", "water_mass", "n_points", "sigma_min", "sigma_max", "mean_dpi", "mean_dS"],
            )
            rows_on = list(reader)
        self.assertEqual(len(rows_on), 4)
        self.assertEqual({(r["Station_Cast"], r["water_mass"]) for r in rows_on}, {
            ("N1-1", "Kuroshio"), ("N1-1", "TSW"),
            ("N5-1", "Kuroshio"), ("N5-1", "TSW"),
        })
        n1_kuro = next(r for r in rows_on if r["Station_Cast"] == "N1-1" and r["water_mass"] == "Kuroshio")
        self.assertTrue(int(n1_kuro["n_points"]) > 0)
        self.assertLess(float(n1_kuro["mean_dpi"]), 0.0)
        self.assertLess(float(n1_kuro["mean_dS"]), 0.0)

        legacy_ref = self.out_dir / "legacy_single_wm.csv"
        legacy_ref.write_text(
            "profile_id,pressure,temperature,salinity\n"
            "P1,5,28.5,34.3\nP1,150,20.5,34.85\nP1,600,7.5,34.30\n"
            "P2,5,28.2,34.2\nP2,150,20.2,34.80\nP2,600,7.4,34.28\n",
            encoding="utf-8",
        )
        ts_png.unlink()
        cfg_single = self.out_dir / "job_ts_single_panel.json"
        cfg_single.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_upstream_envelope": True,
                "ts_upstream_ref_csv": str(legacy_ref),
                "enable_spiciness_panel": False,
            }),
            encoding="utf-8",
        )
        res_single = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_single)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_single.returncode, 0, msg=res_single.stderr)
        self.assertIn("Continuous Anomaly Summary", res_single.stdout + res_single.stderr)
        self.assertTrue(ts_png.is_file())
        self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)
        metrics_csv.unlink()

        ts_png.unlink()
        cfg_off = self.out_dir / "job_ts_env_off.json"
        cfg_off.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_upstream_envelope": False,
            }),
            encoding="utf-8",
        )
        res_off = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_off)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_off.returncode, 0, msg=res_off.stderr)
        self.assertNotIn("Continuous Anomaly Summary", res_off.stdout + res_off.stderr)
        self.assertFalse(metrics_csv.exists())
        self.assertTrue(ts_png.is_file())

        ts_png.unlink()
        cfg_missing = self.out_dir / "job_ts_env_missing.json"
        cfg_missing.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_upstream_envelope": True,
                "ts_upstream_ref_csv": str(self.out_dir / "nonexistent_ref.csv"),
            }),
            encoding="utf-8",
        )
        res_missing = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_missing)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_missing.returncode, 0, msg=res_missing.stderr)
        self.assertIn("找不到上游水團參考檔", res_missing.stdout + res_missing.stderr)
        self.assertTrue(ts_png.is_file())

        custom_ref = self.out_dir / "custom_wm_ref.csv"
        custom_ref.write_text(
            "water_mass,station_id,lon,lat,depth,temperature,salinity\n"
            "Custom_Water_A,A1,121.0,25.0,5,28.5,34.3\n"
            "Custom_Water_A,A1,121.0,25.0,150,20.5,34.85\n"
            "Custom_Water_A,A2,121.2,25.1,5,28.2,34.2\n"
            "Custom_Water_A,A2,121.2,25.1,150,20.2,34.80\n"
            "Custom_Water_B,B1,120.5,24.8,5,27.0,33.7\n"
            "Custom_Water_B,B1,120.5,24.8,60,24.0,34.1\n"
            "Custom_Water_B,B2,120.6,24.9,5,26.8,33.6\n"
            "Custom_Water_B,B2,120.6,24.9,60,23.8,34.0\n",
            encoding="utf-8",
        )
        ts_png.unlink()
        cfg_custom = self.out_dir / "job_ts_custom_wm.json"
        cfg_custom.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_upstream_envelope": True,
                "ts_upstream_ref_csv": str(custom_ref),
                "enable_spiciness_panel": False,
            }),
            encoding="utf-8",
        )
        res_custom = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_custom)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_custom.returncode, 0, msg=res_custom.stderr)
        self.assertTrue(ts_png.is_file())
        self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)
        self.assertTrue(metrics_csv.is_file())
        with metrics_csv.open("r", encoding="utf-8") as f:
            rows_custom = list(csv.DictReader(f))
        self.assertEqual({(r["Station_Cast"], r["water_mass"]) for r in rows_custom}, {
            ("N1-1", "Custom_Water_A"), ("N1-1", "Custom_Water_B"),
            ("N5-1", "Custom_Water_A"), ("N5-1", "Custom_Water_B"),
        })

        # Multi-water-mass evaluation with spiciness panel enabled (clean station-only legend)
        ts_png.unlink()
        metrics_csv.unlink()
        cfg_custom_sp = self.out_dir / "job_ts_custom_wm_sp.json"
        cfg_custom_sp.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_upstream_envelope": True,
                "ts_upstream_ref_csv": str(custom_ref),
                "enable_spiciness_panel": True,
            }),
            encoding="utf-8",
        )
        res_custom_sp = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "plot_ts_diagram.py"), "--config", str(cfg_custom_sp)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        self.assertEqual(res_custom_sp.returncode, 0, msg=res_custom_sp.stderr)
        self.assertIn("Continuous Anomaly Summary", res_custom_sp.stdout + res_custom_sp.stderr)
        self.assertTrue(ts_png.is_file())
        self.assertTrue(metrics_csv.is_file())
        with metrics_csv.open("r", encoding="utf-8") as f:
            rows_custom_sp = list(csv.DictReader(f))
        self.assertEqual(len(rows_custom_sp), 4)

    def test_plot_ts_diagram_median_curve_continuous_anomalies(self):
        import math  # noqa: E402
        import plot_ts_diagram as ptd  # noqa: E402
        import pandas as pd  # noqa: E402

        custom_ref = self.out_dir / "unit_custom_ref.csv"
        custom_ref.write_text(
            "water_mass,station_id,lon,lat,depth,temperature,salinity\n"
            "Alpha_WM,S1,120.0,20.0,10,26.0,34.00\n"
            "Alpha_WM,S1,120.0,20.0,100,20.0,34.40\n"
            "Alpha_WM,S1,120.0,20.0,200,14.0,34.60\n"
            "Alpha_WM,S2,120.1,20.1,10,26.0,34.20\n"
            "Alpha_WM,S2,120.1,20.1,100,20.0,34.60\n"
            "Alpha_WM,S2,120.1,20.1,200,14.0,34.80\n"
            "Beta_WM,B1,121.0,21.0,10,25.0,33.50\n"
            "Beta_WM,B1,121.0,21.0,150,18.0,34.10\n"
            "Beta_WM,B2,121.1,21.1,10,25.0,33.70\n"
            "Beta_WM,B2,121.1,21.1,150,18.0,34.30\n"
            "Cold_WM,C1,122.0,22.0,500,5.0,34.30\n"
            "Cold_WM,C1,122.0,22.0,800,4.0,34.40\n"
            "Cold_WM,C2,122.1,22.1,500,5.2,34.35\n"
            "Cold_WM,C2,122.1,22.1,800,4.1,34.42\n",
            encoding="utf-8",
        )
        env = ptd.build_upstream_envelopes(custom_ref)
        self.assertIsNotNone(env)
        stats = env["stats"]
        self.assertIn("S_med", stats.columns)
        self.assertIn("pi_med", stats.columns)
        self.assertTrue((stats["S_med"] >= stats["S_min"] - 1e-9).all())
        self.assertTrue((stats["S_med"] <= stats["S_max"] + 1e-9).all())

        # Shallow shelf points (< 50 m) must still be evaluated against overlapping water masses
        obs_df = pd.DataFrame({
            "Station_Cast": ["STN-A", "STN-A", "STN-B", "STN-B"],
            "Depth": [15.0, 30.0, 80.0, 140.0],
            "temperature": [23.0, 21.0, 20.0, 17.0],
            "salinity": [34.35, 34.45, 34.45, 34.55],
        })
        obs_df["sigma_theta"], obs_df["spice"] = ptd.compute_sigma_and_spice(
            obs_df["salinity"].to_numpy(), obs_df["temperature"].to_numpy(), obs_df["Depth"].to_numpy()
        )
        metrics = ptd.compute_multi_wm_metrics(obs_df, stats)
        self.assertEqual(
            list(metrics.columns),
            ["Station_Cast", "water_mass", "n_points", "sigma_min", "sigma_max", "mean_dpi", "mean_dS"],
        )
        self.assertEqual(len(metrics), 6)  # 2 stations x 3 water masses

        row_a_alpha = metrics[(metrics["Station_Cast"] == "STN-A") & (metrics["water_mass"] == "Alpha_WM")].iloc[0]
        self.assertEqual(int(row_a_alpha["n_points"]), 2)
        self.assertTrue(math.isfinite(float(row_a_alpha["sigma_min"])))
        self.assertTrue(math.isfinite(float(row_a_alpha["sigma_max"])))
        self.assertNotAlmostEqual(float(row_a_alpha["mean_dS"]), 0.0, places=4)
        self.assertNotAlmostEqual(float(row_a_alpha["mean_dpi"]), 0.0, places=4)

        row_a_beta = metrics[(metrics["Station_Cast"] == "STN-A") & (metrics["water_mass"] == "Beta_WM")].iloc[0]
        self.assertGreater(float(row_a_beta["mean_dS"]), float(row_a_alpha["mean_dS"]))

        # Non-overlapping density range -> n_points=0 and NaN metrics
        row_a_cold = metrics[(metrics["Station_Cast"] == "STN-A") & (metrics["water_mass"] == "Cold_WM")].iloc[0]
        self.assertEqual(int(row_a_cold["n_points"]), 0)
        self.assertTrue(math.isnan(float(row_a_cold["sigma_min"])))
        self.assertTrue(math.isnan(float(row_a_cold["sigma_max"])))
        self.assertTrue(math.isnan(float(row_a_cold["mean_dpi"])))
        self.assertTrue(math.isnan(float(row_a_cold["mean_dS"])))

if __name__ == "__main__":
    unittest.main()
