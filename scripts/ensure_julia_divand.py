#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check and ensure Julia and DIVAnd.jl / DelimitedFiles packages are available."""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys


def find_julia_bin() -> str | None:
    """Locate the Julia executable from JULIA_BIN, PATH, or standard Windows install locations."""
    env_bin = os.environ.get("JULIA_BIN", "").strip()
    if env_bin and os.path.isfile(env_bin):
        return os.path.abspath(env_bin)

    which_bin = shutil.which("julia")
    if which_bin and os.path.isfile(which_bin):
        return os.path.abspath(which_bin)

    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            candidates = sorted(
                glob.glob(os.path.join(local_app, "Programs", "Julia*", "bin", "julia.exe"))
            )
            winapps = os.path.join(local_app, "Microsoft", "WindowsApps", "julia.exe")
            if os.path.isfile(winapps):
                candidates.append(winapps)
            candidates = [c for c in candidates if os.path.isfile(c)]
            if candidates:
                return os.path.abspath(candidates[-1])
    return None


def ensure_julia_and_divand() -> str:
    """Ensure Julia and DIVAnd.jl + DelimitedFiles are installed and return the Julia binary path."""
    julia_bin = find_julia_bin()

    if julia_bin is None:
        if os.name != "nt":
            raise RuntimeError(
                "找不到 Julia 執行檔，請安裝 Julia (https://julialang.org/downloads/) 並加入 PATH。"
            )
        print("[DIVAnd Setup] 系統中未偵測到 Julia，正在透過 winget 自動安裝 Julia...", flush=True)
        res = subprocess.run(
            [
                "winget",
                "install",
                "Julialang.Julia",
                "--accept-source-agreements",
                "--accept-package-agreements",
                "--silent",
            ],
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                "無法透過 winget 自動安裝 Julia，請確認網路連線或手動安裝 Julia (https://julialang.org/downloads/)。"
            )
        julia_bin = find_julia_bin()
        if julia_bin is None:
            raise RuntimeError("Julia 安裝完成但無法在預設路徑找到 julia.exe，請重新啟動終端機。")

    print(f"[DIVAnd Setup] 使用 Julia 執行檔: {julia_bin}", flush=True)
    jl_expr = (
        'using Pkg; '
        'for p in ["DIVAnd", "DelimitedFiles"]; '
        'if Base.find_package(p) === nothing; println("Installing ", p, "..."); Pkg.add(p); end; '
        'end; '
        'using DIVAnd; println("DIVAND_READY")'
    )
    proc = subprocess.run(
        [julia_bin, "-e", jl_expr],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
    if proc.returncode != 0 or "DIVAND_READY" not in combined:
        raise RuntimeError(f"Julia DIVAnd 套件檢核或安裝失敗，輸出訊息：\n{combined}")

    print("[DIVAnd Setup] Julia 與 DIVAnd.jl 環境已就緒！", flush=True)
    return julia_bin


def main() -> int:
    bin_path = ensure_julia_and_divand()
    print(f"JULIA_BIN={bin_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
