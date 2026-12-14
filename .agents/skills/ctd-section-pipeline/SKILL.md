---
name: ctd-section-pipeline
description: >-
  Convert raw Sea-Bird CTD data (.hex/.XMLCON or .cnv) with technician CR Table (.doc/.docx)
  metadata into standardized 1m profiles, perform 2D variational interpolation using Julia DIVAnd,
  and plot publication-quality ODV-style spatial or temporal ocean section contour maps for any sea region.
  TRIGGER when: user asks to convert CTD files (.hex/.cnv), parse CR table Word docs, perform DIVAnd interpolation,
  or plot oceanographic CTD vertical section/contour profiles.
  DO NOT TRIGGER when: task involves non-CTD ocean data (e.g. ADCP current vectors, satellite SST imagery, Argo floats).
---

# CTD 自動轉檔與標準斷面圖繪製 (CTD Section Pipeline)

本 Skill 作為 Agent 決策與工作流的唯一核心入口，提供全海域通用的標準端到端作業流程：將 CTD 水下觀測數據結合技術人員手抄 CR Table（Word 檔 Metadata），透過互動式預檢、地形自動下載、Julia `DIVAnd` 二維變分插值與 ODV 標準配色，繪製出版級之空間斷面圖或時間序列剖面圖。

---

## 關鍵防呆與守則 (Guardrails)

1. **CR Table 坐標最高優先**：CTD 儀器內部 NMEA 經緯度與時間常有缺漏或未校正，必須以技術人員現場手抄 CR Table 紀錄為唯一基準。
2. **轉檔前點位地圖檢核 (Pre-flight Map Verification)**：轉檔前必須先依 Metadata 繪製「測站航線圖」與「水深比對表」，向使用者展示並確認點位與 Cast 無誤後，方可開始轉檔。
3. **單站單 Cast 原則（空間斷面）**：空間斷面每個測站僅能納入 1 個下放 Cast；若有單站多 Cast，必須詢問使用者選定。
4. **物理極限邊界防護**：透光率（Beam Transmission）上限強制為 $100\%$；PAR、螢光與溶氧下限強制為 $0$。
5. **Sea-Bird CLI 語法規範**：呼叫 `DatCnvW.exe` 參數開關嚴禁使用冒號（應使用 `/p"..." /c"..." /i"..." /o"..." /f"..." /s`），避免引發 Windows Modal Dialog 卡死。

---

## 核心工作流程 (Main Workflow)

```mermaid
flowchart LR
    S0["Step 0: 讀取 CR Table 與資料預檢"] --> S05["Step 0.5: 下載地形與確認航線地圖"]
    S05 --> S1["Step 1: CTD 轉檔與 1m 網格化"]
    S1 --> S2["Step 2: Julia DIVAnd 變分內插"]
    S2 --> S3["Step 3: ODV 出版級斷面圖繪製"]
```

### Step 0：資料盤點與互動確認 (Pre-flight Alignment)
1. **模式判定**：
   - **極簡模式（推薦）**：使用者僅需提供包含 Word 手抄表、CTD 檔與（選填）GEBCO 地形檔的資料夾路徑 `data_dir`。系統將自動辨識相關檔案並預設輸出至 `<data_dir>/output`。
   - **自訂模式**：依需求細緻指定 `ctd_dir`、`cr_table_csv`、`output_dir` 等欄位。
2. **解析 CR Table**：呼叫 [`scripts/parse_cr_table.py`](./scripts/parse_cr_table.py) 將 Word 手抄表轉為 `cr_metadata.csv`。
3. **掃描感測器與 CLI**：執行 [`scripts/process_ctd_cnv.R`](./scripts/process_ctd_cnv.R) `--inspect "<ctd_dir>"`。
4. **互動提問**：依 [`templates/preflight_questions_template.md`](./templates/preflight_questions_template.md) 向使用者確認 Cast、參數與 X 軸設定，並填入 `job_config.json`（參考 [`templates/job_config_template.json`](./templates/job_config_template.json)）。若缺 Sea-Bird CLI，指引使用者至官方下載。詳細原則參閱 [`references/guidelines.md`](./references/guidelines.md)。

### Step 0.5：地形下載與測站確認 (Bathymetry & Map)
1. **執行地形下載**：優先調用 GEBCO 2023（備援 NOAA ETOPO 2022）：
   ```powershell
   Rscript "<skill_dir>/scripts/download_bathymetry.R" --config "<work_dir>/job_config.json"
   ```
2. **驗證與展示**：以 `read_file` 呈現 `station_map.png` 與 `station_check.csv`，由使用者確認點位與水深合理性。

### Step 1：CTD 轉檔與 1m 剖面對齊 (Conversion & Binning)
1. **條件式轉檔**：已有 `.cnv` 直接讀取；若為 `.hex` 則自動產生 `DatCnv.psa` 並呼叫 `DatCnvW.exe`。
2. **網格化與下放擷取**：
   ```powershell
   Rscript "<skill_dir>/scripts/process_ctd_cnv.R" --config "<work_dir>/job_config.json"
   ```
   產出 `ctd_1m_profiles.csv`、`station_summary.csv` 與動態邊界 `param_ranges.json`。

### Step 2：Julia `DIVAnd` 二維變分空間/時間內插
1. **環境檢核**：調用 [`scripts/ensure_julia_divand.R`](./scripts/ensure_julia_divand.R) 確保 Julia 與 `DIVAnd.jl` 已安裝。
2. **執行二維變分計算**：
   ```powershell
   julia "<skill_dir>/scripts/run_divand_section.jl" "<work_dir>/job_config.json"
   ```
   輸出各參數之背景均值中心化內插值 `diva_int_<param>.csv` 與 CPME 誤差矩陣 `diva_err_<param>.csv`。

### Step 3：ODV 出版級斷面圖繪製與交付
1. **繪製斷面圖**：
   ```powershell
   Rscript "<skill_dir>/scripts/plot_ctd_section.R" --config "<work_dir>/job_config.json"
   ```
   依 GEBCO 海床地形遮罩、CPME 誤差外推遮蔽、海面上方引線測站標籤、各站實測下放軌跡細虛線（Max_Cast_Depth）進行高解析度出圖。
2. **成果交付**：依 [`templates/report_template.md`](./templates/report_template.md) 格式彙整交付成果，並以 `read_file` 顯示產出圖檔。

> [!TIP]
> **一鍵式主調度執行 (Master CLI)**：
> 亦可直接執行主調度腳本自動串聯全流程（支援分步調用與 Docker 容器化）：
> ```powershell
> python "<skill_dir>/scripts/run_pipeline.py" --config "<work_dir>/job_config.json" [--step all|bathy|cnv|divand|plot]
> ```

---

## 模組目錄映射 (Progressive Loading Map)

| 模組分類 | 路徑 | 職責與內容說明 |
|---|---|---|
| **知識規範** | [`references/guidelines.md`](./references/guidelines.md) | CR 表坐標規範、Pre-flight 決策樹、Sea-Bird CLI 除錯、DIVAnd 參數準則、ODV 色階標準 |
| **輸入模板** | [`templates/job_config_template.json`](./templates/job_config_template.json) | 標準作業參數設定檔樣板（支援 custom_bm、bottle_points） |
| **提問模板** | [`templates/preflight_questions_template.md`](./templates/preflight_questions_template.md) | 轉檔前 Q0 ~ Q3 互動提問格式 |
| **輸出模板** | [`templates/report_template.md`](./templates/report_template.md) | 斷面圖交付與測站驗證報告模板 |
| **執行工具** | [`scripts/`](./scripts/) | 解析、轉檔、地形下載、內插與繪圖之獨立自動化腳本 |
