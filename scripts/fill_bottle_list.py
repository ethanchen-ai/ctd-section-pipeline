#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fill_bottle_list.py
Fill a cruise bottle-list Excel workbook from parsed CR Table metadata and 1 m CTD profiles.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import openpyxl


def normalize_cast_id(raw: str) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if "-" in txt:
        stn, cst = txt.split("-", 1)
    else:
        m = re.fullmatch(r"([A-Za-z0-9]+?)[Dd](\d+)", txt)
        if not m:
            return txt.upper()
        stn, cst = m.group(1), m.group(2)
    stn = stn.strip()
    if re.fullmatch(r"0+\d+", stn):
        stn = str(int(stn))
    return f"{stn.upper()}-{cst.strip()}"


def _parse_hhmm(raw: str) -> tuple[int, int]:
    cleaned = re.sub(r"[\s:]", "", str(raw or "").strip())
    if re.fullmatch(r"\d{3,4}", cleaned):
        cleaned = cleaned.zfill(4)
        hh, mm = int(cleaned[:2]), int(cleaned[2:])
        if 0 <= hh <= 24 and 0 <= mm <= 59:
            return hh, mm
    raise ValueError(f"Invalid HHMM time value: {raw!r}")


def compute_local_datetime(
    date_iso: str,
    start_time: str,
    end_time: str,
    time_field: str = "end",
    tz_offset: float = 8.0,
) -> dt.datetime:
    base_date = dt.date.fromisoformat(str(date_iso).strip())
    chosen = end_time if time_field == "end" and str(end_time or "").strip() else start_time
    hh, mm = _parse_hhmm(chosen)
    utc_dt = dt.datetime(base_date.year, base_date.month, base_date.day) + dt.timedelta(hours=hh, minutes=mm)

    if time_field == "end" and str(start_time or "").strip() and str(end_time or "").strip():
        sh, sm = _parse_hhmm(start_time)
        if (hh * 60 + mm) < (sh * 60 + sm):
            utc_dt += dt.timedelta(days=1)

    return utc_dt + dt.timedelta(hours=tz_offset)


def parse_day_hours(spec: str) -> tuple[float, float]:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", spec)
    if not m:
        raise ValueError(f"Invalid --day-hours format (expected START-END, e.g. 6-18): {spec!r}")
    start_h, end_h = float(m.group(1)), float(m.group(2))
    if not (0.0 <= start_h < end_h <= 24.0):
        raise ValueError(f"--day-hours must satisfy 0 <= start < end <= 24: {spec!r}")
    return start_h, end_h


def compute_mld(
    depths: np.ndarray,
    profile_cols: dict[str, np.ndarray],
    method: str = "dt02",
) -> float | None:
    if len(depths) < 2:
        return None
    if method == "dt02":
        # de Boyer Montégut et al. (2004) MLD_DT02: shallowest z > 10 m where |T(z) - T(10 m)| >= 0.2 deg C
        temp = profile_cols.get("temperature")
        if temp is None:
            return None
        valid = np.isfinite(depths) & np.isfinite(temp)
        z, t = depths[valid], temp[valid]
        if len(z) < 2 or z[0] > 10.0 or z[-1] <= 10.0:
            return None
        t10 = float(np.interp(10.0, z, t))
        mask = (z > 10.0) & (np.abs(t - t10) >= 0.2 - 1e-9)
        idx = np.flatnonzero(mask)
        return float(z[idx[0]]) if len(idx) else None

    if method == "sigma003":
        den = profile_cols.get("sigmaTheta")
        if den is None:
            den = profile_cols.get("sigmaT")
        if den is None:
            return None
        valid = np.isfinite(depths) & np.isfinite(den)
        z, d = depths[valid], den[valid]
        if len(z) < 2 or z[0] > 10.0 or z[-1] <= 10.0:
            return None
        d10 = float(np.interp(10.0, z, d))
        mask = (z > 10.0) & ((d - d10) >= 0.03 - 1e-9)
        idx = np.flatnonzero(mask)
        return float(z[idx[0]]) if len(idx) else None

    raise ValueError(f"Unsupported MLD method: {method}")


def compute_par_1percent(
    depths: np.ndarray,
    par_vals: np.ndarray | None,
    mode: str = "round",
) -> int | float | None:
    if par_vals is None:
        return 0 if mode == "round" else None
    valid = np.isfinite(depths) & np.isfinite(par_vals)
    z, pp = depths[valid], par_vals[valid]
    if len(z) < 2 or pp[0] <= 0:
        return 0 if mode == "round" else None
    threshold = 0.01 * pp[0]
    crossings = np.flatnonzero((pp[:-1] > threshold) & (pp[1:] <= threshold))
    if len(crossings) == 0:
        return 0 if mode == "round" else None
    j = int(crossings[0])
    z_cross = float(z[j] + (z[j + 1] - z[j]) * (threshold - pp[j]) / (pp[j + 1] - pp[j]))
    if mode == "round":
        return int(round(z_cross))
    return round(z_cross, 4)


def load_cr_metadata(cr_csv: Path) -> dict[str, dict]:
    meta: dict[str, dict] = {}
    with cr_csv.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            cid = normalize_cast_id(row.get("Station_Cast") or f"{row.get('Station', '')}-{row.get('Cast', '')}")
            if cid:
                meta[cid] = row
    return meta


def load_profiles(profiles_csv: Path) -> dict[str, tuple[np.ndarray, dict[str, np.ndarray]]]:
    grouped: dict[str, list[dict]] = {}
    with profiles_csv.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or []
        for row in reader:
            cid = normalize_cast_id(row.get("Station_Cast", ""))
            if cid:
                grouped.setdefault(cid, []).append(row)

    numeric_cols = [
        c for c in fieldnames
        if c not in ("Station_Cast", "Station", "Cast", "Date", "Start_Time", "Label")
    ]
    out: dict[str, tuple[np.ndarray, dict[str, np.ndarray]]] = {}
    for cid, rows in grouped.items():
        rows_sorted = sorted(rows, key=lambda r: float(r["Depth"]))
        depths = np.array([float(r["Depth"]) for r in rows_sorted], dtype=float)
        cols: dict[str, np.ndarray] = {}
        for col in numeric_cols:
            vals = []
            for r in rows_sorted:
                raw = str(r.get(col, "")).strip()
                try:
                    vals.append(float(raw) if raw and raw.upper() != "NA" else math.nan)
                except ValueError:
                    vals.append(math.nan)
            cols[col] = np.array(vals, dtype=float)
        out[cid] = (depths, cols)
    return out


def _find_col(col_map: dict[str, int], *candidates: str) -> int | None:
    lower_map = {k.lower(): v for k, v in col_map.items()}
    for name in candidates:
        if name in col_map:
            return col_map[name]
        if name.lower() in lower_map:
            return lower_map[name.lower()]
    return None


def _interp_channel(depth: float, z: np.ndarray, vals: np.ndarray | None) -> float | None:
    if vals is None:
        return None
    valid = np.isfinite(z) & np.isfinite(vals)
    if not np.any(valid):
        return None
    zv, vv = z[valid], vals[valid]
    if depth < zv[0] - 1.0 or depth > zv[-1] + 1.0:
        raise ValueError(f"Bottle depth {depth} m outside profile range [{zv[0]}, {zv[-1]}] m")
    return float(np.interp(depth, zv, vv))


def fill_bottle_workbook(
    template_path: Path,
    cr_csv: Path,
    profiles_csv: Path,
    output_path: Path,
    time_field: str = "end",
    tz_offset: float = 8.0,
    mld_method: str = "dt02",
    par1_mode: str = "round",
    day_hours: str = "6-18",
    fill_layer: bool = False,
    allow_partial: bool = False,
    export_bottle_points: Path | None = None,
    bottle_points_casts: list[str] | None = None,
    bottle_points_axis: str = "lon",
) -> dict:
    day_start, day_end = parse_day_hours(day_hours)
    meta = load_cr_metadata(cr_csv)
    profiles = load_profiles(profiles_csv)

    wb = openpyxl.load_workbook(template_path)
    ws = wb.active
    col_map = {
        str(cell.value).strip(): cell.column
        for cell in ws[1]
        if cell.value is not None and str(cell.value).strip()
    }

    sc_col = _find_col(col_map, "station_cast", "Station_Cast")
    stn_col = _find_col(col_map, "Station")
    cst_col = _find_col(col_map, "Cast")
    depth_col = _find_col(col_map, "Depth")
    if depth_col is None:
        raise ValueError("Template workbook is missing required 'Depth' column.")
    if sc_col is None and (stn_col is None or cst_col is None):
        raise ValueError("Template workbook must contain 'station_cast' or both 'Station' and 'Cast' columns.")

    bottles_by_cast: dict[str, list[tuple[int, float]]] = {}
    for row_idx in range(2, ws.max_row + 1):
        d_raw = ws.cell(row_idx, depth_col).value
        if d_raw is None or str(d_raw).strip() == "":
            continue
        if sc_col is not None and ws.cell(row_idx, sc_col).value is not None:
            cid = normalize_cast_id(ws.cell(row_idx, sc_col).value)
        else:
            cid = normalize_cast_id(f"{ws.cell(row_idx, stn_col).value}-{ws.cell(row_idx, cst_col).value}")
        if not cid:
            continue
        bottles_by_cast.setdefault(cid, []).append((row_idx, float(d_raw)))

    missing_meta = sorted(set(bottles_by_cast) - set(meta))
    missing_prof = sorted(set(bottles_by_cast) - set(profiles))
    missing_casts = sorted(set(missing_meta) | set(missing_prof))
    matched_casts = sorted(cid for cid in bottles_by_cast if cid in meta and cid in profiles)

    if not allow_partial:
        if missing_meta:
            raise KeyError(f"Casts in template missing from CR metadata CSV: {missing_meta}")
        if missing_prof:
            raise KeyError(f"Casts in template missing from CTD profiles CSV: {missing_prof}")

    target_cols = {
        "date": _find_col(col_map, "Date"),
        "time": _find_col(col_map, "Time"),
        "lat": _find_col(col_map, "Latitude"),
        "lon": _find_col(col_map, "Longtitude", "Longitude"),
        "layer": _find_col(col_map, "Layer"),
        "bottom_depth": _find_col(col_map, "Bottom_depth", "Bottom_Depth"),
        "temperature": _find_col(col_map, "temperature"),
        "salinity": _find_col(col_map, "salinity"),
        "fluorescence": _find_col(col_map, "flourescence", "fluorescence"),
        "oxygen": _find_col(col_map, "oxygen"),
        "par": _find_col(col_map, "par"),
        "trans": _find_col(col_map, "trans", "beamTransmission"),
        "mld": _find_col(col_map, "MLD"),
        "par1": _find_col(col_map, "PAR_1percent"),
        "par_pct": _find_col(col_map, "par_percentage"),
        "daynight": _find_col(col_map, "daynight"),
    }

    channel_map = [
        ("temperature", "temperature"),
        ("salinity", "salinity"),
        ("fluorescence", "fluorescence"),
        ("oxygen", "oxygen"),
        ("par", "par"),
        ("trans", "beamTransmission"),
    ]

    filter_casts = {normalize_cast_id(c) for c in bottle_points_casts} if bottle_points_casts else None
    exported_points: list[dict] = []
    warnings: list[str] = []
    out_of_range_rows: list[dict[str, object]] = []
    filled_rows = 0
    skipped_rows = 0

    for cid, row_items in bottles_by_cast.items():
        if cid not in meta or cid not in profiles:
            skipped_rows += len(row_items)
            continue
        m = meta[cid]
        z, p_cols = profiles[cid]

        local_dt = compute_local_datetime(
            m["Date"],
            m.get("Start_Time", ""),
            m.get("End_Time", ""),
            time_field=time_field,
            tz_offset=tz_offset,
        )
        local_hour = local_dt.hour + local_dt.minute / 60.0
        daynight_val = "day" if day_start <= local_hour < day_end else "night"

        mld_val = compute_mld(z, p_cols, method=mld_method)
        par_arr = p_cols.get("par")
        par1_val = compute_par_1percent(z, par_arr, mode=par1_mode)

        par_surf = None
        if par_arr is not None:
            valid_par = par_arr[np.isfinite(z) & np.isfinite(par_arr)]
            if len(valid_par) > 0:
                par_surf = float(valid_par[0])

        lat_val = float(m["Latitude"])
        lon_val = float(m["Longitude"])
        bot_val = float(m["Bottom_Depth"]) if str(m.get("Bottom_Depth", "")).strip() != "" else None

        # Precompute bottle values so optional --fill-layer can locate DCM accurately.
        row_values: list[tuple[int, float, dict[str, float | None]]] = []
        for row_idx, depth in row_items:
            try:
                ch_vals = {
                    excel_key: _interp_channel(depth, z, p_cols.get(prof_col))
                    for excel_key, prof_col in channel_map
                }
            except ValueError as exc:
                if not allow_partial:
                    raise
                skipped_rows += 1
                msg = f"Cast {cid} row {row_idx} ({depth} m): {exc}"
                warnings.append(msg)
                out_of_range_rows.append({"cast": cid, "row": row_idx, "depth": depth, "reason": str(exc)})
                print(f"[fill_bottle_list] WARNING: {msg}", file=sys.stderr, flush=True)
                continue
            row_values.append((row_idx, depth, ch_vals))

        if not row_values:
            continue

        depths_list = [d for _, d, _ in row_values]
        min_d, max_d = min(depths_list), max(depths_list)
        dcm_depth = None
        if fill_layer and len(row_values) >= 3:
            interior = [
                (d, ch["fluorescence"])
                for _, d, ch in row_values
                if min_d < d < max_d and ch.get("fluorescence") is not None
            ]
            if interior:
                dcm_depth = max(interior, key=lambda item: item[1])[0]

        for row_idx, depth, ch_vals in row_values:
            par_val = ch_vals.get("par")
            if par_val is not None and par_surf is not None and par_surf > 0:
                par_pct_val = 100.0 * par_val / par_surf
            else:
                par_pct_val = None

            updates: dict[str, object] = {
                "date": dt.datetime(local_dt.year, local_dt.month, local_dt.day),
                "time": local_dt.strftime("%H:%M:%S"),
                "lat": lat_val,
                "lon": lon_val,
                "bottom_depth": bot_val,
                "mld": mld_val,
                "par1": par1_val,
                "par_pct": par_pct_val,
                "daynight": daynight_val,
            }
            updates.update(ch_vals)

            if fill_layer:
                if depth == min_d:
                    updates["layer"] = "surface"
                elif depth == max_d:
                    updates["layer"] = "bottom"
                elif dcm_depth is not None and depth == dcm_depth:
                    updates["layer"] = "DCM"

            for key, value in updates.items():
                col_idx = target_cols.get(key)
                if col_idx is not None:
                    ws.cell(row_idx, col_idx).value = value

            if export_bottle_points is not None and (filter_casts is None or cid in filter_casts):
                x_val = lat_val if bottle_points_axis == "lat" else lon_val
                exported_points.append({"Station_Cast": cid, "X_Coord": x_val, "Depth": depth})

            filled_rows += 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(output_path)

    if export_bottle_points is not None:
        export_bottle_points.parent.mkdir(parents=True, exist_ok=True)
        with export_bottle_points.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=["Station_Cast", "X_Coord", "Depth"])
            writer.writeheader()
            writer.writerows(exported_points)

    return {
        "status": "ok",
        "output": str(output_path),
        "rows_filled": filled_rows,
        "filled_rows": filled_rows,
        "skipped_rows": skipped_rows,
        "casts": len(matched_casts),
        "matched_casts": matched_casts,
        "missing_casts": missing_casts,
        "allow_partial": allow_partial,
        "warnings": warnings,
        "out_of_range_rows": out_of_range_rows,
        "time_field": time_field,
        "tz_offset": tz_offset,
        "mld_method": mld_method,
        "par1_mode": par1_mode,
        "day_hours": day_hours,
        "fill_layer": fill_layer,
        "exported_bottle_points": len(exported_points) if export_bottle_points is not None else 0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Fill cruise bottle-list Excel template from CR Table CSV and 1 m CTD profiles"
    )
    parser.add_argument("--template", required=True, help="Path to empty bottle-list .xlsx template")
    parser.add_argument("--cr-csv", required=True, help="Path to parsed CR Table metadata CSV")
    parser.add_argument("--profiles-csv", required=True, help="Path to ctd_1m_profiles.csv")
    parser.add_argument("--output", required=True, help="Destination .xlsx output path")
    parser.add_argument(
        "--time-field",
        choices=["end", "start"],
        default="end",
        help="CR timestamp field used for Date/Time and daynight (default: end)",
    )
    parser.add_argument(
        "--tz-offset",
        type=float,
        default=8.0,
        help="Local timezone offset in hours from UTC (default: 8)",
    )
    parser.add_argument(
        "--mld-method",
        choices=["dt02", "sigma003"],
        default="dt02",
        help="MLD definition: dt02 (de Boyer Montegut 2004 |T(z)-T(10m)|>=0.2 C) or sigma003 (default: dt02)",
    )
    parser.add_argument(
        "--par1-mode",
        choices=["round", "float"],
        default="round",
        help="1%% PAR depth formatting: round (integer, 0 if no crossing) or float (default: round)",
    )
    parser.add_argument(
        "--day-hours",
        default="6-18",
        help="Local daytime hour window START-END (default: 6-18)",
    )
    parser.add_argument(
        "--fill-layer",
        action="store_true",
        default=False,
        help="Auto-fill Layer column (default: False, leaves Layer blank)",
    )
    parser.add_argument(
        "--allow-partial",
        action="store_true",
        default=False,
        help="Fill only casts present in both CR metadata and CTD profiles, leaving missing casts blank",
    )
    parser.add_argument(
        "--export-bottle-points",
        default=None,
        help="Optional CSV path to export X_Coord,Depth bottle points for plot_ctd_section.py",
    )
    parser.add_argument(
        "--bottle-points-casts",
        default=None,
        help="Optional comma-separated cast IDs to include in --export-bottle-points",
    )
    parser.add_argument(
        "--bottle-points-axis",
        choices=["lon", "lat"],
        default="lon",
        help="Coordinate axis for --export-bottle-points X_Coord (default: lon)",
    )
    args = parser.parse_args()

    bp_casts = (
        [c.strip() for c in args.bottle_points_casts.split(",") if c.strip()]
        if args.bottle_points_casts
        else None
    )
    summary = fill_bottle_workbook(
        template_path=Path(args.template),
        cr_csv=Path(args.cr_csv),
        profiles_csv=Path(args.profiles_csv),
        output_path=Path(args.output),
        time_field=args.time_field,
        tz_offset=args.tz_offset,
        mld_method=args.mld_method,
        par1_mode=args.par1_mode,
        day_hours=args.day_hours,
        fill_layer=args.fill_layer,
        allow_partial=args.allow_partial,
        export_bottle_points=Path(args.export_bottle_points) if args.export_bottle_points else None,
        bottle_points_casts=bp_casts,
        bottle_points_axis=args.bottle_points_axis,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
