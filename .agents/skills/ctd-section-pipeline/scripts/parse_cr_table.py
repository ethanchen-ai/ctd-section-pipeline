#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
parse_cr_table.py
解析研究船技術人員手抄之 CR Table (.doc / .docx Word 表格)，提取 CTD 施放 Metadata：
Station, Cast, Date, Latitude, Longitude, Bottom_Depth, Target_Depth, Start_Time, End_Time, Work_Type, Notes
並自動標示單一測站包含多個 Cast 之情況，供使用者於轉檔前確認。
"""

import argparse
import csv
import json
import os
import re
import sys


def clean_cell(text: str) -> str:
    if not text:
        return ""
    text = text.replace("\r\x07", "").replace("\x07", "").replace("\r", " ").replace("\n", " ")
    # 移除控制字元與多餘空白
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text.strip()


def parse_coord(val: str) -> float:
    """支援十進位度 (25.721254) 或度分格式 (25-43.28 / 25 43.28)"""
    val = val.strip()
    if not val:
        return float("nan")
    try:
        return float(val)
    except ValueError:
        m = re.match(r"^(\d+)[\s\-°]+(\d+(?:\.\d+)?)", val)
        if m:
            deg = float(m.group(1))
            minute = float(m.group(2))
            return round(deg + minute / 60.0, 6)
        return float("nan")


def parse_word_table_com(doc_path: str):
    import win32com.client
    word = win32com.client.Dispatch("Word.Application")
    word.Visible = False
    rows_out = []
    try:
        doc = word.Documents.Open(os.path.abspath(doc_path), ReadOnly=True)
        for t_idx in range(1, doc.Tables.Count + 1):
            table = doc.Tables(t_idx)
            n_rows = table.Rows.Count
            n_cols = table.Columns.Count
            for r in range(1, n_rows + 1):
                row_vals = []
                for c in range(1, n_cols + 1):
                    try:
                        cell_txt = clean_cell(table.Cell(r, c).Range.Text)
                    except Exception:
                        cell_txt = ""
                    row_vals.append(cell_txt)
                if any(row_vals):
                    rows_out.append(row_vals)
        doc.Close(False)
    finally:
        word.Quit()
    return rows_out


def extract_cr_records(raw_rows):
    records = []
    for row in raw_rows:
        if len(row) < 7:
            continue
        stn = row[0].strip()
        cast = row[1].strip()
        date_str = row[2].strip()
        # 略過表頭列或空白列
        if not stn or not cast or stn.lower() in ("station", "站名", "測站"):
            continue
        lat = parse_coord(row[3]) if len(row) > 3 else float("nan")
        lon = parse_coord(row[4]) if len(row) > 4 else float("nan")
        if lat != lat or lon != lon:
            continue

        def to_float(s):
            try:
                return float(s)
            except Exception:
                return None

        bottom_d = to_float(row[5]) if len(row) > 5 else None
        target_d = to_float(row[6]) if len(row) > 6 else None
        start_t = row[7].strip() if len(row) > 7 else ""
        end_t = row[8].strip() if len(row) > 8 else ""
        work_type = row[13].strip() if len(row) > 13 else ""
        notes = row[14].strip() if len(row) > 14 else ""

        records.append({
            "Station": stn,
            "Cast": cast,
            "Station_Cast": f"{stn}-{cast}",
            "Date": date_str,
            "Latitude": lat,
            "Longitude": lon,
            "Bottom_Depth": bottom_d if bottom_d is not None else "",
            "Target_Depth": target_d if target_d is not None else "",
            "Start_Time": start_t,
            "End_Time": end_t,
            "Work_Type": work_type,
            "Notes": notes,
        })
    return records


def main():
    parser = argparse.ArgumentParser(description="Parse technician CR Table Word file (.doc/.docx)")
    parser.add_argument("--input", "-i", required=True, help="Path to CR table .doc or .docx")
    parser.add_argument("--output", "-o", required=True, help="Output CSV path")
    args = parser.parse_args()

    if not os.path.exists(args.input):
        print(f"Error: CR Table file not found: {args.input}", file=sys.stderr)
        sys.exit(1)

    raw_rows = parse_word_table_com(args.input)
    records = extract_cr_records(raw_rows)

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    fieldnames = [
        "Station", "Cast", "Station_Cast", "Date",
        "Latitude", "Longitude", "Bottom_Depth", "Target_Depth",
        "Start_Time", "End_Time", "Work_Type", "Notes"
    ]
    with open(args.output, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(records)

    # 統計各站 Cast 數量並輸出摘要
    stn_casts = {}
    for r in records:
        stn_casts.setdefault(r["Station"], []).append(r)

    summary = {
        "total_casts": len(records),
        "stations": list(stn_casts.keys()),
        "multi_cast_stations": {
            s: [
                {
                    "Station_Cast": x["Station_Cast"],
                    "Date": x["Date"],
                    "Start_Time": x["Start_Time"],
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
