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

import os
import sys
import time
import json
import argparse
import shutil
import subprocess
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


def run_cmd(cmd, desc: str):
    """執行外部命令並計時"""
    print(f"\n==================================================")
    print(f"[>] 正在執行: {desc}")
    print(f"    指令: {' '.join(str(c) for c in cmd)}")
    print(f"==================================================")
    t0 = time.time()
    res = subprocess.run(cmd)
    dt = time.time() - t0
    if res.returncode != 0:
        print(f"[ERROR] {desc} (結束代碼: {res.returncode}, 耗時: {dt:.1f} 秒)")
        sys.exit(res.returncode)
    print(f"[OK] {desc} (耗時: {dt:.1f} 秒)")


def resolve_data_dir(cfg: dict, cfg_file: Path) -> dict:
    """
    支援極簡單一資料夾模式 (data_dir)：
    使用者只需將手抄 Word 表、CTD 檔、(選填) GEBCO 地形檔丟入同一資料夾，
    程式會自動搜尋並補齊所有對應欄位與輸出路徑。
    """
    if "data_dir" in cfg and cfg["data_dir"]:
        data_p = Path(cfg["data_dir"]).resolve()
        if not data_p.exists():
            sys.exit(f"錯誤: 找不到指定的資料資料夾: {data_p}")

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

        # 寫回以確保 R 與 Julia 腳本能讀取完整路徑
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)

    return cfg


def main():
    parser = argparse.ArgumentParser(description="CTD Section Plotter Master Pipeline")
    parser.add_argument("--config", required=True, help="job_config.json 設定檔路徑")
    parser.add_argument("--step", choices=["all", "bathy", "cnv", "divand", "plot"], default="all",
                        help="執行特定步驟 (預設: all 全部執行)")
    parser.add_argument("--force-bathy", action="store_true", help="強制重新下載地形")
    args = parser.parse_args()

    cfg_file = Path(args.config).resolve()
    if not cfg_file.exists():
        sys.exit(f"錯誤: 找不到設定檔: {cfg_file}")

    with open(cfg_file, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    # 若採用集中單一資料夾模式 (data_dir)，自動補齊路徑
    cfg = resolve_data_dir(cfg, cfg_file)

    script_dir = Path(__file__).resolve().parent
    load_env(script_dir)

    rscript_bin = find_executable("Rscript", "RSCRIPT_BIN")
    julia_bin = find_executable("julia", "JULIA_BIN")
    python_bin = sys.executable

    total_t0 = time.time()

    # Step 0: CR Table Word 檔解析 (若需要)
    cr_doc = cfg.get("cr_table_doc")
    cr_csv = cfg.get("cr_table_csv")
    if cr_doc and (not cr_csv or not Path(cr_csv).exists()):
        out_csv = Path(cfg["output_dir"]) / "cr_metadata.csv"
        out_csv.parent.mkdir(parents=True, exist_ok=True)
        parse_py = script_dir / "parse_cr_table.py"
        run_cmd([python_bin, str(parse_py), "--input", str(cr_doc), "--output", str(out_csv)],
                "Step 0: 解析 CR Table Word 表格")
        cfg["cr_table_csv"] = str(out_csv)
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)

    # Step 0.5: 地形下載與航線檢核圖
    if args.step in ["all", "bathy"]:
        bathy_r = script_dir / "download_bathymetry.R"
        cmd = [rscript_bin, str(bathy_r), "--config", str(cfg_file)]
        if args.force_bathy:
            cmd.append("--force")
        run_cmd(cmd, "Step 0.5: 海床地形下載與測站航線圖繪製")

    # Step 1: CTD 轉檔與 1m 網格化
    if args.step in ["all", "cnv"]:
        cnv_r = script_dir / "process_ctd_cnv.R"
        run_cmd([rscript_bin, str(cnv_r), "--config", str(cfg_file)],
                "Step 1: CTD 轉檔、下放濾除與 1m 網格標準化")

    # Step 2: Julia DIVAnd 變分內插
    if args.step in ["all", "divand"]:
        # 檢核 Julia 與 DIVAnd.jl 套件
        ensure_jl = script_dir / "ensure_julia_divand.R"
        run_cmd([rscript_bin, str(ensure_jl)], "Step 2.1: 檢核 Julia 與 DIVAnd 環境")

        diva_jl = script_dir / "run_divand_section.jl"
        run_cmd([julia_bin, str(diva_jl), str(cfg["output_dir"])],
                "Step 2.2: 執行 Julia DIVAnd 二維變分內插與誤差計算")

    # Step 3: ODV 出版級斷面繪圖
    if args.step in ["all", "plot"]:
        plot_r = script_dir / "plot_ctd_section.R"
        run_cmd([rscript_bin, str(plot_r), "--config", str(cfg_file)],
                "Step 3: 繪製出版級 ODV 斷面圖")

    total_dt = time.time() - total_t0
    print(f"\n🎉 [全流程執行完成] 總耗時: {total_dt:.1f} 秒！")
    print(f"   所有成果圖表儲存於: {cfg.get('output_dir')}\n")


if __name__ == "__main__":
    main()
