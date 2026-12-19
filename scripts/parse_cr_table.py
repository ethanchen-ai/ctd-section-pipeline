#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
parse_cr_table.py
Parse research vessel technician CR Table (.doc / .docx) into structured CTD metadata CSV:
Station, Cast, Date, Latitude, Longitude, Bottom_Depth, Target_Depth, Start_Time, End_Time, Work_Type, Notes
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

W_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
HEADER_TOKENS = {"station", "stn", "站名", "測站", "測站編號"}


def clean_cell(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\x07", "").replace("\x07", "").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _extract_cell_text(tc: ET.Element) -> str:
    paragraphs = tc.findall(".//w:p", W_NS)
    if not paragraphs:
        return clean_cell("".join(t.text or "" for t in tc.findall(".//w:t", W_NS)))
    parts = []
    for p in paragraphs:
        p_txt = "".join(t.text or "" for t in p.findall(".//w:t", W_NS)).strip()
        if p_txt:
            parts.append(p_txt)
    return clean_cell(" ".join(parts))


def parse_coord(val: str) -> float:
    """Parse decimal degrees (25.721254) or DMM (25-43.28, '2 7-24.55', '27- 30.02', '25 -04.99', '25 43.28')."""
    raw = clean_cell(val)
    if not raw:
        return float("nan")
    try:
        return float(raw)
    except ValueError:
        pass

    # Strip internal spaces when an explicit degree-minute separator (- or °) is present.
    if "-" in raw or "°" in raw:
        compact = re.sub(r"\s+", "", raw)
        m = re.match(r"^([+-]?\d+)[\-°]+(\d+(?:\.\d+)?)[′']?$", compact)
        if m:
            deg = float(m.group(1))
            minute = float(m.group(2))
            if 0.0 <= minute < 60.0:
                sign = -1.0 if compact.startswith("-") else 1.0
                return round(sign * (abs(deg) + minute / 60.0), 6)
            return float("nan")

    m_space = re.match(r"^([+-]?\d+)\s+(\d+(?:\.\d+)?)[′']?$", raw)
    if m_space:
        deg = float(m_space.group(1))
        minute = float(m_space.group(2))
        if 0.0 <= minute < 60.0:
            sign = -1.0 if raw.startswith("-") else 1.0
            return round(sign * (abs(deg) + minute / 60.0), 6)
    return float("nan")


def normalize_station(val: str) -> str:
    stn = re.sub(r"\s+", "", clean_cell(val))
    if not stn:
        return ""
    if re.fullmatch(r"0+\d+", stn):
        return str(int(stn))
    return stn


def normalize_time(val: str) -> str:
    cleaned = clean_cell(val)
    if not cleaned:
        return ""
    compact = re.sub(r"\s+", "", cleaned)
    m_colon = re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?", compact)
    if m_colon:
        hh, mm = int(m_colon.group(1)), int(m_colon.group(2))
        if 0 <= hh <= 24 and 0 <= mm <= 59:
            return f"{hh:02d}{mm:02d}"
    if re.fullmatch(r"\d{3,4}", compact):
        hhmm = compact.zfill(4)
        hh, mm = int(hhmm[:2]), int(hhmm[2:])
        if 0 <= hh <= 24 and 0 <= mm <= 59:
            return hhmm
    # Handle technician trailing-digit typos after a valid HHMM (e.g. "1340 4").
    m_lead = re.match(r"^(\d{4})\s+\d+$", cleaned)
    if m_lead:
        hhmm = m_lead.group(1)
        hh, mm = int(hhmm[:2]), int(hhmm[2:])
        if 0 <= hh <= 24 and 0 <= mm <= 59:
            return hhmm
    return compact


def _time_to_minutes(hhmm: str) -> int | None:
    if not re.fullmatch(r"\d{4}", hhmm):
        return None
    hh, mm = int(hhmm[:2]), int(hhmm[2:])
    if hh == 24 and mm == 0:
        return 24 * 60
    if 0 <= hh <= 23 and 0 <= mm <= 59:
        return hh * 60 + mm
    return None


def _parse_date_cell(val: str, default_year: int) -> dt.date | None:
    compact = re.sub(r"\s+", "", clean_cell(val))
    if not compact:
        return None
    m_full = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", compact)
    if m_full:
        try:
            return dt.date(int(m_full.group(1)), int(m_full.group(2)), int(m_full.group(3)))
        except ValueError:
            return None
    m_md = re.fullmatch(r"(\d{1,2})[/\-.](\d{1,2})", compact)
    if m_md:
        try:
            return dt.date(default_year, int(m_md.group(1)), int(m_md.group(2)))
        except ValueError:
            return None
    return None


def _infer_year_from_docx(z: zipfile.ZipFile) -> int | None:
    year_pat = re.compile(r"\b((?:19|20)\d{2})\b")
    names = z.namelist()

    # 1. Explicit year in document headers or non-table body paragraphs
    header_parts = sorted(n for n in names if re.match(r"^word/header\d*\.xml$", n))
    for part in header_parts:
        txt = re.sub(r"<[^>]+>", " ", z.read(part).decode("utf-8", errors="replace"))
        m = year_pat.search(txt)
        if m:
            return int(m.group(1))

    if "word/document.xml" in names:
        tree = ET.fromstring(z.read("word/document.xml"))
        body = tree.find("w:body", W_NS)
        if body is not None:
            for child in body:
                if child.tag.endswith("}p"):
                    txt = "".join(t.text or "" for t in child.findall(".//w:t", W_NS))
                    m = year_pat.search(txt)
                    if m:
                        return int(m.group(1))

    # 2. Fallback to docProps/core.xml modified then created timestamp
    if "docProps/core.xml" in names:
        core_xml = z.read("docProps/core.xml").decode("utf-8", errors="replace")
        for tag in ("modified", "created"):
            m = re.search(rf"<[^:>]*:?{tag}\b[^>]*>(\d{{4}})-", core_xml)
            if m:
                return int(m.group(1))

    return None


def parse_docx_tables(docx_path: str) -> tuple[list[list[str]], int | None]:
    rows_out: list[list[str]] = []
    with zipfile.ZipFile(docx_path, "r") as z:
        inferred_year = _infer_year_from_docx(z)
        tree = ET.fromstring(z.read("word/document.xml"))
        for table in tree.findall(".//w:tbl", W_NS):
            for tr in table.findall("w:tr", W_NS):
                vals = [_extract_cell_text(tc) for tc in tr.findall("w:tc", W_NS)]
                if any(vals):
                    rows_out.append(vals)
    return rows_out, inferred_year


def convert_doc_to_docx_com(doc_path: str, dest_docx: str) -> None:
    import win32com.client

    word = win32com.client.DispatchEx("Word.Application")
    word.Visible = False
    try:
        doc = word.Documents.Open(
            os.path.abspath(doc_path),
            ReadOnly=True,
            AddToRecentFiles=False,
        )
        try:
            doc.SaveAs2(
                os.path.abspath(dest_docx),
                FileFormat=16,
                AddToRecentFiles=False,
            )
        finally:
            doc.Close(False)
    finally:
        word.Quit()


def read_cr_word_tables(doc_path: str) -> tuple[list[list[str]], int | None]:
    suffix = Path(doc_path).suffix.lower()
    if suffix == ".docx":
        return parse_docx_tables(doc_path)
    if suffix == ".doc":
        with tempfile.TemporaryDirectory(prefix="cr_table_") as tmp_dir:
            tmp_docx = os.path.join(tmp_dir, "converted.docx")
            convert_doc_to_docx_com(doc_path, tmp_docx)
            return parse_docx_tables(tmp_docx)
    raise ValueError(f"Unsupported CR Table file extension: {suffix} (expected .doc or .docx)")


def _detect_work_type_col(row: list[str], detected_col: int | None) -> tuple[str, str]:
    if detected_col is not None and detected_col < len(row):
        wt = clean_cell(row[detected_col])
        notes = clean_cell(row[detected_col + 1]) if detected_col + 1 < len(row) else ""
        return wt, notes
    # Standard 16-column NOR1 CR table places Work_Type at index 13 (with Notes at 14),
    # while some technician logs leave index 13 blank and shift Work_Type to index 14.
    if len(row) >= 16:
        if clean_cell(row[13]):
            return clean_cell(row[13]), clean_cell(row[14])
        return clean_cell(row[14]), clean_cell(row[15])
    if len(row) >= 14:
        return clean_cell(row[13]), clean_cell(row[14]) if len(row) > 14 else ""
    return "", ""


def extract_cr_records(
    raw_rows: list[list[str]],
    year: int | None = None,
    work_type_filter: str = "BCR",
) -> list[dict]:
    effective_year = year if year is not None else dt.date.today().year
    wt_filter_norm = (work_type_filter or "ALL").strip().upper()

    current_station = ""
    current_date: dt.date | None = None
    last_start_min: int | None = None
    work_type_col: int | None = None
    candidates: list[dict] = []

    for row in raw_rows:
        if len(row) < 7:
            continue

        raw_stn = clean_cell(row[0])
        if raw_stn.lower() in HEADER_TOKENS:
            for idx, cell in enumerate(row):
                low = clean_cell(cell).lower()
                if low in ("work_type", "work type", "工作項目", "作業項目"):
                    work_type_col = idx
            continue

        stn = normalize_station(row[0])
        if stn:
            current_station = stn

        explicit_date = _parse_date_cell(row[2], effective_year)
        start_t = normalize_time(row[7]) if len(row) > 7 else ""
        end_t = normalize_time(row[8]) if len(row) > 8 else ""
        start_min = _time_to_minutes(start_t)

        if explicit_date is not None:
            current_date = explicit_date
            last_start_min = start_min
        elif start_min is not None:
            if current_date is not None and last_start_min is not None and start_min < last_start_min:
                current_date = current_date + dt.timedelta(days=1)
            last_start_min = start_min

        lat = parse_coord(row[3])
        lon = parse_coord(row[4])
        if math.isnan(lat) or math.isnan(lon):
            continue
        if not current_station:
            continue

        work_type, notes = _detect_work_type_col(row, work_type_col)
        if wt_filter_norm != "ALL" and work_type.upper() != wt_filter_norm:
            continue

        def to_float(s: str):
            try:
                return float(re.sub(r"\s+", "", s))
            except Exception:
                return ""

        cast_raw = re.sub(r"\s+", "", clean_cell(row[1]))
        candidates.append({
            "Station": current_station,
            "Cast": cast_raw,
            "Date": current_date.isoformat() if current_date is not None else "",
            "Latitude": lat,
            "Longitude": lon,
            "Bottom_Depth": to_float(row[5]),
            "Target_Depth": to_float(row[6]),
            "Start_Time": start_t,
            "End_Time": end_t,
            "Work_Type": work_type,
            "Notes": notes,
        })

    # Assign Cast = "1" when a station has a single unnumbered row for its work type.
    counts_per_station_wt: dict[tuple[str, str], int] = {}
    for rec in candidates:
        key = (rec["Station"], rec["Work_Type"].upper())
        counts_per_station_wt[key] = counts_per_station_wt.get(key, 0) + 1

    records: list[dict] = []
    for rec in candidates:
        cast_val = rec["Cast"]
        if not cast_val:
            key = (rec["Station"], rec["Work_Type"].upper())
            if counts_per_station_wt.get(key, 0) == 1:
                cast_val = "1"
            else:
                continue
        rec["Cast"] = cast_val
        records.append({
            "Station": rec["Station"],
            "Cast": cast_val,
            "Station_Cast": f"{rec['Station']}-{cast_val}",
            "Date": rec["Date"],
            "Latitude": rec["Latitude"],
            "Longitude": rec["Longitude"],
            "Bottom_Depth": rec["Bottom_Depth"],
            "Target_Depth": rec["Target_Depth"],
            "Start_Time": rec["Start_Time"],
            "End_Time": rec["End_Time"],
            "Work_Type": rec["Work_Type"],
            "Notes": rec["Notes"],
        })

    return records


def main() -> None:
    parser = argparse.ArgumentParser(description="Parse technician CR Table Word file (.doc/.docx)")
    parser.add_argument("--input", "-i", required=True, help="Path to CR table .doc or .docx")
    parser.add_argument("--output", "-o", required=True, help="Output CSV path")
    parser.add_argument("--year", type=int, default=None, help="Cruise year for MM/DD dates (default: infer from doc)")
    parser.add_argument(
        "--work-type",
        default="BCR",
        help="Work_Type filter (default: BCR; pass ALL to keep every operation row)",
    )
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: CR Table file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    raw_rows, inferred_year = read_cr_word_tables(args.input)
    resolved_year = args.year if args.year is not None else inferred_year
    records = extract_cr_records(raw_rows, year=resolved_year, work_type_filter=args.work_type)

    if not records:
        print(
            f"Error: 0 valid CR Table records extracted from {args.input} (work_type={args.work_type}).",
            file=sys.stderr,
        )
        sys.exit(1)

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    fieldnames = [
        "Station", "Cast", "Station_Cast", "Date",
        "Latitude", "Longitude", "Bottom_Depth", "Target_Depth",
        "Start_Time", "End_Time", "Work_Type", "Notes",
    ]
    with open(args.output, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    stn_casts: dict[str, list[dict]] = {}
    for r in records:
        stn_casts.setdefault(r["Station"], []).append(r)

    summary = {
        "total_casts": len(records),
        "year": resolved_year if resolved_year is not None else dt.date.today().year,
        "work_type": args.work_type,
        "stations": list(stn_casts.keys()),
        "multi_cast_stations": {
            s: [
                {
                    "Station_Cast": x["Station_Cast"],
                    "Date": x["Date"],
                    "Start_Time": x["Start_Time"],
                    "End_Time": x["End_Time"],
                    "Target_Depth": x["Target_Depth"],
                    "Bottom_Depth": x["Bottom_Depth"],
                }
                for x in casts
            ]
            for s, casts in stn_casts.items()
            if len(casts) > 1
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
