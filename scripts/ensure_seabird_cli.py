#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ensure_seabird_cli.py
檢查系統是否已安裝 Sea-Bird SBE Data Processing (DatCnvW.exe)。
- --check         : 回傳 JSON 顯示是否已安裝、執行檔路徑與官方手動下載頁面網址。
- --install-local : 當使用者從 https://www.seabird.com/software#software-listing 下載 SBE Data Processing
                    並回報 AI 後，若尚未執行安裝檔，可自動於 Downloads / Desktop 尋找 SBE_Data_Processing.zip
                    或 SBEDataProcessing*.exe 並完成解壓與安裝。
"""

import argparse
import glob
import json
import os
import subprocess
import tempfile
import zipfile

SBE_SOFTWARE_PAGE = "https://www.seabird.com/software#software-listing"

CANDIDATE_DIRS = [
    r"C:\Program Files (x86)\Sea-Bird\SBEDataProcessing-Win32",
    r"C:\Program Files\Sea-Bird\SBEDataProcessing-Win32",
    os.path.expanduser(r"~\AppData\Local\Sea-Bird\SBEDataProcessing-Win32"),
]


def find_datcnv():
    for d in CANDIDATE_DIRS:
        exe = os.path.join(d, "DatCnvW.exe")
        if os.path.isfile(exe):
            return exe
    return None


def find_local_downloaded_package():
    search_dirs = [
        os.path.expanduser("~/Downloads"),
        os.path.expanduser("~/Desktop"),
    ]
    patterns = [
        "*SBE*Data*Processing*.zip",
        "*SBEDataProcessing*.exe",
        "*SBE*Data*Processing*.exe",
    ]
    found_files = []
    for d in search_dirs:
        if os.path.isdir(d):
            for pat in patterns:
                found_files.extend(glob.glob(os.path.join(d, pat)))
    found_files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return found_files[0] if found_files else None


def install_from_local(pkg_path=None):
    found = find_datcnv()
    if found:
        return found

    if not pkg_path:
        pkg_path = find_local_downloaded_package()
    if not pkg_path or not os.path.isfile(pkg_path):
        raise FileNotFoundError(
            f"找不到已下載的 SBE Data Processing 安裝包，請先至 {SBE_SOFTWARE_PAGE} 下載 SBE Data Processing。"
        )

    work_dir = os.path.join(tempfile.gettempdir(), "sbe_install")
    os.makedirs(work_dir, exist_ok=True)

    exe_files = []
    if pkg_path.lower().endswith(".zip"):
        print(f"正在解壓縮: {pkg_path} -> {work_dir}")
        with zipfile.ZipFile(pkg_path, "r") as zf:
            zf.extractall(work_dir)
        for root, _, files in os.walk(work_dir):
            for fn in files:
                if fn.lower().endswith(".exe"):
                    exe_files.append(os.path.join(root, fn))
    elif pkg_path.lower().endswith(".exe"):
        exe_files.append(pkg_path)

    if exe_files:
        installer = exe_files[0]
        for silent_args in [["/S", "/v/qn"], ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], ["/s"], []]:
            try:
                cmd = [installer] + silent_args
                print("執行安裝指令:", " ".join(cmd))
                subprocess.run(cmd, check=False, timeout=180)
                found = find_datcnv()
                if found:
                    print(f"[完成] DatCnvW.exe 已安裝於: {found}")
                    return found
            except Exception as e:
                print(f"嘗試參數 {silent_args} 失敗: {e}")

    found = find_datcnv()
    if found:
        return found
    raise RuntimeError(f"已執行安裝檔 ({pkg_path})，但尚未在預設路徑偵測到 DatCnvW.exe。")


def main():
    parser = argparse.ArgumentParser(description="Check Sea-Bird SBE Data Processing CLI status.")
    parser.add_argument("--check", action="store_true", help="檢查是否已安裝 DatCnvW.exe")
    parser.add_argument("--install-local", action="store_true", help="從使用者下載資料夾解壓並安裝 SBE Data Processing")
    parser.add_argument("--pkg", default=None, help="指定已下載的 .zip 或 .exe 路徑")
    args = parser.parse_args()

    if args.install_local:
        exe = install_from_local(args.pkg)
        print(json.dumps({"installed": True, "datcnv_path": exe}, ensure_ascii=False))
        return

    exe = find_datcnv()
    local_pkg = find_local_downloaded_package()
    res = {
        "installed": exe is not None,
        "datcnv_path": exe,
        "local_downloaded_installer": local_pkg,
        "manual_download_url": SBE_SOFTWARE_PAGE,
        "instruction": (
            f"請前往 {SBE_SOFTWARE_PAGE} 下載『SBE Data Processing』（並安裝或保留於 Downloads 資料夾），完成後回報 AI。"
            if exe is None else "已安裝 SBE Data Processing。"
        ),
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
