#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_pipeline.py
CTD Section Plotter 一鍵式主調度腳本
依序自動執行：
  1. Step 0   : 解析手抄 CR Table Word 檔（若未生成 CSV）
  2. Step 0.5 : 下載涵蓋測站之 GEBCO 海床地形並繪製航線地圖
  3. Step 1   : 呼叫 Sea-Bird CLI / 讀取 CNV、1m 下放段濾除與網格化
  4. Step 2   : 呼叫 Julia DIVAnd 執行二維變分插值與 CPME 誤差矩陣計算
  5. Step 3   : 繪製出版級 ODV 斷面圖與多面板組合圖

用法：
  python scripts/run_pipeline.py --config ./output/job_config.json [--step all|bathy|cnv|divand|plot]
"""

from __future__ import annotations

import os
import sys
import time
import json
import csv
import hashlib
import argparse
import math
import re
import shutil
import subprocess
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

# 確保在 Windows 控制台 (cp950/gbk) 或 Linux/macOS 下輸出不發生編碼錯誤
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def load_env(script_dir: Path):
    """載入 .env 設定檔中自訂的執行檔路徑"""
    env_paths = [
        Path.cwd() / ".env",
        script_dir.parent / ".env",
        script_dir / ".env"
    ]
    for ep in env_paths:
        if ep.exists():
            with open(ep, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith("#") and "=" in line:
                        k, v = line.split("=", 1)
                        os.environ.setdefault(k.strip(), v.strip())
            break


def find_executable(name: str, env_var: str = None) -> str:
    """自動搜尋執行檔，優先讀取環境變數，次之檢查系統 PATH"""
    if env_var and os.environ.get(env_var):
        candidate = os.environ.get(env_var)
        if shutil.which(candidate) or os.path.exists(candidate):
            return candidate
    found = shutil.which(name)
    if found:
        return found
    # 常見 Windows 預設路徑備援
    if sys.platform == "win32":
        if name.lower() == "rscript":
            for d in [Path(r"C:\Program Files\R"), Path(r"C:\Program Files (x86)\R")]:
                if d.exists():
                    r_exes = list(d.glob("R-*/bin/Rscript.exe"))
                    if r_exes:
                        return str(r_exes[-1])
        elif name.lower() == "julia":
            local_julia = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs"
            if local_julia.exists():
                j_exes = list(local_julia.glob("Julia*/bin/julia.exe"))
                if j_exes:
                    return str(j_exes[-1])
    return name


class OutputVerificationError(RuntimeError):
    """產物預設 FAIL 校驗失敗例外"""


def read_log_tail(log_path: Path, max_lines: int = 20) -> list[str]:
    """以串流方式讀取日誌檔最後 max_lines 行，避免將整份 log 載入記憶體"""
    if max_lines <= 0 or not log_path.exists():
        return []
    with open(log_path, "r", encoding="utf-8", errors="replace") as f:
        return [ln.rstrip("\r\n") for ln in deque(f, maxlen=max_lines)]


def _verify_file_non_empty(path: Path) -> None:
    if not path.exists() or not path.is_file():
        raise OutputVerificationError(f"缺少預期產物: {path}")
    if path.stat().st_size == 0:
        raise OutputVerificationError(f"產物為空檔案 (0 bytes): {path}")


def _verify_csv_lines(path: Path, min_lines: int) -> None:
    _verify_file_non_empty(path)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        non_empty = 0
        for line in f:
            if line.strip():
                non_empty += 1
                if non_empty >= min_lines:
                    return
    raise OutputVerificationError(f"CSV 產物資料列不足 (至少需 {min_lines} 行): {path}")


def _verify_json_non_empty(path: Path) -> dict:
    _verify_file_non_empty(path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise OutputVerificationError(f"JSON 產物格式損毀 ({path}): {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise OutputVerificationError(f"JSON 產物為空物件: {path}")
    return data


def _resolve_expected_params(
    output_dir: Path,
    selected_params: list[str] | None,
    prefer_selected: bool = False,
) -> list[str]:
    param_json = output_dir / "param_ranges.json"
    available: list[str] = []
    if param_json.exists() and param_json.stat().st_size > 0:
        try:
            data = json.loads(param_json.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                available = list(data.keys())
        except json.JSONDecodeError:
            pass
    if prefer_selected and selected_params:
        if available:
            subset = [p for p in selected_params if p in available]
            return subset if subset else list(selected_params)
        return list(selected_params)
    return available if available else list(selected_params or [])


def _is_truthy(val, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val).strip().lower() in {"true", "1", "yes", "y"}


def should_generate_ts_diagram(
    output_dir: Path,
    selected_params: list[str] | None = None,
    enable_ts_diagram=None,
) -> bool:
    """僅當 enable_ts_diagram 啟用且 ctd_1m_profiles.csv 具備有效溫度與鹽度觀測時，才應產出 ts_diagram.png"""
    enabled = enable_ts_diagram
    if enabled is None:
        rcfg_path = output_dir / "resolved_config.json"
        if rcfg_path.exists():
            try:
                rcfg = json.loads(rcfg_path.read_text(encoding="utf-8"))
                enabled = rcfg.get("enable_ts_diagram", True)
            except (json.JSONDecodeError, OSError):
                enabled = True
    if not _is_truthy(enabled, default=True):
        return False

    profiles_path = output_dir / "ctd_1m_profiles.csv"
    if not profiles_path.exists() or not profiles_path.is_file() or profiles_path.stat().st_size == 0:
        return False

    try:
        with open(profiles_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None)
            if not header:
                return False
            lower_map = {col.strip().lower(): idx for idx, col in enumerate(header)}
            if "temperature" not in lower_map or "salinity" not in lower_map:
                return False
            t_idx = lower_map["temperature"]
            s_idx = lower_map["salinity"]
            valid_pairs = 0
            for row in reader:
                if len(row) <= max(t_idx, s_idx):
                    continue
                try:
                    t_val = float(row[t_idx])
                    s_val = float(row[s_idx])
                except ValueError:
                    continue
                if math.isfinite(t_val) and math.isfinite(s_val):
                    valid_pairs += 1
                    if valid_pairs >= 2:
                        return True
    except OSError:
        return False
    return False


def verify_step_outputs(
    step_id: str,
    output_dir: Path,
    selected_params: list[str] | None = None,
    bathy_tif: str | None = None,
    enable_ts_diagram=None,
) -> list[str]:
    """預設 FAIL 產物校驗：確認步驟執行後真實產物存在且非空"""
    verified: list[Path] = []
    if step_id == "cr_parse":
        p = output_dir / "cr_metadata.csv"
        _verify_csv_lines(p, min_lines=2)
        verified.append(p)
    elif step_id == "bathy":
        png = output_dir / "station_map.png"
        csv_p = output_dir / "station_check.csv"
        _verify_file_non_empty(png)
        _verify_csv_lines(csv_p, min_lines=2)
        resolved_bathy = bathy_tif
        if not resolved_bathy:
            rcfg_path = output_dir / "resolved_config.json"
            if rcfg_path.exists():
                try:
                    rcfg = json.loads(rcfg_path.read_text(encoding="utf-8"))
                    resolved_bathy = rcfg.get("bathy_tif") or rcfg.get("gebco_tif")
                except (json.JSONDecodeError, OSError):
                    resolved_bathy = None
        if not resolved_bathy:
            raise OutputVerificationError("bathy 步驟未產出或設定有效的 bathy_tif 地形檔路徑")
        bathy_path = Path(resolved_bathy)
        _verify_file_non_empty(bathy_path)
        verified.extend([png, csv_p, bathy_path])
    elif step_id == "cnv":
        summary = output_dir / "station_summary.csv"
        profiles = output_dir / "ctd_1m_profiles.csv"
        ranges = output_dir / "param_ranges.json"
        diva_obs = output_dir / "diva_obs.csv"
        diva_settings = output_dir / "diva_settings.csv"
        diva_x = output_dir / "diva_xgrid.csv"
        diva_y = output_dir / "diva_ygrid.csv"
        diva_mask = output_dir / "diva_mask.csv"
        _verify_csv_lines(summary, min_lines=2)
        _verify_csv_lines(profiles, min_lines=2)
        _verify_json_non_empty(ranges)
        _verify_csv_lines(diva_obs, min_lines=2)
        _verify_csv_lines(diva_settings, min_lines=2)
        _verify_csv_lines(diva_x, min_lines=1)
        _verify_csv_lines(diva_y, min_lines=1)
        _verify_csv_lines(diva_mask, min_lines=1)
        verified.extend([summary, profiles, ranges, diva_obs, diva_settings, diva_x, diva_y, diva_mask])
    elif step_id == "divand":
        params = _resolve_expected_params(output_dir, selected_params)
        if not params:
            raise OutputVerificationError("無法判定 DIVAnd 預期參數清單 (param_ranges.json 與 selected_params 皆為空)")
        for param in params:
            int_csv = output_dir / f"diva_int_{param}.csv"
            err_csv = output_dir / f"diva_err_{param}.csv"
            _verify_csv_lines(int_csv, min_lines=1)
            _verify_csv_lines(err_csv, min_lines=1)
            verified.extend([int_csv, err_csv])
        diag_json = output_dir / "diva_diagnostics.json"
        if diag_json.exists():
            _verify_json_non_empty(diag_json)
            verified.append(diag_json)
    elif step_id == "plot":
        params = _resolve_expected_params(output_dir, selected_params, prefer_selected=True)
        if not params:
            raise OutputVerificationError("無法判定繪圖預期參數清單 (param_ranges.json 與 selected_params 皆為空)")
        for param in params:
            single = output_dir / f"section_{param}.png"
            _verify_file_non_empty(single)
            verified.append(single)
        if len(params) > 1:
            combined = output_dir / "section_ALL_combined.png"
            _verify_file_non_empty(combined)
            verified.append(combined)
        if should_generate_ts_diagram(output_dir, selected_params, enable_ts_diagram):
            ts_png = output_dir / "ts_diagram.png"
            _verify_file_non_empty(ts_png)
            verified.append(ts_png)
    return [str(p) for p in verified]


def run_cmd(cmd, desc: str, log_path: Path | None = None, quiet: bool = False, tail_lines: int = 20) -> dict:
    """執行外部命令、將完整輸出導向 log_path 並計時"""
    if not quiet:
        print(f"[>] 正在執行: {desc}")
    t0 = time.time()
    try:
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "w", encoding="utf-8", errors="replace") as lf:
                lf.write(f"$ {' '.join(str(c) for c in cmd)}\n\n")
                lf.flush()
                res = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        else:
            res = subprocess.run(cmd)
    except OSError as exc:
        dt = time.time() - t0
        err_msg = f"無法啟動執行檔 ({cmd[0]}): {exc}"
        if log_path is not None:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "a", encoding="utf-8", errors="replace") as lf:
                lf.write(f"[LAUNCHER ERROR] {err_msg}\n")
        if not quiet:
            print(f"[ERROR] {desc}: {err_msg}")
        return {
            "ok": False,
            "returncode": 127,
            "duration_sec": round(dt, 2),
            "log_file": str(log_path) if log_path else None,
            "log_tail": [err_msg],
        }
    dt = time.time() - t0
    if res.returncode != 0:
        tail = read_log_tail(log_path, max_lines=tail_lines) if log_path is not None else []
        if not quiet:
            print(f"[ERROR] {desc} (結束代碼: {res.returncode}, 耗時: {dt:.1f} 秒)")
            if log_path is not None:
                print(f"    日誌檔: {log_path}")
            if tail:
                print(f"    --- 日誌最後 {len(tail)} 行 ---")
                for line in tail:
                    print(f"    {line}")
        return {
            "ok": False,
            "returncode": res.returncode,
            "duration_sec": round(dt, 2),
            "log_file": str(log_path) if log_path else None,
            "log_tail": tail,
        }
    if not quiet:
        log_info = f", 日誌: {log_path}" if log_path else ""
        print(f"[OK] {desc} (耗時: {dt:.1f} 秒{log_info})")
    return {
        "ok": True,
        "returncode": 0,
        "duration_sec": round(dt, 2),
        "log_file": str(log_path) if log_path else None,
        "log_tail": [],
    }


def resolve_data_dir(cfg: dict, cfg_file: Path) -> dict:
    """
    支援極簡單一資料夾模式 (data_dir)：
    使用者只需將手抄 Word 表、CTD 檔、(選填) GEBCO 地形檔丟入同一資料夾，
    程式會自動搜尋並補齊所有對應欄位與輸出路徑。
    """
    if "data_dir" in cfg and cfg["data_dir"]:
        data_p = Path(cfg["data_dir"]).resolve()
        if not data_p.exists():
            raise FileNotFoundError(f"找不到指定的資料資料夾: {data_p}")

        # 1. 輸出資料夾預設為 data_dir/output
        if not cfg.get("output_dir"):
            out_p = data_p / "output"
            out_p.mkdir(parents=True, exist_ok=True)
            cfg["output_dir"] = str(out_p).replace("\\", "/")

        # 2. 自動搜尋手抄 CR Table (.docx / .doc / .csv)
        if not cfg.get("cr_table_csv") and not cfg.get("cr_table_doc"):
            cr_csvs = list(data_p.glob("*cr*.csv")) + list(data_p.glob("*.csv"))
            if cr_csvs:
                cfg["cr_table_csv"] = str(cr_csvs[0]).replace("\\", "/")
            else:
                cr_docs = list(data_p.glob("*cr*.doc*")) + list(data_p.glob("*.doc*"))
                if cr_docs:
                    cfg["cr_table_doc"] = str(cr_docs[0]).replace("\\", "/")

        # 3. 自動搜尋 CTD 原始檔案資料夾
        if not cfg.get("ctd_dir"):
            # 檢查 data_p 本身是否就有 .hex 或 .cnv
            hex_files = list(data_p.glob("*.hex")) + list(data_p.glob("*.cnv"))
            if hex_files:
                cfg["ctd_dir"] = str(data_p).replace("\\", "/")
            else:
                # 搜尋子資料夾 (如 ctd, raw, cr0185 等)
                sub_ctd = [d for d in data_p.iterdir() if d.is_dir() and (
                    list(d.glob("*.hex")) or list(d.glob("*.cnv")) or list(d.rglob("*.cnv"))
                )]
                if sub_ctd:
                    cfg["ctd_dir"] = str(sub_ctd[0]).replace("\\", "/")
                else:
                    cfg["ctd_dir"] = str(data_p).replace("\\", "/")

        # 4. 自動搜尋本地 GEBCO 地形檔 (*.tif / *.nc)
        if not cfg.get("bathy_tif") and not cfg.get("gebco_tif"):
            tif_files = list(data_p.glob("*gebco*.tif")) + list(data_p.glob("*bathy*.tif")) + list(data_p.glob("*.tif"))
            if not tif_files:
                tif_files = list(data_p.glob("*.nc"))
            if tif_files:
                cfg["bathy_tif"] = str(tif_files[0]).replace("\\", "/")

        # 5. 預設選定海洋標準 7 參數
        if not cfg.get("selected_params"):
            cfg["selected_params"] = [
                "temperature", "salinity", "fluorescence",
                "oxygen", "par", "beamTransmission", "sigmaTheta"
            ]

    return cfg


STAGE_ORDER = ["bathy", "cnv", "divand", "plot"]


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, path)


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def compute_config_hash(cfg: dict) -> str:
    """計算影響管線輸出的完整設定與輸入檔內容指紋，供檢查點失效判斷"""
    payload: dict = {k: v for k, v in cfg.items() if k != "_derived_bathy_tif"}
    search_bases = [Path(cfg[b]).resolve() for b in ("data_dir", "output_dir") if cfg.get(b)]
    for path_key in ("cr_table_csv", "cr_table_doc", "bathy_tif", "gebco_tif", "bottle_points_csv", "bottle_list_xlsx"):
        p_val = cfg.get(path_key)
        if not p_val:
            continue
        cand = Path(p_val)
        if not cand.exists() and not cand.is_absolute():
            for base in search_bases:
                if (base / cand).exists():
                    cand = base / cand
                    break
        if cand.exists() and cand.is_file():
            payload[f"_{path_key}_sha256"] = _file_sha256(cand)

    ctd_dir = cfg.get("ctd_dir")
    if ctd_dir and Path(ctd_dir).exists():
        ctd_root = Path(ctd_dir).resolve()
        out_root = Path(cfg["output_dir"]).resolve() if cfg.get("output_dir") else None
        raw_candidates = []
        for p in ctd_root.rglob("*"):
            if not p.is_file() or p.suffix.lower() not in {".hex", ".cnv", ".xmlcon"}:
                continue
            p_res = p.resolve()
            if out_root is not None:
                try:
                    p_res.relative_to(out_root)
                    continue  # 排除 output_dir 內產生的 cnv 等衍生檔
                except ValueError:
                    pass
            raw_candidates.append(p)
        hex_stems = {p.stem.lower() for p in raw_candidates if p.suffix.lower() == ".hex"}
        if hex_stems:
            # 僅排除與 .hex 同 stem 的生成 .cnv，保留混合航次中沒有對應 .hex 的來源 .cnv
            raw_candidates = [
                p for p in raw_candidates
                if p.suffix.lower() != ".cnv" or p.stem.lower() not in hex_stems
            ]
        files = sorted(
            f"{p.relative_to(ctd_root).as_posix()}:{_file_sha256(p)}"
            for p in raw_candidates
        )
        payload["_ctd_files"] = files
    sbe_psa_dir = cfg.get("sbe_psa_dir")
    if sbe_psa_dir and not str(sbe_psa_dir).startswith("<"):
        psa_root = Path(sbe_psa_dir)
        if not psa_root.is_absolute():
            for base in search_bases:
                if (base / psa_root).exists():
                    psa_root = base / psa_root
                    break
        if psa_root.is_dir():
            payload["_sbe_psa_files"] = sorted(
                f"{p.name}:{_file_sha256(p)}"
                for p in psa_root.glob("*.psa")
                if p.is_file()
            )
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def load_pipeline_state(state_path: Path) -> dict:
    if state_path.exists():
        try:
            data = json.loads(state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("steps", {})
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"version": 1, "steps": {}}


def _fmt_diag_num(val) -> str:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return f"{val:.4f}"
    return str(val)


def read_divand_diagnostics(output_dir: Path) -> tuple[list[str], dict[str, dict]]:
    diag_path = output_dir / "diva_diagnostics.json"
    if not diag_path.is_file():
        return [], {}
    try:
        data = json.loads(diag_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return [], {}
    if not isinstance(data, dict):
        return [], {}
    params_map = data.get("parameters")
    if not isinstance(params_map, dict):
        return [], {}

    warnings: list[str] = []
    overshoot: dict[str, dict] = {}
    for param, info in params_map.items():
        if not isinstance(info, dict):
            continue
        is_phys = bool(info.get("physical_violation", False))
        is_over = bool(info.get("overshoot_detected", False))
        severity = info.get("severity") or (
            "physical_violation" if is_phys else ("mild_overshoot" if is_over else "ok")
        )
        if not is_over and severity == "ok":
            continue
        entry = {
            "obs_min": info.get("obs_min"),
            "obs_max": info.get("obs_max"),
            "fi_min": info.get("fi_min"),
            "fi_max": info.get("fi_max"),
            "below_obs_count": int(info.get("below_obs_count") or 0),
            "above_obs_count": int(info.get("above_obs_count") or 0),
            "physical_violation": is_phys,
            "severity": severity,
            "transform": info.get("transform", "linear"),
        }
        overshoot[param] = entry
        warnings.append(
            f"DIVAnd {severity} on {param}: "
            f"fi=[{_fmt_diag_num(entry['fi_min'])}, {_fmt_diag_num(entry['fi_max'])}] outside "
            f"obs=[{_fmt_diag_num(entry['obs_min'])}, {_fmt_diag_num(entry['obs_max'])}] "
            f"(below={entry['below_obs_count']}, above={entry['above_obs_count']})"
        )
    return warnings, overshoot


def _normalize_cast_id(raw: str) -> str:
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


def _haversine_km(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2.0) ** 2
    )
    return 2.0 * r * math.asin(min(1.0, math.sqrt(a)))


def _resolve_input_path(raw_path: str, cfg: dict, cfg_file: Path, output_dir: Path) -> Path:
    cand = Path(raw_path)
    if cand.exists() or cand.is_absolute():
        return cand
    bases = [cfg_file.parent]
    for b in ("data_dir", "output_dir"):
        if cfg.get(b):
            bases.append(Path(cfg[b]).resolve())
    bases.append(output_dir)
    for base in bases:
        resolved = base / cand
        if resolved.exists():
            return resolved
    return cand


def extract_bottle_points_from_xlsx(cfg: dict, cfg_file: Path, output_dir: Path) -> Path:
    import openpyxl

    xlsx_raw = cfg.get("bottle_list_xlsx")
    if not xlsx_raw:
        raise ValueError("bottle_list_xlsx is not set")
    xlsx_path = _resolve_input_path(str(xlsx_raw), cfg, cfg_file, output_dir)
    if not xlsx_path.is_file():
        raise FileNotFoundError(f"找不到 bottle_list_xlsx: {xlsx_path}")

    cr_raw = cfg.get("cr_table_csv")
    cr_path = _resolve_input_path(str(cr_raw), cfg, cfg_file, output_dir) if cr_raw else (output_dir / "cr_metadata.csv")
    if not cr_path.is_file():
        raise FileNotFoundError(f"自動擷取 bottle_points.csv 找不到 cr_table_csv: {cr_path}")

    cr_coords: dict[str, tuple[float, float]] = {}
    cr_order: list[str] = []
    with open(cr_path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            cid = _normalize_cast_id(row.get("Station_Cast") or f"{row.get('Station', '')}-{row.get('Cast', '')}")
            if not cid:
                continue
            lat_s = str(row.get("Latitude", "")).strip()
            lon_s = str(row.get("Longitude", "")).strip()
            if not lat_s or not lon_s:
                continue
            cr_coords[cid] = (float(lat_s), float(lon_s))
            if cid not in cr_order:
                cr_order.append(cid)

    selected_raw = cfg.get("selected_casts") or []
    selected_norm = [_normalize_cast_id(c) for c in selected_raw if str(c).strip()]
    cast_order = selected_norm if selected_norm else cr_order
    selected_set = set(cast_order)

    x_axis_type = str(cfg.get("x_axis_type") or "lon").strip().lower()
    x_coord_by_cast: dict[str, float] = {}
    if x_axis_type == "dist":
        ordered_present = [c for c in cast_order if c in cr_coords]
        cum_km = 0.0
        prev_lon = prev_lat = None
        for cid in ordered_present:
            lat_v, lon_v = cr_coords[cid]
            if prev_lon is not None and prev_lat is not None:
                cum_km += _haversine_km(prev_lon, prev_lat, lon_v, lat_v)
            x_coord_by_cast[cid] = round(cum_km, 3)
            prev_lon, prev_lat = lon_v, lat_v
    else:
        for cid, (lat_v, lon_v) in cr_coords.items():
            x_coord_by_cast[cid] = lat_v if x_axis_type == "lat" else lon_v

    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb.active
    col_map = {
        str(cell.value).strip().lower(): cell.column
        for cell in ws[1]
        if cell.value is not None and str(cell.value).strip()
    }
    sc_col = col_map.get("station_cast")
    stn_col = col_map.get("station")
    cst_col = col_map.get("cast")
    depth_col = col_map.get("depth")
    if depth_col is None:
        raise ValueError(f"bottle_list_xlsx 缺少必要欄位 'Depth': {xlsx_path}")
    if sc_col is None and (stn_col is None or cst_col is None):
        raise ValueError(f"bottle_list_xlsx 必須包含 'station_cast' 或 'Station'+'Cast' 欄位: {xlsx_path}")

    points: list[dict] = []
    for row_idx in range(2, ws.max_row + 1):
        d_raw = ws.cell(row_idx, depth_col).value
        if d_raw is None or str(d_raw).strip() == "":
            continue
        if sc_col is not None and ws.cell(row_idx, sc_col).value is not None:
            cid = _normalize_cast_id(ws.cell(row_idx, sc_col).value)
        else:
            cid = _normalize_cast_id(f"{ws.cell(row_idx, stn_col).value}-{ws.cell(row_idx, cst_col).value}")
        if not cid or (selected_set and cid not in selected_set):
            continue
        if cid not in x_coord_by_cast:
            continue
        points.append({
            "Station_Cast": cid,
            "X_Coord": x_coord_by_cast[cid],
            "Depth": float(d_raw),
        })

    out_bp = output_dir / "bottle_points.csv"
    out_bp.parent.mkdir(parents=True, exist_ok=True)
    with open(out_bp, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["Station_Cast", "X_Coord", "Depth"])
        writer.writeheader()
        writer.writerows(points)
    return out_bp


def _clean_stale_outputs(step_id: str, output_dir: Path) -> None:
    """重跑特定步驟前清理可能殘留的舊參數矩陣或圖檔，確保重入冪等性"""
    patterns = {
        "divand": ["diva_int_*.csv", "diva_err_*.csv", "diva_diagnostics.json"],
        "plot": ["section_*.png", "ts_diagram.png"],
    }.get(step_id, [])
    for pat in patterns:
        for old_file in output_dir.glob(pat):
            if old_file.is_file():
                old_file.unlink()


def main():
    parser = argparse.ArgumentParser(description="CTD Section Plotter Master Pipeline")
    parser.add_argument("--config", required=True, help="job_config.json 設定檔路徑")
    parser.add_argument("--step", choices=["all", "cr_parse", "bathy", "cnv", "divand", "plot"], default="all",
                        help="執行特定步驟 (預設: all 全部執行)")
    parser.add_argument("--from", dest="from_step", choices=STAGE_ORDER, default=None,
                        help="從指定步驟開始續跑至結尾 (不可與非 all 的 --step 並用)")
    parser.add_argument("--skip-completed", action="store_true",
                        help="跳過 pipeline_state.json 中設定雜湊一致且產物驗證通過的步驟")
    parser.add_argument("--force-bathy", action="store_true", help="強制重新下載地形")
    parser.add_argument("--quiet", "-q", action="store_true", help="精簡終端輸出，完整日誌寫入 output_dir/logs/")
    parser.add_argument("--json-summary", action="store_true", help="結束時輸出單行結構化 JSON 摘要（隱含 --quiet）")
    args = parser.parse_args()
    quiet = args.quiet or args.json_summary
    total_t0 = time.time()
    step_records: list[dict] = []

    def emit_failure_and_exit(
        failed_step: str,
        error_msg: str,
        exit_code: int = 1,
        log_dir: Path | None = None,
    ) -> None:
        log_file_str = None
        if log_dir is not None:
            launcher_log = log_dir / "launcher.log"
            launcher_log.parent.mkdir(parents=True, exist_ok=True)
            with open(launcher_log, "a", encoding="utf-8", errors="replace") as lf:
                lf.write(f"[{datetime.now(timezone.utc).isoformat()}] [{failed_step}] {error_msg}\n")
            log_file_str = str(launcher_log)
        if args.json_summary:
            print(json.dumps({
                "status": "failed",
                "failed_step": failed_step,
                "error": error_msg,
                "log_file": log_file_str,
                "total_duration_sec": round(time.time() - total_t0, 2),
                "steps": step_records,
            }, ensure_ascii=False))
        else:
            print(f"[ERROR] {error_msg}")
        sys.exit(exit_code)

    if args.from_step and args.step != "all":
        emit_failure_and_exit("launcher", "--step 與 --from 不可同時指定", exit_code=2)

    if args.from_step:
        selected_stages = STAGE_ORDER[STAGE_ORDER.index(args.from_step):]
    elif args.step == "all":
        selected_stages = list(STAGE_ORDER)
    else:
        selected_stages = [args.step]

    cfg_file = Path(args.config).resolve()
    if not cfg_file.exists():
        emit_failure_and_exit("launcher", f"找不到設定檔: {cfg_file}")

    try:
        with open(cfg_file, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            raise ValueError("設定檔根節點必須為 JSON 物件")
    except (json.JSONDecodeError, ValueError, OSError) as exc:
        emit_failure_and_exit("launcher", f"設定檔讀取或解析失敗 ({cfg_file}): {exc}")

    # 若採用集中單一資料夾模式 (data_dir)，自動補齊路徑，但保持原始 job_config.json 唯讀
    try:
        cfg = resolve_data_dir(cfg, cfg_file)
    except FileNotFoundError as exc:
        emit_failure_and_exit("launcher", str(exc))

    if not cfg.get("output_dir"):
        emit_failure_and_exit("launcher", "設定檔缺少 output_dir 且未提供有效的 data_dir")

    output_dir = Path(cfg["output_dir"])
    output_dir.mkdir(parents=True, exist_ok=True)
    logs_dir = output_dir / "logs"
    resolved_cfg_file = output_dir / "resolved_config.json"

    state_path = output_dir / "pipeline_state.json"
    pipeline_state = load_pipeline_state(state_path)
    cfg_hash = compute_config_hash(cfg)

    script_dir = Path(__file__).resolve().parent
    load_env(script_dir)

    rscript_bin = find_executable("Rscript", "RSCRIPT_BIN")
    julia_bin = find_executable("julia", "JULIA_BIN")
    python_bin = sys.executable

    upstream_reran = False

    def mark_step_started_and_invalidate_downstream(step_id: str) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        pipeline_state.setdefault("steps", {})[step_id] = {
            "status": "running",
            "updated_at": now_iso,
            "config_hash": cfg_hash,
        }
        if step_id in STAGE_ORDER:
            idx = STAGE_ORDER.index(step_id)
            for ds in STAGE_ORDER[idx + 1:]:
                if ds in pipeline_state["steps"] and pipeline_state["steps"][ds].get("status") == "ok":
                    pipeline_state["steps"][ds]["status"] = "stale"
        _atomic_write_json(state_path, pipeline_state)

    def can_skip_stage(step_id: str) -> list[str] | None:
        if not args.skip_completed or upstream_reran:
            return None
        if step_id == "bathy" and args.force_bathy:
            return None
        prev = pipeline_state.get("steps", {}).get(step_id)
        if not prev or prev.get("status") != "ok" or prev.get("config_hash") != cfg_hash:
            return None
        try:
            return verify_step_outputs(
                step_id,
                output_dir,
                cfg.get("selected_params"),
                bathy_tif=cfg.get("bathy_tif") or cfg.get("gebco_tif"),
            )
        except OutputVerificationError:
            return None

    # Resume / 跳過 bathy 時，僅在 bathy 檢查點有效的情況下還原其已驗證的 bathy_tif（取代可能被 bathy 拒絕的原始設定）
    bathy_prev = pipeline_state.get("steps", {}).get("bathy", {})
    bathy_checkpoint_valid = (
        bathy_prev.get("status") == "ok"
        and bathy_prev.get("config_hash") == cfg_hash
    )
    if resolved_cfg_file.exists() and not args.force_bathy and bathy_checkpoint_valid:
        if "bathy" not in selected_stages or can_skip_stage("bathy") is not None:
            try:
                prev_resolved = json.loads(resolved_cfg_file.read_text(encoding="utf-8"))
                prev_bathy = prev_resolved.get("bathy_tif")
                if prev_bathy and Path(prev_bathy).exists():
                    cfg["bathy_tif"] = prev_bathy
            except (json.JSONDecodeError, OSError):
                pass
    _atomic_write_json(resolved_cfg_file, cfg)

    def execute_stage(
        step_id: str,
        cmd: list,
        desc: str,
        log_name: str,
        verify: bool = True,
        track_state: bool = True,
        post_cmd: tuple[list, str, str] | None = None,
    ):
        nonlocal upstream_reran
        if track_state:
            skipped_outputs = can_skip_stage(step_id)
            if skipped_outputs is not None:
                if not quiet:
                    print(f"[SKIP] {desc} (檢查點與產物驗證有效)")
                skip_rec = {
                    "step": step_id,
                    "status": "skipped",
                    "duration_sec": 0.0,
                    "log_file": None,
                    "verified_outputs": skipped_outputs,
                }
                if step_id == "divand":
                    diva_warnings, diva_overshoot = read_divand_diagnostics(output_dir)
                    if diva_warnings:
                        skip_rec["warnings"] = diva_warnings
                        skip_rec["divand_overshoot"] = diva_overshoot
                step_records.append(skip_rec)
                return
            upstream_reran = True
            mark_step_started_and_invalidate_downstream(step_id)
            _clean_stale_outputs(step_id, output_dir)

        log_path = logs_dir / log_name
        res = run_cmd(cmd, desc, log_path=log_path, quiet=quiet)
        record = {
            "step": step_id,
            "status": "ok" if res["ok"] else "failed",
            "duration_sec": res["duration_sec"],
            "log_file": res["log_file"],
            "verified_outputs": [],
        }
        now_iso = datetime.now(timezone.utc).isoformat()
        if not res["ok"]:
            record["returncode"] = res["returncode"]
            record["log_tail"] = res["log_tail"]
            step_records.append(record)
            if track_state:
                pipeline_state["steps"][step_id] = {
                    "status": "failed",
                    "updated_at": now_iso,
                    "config_hash": cfg_hash,
                    "returncode": res["returncode"],
                    "log_file": res["log_file"],
                }
                _atomic_write_json(state_path, pipeline_state)
            if args.json_summary:
                print(json.dumps({
                    "status": "failed",
                    "failed_step": step_id,
                    "error": f"{desc} failed (exit {res['returncode']})",
                    "total_duration_sec": round(time.time() - total_t0, 2),
                    "steps": step_records,
                }, ensure_ascii=False))
            sys.exit(res["returncode"])

        if post_cmd is not None:
            p_cmd, p_desc, p_log = post_cmd
            p_res = run_cmd(p_cmd, p_desc, log_path=logs_dir / p_log, quiet=quiet)
            if not p_res["ok"]:
                record["status"] = "failed"
                record["returncode"] = p_res["returncode"]
                record["log_file"] = p_res["log_file"]
                record["log_tail"] = p_res["log_tail"]
                step_records.append(record)
                if track_state:
                    pipeline_state["steps"][step_id] = {
                        "status": "failed",
                        "updated_at": now_iso,
                        "config_hash": cfg_hash,
                        "returncode": p_res["returncode"],
                        "log_file": p_res["log_file"],
                    }
                    _atomic_write_json(state_path, pipeline_state)
                if args.json_summary:
                    print(json.dumps({
                        "status": "failed",
                        "failed_step": step_id,
                        "error": f"{p_desc} failed (exit {p_res['returncode']})",
                        "total_duration_sec": round(time.time() - total_t0, 2),
                        "steps": step_records,
                    }, ensure_ascii=False))
                sys.exit(p_res["returncode"])

        if verify:
            try:
                record["verified_outputs"] = verify_step_outputs(
                    step_id,
                    output_dir,
                    cfg.get("selected_params"),
                    enable_ts_diagram=cfg.get("enable_ts_diagram"),
                )
            except OutputVerificationError as exc:
                record["status"] = "verification_failed"
                record["error"] = str(exc)
                step_records.append(record)
                if track_state:
                    pipeline_state["steps"][step_id] = {
                        "status": "verification_failed",
                        "updated_at": now_iso,
                        "config_hash": cfg_hash,
                        "error": str(exc),
                        "log_file": res["log_file"],
                    }
                    _atomic_write_json(state_path, pipeline_state)
                if args.json_summary:
                    print(json.dumps({
                        "status": "failed",
                        "failed_step": step_id,
                        "error": str(exc),
                        "total_duration_sec": round(time.time() - total_t0, 2),
                        "steps": step_records,
                    }, ensure_ascii=False))
                else:
                    print(f"[ERROR] 產物校驗失敗 ({step_id}): {exc}")
                sys.exit(1)

        if step_id == "divand":
            diva_warnings, diva_overshoot = read_divand_diagnostics(output_dir)
            if diva_warnings:
                record["warnings"] = diva_warnings
                record["divand_overshoot"] = diva_overshoot
                if not quiet:
                    for w in diva_warnings:
                        print(f"[WARN] {w}")

        if track_state:
            pipeline_state["steps"][step_id] = {
                "status": "ok",
                "updated_at": now_iso,
                "config_hash": cfg_hash,
                "verified_outputs": record["verified_outputs"],
                "log_file": res["log_file"],
            }
            _atomic_write_json(state_path, pipeline_state)
        step_records.append(record)

    # Step 0: CR Table Word 檔解析 (若需要或明確指定 --step cr_parse)
    cr_doc = cfg.get("cr_table_doc")
    cr_csv = cfg.get("cr_table_csv")
    if cr_csv and Path(cr_csv).suffix.lower() in {".doc", ".docx"}:
        cr_doc = cr_csv
        cr_csv = None
    out_csv = output_dir / "cr_metadata.csv"
    if "cr_parse" in selected_stages and not cr_doc:
        emit_failure_and_exit("cr_parse", "找不到可解析的 CR Table Word 檔 (請設定 cr_table_doc 或將 cr_table_csv 指向 .doc/.docx)", log_dir=logs_dir)
    if cr_doc and ("cr_parse" in selected_stages or (not cr_csv or not Path(cr_csv).exists())):
        if "cr_parse" in selected_stages or not out_csv.exists():
            parse_py = script_dir / "parse_cr_table.py"
            parse_cmd = [python_bin, str(parse_py), "--input", str(cr_doc), "--output", str(out_csv)]
            if cfg.get("cr_year") is not None:
                parse_cmd.extend(["--year", str(cfg["cr_year"])])
            execute_stage(
                "cr_parse",
                parse_cmd,
                "Step 0: 解析 CR Table Word 表格",
                "cr_parse.log",
            )
        cfg["cr_table_csv"] = str(out_csv)
        _atomic_write_json(resolved_cfg_file, cfg)
        cfg_hash = compute_config_hash(cfg)

    # Step 0.5: 地形下載與航線檢核圖
    if "bathy" in selected_stages:
        bathy_py = script_dir / "download_bathymetry.py"
        cmd = [sys.executable, str(bathy_py), "--config", str(resolved_cfg_file)]
        if args.force_bathy:
            cmd.append("--force")
        execute_stage("bathy", cmd, "Step 0.5: 海床地形下載與測站航線圖繪製", "bathy.log")
        if resolved_cfg_file.exists():
            try:
                updated_cfg = json.loads(resolved_cfg_file.read_text(encoding="utf-8"))
                if updated_cfg.get("bathy_tif"):
                    cfg["bathy_tif"] = updated_cfg["bathy_tif"]
            except (json.JSONDecodeError, OSError):
                pass

    # Step 1: CTD 轉檔與 1m 網格化
    if "cnv" in selected_stages:
        sbe_mode = str(cfg.get("sbe_processing_mode") or "standard_sbe").strip().lower()
        if sbe_mode not in {"standard_sbe", "datcnv_only"}:
            raise ValueError(f"不支援的 sbe_processing_mode: {sbe_mode!r}（僅支援 standard_sbe 或 datcnv_only）")
        cnv_py = script_dir / "process_ctd_cnv.py"
        execute_stage(
            "cnv",
            [sys.executable, str(cnv_py), "--config", str(resolved_cfg_file)],
            f"Step 1: CTD 轉檔 ({sbe_mode})、下放濾除與 1m 網格標準化",
            "cnv.log",
        )

    # Step 2: Julia DIVAnd 變分內插
    if "divand" in selected_stages:
        divand_skipped = can_skip_stage("divand") is not None
        if not divand_skipped:
            ensure_jl = script_dir / "ensure_julia_divand.py"
            execute_stage(
                "divand_env",
                [sys.executable, str(ensure_jl)],
                "Step 2.1: 檢核 Julia 與 DIVAnd 環境",
                "divand_env.log",
                verify=False,
                track_state=False,
            )

        diva_jl = script_dir / "run_divand_section.jl"
        execute_stage(
            "divand",
            [julia_bin, str(diva_jl), str(cfg["output_dir"])],
            "Step 2.2: 執行 Julia DIVAnd 二維變分內插與誤差計算",
            "divand.log",
        )

    # Step 3: ODV 出版級斷面繪圖
    if "plot" in selected_stages:
        if cfg.get("bottle_list_xlsx") and not cfg.get("bottle_points_csv") and can_skip_stage("plot") is None:
            try:
                bp_csv = extract_bottle_points_from_xlsx(cfg, cfg_file, output_dir)
                cfg["bottle_points_csv"] = str(bp_csv).replace("\\", "/")
                _atomic_write_json(resolved_cfg_file, cfg)
            except Exception as exc:
                emit_failure_and_exit("plot", f"自動擷取 bottle_points.csv 失敗: {exc}", log_dir=logs_dir)
        plot_r = script_dir / "plot_ctd_section.R"
        ts_post_cmd = None
        if should_generate_ts_diagram(output_dir, cfg.get("selected_params"), cfg.get("enable_ts_diagram")):
            ts_r = script_dir / "plot_ts_diagram.R"
            ts_post_cmd = (
                [rscript_bin, str(ts_r), "--config", str(resolved_cfg_file)],
                "Step 3.2: 繪製 T-S 溫鹽水團分佈圖",
                "plot_ts.log",
            )
        execute_stage(
            "plot",
            [rscript_bin, str(plot_r), "--config", str(resolved_cfg_file)],
            "Step 3: 繪製出版級 ODV 斷面圖",
            "plot.log",
            post_cmd=ts_post_cmd,
        )

    total_dt = round(time.time() - total_t0, 2)
    divand_state = pipeline_state.get("steps", {}).get("divand", {})
    divand_checkpoint_valid = (
        divand_state.get("status") == "ok"
        and divand_state.get("config_hash") == cfg_hash
    )
    if "divand" in selected_stages or divand_checkpoint_valid:
        summary_warnings, divand_overshoot = read_divand_diagnostics(output_dir)
    else:
        summary_warnings, divand_overshoot = [], {}
    if args.json_summary:
        print(json.dumps({
            "status": "ok",
            "output_dir": str(output_dir),
            "total_duration_sec": total_dt,
            "warnings": summary_warnings,
            "divand_overshoot": divand_overshoot,
            "steps": step_records,
        }, ensure_ascii=False))
    elif not quiet:
        print(f"\n[DONE] 全流程執行完成 (總耗時: {total_dt:.1f} 秒, 成果目錄: {output_dir})")


if __name__ == "__main__":
    main()
