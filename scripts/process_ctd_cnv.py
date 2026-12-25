#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
process_ctd_cnv.py
負責：
1. (--inspect 模式) 掃描資料夾中的 .cnv / .hex / .XMLCON 檔案，列出可用感測器參數與 Sea-Bird CLI 狀態。
2. (--config 模式) 依 sbe_processing_mode (standard_sbe / datcnv_only) 轉換 .hex + .XMLCON 或讀取 .cnv，
   執行 Wave 1 資料品質防護（bad_flag 排除、binavg 偵測、TEOS-10/UNESCO 壓力轉深度、下放段擷取、
   1m 分層與單站缺參數保護），並輸出 DIVAnd 所需之 CSV/JSON 網格與觀測資料檔。
"""

from __future__ import annotations

import argparse
import csv
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

SBE_SOFTWARE_PAGE = "https://www.seabird.com/software#software-listing"

SBE_CHAIN_SPECS = [
    {"step": "DatCnv",   "exe": "DatCnvW.exe",   "psa": "DatCnv.psa",   "suffix": "_C"},
    {"step": "Filter",   "exe": "FilterW.exe",   "psa": "Filter.psa",   "suffix": "_F"},
    {"step": "AlignCTD", "exe": "AlignCTDW.exe", "psa": "AlignCTD.psa", "suffix": "_A"},
    {"step": "CellTM",   "exe": "CellTMW.exe",   "psa": "CellTM.psa",   "suffix": "_T"},
    {"step": "LoopEdit", "exe": "LoopEditW.exe", "psa": "LoopEdit.psa", "suffix": "_L"},
    {"step": "Derive",   "exe": "DeriveW.exe",   "psa": "Derive.psa",   "suffix": "_D"},
    {"step": "BinAvg",   "exe": "BinAvgW.exe",   "psa": "BinAvg.psa",   "suffix": "_B"},
]


def _atomic_write_text(path: Path, text: str) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(text, encoding="utf-8")
    os.replace(tmp_path, path)


def _atomic_write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp_path, path)


def haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r_earth = 6371.0
    to_rad = math.pi / 180.0
    dlon = (lon2 - lon1) * to_rad
    dlat = (lat2 - lat1) * to_rad
    a = math.sin(dlat / 2.0) ** 2 + math.cos(lat1 * to_rad) * math.cos(lat2 * to_rad) * math.sin(dlon / 2.0) ** 2
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return r_earth * c


def cast_id_aliases(cast_id: str) -> list[str]:
    cid = str(cast_id).strip()
    aliases = [cid]
    if "-" in cid:
        stn, cst = cid.split("-", 1)
        aliases.append(f"{stn}d{cst}")
        if stn.isdigit():
            stn_unpad = str(int(stn))
            stn_pad = f"{int(stn):02d}"
            aliases.extend([
                f"{stn_unpad}-{cst}",
                f"{stn_unpad}d{cst}",
                f"{stn_pad}-{cst}",
                f"{stn_pad}d{cst}",
            ])
    seen: list[str] = []
    for a in aliases:
        low = a.lower()
        if low not in seen:
            seen.append(low)
    return seen


def find_sbe_exe(exe_name: str, sbe_cli_dir: str | None = None) -> str | None:
    if sbe_cli_dir and str(sbe_cli_dir).strip() and not str(sbe_cli_dir).startswith("<"):
        cand = Path(sbe_cli_dir) / exe_name
        return str(cand.resolve()) if cand.is_file() else None

    env_dir = os.environ.get("SEABIRD_DIR", "").strip()
    candidates = [
        Path(env_dir) / exe_name if env_dir else None,
        Path("C:/Program Files (x86)/Sea-Bird/SBEDataProcessing-Win32") / exe_name,
        Path("C:/Program Files/Sea-Bird/SBEDataProcessing-Win32") / exe_name,
    ]
    for cand in candidates:
        if cand is not None and cand.is_file():
            return str(cand.resolve())
    return None


def _poll_win32_error_dialogs(target_pid: int) -> list[tuple[str, list[str]]]:
    """Poll visible #32770 error dialogs belonging to target_pid on Windows."""
    if os.name != "nt":
        return []
    user32 = ctypes.windll.user32
    EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    dialogs: list[tuple[str, list[str]]] = []

    def enum_win(hwnd: int, _lparam: int) -> bool:
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == target_pid and user32.IsWindowVisible(hwnd):
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            if cls_buf.value == "#32770":
                title_buf = ctypes.create_unicode_buffer(512)
                user32.GetWindowTextW(hwnd, title_buf, 512)
                texts: list[str] = []

                def enum_child(chwnd: int, _clparam: int) -> bool:
                    cbuf = ctypes.create_unicode_buffer(1024)
                    user32.GetWindowTextW(chwnd, cbuf, 1024)
                    txt = cbuf.value.strip()
                    if txt:
                        texts.append(txt)
                    return True

                user32.EnumChildWindows(hwnd, EnumWindowsProc(enum_child), 0)
                if not any(lbl in texts for lbl in ("File Setup", "Start Process", "Stop Process")):
                    dialogs.append((title_buf.value.strip(), texts))
        return True

    user32.EnumWindows(EnumWindowsProc(enum_win), 0)
    return dialogs


def run_sbe_subprocess(
    cmd_args: list[str],
    *,
    timeout: float = 60.0,
    poll_interval: float = 0.1,
    step_label: str = "SBE CLI",
) -> int:
    """Execute a Sea-Bird *W.exe module with timeout and Win32 modal error dialog capture."""
    proc = subprocess.Popen(cmd_args)
    deadline = time.monotonic() + timeout
    while True:
        rc = proc.poll()
        if rc is not None:
            if rc != 0:
                raise RuntimeError(f"{step_label} 執行失敗 (exit={rc}): {' '.join(cmd_args)}")
            return rc

        dialogs = _poll_win32_error_dialogs(proc.pid)
        if dialogs:
            title, texts = dialogs[0]
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
            msg_body = " | ".join(t for t in texts if t not in ("確定", "OK"))
            raise RuntimeError(f"{step_label} 彈出錯誤視窗 [{title}]: {msg_body}")

        if time.monotonic() >= deadline:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
            raise RuntimeError(f"{step_label} 執行逾時 ({timeout:.0f}s): {' '.join(cmd_args)}")

        time.sleep(poll_interval)


def build_sbe_cli_args(
    exe_path: str,
    psa_path: str,
    xmlcon_path: str,
    input_path: str,
    out_dir: str,
    out_filename: str,
) -> list[str]:
    """Build SBE CLI argument list without colons after switch letters."""
    return [
        str(Path(exe_path)),
        f"/p{Path(psa_path)}",
        f"/c{Path(xmlcon_path)}",
        f"/i{Path(input_path)}",
        f"/o{Path(out_dir)}",
        f"/f{out_filename}",
        "/s",
    ]


def parse_xmlcon_sensors(xmlcon_path: str | Path, *, raw_only: bool = False) -> list[dict[str, Any]]:
    """Parse Sea-Bird .XMLCON sensor configuration."""
    txt = Path(xmlcon_path).read_text(encoding="utf-8", errors="replace")
    sensors: list[dict[str, Any]] = []

    def add_s(oce_name: str, sbe_code: str, desc: str, calc_id: int, unit_id: int, extra_xml: str = "") -> None:
        sensors.append({
            "oce_name": oce_name,
            "sbe_code": sbe_code,
            "description": desc,
            "calc_id": calc_id,
            "unit_id": unit_id,
            "extra_xml": extra_xml,
        })

    if "<PressureSensor" in txt:
        add_s("pressure", "prDM", "Pressure, Digiquartz [db]", 65, 3)
        if not raw_only:
            add_s("depth", "depSM", "Depth [salt water, m]", 17, 31, '<Latitude value="25.000000" />')
    if "<TemperatureSensor" in txt:
        add_s("temperature", "t090C", "Temperature [ITS-90, deg C]", 81, 6)
    if "<ConductivitySensor" in txt:
        add_s("conductivity", "c0S/m", "Conductivity [S/m]", 12, 58)
        if not raw_only:
            add_s("salinity", "sal00", "Salinity, Practical [PSU]", 70, 49)
            add_s("sigmaTheta", "sigma-theta", "Density [sigma-theta, kg/m^3]", 15, 53)
    if "<OxygenSensor" in txt:
        if raw_only:
            add_s("oxygenVoltage", "sbeox0V", "Oxygen raw, SBE 43 [V]", 57, 63)
        else:
            ox_extra = '<WindowSize value="2.000000" /><ApplyHysteresisCorrection value="1" /><ApplyTauCorrection value="1" />'
            add_s("oxygen", "sbeox0Mg/L", "Oxygen, SBE 43 [mg/l]", 55, 37, ox_extra)
    if "<FluoroWetlabECO_AFL_FL_Sensor" in txt:
        add_s("fluorescence", "flECO-AFL", "Fluorescence, WET Labs ECO-AFL/FL [mg/m^3]", 93, 38)
    if "<FluoroChelseaAqua3Sensor" in txt:
        add_s("fluorescence", "flC", "Fluorescence, Chelsea Aqua 3 Chl Con [ug/l]", 24, 60)
    if "<PARLog_SatlanticSensor" in txt:
        add_s("par", "par/sat/log", "PAR/Logarithmic, Satlantic [umol photons/m^2/sec]", 201, -1, '<PAR_Units value="0" />')
    if "<WET_LabsCStar" in txt:
        add_s("beamTransmission", "CStarTr0", "Beam Transmission, WET Labs C-Star [%]", 179, 46)
    if "<TransChelseaSeatechWetlabCStarSensor" in txt:
        add_s("beamTransmission", "xmiss", "Beam Transmission, Chelsea/Seatech [%]", 5, 46)
    return sensors


def _build_calc_array_xml(calc_items: list[dict[str, Any]]) -> list[str]:
    lines = [f'  <CalcArray Size="{len(calc_items)}" >']
    for i, it in enumerate(calc_items):
        lines.append(f'    <CalcArrayItem index="{i}" CalcID="{it["calc_id"]}" >')
        lines.append(f'      <Calc UnitID="{it["unit_id"]}" Ordinal="0" >')
        lines.append(f'        <FullName value="{it["description"]}" />')
        if it.get("extra_xml"):
            lines.append(f'        {it["extra_xml"]}')
        lines.append("      </Calc>")
        lines.append("    </CalcArrayItem>")
    lines.append("  </CalcArray>")
    return lines


def generate_datcnv_psa(
    xmlcon_path: str | Path,
    psa_out_path: str | Path,
    in_dir: str | Path,
    out_dir: str | Path,
    *,
    name_append: str = "_C",
    raw_only: bool = True,
    lat_val: float = 25.0,
) -> Path:
    sensors = parse_xmlcon_sensors(xmlcon_path, raw_only=raw_only)
    calc_items = [
        {"calc_id": 39, "unit_id": 4, "description": "Latitude [deg]", "extra_xml": ""},
        {"calc_id": 40, "unit_id": 4, "description": "Longitude [deg]", "extra_xml": ""},
        {"calc_id": 84, "unit_id": 52, "description": "Time, Elapsed [seconds]", "extra_xml": ""},
        *sensors,
    ]
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<Data_Conversion >",
        '  <Version value="7.26.8" />',
        '  <ServerName value="Data Conversion" />',
        f'  <InstrumentPath value="{Path(xmlcon_path)}" />',
        '  <InstrumentMatch value="0" />',
        f'  <InputDir value="{Path(in_dir)}" />',
        '  <InputFileArray size="0" GrowBy="-1" />',
        f'  <OutputDir value="{Path(out_dir)}" />',
        f'  <NameAppend value="{name_append}" />',
        '  <OutputFile value="" />',
        '  <LastProcessed value="0" />',
        '  <ProcessScansToEnd value="1" />',
        '  <ScansToSkip value="0" />',
        '  <ScansToProcess value="1" />',
        '  <MergeHeaderFile value="0" />',
        '  <OutputFormat value="0" high="1" low="0" initialValue="0" />',
        '  <FromCast value="0" high="1" low="0" initialValue="0" />',
        '  <CreateFile value="0" high="2" low="0" initialValue="0" />',
        '  <ScanRangeSource value="3" high="3" low="0" initialValue="3" />',
        '  <ScanRangeOffset value="0.000000" />',
        '  <ScanRangeDuration value="2.000000" />',
        '  <StartTimeOption value="0" />',
        '  <PromptForNoteAndOrStartTime value="0" />',
        *_build_calc_array_xml(calc_items),
        "  <MiscellaneousDataForCalculations >",
        f'    <Latitude value="{lat_val:.6f}" />',
        '    <Longitude value="122.000000" />',
        "    <DescentRateAndAcceleration >",
        '      <WindowSize value="2.000000" />',
        "    </DescentRateAndAcceleration>",
        "    <Oxygen >",
        '      <WindowSize value="2.000000" />',
        '      <ApplyHysteresisCorrection value="1" />',
        '      <ApplyTauCorrection value="1" />',
        "    </Oxygen>",
        "  </MiscellaneousDataForCalculations>",
        "</Data_Conversion>",
    ]
    out_p = Path(psa_out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_p


def _psa_has_nonzero_alignctd_advance(psa_path: str | Path) -> bool:
    """Return True if an AlignCTD .psa contains any non-zero advance value."""
    txt = Path(psa_path).read_text(encoding="utf-8", errors="replace")
    vals = re.findall(r'<ValArrayItem\b[^>]*\bvalue="([^"]+)"', txt)
    for v in vals:
        try:
            if abs(float(v)) > 0.0:
                return True
        except ValueError:
            continue
    return False


def generate_alignctd_psa(
    xmlcon_path: str | Path,
    psa_out_path: str | Path,
    in_dir: str | Path,
    out_dir: str | Path,
    *,
    name_append: str = "_A",
) -> Path:
    sensors = parse_xmlcon_sensors(xmlcon_path, raw_only=True)
    align_items: list[tuple[dict[str, Any], float, str]] = []
    for s in sensors:
        if s["oce_name"] == "temperature":
            align_items.append((s, 0.0, "Temperature"))
        elif s["oce_name"] == "conductivity":
            align_items.append((s, 0.0, "Conductivity"))
        elif s["oce_name"] == "oxygenVoltage":
            align_items.append((s, 2.0, "Oxygen raw, SBE 43"))

    calc_items = [it[0] for it in align_items]
    val_lines = [f'  <ValArray size="{len(align_items)}" >']
    for idx, (_s, val, var_name) in enumerate(align_items):
        val_lines.append(f'    <ValArrayItem index="{idx}" value="{val:.6f}" variable_name="{var_name}" />')
    val_lines.append("  </ValArray>")

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<Align_CTD >",
        '  <Version value="7.26.8" />',
        '  <ServerName value="Align CTD" />',
        f'  <InputDir value="{Path(in_dir)}" />',
        '  <InputFileArray size="0" GrowBy="-1" />',
        f'  <OutputDir value="{Path(out_dir)}" />',
        f'  <NameAppend value="{name_append}" />',
        '  <OutputFile value="" />',
        '  <LastProcessed value="0" />',
        *_build_calc_array_xml(calc_items),
        *val_lines,
        "</Align_CTD>",
    ]
    out_p = Path(psa_out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_p


def _psa_has_nonzero_alignctd_advance(psa_path: str | Path) -> bool:
    """Return True if an AlignCTD .psa contains any non-zero advance value."""
    txt = Path(psa_path).read_text(encoding="utf-8", errors="replace")
    vals = re.findall(r'<ValArrayItem\b[^>]*\bvalue="([^"]+)"', txt)
    for v in vals:
        try:
            if abs(float(v)) > 0.0:
                return True
        except ValueError:
            continue
    return False


def generate_derive_psa(
    xmlcon_path: str | Path,
    psa_out_path: str | Path,
    in_dir: str | Path,
    out_dir: str | Path,
    *,
    name_append: str = "_D",
    lat_val: float = 25.0,
) -> Path:
    sensors = parse_xmlcon_sensors(xmlcon_path, raw_only=False)
    derive_items: list[dict[str, Any]] = []
    for s in sensors:
        if s["oce_name"] == "depth":
            item = dict(s)
            item["extra_xml"] = f'<Latitude value="{lat_val:.6f}" />'
            derive_items.append(item)
        elif s["oce_name"] in {"salinity", "sigmaTheta", "oxygen"}:
            derive_items.append(s)

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        "<Derive >",
        '  <Version value="7.26.8" />',
        '  <ServerName value="Derive" />',
        f'  <InstrumentPath value="{Path(xmlcon_path)}" />',
        '  <InstrumentMatch value="0" />',
        f'  <InputDir value="{Path(in_dir)}" />',
        '  <InputFileArray size="0" GrowBy="-1" />',
        f'  <OutputDir value="{Path(out_dir)}" />',
        f'  <NameAppend value="{name_append}" />',
        '  <OutputFile value="" />',
        '  <LastProcessed value="0" />',
        *_build_calc_array_xml(derive_items),
        "  <MiscellaneousDataForCalculations >",
        f'    <Latitude value="{lat_val:.6f}" />',
        '    <Longitude value="122.000000" />',
        "    <Oxygen >",
        '      <WindowSize value="2.000000" />',
        '      <ApplyHysteresisCorrection value="1" />',
        '      <ApplyTauCorrection value="1" />',
        "    </Oxygen>",
        "  </MiscellaneousDataForCalculations>",
        "</Derive>",
    ]
    out_p = Path(psa_out_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_p


def _psa_has_nonzero_alignctd_advance(psa_path: str | Path) -> bool:
    """Return True if an AlignCTD .psa contains any non-zero advance value."""
    txt = Path(psa_path).read_text(encoding="utf-8", errors="replace")
    vals = re.findall(r'<ValArrayItem\b[^>]*\bvalue="([^"]+)"', txt)
    for v in vals:
        try:
            if abs(float(v)) > 0.0:
                return True
        except ValueError:
            continue
    return False


def resolve_builtin_psa_dir() -> Path:
    return REPO_ROOT / "templates" / "psa"


def resolve_sbe_psa_path(psa_filename: str, sbe_psa_dir: str | None = None, builtin_psa_dir: Path | None = None) -> tuple[Path, bool]:
    """Return (psa_path, is_custom) preferring user-supplied sbe_psa_dir."""
    if sbe_psa_dir and not str(sbe_psa_dir).startswith("<"):
        cand = Path(sbe_psa_dir) / psa_filename
        if cand.is_file():
            return cand.resolve(), True
    bdir = builtin_psa_dir or resolve_builtin_psa_dir()
    cand_b = bdir / psa_filename
    if cand_b.is_file():
        return cand_b.resolve(), False
    raise FileNotFoundError(f"找不到 Sea-Bird .psa 設定檔: {psa_filename}")


def prepare_step_psa(
    template_psa: Path,
    out_psa_path: Path,
    xmlcon_path: str | Path,
    in_dir: str | Path,
    out_dir: str | Path,
    name_append: str = "",
) -> Path:
    txt = template_psa.read_text(encoding="utf-8", errors="replace")

    def replace_tag(s: str, tag: str, val: str) -> str:
        pat = re.compile(rf'(<{tag}\s+value=")[^"]*("\s*/>)')
        return pat.sub(lambda m: f"{m.group(1)}{val}{m.group(2)}", s)

    txt = replace_tag(txt, "InstrumentPath", str(Path(xmlcon_path)))
    txt = replace_tag(txt, "InputDir", str(Path(in_dir)))
    txt = replace_tag(txt, "OutputDir", str(Path(out_dir)))
    if name_append:
        txt = replace_tag(txt, "NameAppend", name_append)
    out_psa_path.parent.mkdir(parents=True, exist_ok=True)
    out_psa_path.write_text(txt, encoding="utf-8")
    return out_psa_path


def run_standard_sbe_chain(
    cast_id: str,
    hex_path: str | Path,
    xmlcon_path: str | Path,
    cnv_out_dir: str | Path,
    *,
    sbe_cli_dir: str | None = None,
    sbe_psa_dir: str | None = None,
    builtin_psa_dir: Path | None = None,
    lat_val: float = 25.0,
    timeout: float = 60.0,
) -> Path:
    exe_map: dict[str, str] = {}
    missing_exes: list[str] = []
    for spec in SBE_CHAIN_SPECS:
        exe_p = find_sbe_exe(spec["exe"], sbe_cli_dir=sbe_cli_dir)
        if exe_p is None:
            missing_exes.append(spec["exe"])
        else:
            exe_map[spec["step"]] = exe_p

    if missing_exes:
        raise RuntimeError(
            f"測站 {cast_id} 啟用 standard_sbe 7 步驟處理鏈，但系統缺少 Sea-Bird CLI 模組: "
            f"{', '.join(missing_exes)}。請安裝完整 SBE Data Processing ({SBE_SOFTWARE_PAGE}) "
            '或改用 sbe_processing_mode = "datcnv_only"。'
        )

    out_dir_p = Path(cnv_out_dir)
    out_dir_p.mkdir(parents=True, exist_ok=True)
    psa_work_dir = out_dir_p / "psa"
    psa_work_dir.mkdir(parents=True, exist_ok=True)

    current_input = Path(hex_path)
    accum_stem = cast_id
    for spec in SBE_CHAIN_SPECS:
        step = spec["step"]
        suffix = spec["suffix"]
        in_stem = current_input.stem
        accum_stem = f"{accum_stem}{suffix}"
        out_name = f"{accum_stem}.cnv"
        step_psa = psa_work_dir / f"{cast_id}_{step}.psa"

        has_custom = (
            bool(sbe_psa_dir)
            and not str(sbe_psa_dir).startswith("<")
            and (Path(str(sbe_psa_dir)) / spec["psa"]).is_file()
        )
        if has_custom:
            tmpl_psa, _ = resolve_sbe_psa_path(spec["psa"], sbe_psa_dir=sbe_psa_dir, builtin_psa_dir=builtin_psa_dir)
            prepare_step_psa(tmpl_psa, step_psa, xmlcon_path, current_input.parent, out_dir_p, name_append=suffix)
        elif step == "DatCnv":
            generate_datcnv_psa(
                xmlcon_path, step_psa, current_input.parent, out_dir_p,
                name_append=suffix, raw_only=True, lat_val=lat_val,
            )
        elif step == "AlignCTD":
            generate_alignctd_psa(xmlcon_path, step_psa, current_input.parent, out_dir_p, name_append=suffix)
            if not _psa_has_nonzero_alignctd_advance(step_psa):
                print(
                    f"[Sea-Bird 7-Step {step}] {current_input.name} -> (skipped: all advance values are 0.0 s; passing Filter output directly to CellTM)",
                    flush=True,
                )
                accum_stem = accum_stem[: -len(suffix)] if suffix else accum_stem
                continue
        elif step == "Derive":
            generate_derive_psa(
                xmlcon_path, step_psa, current_input.parent, out_dir_p,
                name_append=suffix, lat_val=lat_val,
            )
        else:
            tmpl_psa, _ = resolve_sbe_psa_path(spec["psa"], sbe_psa_dir=None, builtin_psa_dir=builtin_psa_dir)
            prepare_step_psa(tmpl_psa, step_psa, xmlcon_path, current_input.parent, out_dir_p, name_append=suffix)

        cmd_args = build_sbe_cli_args(exe_map[step], str(step_psa), str(xmlcon_path), str(current_input), str(out_dir_p), out_name)
        print(f"[Sea-Bird 7-Step {step}] {current_input.name} -> {out_name}", flush=True)
        run_sbe_subprocess(cmd_args, timeout=timeout, step_label=f"Sea-Bird {step} ({cast_id})")

        out_cnv = out_dir_p / out_name
        if not out_cnv.is_file():
            for cand_name in (f"{in_stem}{suffix}.cnv", f"{in_stem}.cnv"):
                cand = out_dir_p / cand_name
                if cand.is_file():
                    os.replace(cand, out_cnv)
                    break
        if not out_cnv.is_file():
            raise RuntimeError(f"Sea-Bird {step} 執行完成但未產生預期檔案 (cast={cast_id}): {out_cnv}")
        current_input = out_cnv.resolve()

    return current_input


def _decode_cnv_bytes(cnv_path: Path) -> tuple[list[str], list[str]]:
    """Byte-safe Sea-Bird .cnv reader: avoids Latin-1 header truncation on Windows."""
    raw = cnv_path.read_bytes()
    if not raw:
        raise ValueError(f"CNV file is empty or unreadable: {cnv_path}")
    idx = raw.find(b"*END*")
    if idx < 0:
        raise ValueError(f"CNV file missing *END* marker: {cnv_path}")
    hdr_bytes = raw[:idx]
    body_bytes = raw[idx:]
    hdr_txt = hdr_bytes.decode("latin-1", errors="replace")
    body_txt = body_bytes.decode("latin-1", errors="replace")
    hdr_lines = hdr_txt.splitlines()
    body_lines = [ln for ln in body_txt.splitlines() if ln.strip() and not ln.strip().startswith("*END*")]
    return hdr_lines, body_lines


def parse_cnv_header_metadata(hdr_lines: list[str]) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "binavg_bintype": None,
        "binavg_binsize": None,
        "bad_flag": None,
        "nvalues": None,
        "latitude": None,
        "longitude": None,
        "col_names": [],
    }
    name_map: dict[int, str] = {}
    for ln in hdr_lines:
        s = ln.strip()
        m_nval = re.match(r"^#\s*nvalues\s*=\s*(\d+)", s, re.IGNORECASE)
        if m_nval:
            meta["nvalues"] = int(m_nval.group(1))
            continue
        m_btype = re.match(r"^#\s*binavg_bintype\s*=\s*(.+)$", s, re.IGNORECASE)
        if m_btype:
            meta["binavg_bintype"] = m_btype.group(1).strip().lower()
            continue
        m_bsize = re.match(r"^#\s*binavg_binsize\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", s, re.IGNORECASE)
        if m_bsize:
            meta["binavg_binsize"] = float(m_bsize.group(1))
            continue
        m_bflag = re.match(r"^#\s*bad_flag\s*=\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", s, re.IGNORECASE)
        if m_bflag:
            meta["bad_flag"] = float(m_bflag.group(1))
            continue
        m_name = re.match(r"^#\s*name\s+(\d+)\s*=\s*([^:]+):", s, re.IGNORECASE)
        if m_name:
            name_map[int(m_name.group(1))] = m_name.group(2).strip()
            continue
        m_lat = re.match(r"^\*\s*NMEA\s+Latitude\s*=\s*(\d+)\s+([\d.]+)\s*([NS])", s, re.IGNORECASE)
        if m_lat:
            val = int(m_lat.group(1)) + float(m_lat.group(2)) / 60.0
            meta["latitude"] = -val if m_lat.group(3).upper() == "S" else val
            continue
        m_lon = re.match(r"^\*\s*NMEA\s+Longitude\s*=\s*(\d+)\s+([\d.]+)\s*([EW])", s, re.IGNORECASE)
        if m_lon:
            val = int(m_lon.group(1)) + float(m_lon.group(2)) / 60.0
            meta["longitude"] = -val if m_lon.group(3).upper() == "W" else val
            continue

    if name_map:
        meta["col_names"] = [name_map[i] for i in sorted(name_map)]
    return meta


def parse_cnv_file(cnv_path: str | Path) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    p = Path(cnv_path)
    hdr_lines, body_lines = _decode_cnv_bytes(p)
    meta = parse_cnv_header_metadata(hdr_lines)
    if meta["nvalues"] is not None and meta["nvalues"] <= 0:
        raise ValueError(f"CNV file has nvalues <= 0 ({meta['nvalues']}): {p}")
    col_names: list[str] = meta["col_names"]
    if not col_names:
        raise ValueError(f"CNV file missing # name column definitions: {p}")
    if not body_lines:
        raise ValueError(f"Parsed CTD object has 0 scans (nvalues == 0): {p}")

    rows: list[list[float]] = []
    for ln in body_lines:
        toks = ln.split()
        if len(toks) < len(col_names):
            continue
        rows.append([float(toks[i]) for i in range(len(col_names))])

    if not rows:
        raise ValueError(f"Parsed CTD object has 0 scans (nvalues == 0): {p}")

    mat = np.array(rows, dtype=float)
    data = {col: mat[:, idx] for idx, col in enumerate(col_names)}
    return meta, data


def filter_bad_flag_values(vals: np.ndarray, bad_flag: float | None) -> tuple[np.ndarray, int]:
    arr = np.asarray(vals, dtype=float).copy()
    if bad_flag is None or not math.isfinite(bad_flag):
        return arr, 0
    tol = max(1e-35, abs(bad_flag) * 1e-6)
    is_bad = np.isfinite(arr) & ((arr == bad_flag) | (np.abs(arr - bad_flag) <= tol))
    count = int(np.sum(is_bad))
    if count > 0:
        arr[is_bad] = np.nan
    return arr, count


GROSS_PHYSICAL_BOUNDS: dict[str, tuple[float, float]] = {
    "temperature": (-2.5, 40.0),
    "salinity": (0.0, 45.0),
    "sigmaTheta": (-5.0, 45.0),
    "oxygen": (0.0, 25.0),
    "beamTransmission": (0.0, 100.0),
    "fluorescence": (0.0, 100.0),
    "par": (0.0, 5000.0),
}


def filter_gross_physical_bounds(
    vals: np.ndarray,
    param_name: str,
    bounds: dict[str, tuple[float, float]] | None = None,
) -> tuple[np.ndarray, int, tuple[float, float] | None]:
    """Replace values outside physical oceanic bounds with NaN."""
    tbl = GROSS_PHYSICAL_BOUNDS if bounds is None else bounds
    key_map = {k.lower(): k for k in tbl}
    canon = key_map.get(param_name.lower())
    arr = np.asarray(vals, dtype=float).copy()
    if canon is None:
        return arr, 0, None
    lo, hi = tbl[canon]
    is_oob = np.isfinite(arr) & ((arr < lo) | (arr > hi))
    count = int(np.sum(is_oob))
    if count > 0:
        arr[is_oob] = np.nan
    return arr, count, (lo, hi)


def determine_binning_plan(hdr_meta: dict[str, Any]) -> dict[str, Any]:
    btype = hdr_meta.get("binavg_bintype")
    bsize = hdr_meta.get("binavg_binsize")
    has_type = isinstance(btype, str) and bool(btype.strip())
    has_size = bsize is not None and math.isfinite(float(bsize))
    if has_type and "meter" in btype.lower() and has_size and abs(float(bsize) - 1.0) < 1e-6:
        return {
            "skip_decimate": True,
            "status": "skipped_already_1m",
            "method": "cnv_header_binavg_1m",
            "reason": f"CNV 檔頭已含 binavg_bintype={btype}, binavg_binsize={bsize:g}",
        }
    if has_type and ("decibar" in btype.lower() or "dbar" in btype.lower()) and has_size and abs(float(bsize) - 1.0) < 1e-6:
        return {
            "skip_decimate": False,
            "status": "decimated_from_1dbar",
            "method": "1m_depth_bin",
            "reason": f"CNV 檔頭為 1 dbar 壓力分層 (binavg_bintype={btype}, binavg_binsize={bsize:g})，不可直接等同 1 m，仍執行 1m 分層",
        }
    return {
        "skip_decimate": False,
        "status": "decimated_1m",
        "method": "1m_depth_bin",
        "reason": "CNV 檔頭未顯示 1 m 深度分層，執行 1m 分層",
    }


def pressure_to_depth_m(pressure: np.ndarray, lat_val: float) -> np.ndarray:
    """Convert sea pressure (dbar) to positive-downward depth (m) using gsw if available, else UNESCO 1983."""
    p = np.asarray(pressure, dtype=float)
    try:
        import gsw  # type: ignore

        return np.asarray(-gsw.z_from_p(p, float(lat_val)), dtype=float)
    except ImportError:
        pass

    # UNESCO (1983) / Saunders & Fofonoff (1976) exact pressure-to-depth formula
    lat_rad = math.radians(float(lat_val))
    sin_lat = math.sin(lat_rad)
    x = sin_lat * sin_lat
    g = 9.780318 * (1.0 + (5.2788e-3 + 2.36e-5 * x) * x) + 1.092e-6 * p
    numer = (((-1.82e-15 * p + 2.279e-10) * p - 2.2512e-5) * p + 9.72659) * p
    return numer / g


def _match_col_name(col_names: list[str], candidates: list[str]) -> str | None:
    low_map = {c.lower(): c for c in col_names}
    for cand in candidates:
        if cand.lower() in low_map:
            return low_map[cand.lower()]
    for c in col_names:
        cl = c.lower()
        for cand in candidates:
            if cl.startswith(cand.lower()):
                return c
    return None


def resolve_depth_vec(
    data_slot: dict[str, np.ndarray],
    lat_val: float | None,
    cast_id: str,
    cnv_path: str | Path,
) -> np.ndarray:
    cols = list(data_slot.keys())
    depth_col = _match_col_name(cols, ["depth", "depSM", "depFM"])
    if depth_col is not None:
        return np.asarray(data_slot[depth_col], dtype=float)

    press_col = _match_col_name(cols, ["pressure", "prDM", "prdM", "pr"])
    if press_col is None:
        raise ValueError(f"Cast {cast_id} ({Path(cnv_path).name}) 缺少 depth 與 pressure 欄位，無法建立深度剖面。")

    if lat_val is None or not math.isfinite(float(lat_val)) or float(lat_val) < -90.0 or float(lat_val) > 90.0:
        raise ValueError(
            f"Cast {cast_id} ({Path(cnv_path).name}) 缺少 depth 欄且無有效緯度 (lat_val={lat_val})，"
            "無法以 TEOS-10/UNESCO 換算壓力為深度。"
        )
    return pressure_to_depth_m(data_slot[press_col], float(lat_val))


def trim_downcast(data_slot: dict[str, np.ndarray], cast_id: str, cnv_path: str | Path) -> dict[str, np.ndarray]:
    """Extract downcast scans (up to maximum pressure/depth). Fail fast on empty/invalid profile."""
    cols = list(data_slot.keys())
    ref_col = _match_col_name(cols, ["pressure", "prDM", "prdM", "pr", "depth", "depSM"])
    if ref_col is None:
        raise ValueError(f"下放段擷取失敗 (缺少壓力/深度欄) - Station_Cast={cast_id}, file={Path(cnv_path).name}")

    ref = np.asarray(data_slot[ref_col], dtype=float)
    finite_idx = np.where(np.isfinite(ref))[0]
    if len(finite_idx) == 0:
        raise ValueError(f"下放段擷取結果為空 (0 finite scans) - Station_Cast={cast_id}, file={Path(cnv_path).name}")

    max_pos = int(finite_idx[int(np.argmax(ref[finite_idx]))])
    trimmed = {k: np.asarray(v, dtype=float)[: max_pos + 1] for k, v in data_slot.items()}
    if len(trimmed[ref_col]) == 0:
        raise ValueError(f"下放段擷取結果為空 (0 scans) - Station_Cast={cast_id}, file={Path(cnv_path).name}")
    return trimmed


def _cnv_has_required_params(cnv_path: Path, selected_params: list[str] | None = None) -> bool:
    try:
        hdr_lines, _ = _decode_cnv_bytes(cnv_path)
    except Exception:
        return False
    meta = parse_cnv_header_metadata(hdr_lines)
    if meta["nvalues"] is not None and meta["nvalues"] <= 0:
        return False
    if not selected_params:
        return True
    codes = [c.lower() for c in meta["col_names"]]
    if not codes:
        return False
    patterns = {
        "temperature": r"^(t0|t1|tv290|temp)",
        "salinity": r"^sal",
        "fluorescence": r"^fl",
        "oxygen": r"^(sbeox|ox)",
        "par": r"^par",
        "beamtransmission": r"^(xmiss|cstartr|bat)",
        "sigmatheta": r"^sigma",
        "sigmat": r"^sigma",
        "conductivity": r"^(c0|c1|cond)",
        "depth": r"^dep",
        "pressure": r"^pr",
    }
    for p in selected_params:
        pl = p.lower()
        if pl == "sigmatheta":
            has_sigma = any(re.search(r"^sigma", c) for c in codes)
            has_ts = any(re.search(patterns["temperature"], c) for c in codes) and any(
                re.search(patterns["salinity"], c) for c in codes
            )
            if not (has_sigma or has_ts):
                return False
            continue
        pat = patterns.get(pl)
        if pat:
            if not any(re.search(pat, c) for c in codes):
                return False
        else:
            if not any(c == pl or c.startswith(f"{pl}/") for c in codes):
                return False
    return True


def resolve_or_convert_cnv(
    cast_id: str,
    ctd_dir: str | Path,
    out_dir: str | Path,
    *,
    sbe_cli_dir: str | None = None,
    force_hex: bool = False,
    selected_params: list[str] | None = None,
    sbe_processing_mode: str = "standard_sbe",
    sbe_psa_dir: str | None = None,
    lat_val: float = 25.0,
) -> Path:
    ctd_root = Path(ctd_dir)
    all_files = [p for p in ctd_root.rglob("*") if p.is_file()]
    by_lower = {p.name.lower(): p for p in all_files}
    aliases = cast_id_aliases(cast_id)

    if not force_hex:
        suffixes = ["_c_f_a_t_l_d_b.cnv", "_c_f_a.cnv", "_c_f.cnv", "_c.cnv", ".cnv"]
        for al in aliases:
            for suf in suffixes:
                cand = by_lower.get(f"{al}{suf}")
                if cand is not None:
                    if _cnv_has_required_params(cand, selected_params):
                        return cand.resolve()
                    print(f"[CNV] 現有檔案 {cand.name} 缺少必要參數或資料列為 0，改由 .hex + .XMLCON 轉檔。", flush=True)

    hex_match: Path | None = None
    for al in aliases:
        cand = by_lower.get(f"{al}.hex")
        if cand is not None:
            hex_match = cand
            break

    xml_match: Path | None = None
    if hex_match is not None:
        same_dir_xml = hex_match.parent / f"{hex_match.stem}.xmlcon"
        for p in hex_match.parent.iterdir():
            if p.is_file() and p.name.lower() == same_dir_xml.name.lower():
                xml_match = p
                break
    if xml_match is None:
        for al in aliases:
            cand = by_lower.get(f"{al}.xmlcon")
            if cand is not None:
                xml_match = cand
                break

    if hex_match is None or xml_match is None:
        raise FileNotFoundError(f"找不到測站 {cast_id} 的完整 .cnv 檔案，亦缺少對應的 .hex 或 .XMLCON 原始檔！")

    cnv_out_dir = Path(out_dir) / "cnv"
    cnv_out_dir.mkdir(parents=True, exist_ok=True)

    if sbe_processing_mode == "standard_sbe":
        return run_standard_sbe_chain(
            cast_id,
            hex_match,
            xml_match,
            cnv_out_dir,
            sbe_cli_dir=sbe_cli_dir,
            sbe_psa_dir=sbe_psa_dir,
            lat_val=lat_val,
        )

    datcnv_exe = find_sbe_exe("DatCnvW.exe", sbe_cli_dir=sbe_cli_dir)
    if datcnv_exe is None:
        raise RuntimeError(
            f"測站 {cast_id} 僅有 .hex 檔但系統找不到 Sea-Bird CLI (DatCnvW.exe)。請先指引使用者前往 {SBE_SOFTWARE_PAGE} 下載 SBE Data Processing。"
        )
    psa_path = cnv_out_dir / f"{cast_id}_DatCnv.psa"
    generate_datcnv_psa(xml_match, psa_path, hex_match.parent, cnv_out_dir, name_append="_c", raw_only=False, lat_val=lat_val)
    out_name = f"{cast_id}_c.cnv"
    cmd_args = build_sbe_cli_args(datcnv_exe, str(psa_path), str(xml_match), str(hex_match), str(cnv_out_dir), out_name)
    print(f"[Sea-Bird CLI datcnv_only] 轉換 {hex_match.name} -> {out_name}", flush=True)
    run_sbe_subprocess(cmd_args, step_label=f"Sea-Bird DatCnv ({cast_id})")

    out_cnv = cnv_out_dir / out_name
    if not out_cnv.is_file():
        for cand_name in (f"{hex_match.stem}_c.cnv", f"{hex_match.stem}.cnv"):
            cand = cnv_out_dir / cand_name
            if cand.is_file():
                os.replace(cand, out_cnv)
                break
    if not out_cnv.is_file():
        raise RuntimeError(f"Sea-Bird CLI 轉換失敗，未產生檔案: {out_cnv}")
    return out_cnv.resolve()


def _match_param_column(data_slot: dict[str, np.ndarray], param: str) -> str | None:
    cols = list(data_slot.keys())
    p_low = param.lower()
    aliases: dict[str, list[str]] = {
        "temperature": ["temperature", "t090C", "t190C", "tv290C", "t068", "temp"],
        "salinity": ["salinity", "sal00", "sal11"],
        "oxygen": ["oxygen", "sbeox0Mg/L", "sbeox0ML/L", "sbeox0Mm/Kg", "ox"],
        "fluorescence": ["fluorescence", "flECO-AFL", "flC", "flSP"],
        "par": ["par", "par/sat/log"],
        "beamtransmission": ["beamTransmission", "CStarTr0", "xmiss", "bat"],
        "sigmatheta": ["sigmaTheta", "sigma-theta", "sigmat", "sigma0", "sigma-t00", "sigma-"],
        "conductivity": ["conductivity", "c0S/m", "c1S/m"],
    }
    if p_low in aliases:
        matched = _match_col_name(cols, aliases[p_low])
        if matched is not None:
            return matched
    return _match_col_name(cols, [param])


def _snap_tight_bounds(v_min: float, v_max: float, step: float, lower_bound: float = -math.inf, upper_bound: float = math.inf) -> tuple[float, float]:
    step = float(step) if math.isfinite(step) and step > 0 else 1.0
    lo = math.floor(v_min / step + 1e-9) * step
    hi = math.ceil(v_max / step - 1e-9) * step
    lo = max(lower_bound, lo)
    hi = min(upper_bound, hi)
    if hi <= lo:
        hi = lo + step
    return round(lo, 6), round(hi, 6)


NICE_STEPS = [0.05, 0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0, 250.0, 500.0]


def compute_recommended_bm(
    param: str,
    v_min: float,
    v_max: float,
    values: list[float] | np.ndarray | None = None,
) -> list[float]:
    """Compute statistical SD + robust-quantile color bounds & contour intervals [zmax, zmin, major, minor]."""
    p_low = param.lower()
    if values is not None:
        arr = np.asarray(values, dtype=float)
        arr = arr[np.isfinite(arr)]
    else:
        arr = np.empty(0, dtype=float)
    if arr.size == 0:
        arr = np.array([float(v_min), float(v_max)], dtype=float)

    vmin = float(np.min(arr))
    vmax = float(np.max(arr))
    p02 = float(np.percentile(arr, 2.0))
    p98 = float(np.percentile(arr, 98.0))
    sd = float(np.std(arr))
    core_span = max(p98 - p02, 1e-6)

    is_surface_skewed = ("par" in p_low) or ("fl" in p_low)
    if is_surface_skewed:
        lo = max(0.0, vmin)
        hi = vmax
    else:
        lo = p02 if (p02 - vmin) > 0.35 * core_span else vmin
        hi = p98 if (vmax - p98) > 0.35 * core_span else vmax

    is_beam = any(k in p_low for k in ("trans", "beam", "xmiss"))
    has_zero_floor = is_surface_skewed or ("oxy" in p_low) or is_beam
    if has_zero_floor:
        lo = max(0.0, lo)
    if is_beam:
        hi = min(100.0, hi)

    span = max(hi - lo, 1e-6)
    raw_step = max(span / 10.0, min(sd * 0.45, span / 5.0))
    step = NICE_STEPS[-1]
    for n in NICE_STEPS:
        if n >= raw_step * 0.85:
            step = n
            break

    zmin = math.floor(lo / step + 1e-9) * step
    zmax = math.ceil(hi / step - 1e-9) * step
    if has_zero_floor:
        zmin = max(0.0, zmin)
    if is_beam:
        zmax = min(100.0, zmax)
    if zmax <= zmin:
        zmax = zmin + step
        if is_beam and zmax > 100.0:
            zmax = 100.0
            zmin = max(0.0, zmax - step)

    return [round(zmax, 4), round(zmin, 4), step, round(step / 5.0, 6)]


def build_bottom_polygon(
    station_meta: list[dict[str, Any]],
    x_axis_type: str,
    section_mode: str,
    max_plot_depth: float,
    bathy_tif: str | None = None,
    spar: float = 0.5,
) -> tuple[np.ndarray, np.ndarray]:
    """Build calibrated seafloor profile (x_vec, depth_smooth) for DIVAnd mask."""
    st_sorted = sorted(station_meta, key=lambda r: float(r["X_Coord"]))

    if section_mode == "spatial" and bathy_tif and Path(bathy_tif).is_file() and len(st_sorted) >= 2:
        try:
            from download_bathymetry import extract_bathy_at_points
            from scipy.interpolate import UnivariateSpline, interp1d

            st_lons = np.array([float(r["Longitude"]) for r in st_sorted], dtype=float)
            st_lats = np.array([float(r["Latitude"]) for r in st_sorted], dtype=float)
            st_x = np.array([float(r["X_Coord"]) for r in st_sorted], dtype=float)
            st_cr_depth = np.array([float(r["Bottom_Depth"]) for r in st_sorted], dtype=float)

            # Sample 400 points regularly along station polyline without over-smoothing
            seg_d = np.hypot(np.diff(st_lons), np.diff(st_lats))
            cum = np.concatenate([[0.0], np.cumsum(seg_d)])
            if cum[-1] > 0:
                s_grid = np.linspace(0.0, cum[-1], 400)
                pts_lon = np.interp(s_grid, cum, st_lons)
                pts_lat = np.interp(s_grid, cum, st_lats)
                z_vals = extract_bathy_at_points(bathy_tif, pts_lon, pts_lat)
                depth_vec = np.abs(z_vals)

                if np.all(np.isfinite(depth_vec)):
                    if x_axis_type == "lat":
                        x_vec = pts_lat
                    elif x_axis_type == "dist":
                        d0 = haversine_km(st_lons[0], st_lats[0], float(pts_lon[0]), float(pts_lat[0]))
                        segs = [haversine_km(float(pts_lon[i - 1]), float(pts_lat[i - 1]), float(pts_lon[i]), float(pts_lat[i])) for i in range(1, len(pts_lon))]
                        x_vec = st_x[0] + d0 + np.concatenate([[0.0], np.cumsum(segs)])
                    else:
                        x_vec = pts_lon

                    ord_idx = np.argsort(x_vec)
                    x_vec = x_vec[ord_idx]
                    depth_vec = depth_vec[ord_idx]
                    g_min, g_max = float(np.min(depth_vec)), float(np.max(depth_vec))

                    d_pred = depth_vec
                    fn = interp1d(x_vec, depth_vec, bounds_error=False, fill_value=(depth_vec[0], depth_vec[-1]))
                    st_gebco_pred = fn(st_x)

                    st_offset = st_cr_depth - st_gebco_pred
                    if len(np.unique(st_x)) >= 2:
                        off_fn = interp1d(st_x, st_offset, bounds_error=False, fill_value=(st_offset[0], st_offset[-1]))
                        offset_vec = off_fn(x_vec)
                    else:
                        offset_vec = np.full_like(x_vec, float(np.mean(st_offset)))

                    obs_min = max(min(g_min, float(np.min(st_cr_depth))), 0.0)
                    obs_max = max(g_max, float(np.max(st_cr_depth)))
                    d_cal = np.clip(d_pred + offset_vec, obs_min, obs_max)
                    return x_vec, d_cal
        except Exception:
            pass

    st_x = np.array([float(r["X_Coord"]) for r in st_sorted], dtype=float)
    st_bd = np.array([float(r["Bottom_Depth"]) for r in st_sorted], dtype=float)
    x_seq = np.linspace(float(np.min(st_x)), float(np.max(st_x)), 300)
    obs_min = max(float(np.nanmin(st_bd)), 0.0)
    obs_max = float(np.nanmax(st_bd))
    if len(np.unique(st_x)) < 2:
        d_smooth = np.full_like(x_seq, obs_max)
    else:
        d_smooth = np.interp(x_seq, st_x, st_bd)
    return x_seq, np.clip(d_smooth, obs_min, obs_max)


def inspect_ctd_folder(ctd_dir: str | Path) -> None:
    root = Path(ctd_dir)
    all_files = [p for p in root.rglob("*") if p.is_file()]
    cnv_files = [p for p in all_files if p.suffix.lower() == ".cnv"]
    hex_files = [p for p in all_files if p.suffix.lower() == ".hex"]
    xml_files = [p for p in all_files if p.suffix.lower() == ".xmlcon"]

    datcnv_exe = find_sbe_exe("DatCnvW.exe")
    chain_ready = all(find_sbe_exe(s["exe"]) is not None for s in SBE_CHAIN_SPECS)

    params_set: set[str] = set()
    for cnv in cnv_files[:5]:
        try:
            hdr, _ = _decode_cnv_bytes(cnv)
            meta = parse_cnv_header_metadata(hdr)
            params_set.update(meta["col_names"])
        except Exception:
            pass
    for xml in xml_files[:5]:
        for s in parse_xmlcon_sensors(xml, raw_only=False):
            params_set.add(s["oce_name"])

    payload = {
        "ctd_dir": str(root),
        "cnv_count": len(cnv_files),
        "hex_count": len(hex_files),
        "xmlcon_count": len(xml_files),
        "sbe_cli_installed": datcnv_exe is not None,
        "sbe_chain_ready": chain_ready,
        "available_params": sorted(params_set),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def run_process_config(config_path: str | Path) -> None:
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    ctd_dir = cfg["ctd_dir"]
    out_dir = Path(cfg["output_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)

    selected_casts: list[str] = [str(c) for c in cfg["selected_casts"]]
    selected_params: list[str] = [str(p) for p in cfg["selected_params"]]
    section_mode = str(cfg.get("section_mode") or "spatial")
    x_axis_type = str(cfg.get("x_axis_type") or "lon")
    force_hex = bool(cfg.get("force_hex", False))

    sbe_mode_raw = cfg.get("sbe_processing_mode")
    sbe_processing_mode = str(sbe_mode_raw).strip().lower() if sbe_mode_raw else "standard_sbe"
    if sbe_processing_mode not in {"standard_sbe", "datcnv_only"}:
        raise ValueError(f"不支援的 sbe_processing_mode: '{sbe_processing_mode}'（僅支援 standard_sbe 或 datcnv_only）")

    sbe_psa_dir = cfg.get("sbe_psa_dir")
    if sbe_psa_dir and str(sbe_psa_dir).startswith("<"):
        sbe_psa_dir = None

    cr_rows: dict[str, dict[str, Any]] = {}
    cr_csv = cfg.get("cr_table_csv")
    if cr_csv and Path(cr_csv).is_file():
        with open(cr_csv, "r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                cr_rows[str(r.get("Station_Cast", ""))] = r

    profiles_rows: list[dict[str, Any]] = []
    station_meta_list: list[dict[str, Any]] = []

    for cast_id in selected_casts:
        cr_row = cr_rows.get(cast_id)
        cr_lat_hint = 25.0
        if cr_row is not None:
            try:
                v = float(cr_row["Latitude"])
                if math.isfinite(v):
                    cr_lat_hint = v
            except (KeyError, TypeError, ValueError):
                pass

        cnv_path = resolve_or_convert_cnv(
            cast_id,
            ctd_dir,
            out_dir,
            sbe_cli_dir=cfg.get("sbe_cli_dir"),
            force_hex=force_hex,
            selected_params=selected_params,
            sbe_processing_mode=sbe_processing_mode,
            sbe_psa_dir=sbe_psa_dir,
            lat_val=cr_lat_hint,
        )
        print(f"讀取 CTD 檔案: {cnv_path.name} (Cast: {cast_id})", flush=True)

        hdr_meta, raw_data = parse_cnv_file(cnv_path)

        bad_flag_val = hdr_meta.get("bad_flag")
        if bad_flag_val is not None and math.isfinite(bad_flag_val):
            total_bad = 0
            for col_nm, arr in raw_data.items():
                cleaned, n_bad = filter_bad_flag_values(arr, bad_flag_val)
                raw_data[col_nm] = cleaned
                total_bad += n_bad
            print(
                f"[bad_flag] {cast_id} ({cnv_path.name}): bad_flag={bad_flag_val:g}，於平均與內插前排除 {total_bad} 筆無效值為 NA。",
                flush=True,
            )

        down_data = trim_downcast(raw_data, cast_id, cnv_path)
        bin_plan = determine_binning_plan(hdr_meta)
        print(f"[Binning] {cast_id} ({cnv_path.name}): {bin_plan['reason']}", flush=True)

        stn_str = cast_id.split("-", 1)[0] if "-" in cast_id else cast_id
        cast_str = cast_id.split("-", 1)[1] if "-" in cast_id else "1"
        lat_val: float | None = hdr_meta.get("latitude")
        lon_val: float | None = hdr_meta.get("longitude")
        bot_depth = float("nan")
        date_str = ""
        start_time = ""

        if cr_row is not None:
            try:
                cr_lat = float(cr_row["Latitude"])
                if math.isfinite(cr_lat):
                    lat_val = cr_lat
            except (KeyError, TypeError, ValueError):
                pass
            try:
                cr_lon = float(cr_row["Longitude"])
                if math.isfinite(cr_lon):
                    lon_val = cr_lon
            except (KeyError, TypeError, ValueError):
                pass
            try:
                bot_depth = float(cr_row.get("Bottom_Depth", "nan"))
            except (TypeError, ValueError):
                bot_depth = float("nan")
            date_str = str(cr_row.get("Date", "") or "")
            raw_st = str(cr_row.get("Start_Time", "") or "")
            start_time = f"{int(float(raw_st)):04d}" if raw_st.replace(".", "", 1).isdigit() else raw_st

        depth_vec = resolve_depth_vec(down_data, lat_val, cast_id, cnv_path)
        valid_d = depth_vec[np.isfinite(depth_vec) & (depth_vec >= 0)]
        if len(valid_d) == 0:
            raise ValueError(f"Cast {cast_id} ({cnv_path.name}) 無有效深度資料")
        max_cast_d = float(np.max(valid_d))
        if not math.isfinite(bot_depth) or bot_depth <= 0:
            bot_depth = max_cast_d + 10.0

        param_arrays: dict[str, np.ndarray] = {}
        for p in selected_params:
            col = _match_param_column(down_data, p)
            if col is not None:
                param_arrays[p] = np.asarray(down_data[col], dtype=float)
            elif p.lower() == "sigmatheta":
                t_col = _match_param_column(down_data, "temperature")
                s_col = _match_param_column(down_data, "salinity")
                if t_col is not None and s_col is not None:
                    p_col = _match_param_column(down_data, "pressure") or _match_param_column(down_data, "prDM")
                    p_arr = np.asarray(down_data[p_col], dtype=float) if p_col is not None else depth_vec
                    t_clean, _, _ = filter_gross_physical_bounds(down_data[t_col], "temperature")
                    s_clean, _, _ = filter_gross_physical_bounds(down_data[s_col], "salinity")
                    from plot_ts_diagram import compute_sigma_theta
                    param_arrays[p] = compute_sigma_theta(
                        s_clean,
                        t_clean,
                        p_arr,
                    )
                    print(f"[CNV] {cast_id}: 已由 T/S/P 自動計算 {p} (UNESCO EOS-80)", flush=True)
                else:
                    print(f"[警告] 在 {cast_id} 中找不到參數 '{p}' 且缺少 T/S，以 NA 填補。", flush=True)
                    param_arrays[p] = np.full(len(depth_vec), np.nan, dtype=float)
            else:
                print(f"[警告] 在 {cast_id} 中找不到參數 '{p}'，以 NA 填補。", flush=True)
                param_arrays[p] = np.full(len(depth_vec), np.nan, dtype=float)

        for p in selected_params:
            cleaned_p, n_oob, p_bounds = filter_gross_physical_bounds(param_arrays[p], p)
            if n_oob > 0 and p_bounds is not None:
                param_arrays[p] = cleaned_p
                lo, hi = p_bounds
                print(
                    f"[GrossRange QC] {cast_id} ({cnv_path.name}): {p} 排除 {n_oob} 筆超出物理範圍 [{lo:g}, {hi:g}] 的異常值為 NA。",
                    flush=True,
                )

        # 1 m depth binning (or keep 1 m already-binned depths rounded to integer m)
        depths_rounded = np.round(depth_vec)
        keep_mask = np.isfinite(depths_rounded) & (depths_rounded >= 0)
        unique_depths = sorted(set(int(d) for d in depths_rounded[keep_mask]))
        if not unique_depths:
            raise ValueError(f"Cast {cast_id} ({cnv_path.name}) 1m 分層後無有效資料")

        for d_m in unique_depths:
            sel = keep_mask & (depths_rounded == d_m)
            row_out: dict[str, Any] = {
                "Station_Cast": cast_id,
                "Station": stn_str,
                "Cast": cast_str,
                "Latitude": lat_val,
                "Longitude": lon_val,
                "Depth": d_m,
            }
            for p in selected_params:
                vals = param_arrays[p][sel]
                fin = vals[np.isfinite(vals)]
                row_out[p] = float(np.mean(fin)) if len(fin) > 0 else np.nan
            profiles_rows.append(row_out)

        station_meta_list.append({
            "Station_Cast": cast_id,
            "Station": stn_str,
            "Cast": cast_str,
            "Date": date_str,
            "Start_Time": start_time,
            "Latitude": lat_val,
            "Longitude": lon_val,
            "Bottom_Depth": bot_depth,
            "Max_Cast_Depth": max_cast_d,
            "Binning_Status": bin_plan["status"],
            "Binning_Method": bin_plan["method"],
        })

    # Compute X_Coord & Label
    if section_mode == "temporal" or x_axis_type == "time":
        parsed_dts: list[dt.datetime] = []
        ok_dt = True
        for sm in station_meta_list:
            d_raw = sm["Date"].strip().replace("-", "/")
            if not re.match(r"^\d{4}/\d{1,2}/\d{1,2}$", d_raw):
                d_raw = f"2026/{d_raw}"
            st_s = sm["Start_Time"].zfill(4)
            try:
                parsed_dts.append(dt.datetime.strptime(f"{d_raw} {st_s[:2]}:{st_s[2:4]}", "%Y/%m/%d %H:%M"))
            except ValueError:
                ok_dt = False
                break
        if ok_dt and parsed_dts:
            order = sorted(range(len(station_meta_list)), key=lambda i: parsed_dts[i])
            station_meta_list = [station_meta_list[i] for i in order]
            parsed_dts = [parsed_dts[i] for i in order]
            t0 = parsed_dts[0]
            for sm, pdt in zip(station_meta_list, parsed_dts):
                sm["X_Coord"] = round((pdt - t0).total_seconds() / 3600.0, 4)
                sm["Label"] = f"{sm['Station_Cast']}\n({pdt.strftime('%H:%M')})"
        else:
            for idx, sm in enumerate(station_meta_list, start=1):
                sm["X_Coord"] = idx
                sm["Label"] = sm["Station_Cast"]
    elif x_axis_type == "lat":
        station_meta_list.sort(key=lambda r: float(r["Latitude"]))
        for sm in station_meta_list:
            sm["X_Coord"] = sm["Latitude"]
            sm["Label"] = f"St.{sm['Station']}"
    elif x_axis_type == "dist":
        station_meta_list.sort(key=lambda r: float(r["Longitude"]))
        cum_km = 0.0
        for idx, sm in enumerate(station_meta_list):
            if idx > 0:
                prev = station_meta_list[idx - 1]
                cum_km += haversine_km(float(prev["Longitude"]), float(prev["Latitude"]), float(sm["Longitude"]), float(sm["Latitude"]))
            sm["X_Coord"] = round(cum_km, 3)
            sm["Label"] = f"St.{sm['Station']}"
    else:
        station_meta_list.sort(key=lambda r: float(r["Longitude"]))
        for sm in station_meta_list:
            sm["X_Coord"] = sm["Longitude"]
            sm["Label"] = f"St.{sm['Station']}"

    meta_by_cast = {sm["Station_Cast"]: sm for sm in station_meta_list}
    for pr in profiles_rows:
        sm = meta_by_cast[pr["Station_Cast"]]
        pr["X_Coord"] = sm["X_Coord"]
        pr["Bottom_Depth"] = sm["Bottom_Depth"]
        pr["Max_Cast_Depth"] = sm["Max_Cast_Depth"]

    cfg_max_d = cfg.get("max_depth")
    if cfg_max_d is not None and math.isfinite(float(cfg_max_d)):
        max_plot_depth = float(cfg_max_d)
    else:
        max_plot_depth = max(max(float(sm["Bottom_Depth"]), float(sm["Max_Cast_Depth"])) for sm in station_meta_list)

    clipped_rows = [pr for pr in profiles_rows if float(pr["Depth"]) <= max_plot_depth]

    summary_cols = [
        "Station_Cast", "Station", "Cast", "Date", "Start_Time",
        "Latitude", "Longitude", "Bottom_Depth", "Max_Cast_Depth",
        "Binning_Status", "Binning_Method", "X_Coord", "Label",
    ]
    _atomic_write_csv(out_dir / "station_summary.csv", summary_cols, station_meta_list)

    prof_cols = [
        "Station_Cast", "Station", "Cast", "Latitude", "Longitude", "Depth",
        *selected_params, "X_Coord", "Bottom_Depth", "Max_Cast_Depth",
    ]
    prof_serial = [
        {k: ("NA" if isinstance(v, float) and not math.isfinite(v) else v) for k, v in r.items()}
        for r in clipped_rows
    ]
    _atomic_write_csv(out_dir / "ctd_1m_profiles.csv", prof_cols, prof_serial)

    nx = int(cfg.get("grid_nx") or 300)
    ny = int(cfg.get("grid_ny") or 300)
    xs = [float(sm["X_Coord"]) for sm in station_meta_list]
    x_min, x_max = min(xs), max(xs)
    x_pad = (x_max - x_min) * 0.04
    xgrid = np.linspace(x_min - x_pad, x_max + x_pad, nx)
    ygrid = np.linspace(0.0, max_plot_depth, ny)

    bathy_tif = cfg.get("bathy_tif") or cfg.get("gebco_tif")
    if not bathy_tif or not Path(str(bathy_tif)).is_file():
        for cand_bathy in [out_dir / "bathy.tif", *sorted(out_dir.glob("bathymetry_*.tif"))]:
            if cand_bathy.is_file():
                bathy_tif = str(cand_bathy)
                break
    bathy_spar = float(cfg.get("bathy_spar") or 0.5)
    bx, bd = build_bottom_polygon(station_meta_list, x_axis_type, section_mode, max_plot_depth, bathy_tif=bathy_tif, spar=bathy_spar)
    lim_depths = np.interp(xgrid, bx, bd)
    mask_mat = np.where(ygrid[None, :] <= lim_depths[:, None], 1, 0)

    (out_dir / "diva_xgrid.csv").write_text("\n".join(f"{v:.6f}" for v in xgrid) + "\n", encoding="utf-8")
    (out_dir / "diva_ygrid.csv").write_text("\n".join(f"{v:.6f}" for v in ygrid) + "\n", encoding="utf-8")
    (out_dir / "diva_mask.csv").write_text(
        "\n".join(",".join(str(int(v)) for v in row) for row in mask_mat) + "\n",
        encoding="utf-8",
    )

    # P1-05: per-parameter station coverage & < 2 valid stations protection
    all_stations = [sm["Station_Cast"] for sm in station_meta_list]
    interpolable_params: list[str] = []
    for p in selected_params:
        valid_stations = {
            r["Station_Cast"]
            for r in clipped_rows
            if isinstance(r[p], (int, float)) and math.isfinite(float(r[p]))
        }
        missing_stations = [s for s in all_stations if s not in valid_stations]
        miss_msg = f"，缺測站: {', '.join(missing_stations)}" if missing_stations else ""
        print(f"[覆蓋率] {p}: 有效站數 {len(valid_stations)}/{len(all_stations)}{miss_msg}", flush=True)
        if len(valid_stations) < 2:
            print(f"[警告] 參數 '{p}' 有效站數僅 {len(valid_stations)} 站 (< 2)，停用 2D 內插並自 diva_obs.csv / param_ranges.json 移除。", flush=True)
        else:
            interpolable_params.append(p)

    obs_cols = ["X_Coord", "Depth", *interpolable_params]
    obs_rows = [
        {c: ("NA" if isinstance(r[c], float) and not math.isfinite(float(r[c])) else r[c]) for c in obs_cols}
        for r in clipped_rows
    ]
    _atomic_write_csv(out_dir / "diva_obs.csv", obs_cols, obs_rows)

    default_len_x = 0.24 if len(station_meta_list) <= 6 else 0.15
    diva_cfg_map: dict[str, dict[str, float]] = {
        "default": {"len_x_ratio": default_len_x, "len_y_m": 20.0, "epsilon2": 0.05},
        "fluorescence": {"len_x_ratio": default_len_x, "len_y_m": 18.0, "epsilon2": 0.05},
        "par": {"len_x_ratio": default_len_x, "len_y_m": 18.0, "epsilon2": 0.05},
        "temperature": {"len_x_ratio": default_len_x, "len_y_m": 15.0, "epsilon2": 0.02},
    }
    if isinstance(cfg.get("diva_settings"), dict):
        for usr_p, u_cfg in cfg["diva_settings"].items():
            if isinstance(u_cfg, dict):
                diva_cfg_map[usr_p] = {
                    "len_x_ratio": float(u_cfg.get("len_x_ratio", default_len_x)),
                    "len_y_m": float(u_cfg.get("len_y_m", 20.0)),
                    "epsilon2": float(u_cfg.get("epsilon2", 0.02 if usr_p == "temperature" else 0.05)),
                }
    diva_rows = [{"param": k, **v} for k, v in diva_cfg_map.items()]
    _atomic_write_csv(out_dir / "diva_settings.csv", ["param", "len_x_ratio", "len_y_m", "epsilon2"], diva_rows)

    param_ranges: dict[str, Any] = {}
    for p in interpolable_params:
        vals = [float(r[p]) for r in clipped_rows if isinstance(r[p], (int, float)) and math.isfinite(float(r[p]))]
        if vals:
            v_min, v_max = min(vals), max(vals)
            param_ranges[p] = {
                "obs_min": round(v_min, 4),
                "obs_max": round(v_max, 4),
                "recommended_bm": compute_recommended_bm(p, v_min, v_max, values=vals),
            }
    _atomic_write_text(out_dir / "param_ranges.json", json.dumps(param_ranges, indent=2, ensure_ascii=False))
    print(f"[Step 1 完成] 1m 網格化檔案與 DIVAnd 輸入矩陣已輸出至: {out_dir}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="CTD CNV/HEX conversion and 1m binning.")
    parser.add_argument("--inspect", default=None, help="Inspect CTD folder for available casts/params")
    parser.add_argument("--config", default=None, help="Path to job_config.json")
    args = parser.parse_args()

    if args.inspect:
        inspect_ctd_folder(args.inspect)
        return 0
    if args.config:
        run_process_config(args.config)
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
