from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import run_pipeline  # noqa: E402


class TestRunPipelineP0(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name) / "output"
        self.out_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()

    def test_verify_bathy_passes_and_fails_on_empty_or_missing(self):
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("bathy", self.out_dir)

        png = self.out_dir / "station_map.png"
        csv_p = self.out_dir / "station_check.csv"
        png.write_bytes(b"")
        csv_p.write_text("station,lon,lat\n1,121.5,25.0\n", encoding="utf-8")
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("bathy", self.out_dir)

        png.write_bytes(b"\x89PNG\r\n\x1a\n")
        csv_p.write_text("station,lon,lat\n", encoding="utf-8")
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("bathy", self.out_dir)

        csv_p.write_text("station,lon,lat\n1,121.5,25.0\n", encoding="utf-8")
        # Missing bathy_tif must fail bathy verification
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("bathy", self.out_dir)

        bathy_tif = self.out_dir / "gebco_test.tif"
        bathy_tif.write_bytes(b"")
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("bathy", self.out_dir, bathy_tif=str(bathy_tif))

        bathy_tif.write_bytes(b"tifdata")
        verified = run_pipeline.verify_step_outputs("bathy", self.out_dir, bathy_tif=str(bathy_tif))
        self.assertEqual(len(verified), 3)

    def test_verify_cnv_and_divand_and_plot(self):
        (self.out_dir / "station_summary.csv").write_text("station,depth\n1,100\n", encoding="utf-8")
        (self.out_dir / "ctd_1m_profiles.csv").write_text("station,depth,temperature\n1,1,25.0\n", encoding="utf-8")
        (self.out_dir / "param_ranges.json").write_text(json.dumps({"temperature": {"min": 10, "max": 30}}), encoding="utf-8")
        # Missing Julia DIVAnd inputs should fail cnv verification
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("cnv", self.out_dir)

        (self.out_dir / "diva_obs.csv").write_text("X_Coord,Depth,temperature\n121.5,1,25.0\n", encoding="utf-8")
        (self.out_dir / "diva_settings.csv").write_text("param,len_x_ratio,len_y_m,epsilon2\ndefault,0.15,20,0.05\n", encoding="utf-8")
        (self.out_dir / "diva_xgrid.csv").write_text("121.5\n", encoding="utf-8")
        (self.out_dir / "diva_ygrid.csv").write_text("1.0\n", encoding="utf-8")
        (self.out_dir / "diva_mask.csv").write_text("1\n", encoding="utf-8")

        cnv_verified = run_pipeline.verify_step_outputs("cnv", self.out_dir)
        self.assertEqual(len(cnv_verified), 8)

        # divand should resolve parameter from param_ranges.json
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("divand", self.out_dir, selected_params=["salinity"])

        (self.out_dir / "diva_int_temperature.csv").write_text("25.0,24.5\n", encoding="utf-8")
        (self.out_dir / "diva_err_temperature.csv").write_text("0.1,0.2\n", encoding="utf-8")
        divand_verified = run_pipeline.verify_step_outputs("divand", self.out_dir)
        self.assertEqual(len(divand_verified), 2)

        # Single-parameter plot should pass WITHOUT section_ALL_combined.png
        (self.out_dir / "section_temperature.png").write_bytes(b"png")
        plot_verified_single = run_pipeline.verify_step_outputs("plot", self.out_dir)
        self.assertEqual(len(plot_verified_single), 1)

        # Multi-parameter plot requires section_ALL_combined.png
        (self.out_dir / "param_ranges.json").write_text(
            json.dumps({"temperature": {"min": 10, "max": 30}, "salinity": {"min": 33, "max": 35}}),
            encoding="utf-8",
        )
        (self.out_dir / "section_salinity.png").write_bytes(b"png")
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("plot", self.out_dir)

        (self.out_dir / "section_ALL_combined.png").write_bytes(b"png")
        plot_verified = run_pipeline.verify_step_outputs("plot", self.out_dir)
        self.assertEqual(len(plot_verified), 3)

    def test_run_cmd_redirects_noisy_output_and_truncates_tail_on_failure(self):
        log_path = self.out_dir / "logs" / "noisy.log"
        noisy_code = "import sys; [print(f'line-{i}') for i in range(50)]; sys.exit(2)"
        buf = io.StringIO()
        with redirect_stdout(buf):
            res = run_pipeline.run_cmd(
                [sys.executable, "-c", noisy_code],
                "noisy test",
                log_path=log_path,
                quiet=True,
                tail_lines=20,
            )

        self.assertFalse(res["ok"])
        self.assertEqual(res["returncode"], 2)
        self.assertEqual(buf.getvalue(), "")
        self.assertTrue(log_path.exists())
        self.assertEqual(len(res["log_tail"]), 20)
        self.assertEqual(res["log_tail"][0], "line-30")
        self.assertEqual(res["log_tail"][-1], "line-49")

    def test_cli_json_summary_fails_fast_when_output_missing(self):
        cfg_path = Path(self.tmp.name) / "job_config.json"
        cfg_path.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature"],
            }),
            encoding="utf-8",
        )
        from types import SimpleNamespace

        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(cfg_path), "--step", "plot", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", return_value=SimpleNamespace(returncode=0)),
            redirect_stdout(buf),
            self.assertRaises(SystemExit) as ctx,
        ):
            run_pipeline.main()

        self.assertEqual(ctx.exception.code, 1)
        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["failed_step"], "plot")
        self.assertIn("section_temperature.png", payload["error"])
        self.assertTrue((self.out_dir / "logs" / "plot.log").exists())


if __name__ == "__main__":
    unittest.main()


class TestRunPipelineP1(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.data_dir = self.root / "cruise"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "cr.csv").write_text("cast,lat,lon\n1,25.0,121.5\n", encoding="utf-8")
        (self.data_dir / "cast1.cnv").write_text("*END*\n1.0 25.0\n", encoding="utf-8")
        self.out_dir = self.data_dir / "output"
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.cfg_path = self.root / "job_config.json"
        self.original_cfg_text = json.dumps({
            "data_dir": str(self.data_dir),
            "selected_params": ["temperature"],
        }, indent=2)
        self.cfg_path.write_text(self.original_cfg_text, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_runner_factory(self, called_scripts: list[str], out_dir: Path):
        from types import SimpleNamespace

        def fake_run(cmd, **kwargs):
            script_name = Path(cmd[1]).name
            called_scripts.append(script_name)
            if script_name == "download_bathymetry.py":
                (out_dir / "station_map.png").write_bytes(b"png")
                (out_dir / "station_check.csv").write_text("station,lon,lat\n1,121.5,25.0\n", encoding="utf-8")
            elif script_name == "process_ctd_cnv.py":
                (out_dir / "station_summary.csv").write_text("station,depth\n1,100\n", encoding="utf-8")
                (out_dir / "ctd_1m_profiles.csv").write_text("station,depth,temperature\n1,1,25.0\n", encoding="utf-8")
                (out_dir / "param_ranges.json").write_text(json.dumps({"temperature": {"min": 10, "max": 30}}), encoding="utf-8")
            elif script_name == "run_divand_section.jl":
                (out_dir / "diva_int_temperature.csv").write_text("25.0,24.5\n", encoding="utf-8")
                (out_dir / "diva_err_temperature.csv").write_text("0.1,0.2\n", encoding="utf-8")
            elif script_name == "plot_ctd_section.py":
                (out_dir / "section_ALL_combined.png").write_bytes(b"png")
                (out_dir / "section_temperature.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        return fake_run

    def test_from_flag_and_skip_completed_and_readonly_job_config(self):
        # Pre-seed stale file that should be cleaned when divand runs
        (self.out_dir / "diva_int_stale.csv").write_text("999\n", encoding="utf-8")
        (self.out_dir / "param_ranges.json").write_text(json.dumps({"temperature": {"min": 10, "max": 30}}), encoding="utf-8")

        called: list[str] = []
        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--from", "divand", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=self._fake_runner_factory(called, self.out_dir)),
            redirect_stdout(buf),
        ):
            run_pipeline.main()

        # job_config.json stays untouched; resolved_config.json and pipeline_state.json are created
        self.assertEqual(self.cfg_path.read_text(encoding="utf-8"), self.original_cfg_text)
        self.assertTrue((self.out_dir / "resolved_config.json").exists())
        self.assertTrue((self.out_dir / "pipeline_state.json").exists())
        self.assertFalse((self.out_dir / "diva_int_stale.csv").exists())
        self.assertEqual(called, ["ensure_julia_divand.py", "run_divand_section.jl", "plot_ctd_section.py"])

        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual([s["step"] for s in payload["steps"]], ["divand_env", "divand", "plot"])

        # Second run with --from divand --skip-completed should skip both divand and plot
        called_second: list[str] = []
        buf_second = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--from", "divand", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=self._fake_runner_factory(called_second, self.out_dir)),
            redirect_stdout(buf_second),
        ):
            run_pipeline.main()

        self.assertEqual(called_second, [])
        payload_second = json.loads(buf_second.getvalue().strip())
        self.assertEqual([s["status"] for s in payload_second["steps"]], ["skipped", "skipped"])

        # Changing selected_params invalidates config_hash so --skip-completed re-runs
        self.cfg_path.write_text(json.dumps({
            "data_dir": str(self.data_dir),
            "selected_params": ["temperature", "salinity"],
        }, indent=2), encoding="utf-8")
        called_third: list[str] = []
        buf_third = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--from", "divand", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=self._fake_runner_factory(called_third, self.out_dir)),
            redirect_stdout(buf_third),
        ):
            run_pipeline.main()

        self.assertEqual(called_third, ["ensure_julia_divand.py", "run_divand_section.jl", "plot_ctd_section.py"])


    def test_resume_preserves_bathy_tif_and_upstream_rerun_invalidates_downstream(self):
        from types import SimpleNamespace

        bathy_file = self.out_dir / "gebco_test.tif"
        bathy_file.write_bytes(b"tifdata")
        observed_bathy_in_cnv: list[str | None] = []

        def fake_run(cmd, **kwargs):
            script_name = Path(cmd[1]).name
            if script_name == "download_bathymetry.py":
                cfg_arg = Path(cmd[cmd.index("--config") + 1])
                rcfg = json.loads(cfg_arg.read_text(encoding="utf-8"))
                rcfg["bathy_tif"] = str(bathy_file)
                cfg_arg.write_text(json.dumps(rcfg), encoding="utf-8")
                (self.out_dir / "station_map.png").write_bytes(b"png")
                (self.out_dir / "station_check.csv").write_text("station,lon,lat\n1,121.5,25.0\n", encoding="utf-8")
            elif script_name == "process_ctd_cnv.py":
                cfg_arg = Path(cmd[cmd.index("--config") + 1])
                rcfg = json.loads(cfg_arg.read_text(encoding="utf-8"))
                observed_bathy_in_cnv.append(rcfg.get("bathy_tif"))
                (self.out_dir / "station_summary.csv").write_text("station,depth\n1,100\n", encoding="utf-8")
                (self.out_dir / "ctd_1m_profiles.csv").write_text("station,depth,temperature\n1,1,25.0\n", encoding="utf-8")
                (self.out_dir / "param_ranges.json").write_text(json.dumps({"temperature": {"min": 10, "max": 30}}), encoding="utf-8")
                (self.out_dir / "diva_obs.csv").write_text("X_Coord,Depth,temperature\n121.5,1,25.0\n", encoding="utf-8")
                (self.out_dir / "diva_settings.csv").write_text("param,len_x_ratio,len_y_m,epsilon2\ndefault,0.15,20,0.05\n", encoding="utf-8")
                (self.out_dir / "diva_xgrid.csv").write_text("121.5\n", encoding="utf-8")
                (self.out_dir / "diva_ygrid.csv").write_text("1.0\n", encoding="utf-8")
                (self.out_dir / "diva_mask.csv").write_text("1\n", encoding="utf-8")
            elif script_name == "run_divand_section.jl":
                (self.out_dir / "diva_int_temperature.csv").write_text("25.0\n", encoding="utf-8")
                (self.out_dir / "diva_err_temperature.csv").write_text("0.1\n", encoding="utf-8")
            elif script_name == "plot_ctd_section.py":
                (self.out_dir / "section_ALL_combined.png").write_bytes(b"png")
                (self.out_dir / "section_temperature.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        # 1. Run bathy only
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "bathy", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        # 2. Resume --from cnv with --skip-completed: bathy_tif must survive in resolved_config.json!
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--from", "cnv", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        self.assertEqual(observed_bathy_in_cnv, [str(bathy_file)])

        # 3. Force bathy re-run with --skip-completed: downstream cnv/divand/plot must NOT be skipped
        buf3 = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "all", "--force-bathy", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(buf3),
        ):
            run_pipeline.main()

        payload3 = json.loads(buf3.getvalue().strip())
        self.assertTrue(all(s["status"] == "ok" for s in payload3["steps"]))

    def test_launcher_missing_config_and_missing_executable_emit_json_summary(self):
        missing_cfg = self.root / "does_not_exist.json"
        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(missing_cfg), "--json-summary"]),
            redirect_stdout(buf),
            self.assertRaises(SystemExit) as ctx,
        ):
            run_pipeline.main()
        self.assertEqual(ctx.exception.code, 1)
        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["failed_step"], "launcher")

        buf2 = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "plot", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value="nonexistent_python_bin"),
            patch.object(run_pipeline.subprocess, "run", side_effect=FileNotFoundError("No such file")),
            redirect_stdout(buf2),
            self.assertRaises(SystemExit) as ctx2,
        ):
            run_pipeline.main()
        self.assertEqual(ctx2.exception.code, 127)
        payload2 = json.loads(buf2.getvalue().strip())
        self.assertEqual(payload2["status"], "failed")
        self.assertEqual(payload2["failed_step"], "plot")


    def test_cross_run_upstream_rerun_invalidates_downstream_and_nested_cast_hash(self):
        from types import SimpleNamespace

        bathy_file = self.out_dir / "gebco_test.tif"
        bathy_file.write_bytes(b"tifdata")
        called: list[str] = []

        def fake_run(cmd, **kwargs):
            script_name = Path(cmd[1]).name
            called.append(script_name)
            if script_name == "download_bathymetry.py":
                cfg_arg = Path(cmd[cmd.index("--config") + 1])
                rcfg = json.loads(cfg_arg.read_text(encoding="utf-8"))
                rcfg["bathy_tif"] = str(bathy_file)
                cfg_arg.write_text(json.dumps(rcfg), encoding="utf-8")
                (self.out_dir / "station_map.png").write_bytes(b"png")
                (self.out_dir / "station_check.csv").write_text("station,lon,lat\n1,121.5,25.0\n", encoding="utf-8")
            elif script_name == "process_ctd_cnv.py":
                (self.out_dir / "station_summary.csv").write_text("station,depth\n1,100\n", encoding="utf-8")
                (self.out_dir / "ctd_1m_profiles.csv").write_text("station,depth,temperature\n1,1,25.0\n", encoding="utf-8")
                (self.out_dir / "param_ranges.json").write_text(json.dumps({"temperature": {"min": 10, "max": 30}}), encoding="utf-8")
                (self.out_dir / "diva_obs.csv").write_text("X_Coord,Depth,temperature\n121.5,1,25.0\n", encoding="utf-8")
                (self.out_dir / "diva_settings.csv").write_text("param,len_x_ratio,len_y_m,epsilon2\ndefault,0.15,20,0.05\n", encoding="utf-8")
                (self.out_dir / "diva_xgrid.csv").write_text("121.5\n", encoding="utf-8")
                (self.out_dir / "diva_ygrid.csv").write_text("1.0\n", encoding="utf-8")
                (self.out_dir / "diva_mask.csv").write_text("1\n", encoding="utf-8")
            elif script_name == "run_divand_section.jl":
                (self.out_dir / "diva_int_temperature.csv").write_text("25.0\n", encoding="utf-8")
                (self.out_dir / "diva_err_temperature.csv").write_text("0.1\n", encoding="utf-8")
            elif script_name == "plot_ctd_section.py":
                (self.out_dir / "section_temperature.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        # 1. Run all
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "all", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        # 2. Re-run cnv only in a separate invocation -> must mark divand & plot stale
        called.clear()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "cnv", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        state_after_cnv = json.loads((self.out_dir / "pipeline_state.json").read_text(encoding="utf-8"))
        self.assertEqual(state_after_cnv["steps"]["divand"]["status"], "stale")
        self.assertEqual(state_after_cnv["steps"]["plot"]["status"], "stale")

        # 3. Resume --from divand --skip-completed -> must NOT skip divand or plot
        called.clear()
        buf3 = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--from", "divand", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(buf3),
        ):
            run_pipeline.main()
        self.assertEqual(called, ["ensure_julia_divand.py", "run_divand_section.jl", "plot_ctd_section.py"])

        # 4. compute_config_hash must detect plot options and nested cast files
        base_cfg = {"ctd_dir": str(self.data_dir), "selected_params": ["temperature"]}
        h1 = run_pipeline.compute_config_hash(base_cfg)
        h2 = run_pipeline.compute_config_hash({**base_cfg, "cpme_limit": 0.25})
        self.assertNotEqual(h1, h2)

        nested_dir = self.data_dir / "nested"
        nested_dir.mkdir()
        (nested_dir / "cast_nested.cnv").write_text("*END*\n2.0 24.0\n", encoding="utf-8")
        h3 = run_pipeline.compute_config_hash(base_cfg)
        self.assertNotEqual(h1, h3)


    def test_plot_subset_bottle_points_hash_generated_cnv_and_interrupted_step(self):
        from types import SimpleNamespace

        # 1. Plot-only narrower selected_params subset should pass when only subset PNG exists
        (self.out_dir / "param_ranges.json").write_text(
            json.dumps({"temperature": {"min": 10, "max": 30}, "salinity": {"min": 33, "max": 35}}),
            encoding="utf-8",
        )
        (self.out_dir / "section_temperature.png").write_bytes(b"png")
        subset_verified = run_pipeline.verify_step_outputs("plot", self.out_dir, selected_params=["temperature"])
        self.assertEqual(len(subset_verified), 1)

        # 2. bottle_points_csv in-place edit must invalidate config_hash
        bp_csv = self.data_dir / "bottles.csv"
        bp_csv.write_text("X_Coord,Depth\n121.5,10\n", encoding="utf-8")
        bp_cfg = {"data_dir": str(self.data_dir), "output_dir": str(self.out_dir), "bottle_points_csv": str(bp_csv)}
        h_bp1 = run_pipeline.compute_config_hash(bp_cfg)
        bp_csv.write_text("X_Coord,Depth\n121.5,10\n121.6,25\n", encoding="utf-8")
        h_bp2 = run_pipeline.compute_config_hash(bp_cfg)
        self.assertNotEqual(h_bp1, h_bp2)

        # 3. Generated .cnv inside output_dir/cnv/ or alongside .hex must NOT change source hash
        hex_dir = self.root / "hex_cruise"
        hex_dir.mkdir()
        hex_out = hex_dir / "output"
        (hex_out / "cnv").mkdir(parents=True)
        (hex_dir / "cast1.hex").write_text("HEXDATA", encoding="utf-8")
        hex_cfg = {"ctd_dir": str(hex_dir), "output_dir": str(hex_out)}
        h_hex1 = run_pipeline.compute_config_hash(hex_cfg)
        (hex_out / "cnv" / "cast1_converted.cnv").write_text("GENERATED", encoding="utf-8")
        (hex_dir / "cast1.cnv").write_text("GENERATED", encoding="utf-8")
        h_hex2 = run_pipeline.compute_config_hash(hex_cfg)
        self.assertEqual(h_hex1, h_hex2)

        # 4. Step state must be marked 'running' before subprocess starts (survives mid-run abort)
        observed_state_during_run: list[str] = []
        state_file = self.out_dir / "pipeline_state.json"
        # Pre-seed cnv as 'ok'
        cfg_hash = run_pipeline.compute_config_hash({
            "data_dir": str(self.data_dir),
            "selected_params": ["temperature"],
        })
        state_file.write_text(json.dumps({"version": 1, "steps": {"cnv": {"status": "ok", "config_hash": cfg_hash}}}), encoding="utf-8")

        def crash_during_cnv(cmd, **kwargs):
            st = json.loads(state_file.read_text(encoding="utf-8"))
            observed_state_during_run.append(st["steps"]["cnv"]["status"])
            return SimpleNamespace(returncode=130)

        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "cnv", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=crash_during_cnv),
            redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            run_pipeline.main()

        self.assertEqual(observed_state_during_run, ["running"])


    def test_mixed_hex_cnv_same_second_edit_and_rejected_bathy_not_reused(self):
        import os
        from types import SimpleNamespace

        # 1. Mixed HEX + CNV: cast1.hex + standalone cast2.cnv
        mix_dir = self.root / "mixed_cruise"
        mix_dir.mkdir()
        mix_out = mix_dir / "output"
        mix_out.mkdir()
        (mix_dir / "cast1.hex").write_text("HEX1", encoding="utf-8")
        standalone_cnv = mix_dir / "cast2.cnv"
        standalone_cnv.write_text("VAL=25.0\n", encoding="utf-8")
        mix_cfg = {"ctd_dir": str(mix_dir), "output_dir": str(mix_out)}

        h1 = run_pipeline.compute_config_hash(mix_cfg)
        # Same-stem generated cast1.cnv is ignored
        (mix_dir / "cast1.cnv").write_text("GEN1", encoding="utf-8")
        h2 = run_pipeline.compute_config_hash(mix_cfg)
        self.assertEqual(h1, h2)

        # Same-size edit within the same second on standalone cast2.cnv MUST change hash
        orig_stat = standalone_cnv.stat()
        standalone_cnv.write_text("VAL=26.0\n", encoding="utf-8")
        os.utime(standalone_cnv, ns=(orig_stat.st_atime_ns, orig_stat.st_mtime_ns))
        h3 = run_pipeline.compute_config_hash(mix_cfg)
        self.assertNotEqual(h1, h3)

        # 2. Rejected bathy_tif in job_config.json replaced by download_bathymetry.py must not come back on resume
        rejected_tif = self.root / "rejected_bathy.tif"
        rejected_tif.write_bytes(b"bad")
        accepted_tif = self.out_dir / "downloaded_etopo.tif"
        accepted_tif.write_bytes(b"good")
        cfg_with_rejected = self.root / "job_rejected.json"
        cfg_with_rejected.write_text(
            json.dumps({
                "data_dir": str(self.data_dir),
                "bathy_tif": str(rejected_tif),
                "selected_params": ["temperature"],
            }),
            encoding="utf-8",
        )
        seen_cnv_bathy: list[str | None] = []

        def fake_run(cmd, **kwargs):
            script_name = Path(cmd[1]).name
            if script_name == "download_bathymetry.py":
                cfg_arg = Path(cmd[cmd.index("--config") + 1])
                rcfg = json.loads(cfg_arg.read_text(encoding="utf-8"))
                rcfg["bathy_tif"] = str(accepted_tif)
                cfg_arg.write_text(json.dumps(rcfg), encoding="utf-8")
                (self.out_dir / "station_map.png").write_bytes(b"png")
                (self.out_dir / "station_check.csv").write_text("station,lon,lat\n1,121.5,25.0\n", encoding="utf-8")
            elif script_name == "process_ctd_cnv.py":
                cfg_arg = Path(cmd[cmd.index("--config") + 1])
                rcfg = json.loads(cfg_arg.read_text(encoding="utf-8"))
                seen_cnv_bathy.append(rcfg.get("bathy_tif"))
                (self.out_dir / "station_summary.csv").write_text("station,depth\n1,100\n", encoding="utf-8")
                (self.out_dir / "ctd_1m_profiles.csv").write_text("station,depth,temperature\n1,1,25.0\n", encoding="utf-8")
                (self.out_dir / "param_ranges.json").write_text(json.dumps({"temperature": {"min": 10, "max": 30}}), encoding="utf-8")
                (self.out_dir / "diva_obs.csv").write_text("X_Coord,Depth,temperature\n121.5,1,25.0\n", encoding="utf-8")
                (self.out_dir / "diva_settings.csv").write_text("param,len_x_ratio,len_y_m,epsilon2\ndefault,0.15,20,0.05\n", encoding="utf-8")
                (self.out_dir / "diva_xgrid.csv").write_text("121.5\n", encoding="utf-8")
                (self.out_dir / "diva_ygrid.csv").write_text("1.0\n", encoding="utf-8")
                (self.out_dir / "diva_mask.csv").write_text("1\n", encoding="utf-8")
            elif script_name == "run_divand_section.jl":
                (self.out_dir / "diva_int_temperature.csv").write_text("25.0\n", encoding="utf-8")
                (self.out_dir / "diva_err_temperature.csv").write_text("0.1\n", encoding="utf-8")
            elif script_name == "plot_ctd_section.py":
                (self.out_dir / "section_temperature.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(cfg_with_rejected), "--step", "bathy", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(cfg_with_rejected), "--from", "cnv", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_run),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        self.assertEqual(seen_cnv_bathy, [str(accepted_tif)])

    def test_divand_overshoot_diagnostics_surfaced_in_json_summary(self):
        from types import SimpleNamespace

        (self.out_dir / "param_ranges.json").write_text(
            json.dumps({"temperature": {"obs_min": 18.0, "obs_max": 28.0}}),
            encoding="utf-8",
        )
        diag_payload = {
            "tolerance": 1e-6,
            "any_overshoot": True,
            "overshoot_params": ["temperature"],
            "parameters": {
                "temperature": {
                    "obs_min": 18.0,
                    "obs_max": 28.0,
                    "fi_min": 17.42,
                    "fi_max": 28.15,
                    "below_obs_count": 14,
                    "above_obs_count": 3,
                    "overshoot_detected": True,
                }
            },
        }

        def fake_divand(cmd, **kwargs):
            script_name = Path(cmd[1]).name
            if script_name == "run_divand_section.jl":
                (self.out_dir / "diva_int_temperature.csv").write_text("25.0,24.5\n", encoding="utf-8")
                (self.out_dir / "diva_err_temperature.csv").write_text("0.1,0.2\n", encoding="utf-8")
                (self.out_dir / "diva_diagnostics.json").write_text(json.dumps(diag_payload), encoding="utf-8")
            return SimpleNamespace(returncode=0)

        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "divand", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_divand),
            redirect_stdout(buf),
        ):
            run_pipeline.main()

        lines = [ln for ln in buf.getvalue().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0])
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(len(payload["warnings"]), 1)
        self.assertIn("temperature", payload["warnings"][0])
        self.assertIn("temperature", payload["divand_overshoot"])
        self.assertEqual(payload["divand_overshoot"]["temperature"]["below_obs_count"], 14)
        self.assertEqual(payload["divand_overshoot"]["temperature"]["above_obs_count"], 3)
        divand_step = [s for s in payload["steps"] if s["step"] == "divand"][0]
        self.assertIn("warnings", divand_step)
        self.assertIn("divand_overshoot", divand_step)
        self.assertTrue(any(p.endswith("diva_diagnostics.json") for p in divand_step["verified_outputs"]))

        # Skipped divand run still surfaces diagnostics in --json-summary
        buf_skip = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "divand", "--skip-completed", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_divand),
            redirect_stdout(buf_skip),
        ):
            run_pipeline.main()

        payload_skip = json.loads(buf_skip.getvalue().strip())
        self.assertEqual(payload_skip["steps"][0]["status"], "skipped")
        self.assertIn("temperature", payload_skip["divand_overshoot"])

        # Re-running upstream cnv marks divand stale: obsolete diva_diagnostics.json must NOT leak into top-level summary
        def fake_cnv_only(cmd, **kwargs):
            script_name = Path(cmd[1]).name
            if script_name == "process_ctd_cnv.py":
                (self.out_dir / "station_summary.csv").write_text("station,depth\n1,100\n", encoding="utf-8")
                (self.out_dir / "ctd_1m_profiles.csv").write_text("station,depth,temperature\n1,1,25.0\n", encoding="utf-8")
                (self.out_dir / "param_ranges.json").write_text(
                    json.dumps({"temperature": {"obs_min": 18.0, "obs_max": 28.0}}),
                    encoding="utf-8",
                )
                (self.out_dir / "diva_obs.csv").write_text("X_Coord,Depth,temperature\n121.5,1,25.0\n", encoding="utf-8")
                (self.out_dir / "diva_settings.csv").write_text("param,len_x_ratio,len_y_m,epsilon2\ndefault,0.15,20,0.05\n", encoding="utf-8")
                (self.out_dir / "diva_xgrid.csv").write_text("121.5\n", encoding="utf-8")
                (self.out_dir / "diva_ygrid.csv").write_text("1.0\n", encoding="utf-8")
                (self.out_dir / "diva_mask.csv").write_text("1\n", encoding="utf-8")
            return SimpleNamespace(returncode=0)

        buf_cnv = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "cnv", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_cnv_only),
            redirect_stdout(buf_cnv),
        ):
            run_pipeline.main()

        payload_cnv = json.loads(buf_cnv.getvalue().strip())
        self.assertEqual(payload_cnv["warnings"], [])
        self.assertEqual(payload_cnv["divand_overshoot"], {})

        # Running plot while divand is marked stale must also not leak obsolete diagnostics
        def fake_plot_only(cmd, **kwargs):
            if Path(cmd[1]).name == "plot_ctd_section.py":
                (self.out_dir / "section_temperature.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        buf_plot = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "plot", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_plot_only),
            redirect_stdout(buf_plot),
        ):
            run_pipeline.main()

        payload_plot = json.loads(buf_plot.getvalue().strip())
        self.assertEqual(payload_plot["warnings"], [])
        self.assertEqual(payload_plot["divand_overshoot"], {})

    def test_divand_physical_violation_vs_mild_overshoot_in_json_summary(self):
        from types import SimpleNamespace

        (self.out_dir / "param_ranges.json").write_text(
            json.dumps({
                "temperature": {"obs_min": 18.0, "obs_max": 28.0},
                "par": {"obs_min": 0.01, "obs_max": 500.0},
            }),
            encoding="utf-8",
        )
        diag_payload = {
            "tolerance": 1e-6,
            "any_overshoot": True,
            "overshoot_params": ["temperature", "par"],
            "any_physical_violation": True,
            "physical_violation_params": ["par"],
            "parameters": {
                "temperature": {
                    "obs_min": 18.0, "obs_max": 28.0, "fi_min": 17.5, "fi_max": 28.1,
                    "below_obs_count": 5, "above_obs_count": 2,
                    "overshoot_detected": True, "physical_violation": False,
                    "severity": "mild_overshoot", "transform": "linear",
                },
                "par": {
                    "obs_min": 0.01, "obs_max": 500.0, "fi_min": -0.5, "fi_max": 501.0,
                    "below_obs_count": 3, "above_obs_count": 1,
                    "overshoot_detected": True, "physical_violation": True,
                    "severity": "physical_violation", "transform": "linear",
                },
            },
        }

        def fake_divand(cmd, **kwargs):
            if Path(cmd[1]).name == "run_divand_section.jl":
                for p in ("temperature", "par"):
                    (self.out_dir / f"diva_int_{p}.csv").write_text("20.0\n", encoding="utf-8")
                    (self.out_dir / f"diva_err_{p}.csv").write_text("0.1\n", encoding="utf-8")
                (self.out_dir / "diva_diagnostics.json").write_text(json.dumps(diag_payload), encoding="utf-8")
            return SimpleNamespace(returncode=0)

        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(self.cfg_path), "--step", "divand", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_divand),
            redirect_stdout(buf),
        ):
            run_pipeline.main()

        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["divand_overshoot"]["temperature"]["severity"], "mild_overshoot")
        self.assertFalse(payload["divand_overshoot"]["temperature"]["physical_violation"])
        self.assertEqual(payload["divand_overshoot"]["par"]["severity"], "physical_violation")
        self.assertTrue(payload["divand_overshoot"]["par"]["physical_violation"])
        self.assertTrue(any("mild_overshoot" in w and "temperature" in w for w in payload["warnings"]))
        self.assertTrue(any("physical_violation" in w and "par" in w for w in payload["warnings"]))

    def test_bottle_list_xlsx_auto_extraction_and_config_hash(self):
        import csv
        import openpyxl
        from types import SimpleNamespace

        cr_csv = self.root / "cr_meta.csv"
        with cr_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["Station", "Cast", "Station_Cast", "Date", "Latitude", "Longitude", "Bottom_Depth", "Start_Time", "End_Time"])
            w.writerow(["1", "1", "1-1", "2026-06-01", "25.75", "121.00", "85", "0800", "0820"])
            w.writerow(["2", "1", "2-1", "2026-06-01", "25.50", "121.50", "125", "1000", "1020"])
            w.writerow(["3", "1", "3-1", "2026-06-01", "25.25", "122.25", "700", "1200", "1230"])

        bl_xlsx = self.root / "bottle_list.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["station_cast", "Depth"])
        ws.append(["1-1", 5])
        ws.append(["1-1", 50])
        ws.append(["2-1", 25])
        ws.append(["3-1", 100])
        ws.append(["99-1", 10])
        wb.save(bl_xlsx)

        (self.out_dir / "param_ranges.json").write_text(
            json.dumps({"temperature": {"obs_min": 10, "obs_max": 30}}),
            encoding="utf-8",
        )
        cfg_obj = {
            "output_dir": str(self.out_dir),
            "cr_table_csv": str(cr_csv),
            "bottle_list_xlsx": str(bl_xlsx),
            "selected_casts": ["1-1", "3-1"],
            "selected_params": ["temperature"],
            "x_axis_type": "dist",
        }
        cfg_path = self.root / "job_dist.json"
        cfg_path.write_text(json.dumps(cfg_obj), encoding="utf-8")

        h_before = run_pipeline.compute_config_hash(cfg_obj)
        seen_bp_path: list[str] = []

        def fake_plot(cmd, **kwargs):
            if Path(cmd[1]).name == "plot_ctd_section.py":
                rcfg = json.loads((self.out_dir / "resolved_config.json").read_text(encoding="utf-8"))
                seen_bp_path.append(rcfg.get("bottle_points_csv", ""))
                (self.out_dir / "section_temperature.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(cfg_path), "--step", "plot", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_plot),
            redirect_stdout(io.StringIO()),
        ):
            run_pipeline.main()

        bp_csv = self.out_dir / "bottle_points.csv"
        self.assertTrue(bp_csv.is_file())
        raw_bytes = bp_csv.read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"))
        rows = list(csv.DictReader(raw_bytes.decode("utf-8").splitlines()))
        self.assertEqual([r["Station_Cast"] for r in rows], ["1-1", "1-1", "3-1"])
        self.assertEqual(float(rows[0]["X_Coord"]), 0.0)
        expected_km = round(run_pipeline._haversine_km(121.00, 25.75, 122.25, 25.25), 3)
        self.assertAlmostEqual(float(rows[2]["X_Coord"]), expected_km, places=3)
        self.assertEqual(Path(seen_bp_path[0]), bp_csv)

        # Updating bottle_list_xlsx must change compute_config_hash
        ws.append(["3-1", 200])
        wb.save(bl_xlsx)
        h_after = run_pipeline.compute_config_hash(cfg_obj)
        self.assertNotEqual(h_before, h_after)

    def test_ts_diagram_verification_and_step_execution(self):
        from types import SimpleNamespace

        (self.out_dir / "param_ranges.json").write_text(
            json.dumps({"temperature": {"obs_min": 15, "obs_max": 27}, "salinity": {"obs_min": 33.6, "obs_max": 34.8}}),
            encoding="utf-8",
        )
        (self.out_dir / "ctd_1m_profiles.csv").write_text(
            "Station_Cast,Depth,temperature,salinity\n"
            "N5-1,1,27.0,34.4\n"
            "N5-1,150,20.9,34.85\n",
            encoding="utf-8",
        )
        (self.out_dir / "section_temperature.png").write_bytes(b"png")
        (self.out_dir / "section_salinity.png").write_bytes(b"png")
        (self.out_dir / "section_ALL_combined.png").write_bytes(b"png")

        # Missing ts_diagram.png should fail when enable_ts_diagram is enabled and T+S exist
        with self.assertRaises(run_pipeline.OutputVerificationError):
            run_pipeline.verify_step_outputs("plot", self.out_dir, ["temperature", "salinity"])

        # Disabled enable_ts_diagram should pass without ts_diagram.png
        self.assertFalse(run_pipeline.should_generate_ts_diagram(self.out_dir, ["temperature", "salinity"], enable_ts_diagram=False))
        verified_disabled = run_pipeline.verify_step_outputs("plot", self.out_dir, ["temperature", "salinity"], enable_ts_diagram=False)
        self.assertEqual(len(verified_disabled), 3)

        # Enabled via main(): plot_ctd_section.py and plot_ts_diagram.py are both invoked
        cfg_path = self.root / "job_ts.json"
        cfg_path.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "selected_params": ["temperature", "salinity"],
                "enable_ts_diagram": True,
                "ts_water_masses": "ne_taiwan_kuroshio",
                "ts_season_overlay": "both",
                "ts_upstream_envelope": True,
                "enable_spiciness_panel": True,
            }),
            encoding="utf-8",
        )
        called_scripts: list[str] = []

        def fake_plot(cmd, **kwargs):
            name = Path(cmd[1]).name
            called_scripts.append(name)
            if name == "plot_ctd_section.py":
                (self.out_dir / "section_temperature.png").write_bytes(b"png")
                (self.out_dir / "section_salinity.png").write_bytes(b"png")
                (self.out_dir / "section_ALL_combined.png").write_bytes(b"png")
            elif name == "plot_ts_diagram.py":
                (self.out_dir / "ts_diagram.png").write_bytes(b"png")
            return SimpleNamespace(returncode=0)

        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(cfg_path), "--step", "plot", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_plot),
            redirect_stdout(buf),
        ):
            run_pipeline.main()

        self.assertEqual(called_scripts, ["plot_ctd_section.py", "plot_ts_diagram.py"])
        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(any(p.endswith("ts_diagram.png") for p in payload["steps"][0]["verified_outputs"]))

        # Negative case: missing salinity column skips plot_ts_diagram.py safely
        (self.out_dir / "ctd_1m_profiles.csv").write_text(
            "Station_Cast,Depth,temperature\n"
            "N5-1,1,27.0\n"
            "N5-1,150,20.9\n",
            encoding="utf-8",
        )
        self.assertFalse(run_pipeline.should_generate_ts_diagram(self.out_dir, ["temperature"], enable_ts_diagram=True))

    def test_cr_parse_step_accepts_docx_in_cr_table_csv_and_cr_year(self):
        from types import SimpleNamespace

        docx_path = self.root / "cruise_cr.docx"
        docx_path.write_bytes(b"stub-docx")
        cfg_path = self.root / "job_cr_parse.json"
        cfg_path.write_text(
            json.dumps({
                "output_dir": str(self.out_dir),
                "cr_table_csv": str(docx_path),
                "cr_year": 2025,
            }),
            encoding="utf-8",
        )
        seen_cmds: list[list[str]] = []

        def fake_cr_parse(cmd, **kwargs):
            seen_cmds.append(cmd)
            out_idx = cmd.index("--output") + 1
            Path(cmd[out_idx]).write_text(
                "Station,Cast,Station_Cast,Date,Latitude,Longitude,Bottom_Depth\n"
                "N1,1,N1-1,2025-07-01,26.0,121.0,90\n",
                encoding="utf-8",
            )
            return SimpleNamespace(returncode=0)

        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["run_pipeline.py", "--config", str(cfg_path), "--step", "cr_parse", "--json-summary"]),
            patch.object(run_pipeline, "find_executable", return_value=sys.executable),
            patch.object(run_pipeline.subprocess, "run", side_effect=fake_cr_parse),
            redirect_stdout(buf),
        ):
            run_pipeline.main()

        self.assertEqual(len(seen_cmds), 1)
        self.assertIn("--year", seen_cmds[0])
        self.assertIn("2025", seen_cmds[0])
        payload = json.loads(buf.getvalue().strip())
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["steps"][0]["step"], "cr_parse")
        rcfg = json.loads((self.out_dir / "resolved_config.json").read_text(encoding="utf-8"))
        self.assertEqual(Path(rcfg["cr_table_csv"]), self.out_dir / "cr_metadata.csv")

    def test_ensure_seabird_cli_reports_7_modules_and_datcnv_only_compat(self):
        import subprocess

        ensure_py = Path(__file__).resolve().parent.parent / "scripts" / "ensure_seabird_cli.py"
        with tempfile.TemporaryDirectory() as tmp:
            sbe_dir = Path(tmp) / "sbe_bin"
            sbe_dir.mkdir(parents=True, exist_ok=True)
            (sbe_dir / "DatCnvW.exe").write_bytes(b"stub")

            res_partial = subprocess.run(
                [sys.executable, str(ensure_py), "--check", "--sbe-cli-dir", str(sbe_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            data_partial = json.loads(res_partial.stdout)
            self.assertTrue(data_partial["installed"])
            self.assertTrue(data_partial["datcnv_only_ready"])
            self.assertFalse(data_partial["standard_sbe_ready"])
            self.assertEqual(len(data_partial["missing_chain_modules"]), 6)

            for exe_name in [
                "FilterW.exe",
                "AlignCTDW.exe",
                "CellTMW.exe",
                "LoopEditW.exe",
                "DeriveW.exe",
                "BinAvgW.exe",
                "SBEBatch.exe",
            ]:
                (sbe_dir / exe_name).write_bytes(b"stub")

            res_full = subprocess.run(
                [sys.executable, str(ensure_py), "--check", "--sbe-cli-dir", str(sbe_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            data_full = json.loads(res_full.stdout)
            self.assertTrue(data_full["installed"])
            self.assertTrue(data_full["datcnv_only_ready"])
            self.assertTrue(data_full["standard_sbe_ready"])
            self.assertEqual(data_full["missing_chain_modules"], [])
            self.assertIsNotNone(data_full["modules"]["BinAvgW.exe"])
            self.assertIsNotNone(data_full["modules"]["SBEBatch.exe"])

    def test_compute_config_hash_and_odb_example_sbe_mode(self):
        repo_root = Path(__file__).resolve().parent.parent
        odb_cfg = json.loads((repo_root / "examples" / "odb_ctd15moa" / "job_config.json").read_text(encoding="utf-8"))
        self.assertEqual(odb_cfg.get("sbe_processing_mode"), "datcnv_only")

        with tempfile.TemporaryDirectory() as tmp:
            psa_dir = Path(tmp) / "psa"
            psa_dir.mkdir(parents=True, exist_ok=True)
            bin_psa = psa_dir / "BinAvg.psa"
            bin_psa.write_text("<Bin_Average><BinSize value=\"1.0\" /></Bin_Average>\n", encoding="utf-8")

            cfg_std = {"selected_casts": ["1-1"], "sbe_processing_mode": "standard_sbe", "sbe_psa_dir": str(psa_dir)}
            cfg_legacy = {"selected_casts": ["1-1"], "sbe_processing_mode": "datcnv_only", "sbe_psa_dir": str(psa_dir)}
            h_std = run_pipeline.compute_config_hash(cfg_std)
            h_legacy = run_pipeline.compute_config_hash(cfg_legacy)
            self.assertNotEqual(h_std, h_legacy)

            bin_psa.write_text("<Bin_Average><BinSize value=\"2.0\" /></Bin_Average>\n", encoding="utf-8")
            h_std_changed = run_pipeline.compute_config_hash(cfg_std)
            self.assertNotEqual(h_std, h_std_changed)


