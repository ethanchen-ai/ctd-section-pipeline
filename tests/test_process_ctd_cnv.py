from __future__ import annotations

import csv
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import download_bathymetry  # noqa: E402
import ensure_julia_divand  # noqa: E402
import process_ctd_cnv  # noqa: E402


def _write_synth_cnv(
    path: Path,
    rows: list[tuple[float, float, float]],
    *,
    include_depth: bool = False,
    binavg_bintype: str | None = None,
    binavg_binsize: float | None = None,
    bad_flag: str = "-9.990e-29",
    lat_header: str | None = "25 00.00 N",
    lon_header: str | None = "121 00.00 E",
    latin1_header_note: bool = False,
) -> None:
    lines: list[bytes] = [
        b"* Sea-Bird SBE 9 Data File:",
        b"* Software Version Seasave V 7.26.7.121",
    ]
    if lat_header:
        lines.append(f"* NMEA Latitude = {lat_header}".encode("ascii"))
    if lon_header:
        lines.append(f"* NMEA Longitude = {lon_header}".encode("ascii"))
    lines.append(f"# nquan = {4 if include_depth else 3}".encode("ascii"))
    lines.append(f"# nvalues = {len(rows)}".encode("ascii"))
    lines.append(b"# name 0 = prDM: Pressure, Digiquartz [db]")
    lines.append(b"# name 1 = t090C: Temperature [ITS-90, deg C]")
    if latin1_header_note:
        lines.append(b"# name 2 = sal00: Salinity, Practical [PSU, \xb0C / \xe3]")
    else:
        lines.append(b"# name 2 = sal00: Salinity, Practical [PSU]")
    if include_depth:
        lines.append(b"# name 3 = depSM: Depth [salt water, m]")
    lines.append(f"# bad_flag = {bad_flag}".encode("ascii"))
    if binavg_bintype is not None:
        lines.append(f"# binavg_bintype = {binavg_bintype}".encode("ascii"))
    if binavg_binsize is not None:
        lines.append(f"# binavg_binsize = {binavg_binsize}".encode("ascii"))
    lines.append(b"*END*")

    def fmt_val(v: float) -> str:
        if abs(v) > 0 and abs(v) < 1e-10:
            return f"{v:12.3e}"
        return f"{v:10.4f}"

    for p, t, s in rows:
        if include_depth:
            lines.append(f"  {p:8.3f}  {fmt_val(t)}  {fmt_val(s)}  {p * 0.99:8.3f}".encode("ascii"))
        else:
            lines.append(f"  {p:8.3f}  {fmt_val(t)}  {fmt_val(s)}".encode("ascii"))
    path.write_bytes(b"\r\n".join(lines) + b"\r\n")


class TestProcessCtdCnvPython(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out_dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_wave1_guards_bytesafe_badflag_binavg_swdepth_and_coverage(self):
        # Byte-safe Latin-1 header parsing
        cnv_l1 = self.out_dir / "latin1.cnv"
        _write_synth_cnv(
            cnv_l1,
            [(float(p), 25.0 - 0.1 * p, 34.0 + 0.01 * p) for p in range(1, 11)],
            latin1_header_note=True,
        )
        meta, data = process_ctd_cnv.parse_cnv_file(cnv_l1)
        self.assertEqual(len(data["prDM"]), 10)
        self.assertAlmostEqual(meta["latitude"], 25.0, places=5)

        # P0-03: pressure-to-depth at two latitudes (0 vs 60) + missing lat fail-fast
        d_eq = process_ctd_cnv.resolve_depth_vec({"prDM": np.array([1000.0])}, 0.0, "1-1", "a.cnv")
        d_hi = process_ctd_cnv.resolve_depth_vec({"prDM": np.array([1000.0])}, 60.0, "1-1", "a.cnv")
        self.assertGreater(d_eq[0], d_hi[0])
        self.assertGreater(abs(d_eq[0] - 1000.0), 1.0)
        with self.assertRaises(ValueError) as ctx_lat:
            process_ctd_cnv.resolve_depth_vec({"prDM": np.array([10.0])}, None, "9-1", "missing_lat.cnv")
        self.assertIn("9-1", str(ctx_lat.exception))
        self.assertIn("missing_lat.cnv", str(ctx_lat.exception))

        # P1-01: binning plan detection
        self.assertTrue(process_ctd_cnv.determine_binning_plan({"binavg_bintype": "meters", "binavg_binsize": 1.0})["skip_decimate"])
        p_db = process_ctd_cnv.determine_binning_plan({"binavg_bintype": "decibars", "binavg_binsize": 1.0})
        self.assertFalse(p_db["skip_decimate"])
        self.assertEqual(p_db["status"], "decimated_from_1dbar")

        # P1-04: bad_flag filtering
        cleaned, cnt = process_ctd_cnv.filter_bad_flag_values(np.array([25.1, -9.990e-29, 24.8, -9.99e-29]), -9.990e-29)
        self.assertEqual(cnt, 2)
        self.assertTrue(math.isnan(cleaned[1]) and math.isnan(cleaned[3]))

        # P0-01: empty downcast fail-fast
        with self.assertRaises(ValueError):
            process_ctd_cnv.trim_downcast({"prDM": np.array([np.nan, np.nan])}, "1-1", "bad.cnv")

        # End-to-end run_process_config with 1-station valid salinity (P1-05)
        ctd_dir = self.out_dir / "ctd"
        out_case = self.out_dir / "out"
        ctd_dir.mkdir()
        rows_1 = [(float(p), 26.0 - 0.1 * p, 34.0 + 0.01 * p) for p in range(1, 15)]
        rows_1[3] = (4.0, -9.990e-29, 34.04)
        _write_synth_cnv(ctd_dir / "1-1.cnv", rows_1, binavg_bintype="meters", binavg_binsize=1.0)
        rows_2 = [(float(p), 25.5 - 0.1 * p, -9.990e-29) for p in range(1, 15)]
        _write_synth_cnv(ctd_dir / "2-1.cnv", rows_2, binavg_bintype="decibars", binavg_binsize=1.0)

        cr_csv = self.out_dir / "cr.csv"
        cr_csv.write_text(
            "Station_Cast,Date,Start_Time,Latitude,Longitude,Bottom_Depth\n"
            "1-1,2026/07/01,0800,25.0,121.1,50\n"
            "2-1,2026/07/01,0930,25.2,121.5,55\n",
            encoding="utf-8",
        )
        cfg_p = self.out_dir / "job.json"
        cfg_p.write_text(
            json.dumps({
                "ctd_dir": str(ctd_dir),
                "output_dir": str(out_case),
                "cr_table_csv": str(cr_csv),
                "selected_casts": ["1-1", "2-1"],
                "selected_params": ["temperature", "salinity"],
                "grid_nx": 10,
                "grid_ny": 10,
            }),
            encoding="utf-8",
        )
        process_ctd_cnv.run_process_config(cfg_p)

        with open(out_case / "station_summary.csv", "r", encoding="utf-8") as f:
            sm = {r["Station_Cast"]: r for r in csv.DictReader(f)}
        self.assertEqual(sm["1-1"]["Binning_Status"], "skipped_already_1m")
        self.assertEqual(sm["2-1"]["Binning_Status"], "decimated_from_1dbar")

        ranges = json.loads((out_case / "param_ranges.json").read_text(encoding="utf-8"))
        self.assertIn("temperature", ranges)
        self.assertNotIn("salinity", ranges)
        self.assertGreater(ranges["temperature"]["obs_min"], 20.0)

    def test_wave2_bug1_bug2_bug3_psa_generation_and_xmlcon_adaptation(self):
        # Bug 3: BinAvg.psa verified enum values & required elements
        bin_psa = (REPO_ROOT / "templates" / "psa" / "BinAvg.psa").read_text(encoding="utf-8")
        self.assertIn('<BinType value="2" />', bin_psa)
        self.assertIn('<CastToProcess value="1"', bin_psa)
        for tag in ("IncludeNumberScans", "ScansToSkip", "MinScansPerBin", "MaxScansPerBin"):
            self.assertIn(tag, bin_psa)

        # Bug 1 & Bug 2: XMLCON WITHOUT OxygenSensor vs WITH OxygenSensor
        xml_no_o2 = self.out_dir / "no_o2.XMLCON"
        xml_no_o2.write_text(
            "<SBE_InstrumentConfiguration><SensorArray>"
            "<PressureSensor /><TemperatureSensor /><ConductivitySensor />"
            "</SensorArray></SBE_InstrumentConfiguration>\n",
            encoding="utf-8",
        )
        xml_with_o2 = self.out_dir / "with_o2.XMLCON"
        xml_with_o2.write_text(
            "<SBE_InstrumentConfiguration><SensorArray>"
            "<PressureSensor /><TemperatureSensor /><ConductivitySensor /><OxygenSensor />"
            "</SensorArray></SBE_InstrumentConfiguration>\n",
            encoding="utf-8",
        )

        # Bug 1: standard_sbe DatCnv must output raw vars ONLY (no sal00, sigma-theta, depSM, sbeox0Mg/L)
        psa_dc_raw = process_ctd_cnv.generate_datcnv_psa(
            xml_with_o2, self.out_dir / "dc_raw.psa", self.out_dir, self.out_dir, raw_only=True
        ).read_text(encoding="utf-8")
        self.assertIn("Pressure, Digiquartz", psa_dc_raw)
        self.assertIn("Temperature [ITS-90", psa_dc_raw)
        self.assertIn("Conductivity [S/m]", psa_dc_raw)
        self.assertIn('CalcID="57"', psa_dc_raw)
        self.assertIn('UnitID="63"', psa_dc_raw)
        self.assertIn("Oxygen raw, SBE 43 [V]", psa_dc_raw)
        self.assertIn('<InstrumentMatch value="0" />', psa_dc_raw)
        self.assertNotIn("Salinity, Practical", psa_dc_raw)
        self.assertNotIn("sigma-theta", psa_dc_raw)
        self.assertNotIn("Depth [salt water", psa_dc_raw)
        self.assertNotIn("Oxygen, SBE 43 [mg/l]", psa_dc_raw)

        # datcnv_only keeps derived vars
        psa_dc_legacy = process_ctd_cnv.generate_datcnv_psa(
            xml_with_o2, self.out_dir / "dc_leg.psa", self.out_dir, self.out_dir, raw_only=False
        ).read_text(encoding="utf-8")
        self.assertIn("Salinity, Practical", psa_dc_legacy)
        self.assertIn("Oxygen, SBE 43 [mg/l]", psa_dc_legacy)

        # Bug 2: AlignCTD and Derive without OxygenSensor must omit O2; Derive uses station lat_val
        psa_align_no_o2 = process_ctd_cnv.generate_alignctd_psa(
            xml_no_o2, self.out_dir / "al_no.psa", self.out_dir, self.out_dir
        ).read_text(encoding="utf-8")
        self.assertNotIn("Oxygen", psa_align_no_o2)

        psa_align_o2 = process_ctd_cnv.generate_alignctd_psa(
            xml_with_o2, self.out_dir / "al_o2.psa", self.out_dir, self.out_dir
        ).read_text(encoding="utf-8")
        self.assertIn('CalcID="57"', psa_align_o2)
        self.assertIn('UnitID="63"', psa_align_o2)
        self.assertIn("Oxygen raw, SBE 43", psa_align_o2)
        self.assertIn('value="2.000000"', psa_align_o2)

        psa_drv_no_o2 = process_ctd_cnv.generate_derive_psa(
            xml_no_o2, self.out_dir / "drv_no.psa", self.out_dir, self.out_dir, lat_val=23.45
        ).read_text(encoding="utf-8")
        self.assertNotIn("Oxygen, SBE 43", psa_drv_no_o2)
        self.assertIn('<Latitude value="23.450000" />', psa_drv_no_o2)
        self.assertIn('<InstrumentMatch value="0" />', psa_drv_no_o2)

    def test_zero_padded_cast_id_aliases_and_file_matching(self):
        aliases_unpadded = process_ctd_cnv.cast_id_aliases("1-1")
        for expected in ("1-1", "1d1", "01-1", "01d1"):
            self.assertIn(expected, aliases_unpadded)

        aliases_padded = process_ctd_cnv.cast_id_aliases("01-1")
        for expected in ("01-1", "01d1", "1-1", "1d1"):
            self.assertIn(expected, aliases_padded)

        ctd_dir = self.out_dir / "ctd_pad"
        cast_dir = ctd_dir / "01D1"
        cast_dir.mkdir(parents=True, exist_ok=True)
        hex_f = cast_dir / "01d1.hex"
        xml_f = cast_dir / "01D1.XMLCON"
        hex_f.write_text("* Sea-Bird\n", encoding="utf-8")
        xml_f.write_text("<SBE_InstrumentConfiguration><SensorArray /></SBE_InstrumentConfiguration>\n", encoding="utf-8")

        captured: dict[str, Path] = {}
        fake_cnv = self.out_dir / "out_pad" / "cnv" / "1-1_C_F_A_T_L_D_B.cnv"
        fake_cnv.parent.mkdir(parents=True, exist_ok=True)
        fake_cnv.write_text("*END*\n", encoding="utf-8")

        def fake_chain(cast_id, hex_path, xmlcon_path, cnv_out_dir, **_kwargs):
            captured["hex"] = Path(hex_path)
            captured["xmlcon"] = Path(xmlcon_path)
            return fake_cnv

        with patch.object(process_ctd_cnv, "run_standard_sbe_chain", side_effect=fake_chain):
            out = process_ctd_cnv.resolve_or_convert_cnv(
                "1-1", ctd_dir, self.out_dir / "out_pad", sbe_processing_mode="standard_sbe"
            )
        self.assertEqual(out, fake_cnv)
        self.assertEqual(captured["hex"].name, "01d1.hex")
        self.assertEqual(captured["xmlcon"].name, "01D1.XMLCON")

    def test_sbe_subprocess_win32_dialog_capture_and_timeout(self):
        class FakeProc:
            def __init__(self, pid: int = 9999):
                self.pid = pid
                self.terminated = False

            def poll(self):
                return None

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                return 0

            def kill(self):
                self.terminated = True

        fake_proc = FakeProc()
        with (
            patch.object(process_ctd_cnv.subprocess, "Popen", return_value=fake_proc),
            patch.object(
                process_ctd_cnv,
                "_poll_win32_error_dialogs",
                return_value=[("Application Error", ["確定", "Error, flag column missing"])],
            ),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                process_ctd_cnv.run_sbe_subprocess(["BinAvgW.exe", "/s"], timeout=5.0, step_label="Sea-Bird BinAvg")
            self.assertIn("Application Error", str(ctx.exception))
            self.assertIn("flag column missing", str(ctx.exception))
            self.assertTrue(fake_proc.terminated)

        fake_proc_to = FakeProc()
        with (
            patch.object(process_ctd_cnv.subprocess, "Popen", return_value=fake_proc_to),
            patch.object(process_ctd_cnv, "_poll_win32_error_dialogs", return_value=[]),
        ):
            with self.assertRaises(RuntimeError) as ctx_to:
                process_ctd_cnv.run_sbe_subprocess(["DatCnvW.exe", "/s"], timeout=0.05, poll_interval=0.01, step_label="Sea-Bird DatCnv")
            self.assertIn("逾時", str(ctx_to.exception))
            self.assertTrue(fake_proc_to.terminated)

    def test_ensure_julia_divand_and_download_bathymetry_python(self):
        # ensure_julia_divand mocked ready check
        with (
            patch.object(ensure_julia_divand, "find_julia_bin", return_value="julia"),
            patch.object(
                ensure_julia_divand.subprocess,
                "run",
                return_value=type("R", (), {"returncode": 0, "stdout": "DIVAND_READY\n", "stderr": ""})(),
            ),
        ):
            self.assertEqual(ensure_julia_divand.ensure_julia_and_divand(), "julia")

        # download_bathymetry GeoTIFF round-trip + offline CR fallback + station_map.png
        cr_csv = self.out_dir / "cr.csv"
        cr_csv.write_text(
            "Station_Cast,Station,Date,Start_Time,Latitude,Longitude,Bottom_Depth,Target_Depth\n"
            "1-1,1,2026/07/01,0800,25.0,121.2,45,40\n"
            "2-1,2,2026/07/01,0900,25.2,121.6,120,100\n",
            encoding="utf-8",
        )
        tif_p = self.out_dir / "test_bathy.tif"
        lons = np.linspace(120.5, 122.5, 10)
        lats = np.linspace(26.0, 24.5, 10)
        z = np.full((10, 10), -100.0, dtype=np.float32)
        download_bathymetry.write_geotiff_grid(tif_p, lons, lats, z)
        glon, glat, gz = download_bathymetry.read_geotiff_grid(tif_p)
        self.assertEqual(gz.shape, (10, 10))
        sampled = download_bathymetry.extract_bathy_at_points(tif_p, np.array([121.2]), np.array([25.0]))
        self.assertAlmostEqual(float(sampled[0]), -100.0, places=3)

        cfg = {
            "cr_table_csv": str(cr_csv),
            "output_dir": str(self.out_dir),
            "selected_casts": ["1-1", "2-1"],
        }
        with patch.object(download_bathymetry, "download_etopo_erddap", side_effect=RuntimeError("offline")):
            res = download_bathymetry.ensure_bathymetry(cfg)
            self.assertEqual(res["source"], "cr_table_fallback")
            self.assertIsNone(res["path"])
        tab = download_bathymetry.plot_station_map(None, res["stations"], self.out_dir / "station_map.png")
        self.assertTrue((self.out_dir / "station_map.png").is_file())
        self.assertEqual(len(tab), 2)

    def test_psa_templates_downcast_and_instrument_match(self):
        import xml.etree.ElementTree as ET

        psa_dir = REPO_ROOT / "templates" / "psa"
        bin_root = ET.parse(psa_dir / "BinAvg.psa").getroot()
        cast_el = bin_root.find("CastToProcess")
        self.assertIsNotNone(cast_el)
        self.assertEqual(cast_el.attrib.get("value"), "1")

        for name in ("DatCnv.psa", "Derive.psa"):
            root = ET.parse(psa_dir / name).getroot()
            match_el = root.find("InstrumentMatch")
            self.assertIsNotNone(match_el, name)
            self.assertEqual(match_el.attrib.get("value"), "0", name)

    def test_alignctd_zero_advance_skip_and_cnv_sigmatheta_derivation(self):
        xml_no_o2 = self.out_dir / "no_o2_align.XMLCON"
        xml_no_o2.write_text(
            "<SBE_InstrumentConfiguration><SensorArray>"
            '<Sensor index="0"><TemperatureSensor /></Sensor>'
            '<Sensor index="1"><ConductivitySensor /></Sensor>'
            "</SensorArray></SBE_InstrumentConfiguration>\n",
            encoding="utf-8",
        )
        xml_with_o2 = self.out_dir / "with_o2_align.XMLCON"
        xml_with_o2.write_text(
            "<SBE_InstrumentConfiguration><SensorArray>"
            '<Sensor index="0"><TemperatureSensor /></Sensor>'
            '<Sensor index="1"><ConductivitySensor /></Sensor>'
            '<Sensor index="2"><OxygenSensor /></Sensor>'
            "</SensorArray></SBE_InstrumentConfiguration>\n",
            encoding="utf-8",
        )
        psa_zero = process_ctd_cnv.generate_alignctd_psa(xml_no_o2, self.out_dir / "al_zero.psa", self.out_dir, self.out_dir)
        psa_nonzero = process_ctd_cnv.generate_alignctd_psa(xml_with_o2, self.out_dir / "al_nonzero.psa", self.out_dir, self.out_dir)
        self.assertFalse(process_ctd_cnv._psa_has_nonzero_alignctd_advance(psa_zero))
        self.assertTrue(process_ctd_cnv._psa_has_nonzero_alignctd_advance(psa_nonzero))

        # .cnv with T/S/P/Depth but no sigmaTheta column
        ctd_dir = self.out_dir / "cnv_only"
        ctd_dir.mkdir(parents=True, exist_ok=True)
        cnv_p = ctd_dir / "1-1.cnv"
        cnv_p.write_text(
            "* Sea-Bird SBE 9 Data File:\n"
            "# nvalues = 3\n"
            "# name 0 = prDM: Pressure, Digiquartz [db]\n"
            "# name 1 = depSM: Depth [salt water, m]\n"
            "# name 2 = t090C: Temperature [ITS-90, deg C]\n"
            "# name 3 = sal00: Salinity, Practical [PSU]\n"
            "# bad_flag = -9.990e-29\n"
            "*END*\n"
            "   5.0   5.0  25.0  34.5\n"
            "  10.0  10.0  24.0  34.6\n"
            "  15.0  15.0  23.0  34.7\n",
            encoding="utf-8",
        )
        self.assertTrue(process_ctd_cnv._cnv_has_required_params(cnv_p, ["temperature", "salinity", "sigmaTheta"]))

        cr_csv = self.out_dir / "cr_sigma.csv"
        cr_csv.write_text(
            "Station_Cast,Station,Cast,Date,Start_Time,Latitude,Longitude,Bottom_Depth,Target_Depth\n"
            "1-1,1,1,2026/07/01,0800,25.0,121.5,100,80\n",
            encoding="utf-8",
        )
        cfg_p = self.out_dir / "job_sigma.json"
        cfg_p.write_text(
            json.dumps({
                "ctd_dir": str(ctd_dir),
                "cr_table_csv": str(cr_csv),
                "output_dir": str(self.out_dir / "out_sigma"),
                "selected_casts": ["1-1"],
                "selected_params": ["temperature", "salinity", "sigmaTheta"],
                "sbe_processing_mode": "datcnv_only",
            }),
            encoding="utf-8",
        )
        process_ctd_cnv.run_process_config(cfg_p)
        prof_csv = (self.out_dir / "out_sigma" / "ctd_1m_profiles.csv").read_text(encoding="utf-8")
        self.assertIn("sigmaTheta", prof_csv.splitlines()[0])
        lines = [ln for ln in prof_csv.splitlines()[1:] if ln.strip()]
        self.assertEqual(len(lines), 3)
        self.assertNotIn("NA", lines[0])

    def test_gross_range_qc_bounds_and_pipeline(self):
        import io
        from contextlib import redirect_stdout

        # Direct unit checks on GROSS_PHYSICAL_BOUNDS
        t_clean, t_cnt, _ = process_ctd_cnv.filter_gross_physical_bounds(
            np.array([-46.0, -1.8, 12.5, 40.0, 42.0]), "temperature"
        )
        self.assertEqual(t_cnt, 2)
        self.assertTrue(math.isnan(t_clean[0]) and math.isnan(t_clean[4]))
        self.assertAlmostEqual(t_clean[1], -1.8)

        s_clean, s_cnt, _ = process_ctd_cnv.filter_gross_physical_bounds(
            np.array([-0.3, 3.1, 36.3, 185.0]), "salinity"
        )
        self.assertEqual(s_cnt, 2)
        self.assertTrue(math.isnan(s_clean[0]) and math.isnan(s_clean[3]))
        self.assertAlmostEqual(s_clean[1], 3.1)
        self.assertAlmostEqual(s_clean[2], 36.3)

        o2_clean, o2_cnt, _ = process_ctd_cnv.filter_gross_physical_bounds(
            np.array([6.2, 2600.0, -0.5]), "oxygen"
        )
        self.assertEqual(o2_cnt, 2)
        self.assertAlmostEqual(o2_clean[0], 6.2)

        # End-to-end run_process_config: spikes rejected before 1m binning, valid Arctic/Baltic/subtropical preserved
        ctd_dir = self.out_dir / "ctd_qc"
        ctd_dir.mkdir(parents=True, exist_ok=True)
        cnv_p = ctd_dir / "1-1.cnv"
        cnv_p.write_text(
            "* Sea-Bird SBE 9 Data File:\n"
            "# nvalues = 5\n"
            "# name 0 = prDM: Pressure, Digiquartz [db]\n"
            "# name 1 = depSM: Depth [salt water, m]\n"
            "# name 2 = t090C: Temperature [ITS-90, deg C]\n"
            "# name 3 = sal00: Salinity, Practical [PSU]\n"
            "# name 4 = sbeox0Mg/L: Oxygen, SBE 43 [mg/l]\n"
            "# bad_flag = -9.990e-29\n"
            "*END*\n"
            "   1.0   1.0   -46.0   -0.30   2600.0\n"
            "   2.0   2.0    -1.8    3.10      8.5\n"
            "   3.0   3.0    25.0   36.30      5.2\n"
            "   4.0   4.0    10.0  185.00      6.0\n",
            encoding="utf-8",
        )
        cr_csv = self.out_dir / "cr_qc.csv"
        cr_csv.write_text(
            "Station_Cast,Station,Cast,Date,Start_Time,Latitude,Longitude,Bottom_Depth,Target_Depth\n"
            "1-1,1,1,2026/07/01,0800,78.0,15.0,100,80\n",
            encoding="utf-8",
        )
        out_qc = self.out_dir / "out_qc"
        cfg_p = self.out_dir / "job_qc.json"
        cfg_p.write_text(
            json.dumps({
                "ctd_dir": str(ctd_dir),
                "cr_table_csv": str(cr_csv),
                "output_dir": str(out_qc),
                "selected_casts": ["1-1"],
                "selected_params": ["temperature", "salinity", "oxygen", "sigmaTheta"],
                "sbe_processing_mode": "datcnv_only",
            }),
            encoding="utf-8",
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            process_ctd_cnv.run_process_config(cfg_p)
        log_txt = buf.getvalue()
        self.assertIn("[GrossRange QC]", log_txt)

        with (out_qc / "ctd_1m_profiles.csv").open("r", encoding="utf-8-sig", newline="") as f:
            rows = {int(float(r["Depth"])): r for r in csv.DictReader(f)}
        # Depth 1 had all spiked T/S/O2 -> all NA (and derived sigmaTheta NA)
        self.assertEqual(rows[1]["temperature"], "NA")
        self.assertEqual(rows[1]["salinity"], "NA")
        self.assertEqual(rows[1]["oxygen"], "NA")
        self.assertEqual(rows[1]["sigmaTheta"], "NA")
        # Depth 2 (Arctic -1.8 C, Baltic 3.1 psu) and Depth 3 (subtropical 36.3 psu) untouched
        self.assertAlmostEqual(float(rows[2]["temperature"]), -1.8, places=3)
        self.assertAlmostEqual(float(rows[2]["salinity"]), 3.1, places=3)
        self.assertAlmostEqual(float(rows[3]["salinity"]), 36.3, places=3)
        # Depth 4 had valid T=10.0, spiked S=185.0 -> T preserved, S and derived sigmaTheta NA
        self.assertAlmostEqual(float(rows[4]["temperature"]), 10.0, places=3)
        self.assertEqual(rows[4]["salinity"], "NA")
        self.assertEqual(rows[4]["sigmaTheta"], "NA")

    def test_compute_recommended_bm_sd_step_and_outlier_robustness(self):
        # Low-SD tight open-ocean salinity -> fine step (0.1 or 0.2)
        tight_sal = np.linspace(34.2, 34.9, 100)
        bm_tight = process_ctd_cnv.compute_recommended_bm("salinity", 34.2, 34.9, values=tight_sal)
        self.assertLessEqual(bm_tight[2], 0.2)
        self.assertEqual(bm_tight[3], round(bm_tight[2] / 5.0, 6))

        # High-SD wide fjord/estuarine salinity -> much larger adaptive step
        wide_sal = np.concatenate([np.linspace(10.0, 35.0, 50), np.array([10.0] * 25 + [35.0] * 25)])
        bm_wide = process_ctd_cnv.compute_recommended_bm("salinity", 10.0, 35.0, values=wide_sal)
        self.assertGreaterEqual(bm_wide[2], 2.0)
        self.assertLessEqual(bm_wide[1], 10.0)
        self.assertGreaterEqual(bm_wide[0], 35.0)

        # Outlier / fjord tail robustness: isolated surface freshwater spike (12.0)
        # below a tight 34.0..34.8 core should be clipped to p02, not stretch zmin to 12.0
        fjord_sal = np.concatenate([np.array([12.0]), np.linspace(34.0, 34.8, 99)])
        bm_robust = process_ctd_cnv.compute_recommended_bm("salinity", 12.0, 34.8, values=fjord_sal)
        self.assertGreater(bm_robust[1], 30.0)
        self.assertLessEqual(bm_robust[2], 0.5)

        # Surface-skewed PAR/fluorescence must NOT clip surface peak vmax, and lo >= 0.0
        par_vals = np.concatenate([np.zeros(98), np.array([800.0, 1200.0])])
        bm_par = process_ctd_cnv.compute_recommended_bm("par", 0.0, 1200.0, values=par_vals)
        self.assertEqual(bm_par[1], 0.0)
        self.assertGreaterEqual(bm_par[0], 1200.0)


if __name__ == "__main__":
    unittest.main()
