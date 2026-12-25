# CTD 轉檔與繪圖前互動確認提問模板 (Pre-flight Questions Template)

當掃描完 CTD 目錄與 CR Table 後，Agent 應依序組織以下確認清單向使用者提出確認：

---

### 【系統檢核】
- [ ] **Sea-Bird CLI 狀態**：執行 `python scripts/ensure_seabird_cli.py --check` 確認 7 步驟 CLI 模組（`standard_sbe` 模式：`DatCnvW` → `FilterW` → `AlignCTDW` → `CellTMW` → `LoopEditW` → `DeriveW` → `BinAvgW`）是否已就緒？（若僅處理預先平均之資料可改用 `datcnv_only`；若未安裝請至 `https://www.seabird.com/software#software-listing` 下載，詳見 [`docs/sbe_processing.md`](../docs/sbe_processing.md)）
- [ ] **CR Table 狀態**：是否已讀取技術人員手抄經緯度與水深？

---

### 【確認問題清單】

#### Q1. 測站與 Cast 選擇
- **全測站分布預覽圖（空間斷面選站參考）**：請先檢視 [`all_stations_map.png`](file:///<work_dir>/all_stations_map.png) 確認各測站相對位置。
- **斷面類型**：本次繪圖為「空間變化斷面（跨測站）」還是「單站時間變化序列」？
- **測站名單**：預計納入哪些測站？（例如：St.6 ~ St.12）
- **多 Cast 抉擇**：若單一測站具有多個 Cast（如下表所示），請問各站選用哪一個？
  | 測站 | 可用 Cast | 施放時間 | 最大深度 (m) | 備註 |
  |---|---|---|---|---|
  | St.9 | 9-1, 9-2, 9-3, 9-4 | 13:04, 13:52, 14:37, 19:02 | 100, 100, 100, 100 | 推薦選用白天 9-3 |

#### Q2. 感測器參數選擇
偵測到可用感測器如下，請問本次要轉換並繪製哪些參數？
- [ ] `temperature`：溫度 (°C)
- [ ] `salinity`：實用鹽度 (psu)
- [ ] `fluorescence`：葉綠素螢光 (mg/m³)
- [ ] `oxygen`：溶氧量 (mg/L)
- [ ] `par`：光合有效輻射 (μE/m²/s)
- [ ] `beamTransmission`：透光率 (%)
- [ ] `sigmaTheta`：位密差 σθ (kg/m³)

#### Q3. 斷面坐標軸與深度範圍
- **橫軸 (X 軸)**：
  - 空間斷面：請選擇「經度 (`lon`)」、「緯度 (`lat`)」或「沿測線累積距離 (`dist`)」。
  - 時間變化：以「施放時間 (`time`)」為軸。
- **最大繪圖深度**：預設為實測最深層（或指定例如 `150 m`、`250 m`）。

