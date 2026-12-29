# CTD Section Pipeline (CTD 垂直斷面圖自動化繪製系統)

[English](./README.md) | **繁體中文** | [官方網站](https://ethanchen-ai.github.io/ctd-section-pipeline/zh-tw/)

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Julia: >= 1.9](https://img.shields.io/badge/Julia-%3E%3D%201.9-purple.svg)](https://julialang.org/)
[![Python: >= 3.8](https://img.shields.io/badge/Python-%3E%3D%203.8-brightgreen.svg)](https://www.python.org/)

一套專為 AI Agent 與命令列設計的端到端水文管線，能將原始 Sea-Bird CTD 觀測檔與技術員手抄 CR 表自動轉為出版級海洋垂直斷面圖與 T–S 溫鹽圖。

## 為什麼需要這套管線

本管線讓 AI Agent 能端到端調度 Sea-Bird SBE Data Processing 標準轉檔流程，並以可重現的 Python + Julia ([`DIVAnd`](docs/divand_algorithm.zh-TW.md)) 自動化工作流取代人工操作 Ocean Data View (ODV) 進行網格內插與出圖，同時將所有原始觀測數據保留於本機運算。

---

## 核心特色

1. **結合 CR Table**：自動解析技術員手抄表（`.doc` / `.docx`），精準校正測站經緯度、施放時間，並以船載測深實測值動態錨定海床。
2. **載入公開海床地形**：支援原生讀取 [GEBCO 2023/2024](https://www.gebco.net/data_and_products/gridded_bathymetry_data/) 全球 15 角秒高解析度海床網格（透過 `gebco_nc` / `gebco_tif` / `BATHYMETRY_CACHE_DIR` 讀取 NetCDF `.nc` 或 GeoTIFF `.tif`，無需 GDAL），無覆蓋時自動聯網下載 NOAA CoastWatch 15 角秒 `GEBCO_2020.nc` / `srtm15plus.nc`（僅於雙備援皆失敗時回退至粗解析度 ETOPO1）。
3. **嚴謹內插法 (ODV 核心演算法)**：採用與國際權威海洋學軟體 Ocean Data View (ODV) 相同的 [Julia DIVAnd](docs/divand_algorithm.zh-TW.md)（二維變分同化分析）方法，將海床作為實體邊界，無地形處保持圓形自然擴散。
4. **ODV 視覺化與統一期刊樣式**：呈現國際海洋學標準 ODV 經典 7 色色階、整數化等值線與色階端點（`extend="both"`）、深炭灰海床遮罩（`#3a3a3a`），並透過 `scripts/plot_style.py` 統一三張圖表之 `St.<N>` 測站命名與經緯度刻度格式。
5. **本地運算與隱私保護**：AI Agent 僅負責解析需求並產出設定檔，所有 CTD 原始觀測數據與密集變分計算全留在本機執行，確保未出版之科研數據不外洩。

---

## 目錄結構說明

```
ctd-section-pipeline/
├── Dockerfile               # [Docker] 容器化環境映像檔 (Python + Julia)
├── compose.yml              # [Docker Compose] 一鍵容器化執行配置
├── .env.example             # 外部路徑與直譯器設定樣板
├── SKILL.md                 # Agent 主決策大腦 (含觸發時機與核心 Workflow)
├── docs/                    # 專案詳細演算法與技術說明文件
│   ├── divand_algorithm.md  # Julia DIVAnd 演算法與參數解析 (English)
│   ├── divand_algorithm.zh-TW.md # Julia DIVAnd 演算法與參數解析 (繁體中文)
│   ├── sbe_processing.md    # Sea-Bird CLI 整合與防呆機制 (English)
│   ├── sbe_processing.zh-TW.md # Sea-Bird CLI 整合與防呆機制 (繁體中文)
│   └── images/              # 中文工作流與檢核圖解
├── examples/                # 公開測試範例
│   └── odb_ctd15moa/        # 北台灣陸棚至黑潮 5 站 .hex + .XMLCON 與 ODB-CTD15MOA-CR.docx
├── references/              # 領域知識庫 (資料優先級、CLI 除錯、上游水團包絡線)
│   ├── guidelines.md
│   └── ne_taiwan_upstream_summer_ts.csv
├── templates/               # 輸入輸出格式樣板
│   ├── job_config_template.json
│   ├── preflight_questions_template.md
│   └── report_template.md
└── scripts/                 # 自動化工具腳本
    ├── run_pipeline.py      # [一鍵調度] 主入口 CLI，依序自動執行全流程
    ├── parse_cr_table.py    # Word 檔手抄 CR 表解析 (.docx 跨平台原生)
    ├── fill_bottle_list.py  # 採樣瓶紀錄表自動填寫與 bottle_points.csv 匯出
    ├── download_bathymetry.py# ETOPO/GEBCO 地形下載與測站航線圖繪製
    ├── ensure_seabird_cli.py # Sea-Bird CLI 探測與離線解壓
    ├── process_ctd_cnv.py    # SBE 轉檔、下放濾除與 1m 網格化
    ├── ensure_julia_divand.py# Julia 與 DIVAnd.jl 套件自檢
    ├── run_divand_section.jl# Julia 二維變分插值 (支援各參數專屬長度設定)
    ├── plot_style.py        # 跨圖表共用期刊樣式、St.<N> 命名與經緯度刻度格式
    ├── plot_ctd_section.py  # ODV 斷面圖出圖 (Pure Python + Matplotlib)
    └── plot_ts_diagram.py   # T-S 與等密度面單面板圖 (含多水團上游包絡線與位置小圖)
```

---

## 如何讓 AI 代理 (Agent) 協助你？

本專案支援無縫導入 ChatGPT、Claude 或支援客製化 Skill 的 AI 程式碼助理（如 Antigravity / Cursor）。你可以透過以下步驟讓 AI 代理協助你規劃任務：

1. **上傳能力定義**：將本專案的 `SKILL.md` 與 `templates/preflight_questions_template.md` 提供給 AI Agent。
2. **啟動互動指引**：對 AI 輸入指令：
   > 「請載入 `ctd-section-pipeline` 技能，並引導我設定本次水文斷面圖任務。」
3. **對話式參數確認**：AI 會根據範本主動向你確認關鍵條件（例如：航次名稱、欲繪製之測站 Cast 範圍、感測器參數清單、X 軸投影基準與水深上限等），並為你自動生成結構完整的 `job_config.json`。
4. **本機一鍵執行**：將 AI 產生的 `job_config.json` 儲存於本機工作目錄，透過本機 CLI 或 Docker 一鍵啟動管線產出出版級圖表，享受 AI 輔助規劃與本地隱私運算的雙重優勢。

---

## 安裝與前置需求

- **執行環境**：需 Python 3.8+ 與 Julia 1.9+，或透過 [`compose.yml`](./compose.yml) 使用 Docker。`.docx` CR Table 支援 Windows / macOS / Linux / Docker 跨平台原生解析；僅舊版 `.doc` 需 Windows Microsoft Word 與 `pywin32`。
- **Sea-Bird `.hex` 轉檔工具（`.cnv` 檔免安裝）**：若輸入為原始 `.hex` 檔，需於 Windows 安裝 **Sea-Bird SBE Data Processing**（[官方下載頁面](https://www.seabird.com/software#software-listing)），並可執行以下指令檢查 7 步驟 CLI 模組狀態：
  ```bash
  python scripts/ensure_seabird_cli.py --check
  ```
  - `sbe_processing_mode: "standard_sbe"`（預設，依 [Sea-Bird SBE Data Processing 7.26.8 手冊](https://242648281.fs1.hubspotusercontent-na2.net/hubfs/242648281/Product%20Assets/SBE%2049/Manuals/manual-Seassoft_DataProcessing_7268.pdf)，詳見 [`docs/sbe_processing.zh-TW.md`](./docs/sbe_processing.zh-TW.md)）：依序執行 7 步驟 CLI 鏈（`DatCnvW` → `FilterW` → `AlignCTDW` → `CellTMW` → `LoopEditW` → `DeriveW` → `BinAvgW`），預設使用內建 `templates/psa/`（或以 `sbe_psa_dir` 指定自訂 `.psa` 目錄）。
  - `sbe_processing_mode: "datcnv_only"`：保留舊版／快速檢視單步 `DatCnvW.exe` 轉檔（預先平均之氣候態資料如 `examples/odb_ctd15moa/job_config.json` 明確設為此模式）。

---

## 系統架構與檢核流程圖解

![CTD Section Pipeline 端到端工作流程](./docs/images/CTD-section-workflow.png)

![CTD Section Pipeline 自動化品質檢核與防呆泳道圖](./docs/images/CTD-checks-swimlane.png)

---

## 三步快速上手指南

本專案採用**「單一資料夾集中管理」**原則，不需要手動設定繁雜的路徑：

### 步驟 1：把本次航次需要的檔案放進同一個資料夾
建立一個資料夾（例如 `./cruise_data`），把需要處理的檔案全部放進去：
- **手抄 CR 表**（`.doc` 或 `.docx`）
- **CTD 原始檔**（`.hex` / `.XMLCON` 或已轉好的 `.cnv`）
- *(選填)* **海床地形檔**（若有自備 `GEBCO_2023.tif` 或 `.nc` 也直接放這，沒放會自動聯網下載）

---

### 步驟 2：填寫極簡設定 (`job_config.json`)
在專案根目錄打開 `job_config.json`，只需指定這個資料夾與你想畫的測站 Cast：

```json
{
  "data_dir": "./cruise_data",
  "selected_casts": ["6-2", "7-2", "8-2", "9-3", "10-2"]
}
```
> **全自動偵測**：程式會自動在 `data_dir` 裡辨識 Word 手抄表與 CTD 檔；產出的圖片也會自動存進 `./cruise_data/output/`。

---

### 步驟 3：在終端機輸入一行指令出圖！
開啟終端機（PowerShell 或 Command Prompt），切換至本專案目錄並執行：

```bash
python scripts/run_pipeline.py --config ./job_config.json
```

執行完成後，打開 `./cruise_data/output/` 資料夾查看成果圖表：
- **`section_ALL_combined.png`**：所有選定參數的出版級合併大圖（包含溫、鹽、螢光、溶氧等）。

### 執行測試

```bash
# 快速純 Python 單元與繪圖冒煙測試（免 Julia）
python -m unittest tests.test_plot_smoke tests.test_process_ctd_cnv tests.test_run_pipeline tests.test_parse_cr_table tests.test_fill_bottle_list

# Julia DIVAnd 變分內插契約測試（需 Julia 與 DIVAnd.jl）
python -m unittest tests.test_julia_divand_smoke
```
- **`section_<參數名稱>.png`**：各參數獨立的高解析度斷面圖。
- **`ts_diagram.png`**：當資料同時具備溫度與鹽度時，自動由 `scripts/plot_ts_diagram.py` 產出 T–S 溫鹽圖（含多水團上游包絡線、$\sigma_\theta$ 等密度線與自動位置小地圖；完整參數見 [`templates/job_config_template.json`](./templates/job_config_template.json)、範例端元見 [`examples/odb_ctd15moa/README.md`](./examples/odb_ctd15moa/README.md)）。預設上游包絡線會自動檢查測站是否位於東北台灣（`23.5–27.5°N`、`119.5–124.5°E`）與夏季（6–8 月，ODB `ctd15moa` `time_period=15`），超出範圍時自動略過，亦可透過 `ts_upstream_ref_csv` 或 `ts_upstream_envelope: true` 覆寫。
- **`station_map.png`**：包含海床地形與航線測站點位的分布確認圖。

> **進階功能**：`run_divand_section.jl` 對 `par` 與 `fluorescence` 自動採用對數空間變分內插並於 `diva_diagnostics.json` 區分 `physical_violation` 與 `mild_overshoot`；`job_config.json` 支援 `bottle_list_xlsx` 於 `plot` 前自動擷取 `bottle_points.csv`；`scripts/fill_bottle_list.py --allow-partial` 支援航次尚未全數採樣完成時僅填入已存在測站。

### 公開範例資料集（ODB `ctd15moa` 夏季氣候態：北台灣陸棚至黑潮斷面）

專案內附以國科會海洋學門資料庫（ODB）`ctd15moa` 夏季氣候態（`time_period = 15`，6–8 月）製作的 5 站 `.hex` + `.XMLCON` 範例（[`examples/odb_ctd15moa/`](./examples/odb_ctd15moa/README.md)）：
```bash
python scripts/run_pipeline.py --config examples/odb_ctd15moa/job_config.json --step all --json-summary
```

註：本範例僅含局部小樣本（5 站與少數上游參考網格），完整資料請自 ODB 官網（https://www.odb.ntu.edu.tw/ctd/ctd15moa/）下載。Citation：Ocean Data Bank, National Science and Technology Council (https://www.odb.ntu.edu.tw/), DOI: https://doi.org/10.5281/zenodo.7512112。

---

### 進階技巧

#### 僅微調繪圖（跳過轉檔與 DIVAnd 運算）
若你只想微調繪圖設定或色階，不想重新轉檔與重新跑 DIVAnd 運算，加上 `--step plot` 即可在數秒內極速重新出圖：
```bash
python scripts/run_pipeline.py --config ./job_config.json --step plot
```

#### Docker 容器化執行 (免裝本機 Python/Julia)
如果不想在主機安裝 Python 與 Julia 環境，可透過 Docker 執行（預設讀取 `./job_config.json`）。`.docx` 檔可在 Windows / macOS / Linux / Docker 跨平台原生解析（免 Word COM）；僅舊版 `.doc` 需先於 Windows 透過 Word COM 產出 `cr_metadata.csv`（或轉存為 `.docx`）。此外 Linux 容器無法執行 Windows 版 Sea-Bird `DatCnvW.exe`，使用 Docker 時請提供已轉檔的 `.cnv` 檔：
```bash
docker compose up --build
```
或使用標準 Docker 命令：
```bash
docker build -t ctd-section-pipeline .
docker run --rm -v $(pwd):/workspace ctd-section-pipeline --config ./job_config.json
```

---

## 授權條款 (License)
本專案依 [MIT License](LICENSE) 條款開源發布。
