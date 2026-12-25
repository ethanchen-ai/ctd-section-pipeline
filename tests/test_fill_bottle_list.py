from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import openpyxl

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import fill_bottle_list  # noqa: E402


class TestFillBottleList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

        self.template_path = self.root / "template.xlsx"
        wb = openpyxl.Workbook()
        ws = wb.active
        headers = [
            "Station", "Cast", "Date", "Time", "Latitude", "Longtitude", "Layer", "Depth",
            "Bottom_depth", "temperature", "salinity", "flourescence", "oxygen", "par",
            "station_cast", "MLD", "PAR_1percent", "par_percentage", "trans", "daynight",
        ]
        ws.append(headers)
        for stn, cst, sc, depth in [
            (2, 1, "2D1", 5),
            (2, 1, "2D1", 10),
            (2, 1, "2D1", 25),
            (17, 1, "17D1", 10),
            (17, 1, "17D1", 30),
        ]:
            row = [None] * len(headers)
            row[0] = stn
            row[1] = cst
            row[7] = depth
            row[14] = sc
            ws.append(row)
        wb.save(self.template_path)

        self.cr_csv = self.root / "cr_metadata.csv"
        with self.cr_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "Station", "Cast", "Station_Cast", "Date", "Latitude", "Longitude",
                    "Bottom_Depth", "Target_Depth", "Start_Time", "End_Time", "Work_Type", "Notes",
                ],
            )
            writer.writeheader()
            writer.writerow({
                "Station": "2", "Cast": "1", "Station_Cast": "2-1", "Date": "2026-06-29",
                "Latitude": "25.5495", "Longitude": "121.806833", "Bottom_Depth": "117",
                "Target_Depth": "100", "Start_Time": "0752", "End_Time": "0808", "Work_Type": "BCR", "Notes": "",
            })
            # 17-1 rolls over to next local date when +8h applied to End_Time 1631 -> 00:31 next day
            writer.writerow({
                "Station": "17", "Cast": "1", "Station_Cast": "17-1", "Date": "2026-07-03",
                "Latitude": "28.992667", "Longitude": "123.742667", "Bottom_Depth": "68",
                "Target_Depth": "60", "Start_Time": "1610", "End_Time": "1631", "Work_Type": "BCR", "Notes": "",
            })

        self.profiles_csv = self.root / "ctd_1m_profiles.csv"
        with self.profiles_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "Station_Cast", "Station", "Cast", "Latitude", "Longitude", "Depth",
                    "temperature", "salinity", "fluorescence", "oxygen", "par", "beamTransmission", "sigmaTheta",
                ],
            )
            writer.writeheader()
            # Cast 2-1: cooling below 10m; T(10m)=28.0, T(15m)=27.8 (|dT|=0.2 -> MLD_DT02=15);
            # sigmaTheta(10m)=21.00, sigmaTheta(18m)=21.04 (dSigma>=0.03 -> sigma003=18);
            # PAR(5m)=500 -> 1% = 5.0 crossed between 20m (10.0) and 21m (0.0) -> z=20.5 -> round=20
            for d in range(5, 31):
                temp = 28.0 if d <= 14 else 28.0 - 0.2 * (d - 14)
                sigma = 21.00 if d <= 17 else 21.04
                par = 500.0 if d == 5 else (10.0 if d <= 20 else 0.0)
                fluor = 0.45 if d == 10 else 0.20
                writer.writerow({
                    "Station_Cast": "2-1", "Station": "2", "Cast": "1",
                    "Latitude": "25.5495", "Longitude": "121.806833", "Depth": d,
                    "temperature": temp, "salinity": 33.5, "fluorescence": fluor,
                    "oxygen": 6.5, "par": par, "beamTransmission": 88.0, "sigmaTheta": sigma,
                })
            # Cast 17-1: warming below 10m (tests two-sided |T(z)-T(10m)|>=0.2 -> MLD=14); night PAR (no crossing -> 0)
            for d in range(5, 31):
                temp = 20.0 if d <= 13 else 20.25
                sigma = 23.00 if d <= 20 else 23.05
                writer.writerow({
                    "Station_Cast": "17-1", "Station": "17", "Cast": "1",
                    "Latitude": "28.992667", "Longitude": "123.742667", "Depth": d,
                    "temperature": temp, "salinity": 34.0, "fluorescence": 0.15,
                    "oxygen": 6.1, "par": 0.2, "beamTransmission": 90.0, "sigmaTheta": sigma,
                })

    def tearDown(self):
        self.tmp.cleanup()

    def test_defaults_dt02_end_time_tz8_layer_blank_and_export_bottle_points(self):
        out_xlsx = self.root / "filled.xlsx"
        bp_csv = self.root / "bottle_points.csv"
        buf = io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                [
                    "fill_bottle_list.py",
                    "--template", str(self.template_path),
                    "--cr-csv", str(self.cr_csv),
                    "--profiles-csv", str(self.profiles_csv),
                    "--output", str(out_xlsx),
                    "--export-bottle-points", str(bp_csv),
                    "--bottle-points-casts", "2-1",
                ],
            ),
            redirect_stdout(buf),
        ):
            fill_bottle_list.main()

        summary = json.loads(buf.getvalue())
        self.assertEqual(summary["rows_filled"], 5)
        self.assertEqual(summary["mld_method"], "dt02")
        self.assertFalse(summary["fill_layer"])
        self.assertEqual(summary["exported_bottle_points"], 3)

        wb = openpyxl.load_workbook(out_xlsx)
        ws = wb.active
        cols = {c.value: c.column for c in ws[1]}

        # Row 2 (2D1, 5m)
        self.assertEqual(ws.cell(2, cols["Date"]).value, dt.datetime(2026, 6, 29, 0, 0))
        self.assertEqual(ws.cell(2, cols["Time"]).value, "16:08:00")
        self.assertEqual(ws.cell(2, cols["daynight"]).value, "day")
        self.assertIsNone(ws.cell(2, cols["Layer"]).value)
        self.assertEqual(ws.cell(2, cols["MLD"]).value, 15.0)
        self.assertEqual(ws.cell(2, cols["PAR_1percent"]).value, 20)
        self.assertAlmostEqual(ws.cell(2, cols["par_percentage"]).value, 100.0)

        # Row 5 (17D1, 10m): local rollover 2026-07-04 00:31:00, night, two-sided warming MLD=14, PAR_1percent=0
        self.assertEqual(ws.cell(5, cols["Date"]).value, dt.datetime(2026, 7, 4, 0, 0))
        self.assertEqual(ws.cell(5, cols["Time"]).value, "00:31:00")
        self.assertEqual(ws.cell(5, cols["daynight"]).value, "night")
        self.assertIsNone(ws.cell(5, cols["Layer"]).value)
        self.assertEqual(ws.cell(5, cols["MLD"]).value, 14.0)
        self.assertEqual(ws.cell(5, cols["PAR_1percent"]).value, 0)

        bp_rows = list(csv.DictReader(bp_csv.read_text(encoding="utf-8").splitlines()))
        self.assertEqual(len(bp_rows), 3)
        self.assertEqual([float(r["Depth"]) for r in bp_rows], [5.0, 10.0, 25.0])

    def test_sigma003_float_par1_start_time_and_fill_layer(self):
        out_xlsx = self.root / "filled_alt.xlsx"
        fill_bottle_list.fill_bottle_workbook(
            template_path=self.template_path,
            cr_csv=self.cr_csv,
            profiles_csv=self.profiles_csv,
            output_path=out_xlsx,
            time_field="start",
            tz_offset=0.0,
            mld_method="sigma003",
            par1_mode="float",
            day_hours="6-18",
            fill_layer=True,
        )

        wb = openpyxl.load_workbook(out_xlsx)
        ws = wb.active
        cols = {c.value: c.column for c in ws[1]}

        self.assertEqual(ws.cell(2, cols["Time"]).value, "07:52:00")
        self.assertEqual(ws.cell(2, cols["MLD"]).value, 18.0)
        self.assertAlmostEqual(ws.cell(2, cols["PAR_1percent"]).value, 20.5)
        self.assertEqual(ws.cell(2, cols["Layer"]).value, "surface")
        self.assertEqual(ws.cell(3, cols["Layer"]).value, "DCM")
        self.assertEqual(ws.cell(4, cols["Layer"]).value, "bottom")
        # No crossing in float mode returns None
        self.assertIsNone(ws.cell(5, cols["PAR_1percent"]).value)

    def test_allow_partial_skips_missing_casts_and_reports_summary(self):
        partial_tpl = self.root / "partial_template.xlsx"
        wb = openpyxl.load_workbook(self.template_path)
        ws = wb.active
        headers = [c.value for c in ws[1]]
        for depth in (10, 40):
            row = [None] * len(headers)
            row[0] = 99
            row[1] = 1
            row[7] = depth
            row[14] = "99D1"
            ws.append(row)
        wb.save(partial_tpl)

        out_xlsx = self.root / "partial_filled.xlsx"
        # Without --allow-partial, missing cast must raise KeyError
        with self.assertRaises(KeyError):
            fill_bottle_list.fill_bottle_workbook(
                template_path=partial_tpl,
                cr_csv=self.cr_csv,
                profiles_csv=self.profiles_csv,
                output_path=out_xlsx,
                allow_partial=False,
            )

        buf = io.StringIO()
        with (
            patch.object(
                sys,
                "argv",
                [
                    "fill_bottle_list.py",
                    "--template", str(partial_tpl),
                    "--cr-csv", str(self.cr_csv),
                    "--profiles-csv", str(self.profiles_csv),
                    "--output", str(out_xlsx),
                    "--allow-partial",
                ],
            ),
            redirect_stdout(buf),
        ):
            fill_bottle_list.main()

        summary = json.loads(buf.getvalue())
        self.assertTrue(summary["allow_partial"])
        self.assertEqual(summary["filled_rows"], 5)
        self.assertEqual(summary["skipped_rows"], 2)
        self.assertEqual(summary["matched_casts"], ["17-1", "2-1"])
        self.assertEqual(summary["missing_casts"], ["99-1"])

        out_wb = openpyxl.load_workbook(out_xlsx)
        out_ws = out_wb.active
        cols = {c.value: c.column for c in out_ws[1]}
        # Existing cast filled
        self.assertEqual(out_ws.cell(2, cols["daynight"]).value, "day")
        # Missing cast rows (rows 7 and 8) left untouched/blank
        self.assertIsNone(out_ws.cell(7, cols["Date"]).value)
        self.assertIsNone(out_ws.cell(7, cols["temperature"]).value)
        self.assertIsNone(out_ws.cell(8, cols["temperature"]).value)

    def test_allow_partial_skips_out_of_range_depth_with_warning(self):
        partial_tpl = self.root / "partial_depth_template.xlsx"
        wb = openpyxl.load_workbook(self.template_path)
        ws = wb.active
        # Keep only cast 2-1 rows (rows 2..4) and set row 2 depth to 5.0 m
        ws.delete_rows(5, ws.max_row - 4)
        cols_tpl = {c.value: c.column for c in ws[1]}
        ws.cell(2, cols_tpl["Depth"]).value = 5.0
        ws.cell(3, cols_tpl["Depth"]).value = 10.0
        ws.cell(4, cols_tpl["Depth"]).value = 60.0
        wb.save(partial_tpl)

        prof_csv = self.root / "profiles_trimmed.csv"
        with prof_csv.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "Station_Cast", "Station", "Cast", "Date", "Start_Time",
                "Latitude", "Longitude", "Bottom_Depth", "Max_Cast_Depth", "Depth",
                "temperature", "salinity", "fluorescence", "oxygen", "par", "beamTransmission",
            ])
            for z in (7.0, 10.0, 25.0, 65.0):
                writer.writerow([
                    "2-1", "2", "1", "2026-06-29", "0752",
                    25.5495, 121.806833, 117.0, 65.0, z,
                    26.0 - 0.1 * z, 34.0 + 0.01 * z, 0.5, 6.0, 500.0 / (1.0 + 0.1 * z), 90.0,
                ])

        out_xlsx = self.root / "partial_depth_filled.xlsx"
        summary = fill_bottle_list.fill_bottle_workbook(
            template_path=partial_tpl,
            cr_csv=self.cr_csv,
            profiles_csv=prof_csv,
            output_path=out_xlsx,
            allow_partial=True,
        )
        self.assertEqual(summary["filled_rows"], 2)
        self.assertEqual(summary["skipped_rows"], 1)
        self.assertEqual(len(summary["warnings"]), 1)
        self.assertEqual(len(summary["out_of_range_rows"]), 1)
        self.assertEqual(summary["out_of_range_rows"][0]["depth"], 5.0)

        out_wb = openpyxl.load_workbook(out_xlsx)
        out_ws = out_wb.active
        cols = {c.value: c.column for c in out_ws[1]}
        self.assertIsNone(out_ws.cell(2, cols["Date"]).value)
        self.assertIsNone(out_ws.cell(2, cols["temperature"]).value)
        self.assertIsNotNone(out_ws.cell(3, cols["temperature"]).value)
        self.assertIsNotNone(out_ws.cell(4, cols["temperature"]).value)


if __name__ == "__main__":
    unittest.main()
