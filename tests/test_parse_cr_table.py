from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from xml.sax.saxutils import escape

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import parse_cr_table  # noqa: E402


def _build_minimal_docx(path: Path, rows: list[list[str]], header_text: str = "", core_year: int | None = None) -> None:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    tr_xml = []
    for row in rows:
        tcs = "".join(
            f"<w:tc><w:p><w:r><w:t>{escape(cell)}</w:t></w:r></w:p></w:tc>"
            for cell in row
        )
        tr_xml.append(f"<w:tr>{tcs}</w:tr>")
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{ns}"><w:body>'
        f'<w:tbl>{"".join(tr_xml)}</w:tbl>'
        f"</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", doc_xml.encode("utf-8"))
        if header_text:
            hdr_xml = (
                f'<?xml version="1.0" encoding="UTF-8"?>'
                f'<w:hdr xmlns:w="{ns}"><w:p><w:r><w:t>{escape(header_text)}</w:t></w:r></w:p></w:hdr>'
            )
            z.writestr("word/header1.xml", hdr_xml.encode("utf-8"))
        if core_year is not None:
            core_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                'xmlns:dcterms="http://purl.org/dc/terms/">'
                f"<dcterms:modified>{core_year}-07-01T00:00:00Z</dcterms:modified>"
                "</cp:coreProperties>"
            )
            z.writestr("docProps/core.xml", core_xml.encode("utf-8"))


class TestParseCrTable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_coord_handles_spaces_and_formats(self):
        self.assertAlmostEqual(parse_cr_table.parse_coord("2 7-24.55"), round(27 + 24.55 / 60.0, 6))
        self.assertAlmostEqual(parse_cr_table.parse_coord("27- 30.02"), round(27 + 30.02 / 60.0, 6))
        self.assertAlmostEqual(parse_cr_table.parse_coord("25 -04.99"), round(25 + 4.99 / 60.0, 6))
        self.assertAlmostEqual(parse_cr_table.parse_coord("25 43.28"), round(25 + 43.28 / 60.0, 6))
        self.assertAlmostEqual(parse_cr_table.parse_coord("25.721254"), 25.721254)
        self.assertNotEqual(parse_cr_table.parse_coord("bad"), parse_cr_table.parse_coord("bad"))

    def test_docx_carry_forward_rollover_work_type_and_unnumbered_station(self):
        rows = [
            ["", "", "0 6 / 2 9", "", "", "", "", "00 :00", "", "", "", "", "", "", "電儀室開啟", ""],
            ["3", "1", "", "25-40.75", "121-24.16", "77", "75", "1245", "1316", "", "", "", "", "", "拖網", "YEH"],
            ["", "1", "", "25-41.20", "121-22.77", "77", "70", "1330", "1355", "", "", "", "", "", "BCR", "YEH"],
            ["", "2", "", "25-41.21", "121-22.76", "76", "60", "2350", "0010", "", "", "", "", "", "BCR", "YEH"],
            ["17", "1", "", "28-59.72", "123-43.45", "70", "70", "0110", "0125", "", "", "", "", "", "拖網", "JG"],
            ["", "", "", "28-59.56", "123-44.56", "68", "60", "0200", "0220", "", "", "", "", "", "BCR", "JG"],
            ["01", "1", "", "2 5-25.00", "122- 12.35", "269", "250", "1350", "1425", "", "", "", "", "", "BCR", "LU"],
            ["K", "1", "7/6", "25 -05.01", "123-08.93", "1685", "250", "2135", "2210", "", "", "", "", "", "BCR", "YEH"],
        ]
        docx_path = self.root / "sample_cr.docx"
        _build_minimal_docx(docx_path, rows, header_text="NOR1 Cruise 2026 Survey Log")

        out_csv = self.root / "cr_bcr.csv"
        buf = io.StringIO()
        with (
            patch.object(sys, "argv", ["parse_cr_table.py", "--input", str(docx_path), "--output", str(out_csv)]),
            redirect_stdout(buf),
        ):
            parse_cr_table.main()

        raw_bytes = out_csv.read_bytes()
        self.assertFalse(raw_bytes.startswith(b"\xef\xbb\xbf"), "Output CSV must be UTF-8 without BOM")

        summary = json.loads(buf.getvalue())
        self.assertEqual(summary["total_casts"], 5)
        self.assertEqual(summary["year"], 2026)

        parsed = {r["Station_Cast"]: r for r in csv.DictReader(raw_bytes.decode("utf-8").splitlines())}
        self.assertEqual(set(parsed.keys()), {"3-1", "3-2", "17-1", "1-1", "K-1"})
        self.assertEqual(parsed["3-1"]["Date"], "2026-06-29")
        self.assertEqual(parsed["17-1"]["Date"], "2026-06-30")
        self.assertEqual(parsed["17-1"]["Cast"], "1")
        self.assertEqual(parsed["1-1"]["Station"], "1")
        self.assertAlmostEqual(float(parsed["1-1"]["Latitude"]), round(25 + 25.0 / 60.0, 6))
        self.assertAlmostEqual(float(parsed["1-1"]["Longitude"]), round(122 + 12.35 / 60.0, 6))
        self.assertEqual(parsed["K-1"]["Date"], "2026-07-06")
        self.assertAlmostEqual(float(parsed["K-1"]["Latitude"]), round(25 + 5.01 / 60.0, 6))

        # --work-type ALL retains trawl rows too
        out_all = self.root / "cr_all.csv"
        with (
            patch.object(
                sys,
                "argv",
                ["parse_cr_table.py", "--input", str(docx_path), "--output", str(out_all), "--work-type", "ALL", "--year", "2025"],
            ),
            redirect_stdout(io.StringIO()),
        ):
            parse_cr_table.main()

        all_rows = list(csv.DictReader(out_all.read_text(encoding="utf-8").splitlines()))
        self.assertEqual(len(all_rows), 7)
        self.assertEqual(all_rows[0]["Date"], "2025-06-29")
        self.assertEqual(all_rows[0]["Work_Type"], "拖網")

    def test_zero_valid_records_exits_nonzero(self):
        rows = [
            ["Station", "Cast", "Date", "Lat", "Lon", "Bot", "Tgt", "Start", "End", "", "", "", "", "", "Work_Type", "Notes"],
            ["3", "1", "06/29", "25-40.75", "121-24.16", "77", "75", "1245", "1316", "", "", "", "", "", "拖網", "YEH"],
        ]
        docx_path = self.root / "empty_bcr.docx"
        _build_minimal_docx(docx_path, rows, core_year=2026)
        out_csv = self.root / "none.csv"

        with (
            patch.object(sys, "argv", ["parse_cr_table.py", "--input", str(docx_path), "--output", str(out_csv)]),
            self.assertRaises(SystemExit) as ctx,
        ):
            parse_cr_table.main()

        self.assertNotEqual(ctx.exception.code, 0)
        self.assertFalse(out_csv.exists())


if __name__ == "__main__":
    unittest.main()
