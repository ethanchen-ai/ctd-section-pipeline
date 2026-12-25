from __future__ import annotations

import contextlib
import csv
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _write_synthetic_section_inputs(out_dir: Path, nx: int = 20, ny: int = 16) -> tuple[list[float], list[float], list[list[int]]]:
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
        "temperature": {"obs_min": 18.0, "obs_max": 27.0, "recommended_bm": [27.5, 17.5, 2.5, 0.5]},
        "salinity": {"obs_min": 33.8, "obs_max": 34.9, "recommended_bm": [35.0, 33.8, 0.2, 0.05]},
    }
    (out_dir / "param_ranges.json").write_text(json.dumps(param_ranges, indent=2), encoding="utf-8")
    return xgrid, ygrid, mask


def _run_in_process(fn, cfg_path: Path) -> str:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        fn(cfg_path)
    return buf.getvalue()


class TestPlotSmoke(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_gebco_nc_h5py_reading_and_sharp_ridge_preservation(self):
        import h5py  # noqa: E402
        import numpy as np  # noqa: E402
        import pandas as pd  # noqa: E402
        import download_bathymetry  # noqa: E402
        import plot_ctd_section  # noqa: E402

        nc_path = self.out_dir / "synth_gebco.nc"
        glon = np.linspace(120.5, 123.0, 300)
        glat = np.linspace(24.5, 26.0, 180)
        lon_g, lat_g = np.meshgrid(glon, glat)
        # Flat 900 m basin with a sharp submarine ridge rising to 180 m around lon=121.75
        z_grid = -900.0 + 720.0 * np.exp(-((lon_g - 121.75) / 0.03) ** 2)
        with h5py.File(nc_path, "w") as f:
            f.create_dataset("lon", data=glon)
            f.create_dataset("lat", data=glat)
            elev = f.create_dataset("elevation", data=z_grid.astype(np.float32))
            elev.attrs["_FillValue"] = np.float32(-32767.0)

        cr_csv = self.out_dir / "cr_table.csv"
        with cr_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Station_Cast", "Latitude", "Longitude", "Bottom_Depth"])
            w.writerow(["N1-1", 25.25, 121.20, 900.0])
            w.writerow(["N2-1", 25.25, 122.30, 900.0])

        cfg = {
            "cr_table_csv": str(cr_csv),
            "output_dir": str(self.out_dir),
            "selected_casts": ["N1-1", "N2-1"],
            "gebco_nc": str(nc_path),
        }
        res = download_bathymetry.ensure_bathymetry(cfg, pad=0.25, force=False)
        self.assertEqual(res["source"], "gebco")
        bathy_tif = Path(res["path"])
        self.assertTrue(bathy_tif.is_file())
        self.assertEqual(bathy_tif.name, "bathy.tif")

        st_df = pd.DataFrame({
            "Longitude": [121.20, 122.30],
            "Latitude": [25.25, 25.25],
            "X_Coord": [121.20, 122.30],
            "Bottom_Depth": [900.0, 900.0],
        })
        poly = plot_ctd_section.build_bottom_polygon(st_df, "lon", "spatial", 1000.0, bathy_tif=str(bathy_tif))
        self.assertEqual(len(poly), 400)
        # Ridge peak (~180 m) must be preserved without wide-window over-smoothing
        self.assertLess(float(poly["depth_smooth"].min()), 210.0)
        self.assertGreater(float(poly["depth_smooth"].max()), 880.0)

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

        import plot_ctd_section  # noqa: E402

        _run_in_process(plot_ctd_section.run_plot_section, cfg_path)

        for name in ["section_temperature.png", "section_salinity.png", "section_ALL_combined.png"]:
            png_path = self.out_dir / name
            self.assertTrue(png_path.is_file(), f"missing {name}")
            self.assertEqual(png_path.read_bytes()[:8], PNG_SIGNATURE, f"{name} is not a valid PNG")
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
        self.assertEqual(len(poly_dist), 400)
        self.assertTrue(np.all(np.diff(poly_dist["X_Coord"]) >= 0.0))
        self.assertGreaterEqual(float(poly_dist["X_Coord"].iloc[0]), 0.0)
        self.assertLess(float(poly_dist["X_Coord"].iloc[0]), 1.0)
        self.assertLess(abs(float(poly_dist["X_Coord"].iloc[-1]) - (d12 + d23)), 1.0)
        self.assertGreaterEqual(float(poly_dist["depth_smooth"].min()), 40.0 - 1e-6)
        self.assertLessEqual(float(poly_dist["depth_smooth"].max()), 1200.0 + 1e-6)

    def test_tight_param_ranges_envelope_mask_and_plot_parity(self):
        import numpy as np  # noqa: E402
        import pandas as pd  # noqa: E402
        import plot_ctd_section  # noqa: E402
        import process_ctd_cnv  # noqa: E402

        oxy_bm = process_ctd_cnv.compute_recommended_bm("oxygen", 5.253, 6.843)
        self.assertAlmostEqual(oxy_bm[0], 7.0, places=6)
        self.assertAlmostEqual(oxy_bm[1], 5.0, places=6)
        self.assertAlmostEqual(oxy_bm[2], 0.5, places=6)
        self.assertAlmostEqual(oxy_bm[3], 0.1, places=6)

        tr_bm = process_ctd_cnv.compute_recommended_bm("beamTransmission", 77.78, 92.12)
        self.assertLessEqual(tr_bm[0], 100.0)
        self.assertAlmostEqual(tr_bm[0], 92.5, places=6)
        self.assertAlmostEqual(tr_bm[1], 77.5, places=6)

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
        out_default = _run_in_process(plot_ctd_section.run_plot_section, cfg_default)
        self.assertNotIn("Station depth envelope mask enabled", out_default)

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
        out_masked = _run_in_process(plot_ctd_section.run_plot_section, cfg_masked)
        self.assertIn("Station depth envelope mask enabled", out_masked)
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
        import plot_ts_diagram  # noqa: E402

        with mock.patch.object(plot_ts_diagram, "download_etopo_erddap", side_effect=RuntimeError("offline unit test")):
            _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_ts)
            ts_png = self.out_dir / "ts_diagram.png"
            self.assertTrue(ts_png.is_file())
            self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

            ts_png.unlink()
            (self.out_dir / "ctd_1m_profiles.csv").write_text(
                "Station_Cast,Depth,temperature\n"
                "1-1,5,25.5\n"
                "1-1,15,24.5\n",
                encoding="utf-8",
            )
            _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_ts)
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
        import plot_ts_diagram  # noqa: E402

        with mock.patch.object(plot_ts_diagram, "download_etopo_erddap", side_effect=RuntimeError("offline unit test")):
            _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_on)
            ts_png = self.out_dir / "ts_diagram.png"
            self.assertTrue(ts_png.is_file())
            self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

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
                }),
                encoding="utf-8",
            )
            _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_single)
            self.assertTrue(ts_png.is_file())
            self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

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
            _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_off)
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
            out_missing = _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_missing)
            self.assertIn("找不到上游水團參考檔", out_missing)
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
                }),
                encoding="utf-8",
            )
            _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_custom)
            self.assertTrue(ts_png.is_file())
            self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

    def test_plot_ts_diagram_upstream_auto_guard(self):
        import plot_ts_diagram  # noqa: E402

        _write_synthetic_section_inputs(self.out_dir, nx=20, ny=16)

        def _write_station_summary(date_str: str, lat: float, lon: float) -> None:
            with (self.out_dir / "station_summary.csv").open("w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["Station_Cast", "Station", "Cast", "Date", "Start_Time", "Latitude", "Longitude", "Bottom_Depth", "Max_Cast_Depth", "X_Coord", "Label"])
                w.writerow(["1-1", 1, 1, date_str, "0800", lat, lon, 120.0, 90.0, lon, "St.1"])
                w.writerow(["2-1", 2, 1, date_str, "1000", lat + 0.1, lon + 0.2, 200.0, 150.0, lon + 0.2, "St.2"])

        cfg_auto = self.out_dir / "job_ts_auto_guard.json"
        cfg_auto.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_water_masses": "ne_taiwan_kuroshio",
            }),
            encoding="utf-8",
        )
        cfg_force = self.out_dir / "job_ts_force_override.json"
        cfg_force.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_upstream_envelope": True,
            }),
            encoding="utf-8",
        )
        ts_png = self.out_dir / "ts_diagram.png"

        with mock.patch.object(plot_ts_diagram, "download_etopo_erddap", side_effect=RuntimeError("offline unit test")):
            # (a) NE Taiwan + Jul -> keeps default upstream envelope enabled
            _write_station_summary("2025-07-15", 25.2, 121.8)
            with mock.patch.object(
                plot_ts_diagram, "build_upstream_envelopes", wraps=plot_ts_diagram.build_upstream_envelopes
            ) as spy_build:
                out_a = _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_auto)
                spy_build.assert_called_once()
                self.assertNotIn("自動略過預設上游水團包絡線", out_a)
                self.assertTrue(ts_png.is_file())
                self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

            # (b) NE Taiwan + Nov -> auto-disables default upstream envelope
            ts_png.unlink()
            _write_station_summary("2025/11/15", 25.2, 121.8)
            with mock.patch.object(
                plot_ts_diagram, "build_upstream_envelopes", wraps=plot_ts_diagram.build_upstream_envelopes
            ) as spy_build:
                out_b = _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_auto)
                spy_build.assert_not_called()
                self.assertIn("自動略過預設上游水團包絡線", out_b)
                self.assertTrue(ts_png.is_file())
                self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

            # (c) Outside region (18.0N, 115.0E) + Jul -> auto-disables default upstream envelope
            ts_png.unlink()
            _write_station_summary("2025-07-15", 18.0, 115.0)
            with mock.patch.object(
                plot_ts_diagram, "build_upstream_envelopes", wraps=plot_ts_diagram.build_upstream_envelopes
            ) as spy_build:
                out_c = _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_auto)
                spy_build.assert_not_called()
                self.assertIn("自動略過預設上游水團包絡線", out_c)
                self.assertTrue(ts_png.is_file())
                self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

            # (d) Explicit ts_upstream_envelope: true overrides auto-guard
            ts_png.unlink()
            with mock.patch.object(
                plot_ts_diagram, "build_upstream_envelopes", wraps=plot_ts_diagram.build_upstream_envelopes
            ) as spy_build:
                out_d = _run_in_process(plot_ts_diagram.run_plot_ts_diagram, cfg_force)
                spy_build.assert_called_once()
                self.assertIn("仍強制套用預設上游包絡線", out_d)
                self.assertTrue(ts_png.is_file())
                self.assertEqual(ts_png.read_bytes()[:8], PNG_SIGNATURE)

    def test_download_bathymetry_cr_csv_overview_mode(self):
        import download_bathymetry  # noqa: E402

        cr_csv = self.out_dir / "cr_metadata.csv"
        with cr_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Station", "Cast", "Station_Cast", "Latitude", "Longitude", "Bottom_Depth"])
            w.writerow(["2", "1", "2-1", 25.55, 121.80, 117.0])
            w.writerow(["2", "2", "2-2", 25.56, 121.81, 118.0])
            w.writerow(["3", "1", "3-1", 25.69, 121.38, 77.0])
            w.writerow(["3", "2", "3-2", 25.70, 121.39, 76.0])
            w.writerow(["4", "1", "4-1", 25.84, 121.03, 85.0])
            w.writerow(["5", "1", "5-1", "", "", 90.0])

        out_png = self.out_dir / "all_stations_map.png"
        buf = io.StringIO()
        with (
            mock.patch.object(download_bathymetry, "download_etopo_erddap", side_effect=RuntimeError("offline unit test")),
            mock.patch.object(download_bathymetry, "plot_station_map", wraps=download_bathymetry.plot_station_map) as spy_plot,
            mock.patch.object(sys, "argv", ["download_bathymetry.py", "--cr-csv", str(cr_csv), "--out-png", str(out_png)]),
            contextlib.redirect_stdout(buf),
            contextlib.redirect_stderr(buf),
        ):
            rc = download_bathymetry.main()

        self.assertEqual(rc, 0)
        self.assertTrue(out_png.is_file())
        self.assertGreater(out_png.stat().st_size, 0)
        self.assertEqual(out_png.read_bytes()[:8], PNG_SIGNATURE)
        self.assertFalse((self.out_dir / "station_check.csv").exists())
        spy_plot.assert_called_once()
        _, call_kwargs = spy_plot.call_args
        self.assertIs(call_kwargs["connect_line"], False)
        plotted_stations = spy_plot.call_args[0][1]
        self.assertEqual([s["Station"] for s in plotted_stations], ["2", "3", "4"])
        self.assertAlmostEqual(plotted_stations[0]["Latitude"], 25.55)

    def test_ensure_map_aspect_bbox_and_tick_step(self):
        import math
        import plot_style  # noqa: E402

        # High-latitude narrow-lon expansion (76.5N along 30E)
        w, e, s, n = plot_style.ensure_map_aspect_bbox(29.0, 31.0, 75.0, 78.0)
        cos_hi = math.cos(math.radians(0.5 * (s + n)))
        self.assertGreater(e - w, 2.0)
        self.assertAlmostEqual((e - w) * cos_hi, 0.75 * (n - s), places=4)

        # Wide-zonal narrow-lat expansion (South Atlantic 34.5S)
        w2, e2, s2, n2 = plot_style.ensure_map_aspect_bbox(-50.0, 18.0, -35.0, -34.0)
        cos_sa = math.cos(math.radians(0.5 * (s2 + n2)))
        self.assertGreater(n2 - s2, 1.0)
        self.assertAlmostEqual((e2 - w2) * cos_sa, 1.8 * (n2 - s2), places=4)

        self.assertEqual(plot_style.choose_degree_tick_step(67.5), 15.0)
        self.assertEqual(plot_style.choose_degree_tick_step(25.0), 10.0)
        self.assertEqual(plot_style.choose_degree_tick_step(12.0), 5.0)
        self.assertEqual(plot_style.choose_degree_tick_step(6.0), 2.0)
        self.assertEqual(plot_style.choose_degree_tick_step(3.0), 1.0)
        self.assertEqual(plot_style.choose_degree_tick_step(1.2), 0.5)
        self.assertEqual(plot_style.choose_degree_tick_step(0.5), 0.25)

    def test_smart_short_station_labels_and_collision_fallback(self):
        import matplotlib.pyplot as plt  # noqa: E402
        import download_bathymetry  # noqa: E402
        import plot_style  # noqa: E402

        # Existing clean-ID behavior preserved
        self.assertEqual(
            plot_style.format_station_labels(["N1-1", "N2-1", "N5-1"]),
            ["St.1", "St.2", "St.5"],
        )
        self.assertEqual(
            plot_style.format_station_labels(["4-3", "1A-1", "K-1", "0452-1"]),
            ["St.4", "St.1A", "St.K", "St.0452"],
        )

        # Long cruise filenames with explicit Station/Cast tokens
        oden_ids = [
            "AO25-Oden-CTD-20250813_1455_Station-01_Cast-01",
            "AO25-Oden-CTD-20250814_0900_Station-02_Cast-01",
        ]
        self.assertEqual(plot_style.format_station_labels(oden_ids), ["St.01", "St.02"])

        oden_multi_cast = [
            "AO25-Oden-CTD-20250813_1455_Station-01_Cast-01",
            "AO25-Oden-CTD-20250813_1655_Station-01_Cast-02",
            "AO25-Oden-CTD-20250814_0900_Station-02_Cast-01",
        ]
        self.assertEqual(
            plot_style.format_station_labels(oden_multi_cast),
            ["St.01-01", "St.01-02", "St.02"],
        )

        # Long IDs (>12 chars) without Station token -> trailing unique _<token>
        skagerak_ids = [
            "SBE09_0469_20260723_1935_2610_007",
            "SBE09_0469_20260723_2100_2610_012",
            "SBE09_0469_20260724_0500_2610_019",
        ]
        self.assertEqual(
            plot_style.format_station_labels(skagerak_ids),
            ["St.007", "St.012", "St.019"],
        )

        # download_bathymetry fallback when Station="test" collides across distinct Station_Cast rows
        stations = [
            {"Station": "test", "Cast": "1", "Station_Cast": sc, "Latitude": 58.0 + 0.1 * i, "Longitude": 10.0 + 0.1 * i, "X_Coord": float(i), "Bottom_Depth": 100.0}
            for i, sc in enumerate(skagerak_ids)
        ]
        captured_texts: list[str] = []
        orig_savefig = plt.Figure.savefig

        def _capture_savefig(fig_self, *args, **kwargs):
            for ax in fig_self.axes:
                for t in ax.texts:
                    if t.get_text().startswith("St."):
                        captured_texts.append(t.get_text())
            return orig_savefig(fig_self, *args, **kwargs)

        out_png = self.out_dir / "station_map_fallback.png"
        with mock.patch.object(plt.Figure, "savefig", autospec=True, side_effect=_capture_savefig):
            download_bathymetry.plot_station_map(None, stations, out_png)
        self.assertEqual(sorted(captured_texts), ["St.007", "St.012", "St.019"])
        self.assertNotIn("St.test", captured_texts)

    def test_ts_diagram_orders_stations_and_inset_by_x_coord(self):
        import pandas as pd  # noqa: E402
        import plot_ts_diagram  # noqa: E402

        # Station_Cast alphabetical order (A-1, B-1, C-1) differs from X_Coord (C-1=0, A-1=10, B-1=20)
        # and from Longitude order (B-1=120.5, C-1=121.0, A-1=121.5).
        sum_df = pd.DataFrame({
            "Station_Cast": ["A-1", "B-1", "C-1"],
            "Station": ["A", "B", "C"],
            "Cast": [1, 1, 1],
            "Longitude": [121.5, 120.5, 121.0],
            "Latitude": [25.2, 25.0, 25.5],
            "X_Coord": [10.0, 20.0, 0.0],
        })
        sum_df.to_csv(self.out_dir / "station_summary.csv", index=False)

        prof_rows = []
        for sc, lon, lat, t0, s0 in [
            ("A-1", 121.5, 25.2, 24.0, 34.4),
            ("B-1", 120.5, 25.0, 22.0, 34.6),
            ("C-1", 121.0, 25.5, 26.0, 34.2),
        ]:
            for d in (5, 25, 50):
                prof_rows.append({
                    "Station_Cast": sc,
                    "Longitude": lon,
                    "Latitude": lat,
                    "Depth": d,
                    "temperature": t0 - 0.05 * d,
                    "salinity": s0 + 0.005 * d,
                })
        raw_df = pd.DataFrame(prof_rows)
        raw_df.to_csv(self.out_dir / "ctd_1m_profiles.csv", index=False)

        coords = plot_ts_diagram._extract_station_coords(self.out_dir, raw_df, "Station_Cast")
        self.assertIsNotNone(coords)
        ordered = plot_ts_diagram._order_station_casts(raw_df["Station_Cast"].unique(), coords)
        self.assertEqual(ordered, ["C-1", "A-1", "B-1"])

        cfg_path = self.out_dir / "job_ts_order.json"
        cfg_path.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "plot_title": "T-S Transect Order Smoke",
                "ts_upstream_envelope": False,
            }),
            encoding="utf-8",
        )
        out_png = Path(plot_ts_diagram.run_plot_ts_diagram(cfg_path))
        self.assertTrue(out_png.is_file())
        self.assertEqual(out_png.read_bytes()[:8], PNG_SIGNATURE)

    def test_wide_salinity_ts_adaptive_isopycnals_and_oden_section_labels(self):
        import matplotlib.pyplot as plt  # noqa: E402
        import numpy as np  # noqa: E402
        import pandas as pd  # noqa: E402
        import plot_ctd_section  # noqa: E402
        import plot_ts_diagram  # noqa: E402

        # 1) Wide-salinity (10-35 psu) T-S diagram adaptive isopycnals
        ts_dir = self.out_dir / "ts_wide"
        ts_dir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({
            "Station_Cast": ["S1-1", "S2-1"],
            "Station": ["S1", "S2"],
            "Cast": [1, 1],
            "Longitude": [121.0, 121.5],
            "Latitude": [25.0, 25.1],
            "X_Coord": [121.0, 121.5],
        }).to_csv(ts_dir / "station_summary.csv", index=False)
        rows = []
        for sc, lon, lat in [("S1-1", 121.0, 25.0), ("S2-1", 121.5, 25.1)]:
            for d, t, s in [(1, 18.0, 10.0), (15, 10.0, 22.0), (50, 2.0, 35.0)]:
                rows.append({
                    "Station_Cast": sc,
                    "Longitude": lon,
                    "Latitude": lat,
                    "Depth": d,
                    "temperature": t,
                    "salinity": s,
                })
        pd.DataFrame(rows).to_csv(ts_dir / "ctd_1m_profiles.csv", index=False)
        ts_cfg = ts_dir / "job_ts_wide.json"
        ts_cfg.write_text(
            json.dumps({
                "output_dir": str(ts_dir),
                "plot_title": "Estuarine Wide Salinity T-S",
                "ts_upstream_envelope": False,
            }),
            encoding="utf-8",
        )
        out_ts_png = Path(plot_ts_diagram.run_plot_ts_diagram(ts_cfg))
        self.assertTrue(out_ts_png.is_file())
        self.assertEqual(out_ts_png.read_bytes()[:8], PNG_SIGNATURE)

        # 2) Long Oden-style Station_Cast formatting in plot_ctd_section.py
        xgrid = np.linspace(10.0, 20.0, 10)
        ygrid = np.linspace(0.0, 100.0, 10)
        field = np.full((10, 10), 2.0, dtype=float)
        err = np.zeros((10, 10), dtype=float)
        st_meta = pd.DataFrame({
            "Station_Cast": [
                "AO25-Oden-CTD-20250813_1455_Station-01_Cast-01",
                "AO25-Oden-CTD-20250814_0930_Station-02_Cast-01",
            ],
            "Station": ["STALE_S1", "STALE_S2"],
            "Cast": ["1", "1"],
            "X_Coord": [11.0, 19.0],
            "Max_Cast_Depth": [80.0, 90.0],
            "Label": ["STALE_LBL_1", "STALE_LBL_2"],
        })
        fig, ax = plt.subplots(figsize=(6, 4))
        try:
            plot_ctd_section._render_section_panel(
                fig=fig,
                ax=ax,
                p_name="temperature",
                xgrid=xgrid,
                ygrid=ygrid,
                grid_vals=field,
                bm_val=[5.0, 0.0, 1.0, 0.2],
                lbl_cfg={"title": "Temperature", "legend": "Temp", "clamp_zero": False},
                x_label="Longitude",
                x_axis_type="lon",
                max_plot_depth=100.0,
                bottom_y=np.full_like(xgrid, 100.0),
                station_meta=st_meta,
                plot_opts=plot_ctd_section.resolve_plot_options({}, "spatial", 100.0),
                par_1pct_df=None,
                bottle_pts=None,
            )
            texts = [t.get_text() for t in ax.texts]
            self.assertIn("St.01", texts)
            self.assertIn("St.02", texts)
            self.assertNotIn("STALE_LBL_1", texts)
            self.assertNotIn("STALE_S1", texts)
        finally:
            plt.close(fig)


if __name__ == "__main__":
    unittest.main()
