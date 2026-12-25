# CTD Section Plotter 專業規範與判斷指引 (Guidelines & Knowledge Base)

本文檔存放本 Skill 之詳細水文資料處理規範、判斷準則、技術背景與 Edge Cases 處理邏輯，供 Agent 於各階段按需查閱。

---

## 1. CR Table Metadata vs. CTD NMEA 經緯度規範

- **背景與優先級**：
  - CTD 水下儀器原始檔（`.hex` / `.cnv`）中所夾帶之船載 NMEA GPS 經緯度與系統時間，在實際出海作業時常因船載訊號中斷、未校時或甲板單元初始化問題而出現缺漏、時間跳轉或固定在預設經緯度。
  - 海洋調查技術人員在甲板作業現場手抄之 **CR Table（Word 檔 `.doc` / `.docx`）** 為最高優先級之真實基準（包含實測水深 `Bottom_Depth`、各 Cast 施放起訖時間、真實經緯度與鋼纜放長深度）。
- **處理原則**：
  - 必須優先調用 [`scripts/parse_cr_table.py`](../scripts/parse_cr_table.py) 擷取結構化資料。
  - 後續所有斷面 X 軸座標、海床水深校準與標籤皆以 CR Table 之真實觀測值為準。

---

## 2. 轉檔前互動式決策邏輯 (Pre-flight Decision Logic)

在執行任何重度計算或轉檔前，必須嚴格依照以下邏輯與使用者對齊（可參考 [`templates/preflight_questions_template.md`](../templates/preflight_questions_template.md)）：

```mermaid
flowchart TD
    Scan[掃描 CTD 資料夾與 CR Table] --> Q0{是否需要轉 .hex 且未裝 DatCnvW?}
    Q0 -- 是 --> GuideSBE[指引使用者至 Sea-Bird 官網下載 SBE Data Processing]
    GuideSBE --> Recheck[使用者回報後重新檢驗]
    Recheck --> Q1
    Q0 -- 否 --> Q1{確認斷面形態}
    Q1 -->|空間斷面| Spatial[多站橫跨海域: 每站僅能選 1 個 Cast]
    Q1 -->|時間序列| Temporal[單站多 Cast: 依時間排序剖面]
    Spatial --> Q2[列出可用感測器參數供勾選]
    Temporal --> Q2
    Q2 --> Q3{確認橫軸與最大深度}
    Q3 -->|空間| XType[選擇 經度 lon / 緯度 lat / 累積距離 dist]
    Q3 -->|時間| TType[橫軸固定為 施放時間 Time]
```

### 測站與 Cast 篩選原則
1. **單站單 Cast 原則（空間斷面）**：
   - 空間斷面每個測站代表海域中的一個地理點位，若資料夾中同一測站有多次施放（如 `9-1` 表層測試、`9-2` 失敗、`9-3` 正式下放），必須列出各 Cast 時間與下放深度，由使用者確認選取最完整的下放段（Downcast）。
2. **白天 vs. 夜晚 Cast**：
   - 若使用者指定「白天 Cast」或「夜間 Cast」，應比對 CR Table 之 `Start_Time`（白天一般為 06:00 ~ 18:00）。

---

## 3. Sea-Bird CLI 7 步驟處理鏈與呼叫規範 (詳細請參閱 docs/sbe_processing.zh-TW.md)

- **處理模式與 7 步驟鏈**：
  - 執行前可用 `python scripts/ensure_seabird_cli.py --check` 檢核所有 7 個模組（`DatCnvW`, `FilterW`, `AlignCTDW`, `CellTMW`, `LoopEditW`, `DeriveW`, `BinAvgW`）。
  - `standard_sbe`（預設）依序執行 7 步驟處理鏈，並依 `.XMLCON` 動態偵測感測器（無 SBE 43 溶氧感測器之測站亦不會失敗），最終以 `BinAvgW` (`BinType=2`, meters) 完成 1 m 分層；`datcnv_only` 僅執行 `DatCnvW.exe`。詳細規範與官方手冊連結請參閱 [`docs/sbe_processing.zh-TW.md`](../docs/sbe_processing.zh-TW.md)。
- **命令列語法禁忌**：
  - Sea-Bird Windows CLI 工具之參數開關 **嚴禁使用冒號**！
  - **正確語法**：
    ```powershell
    DatCnvW.exe /p"<psa_path>" /c"<xmlcon_path>" /i"<hex_path>" /o"<out_dir>" /f"<out_name>" /s
    ```
  - **錯誤語法**：`/c:"..."` 或 `/p:"..."` 會被 Sea-Bird 解析為包含冒號的非法檔名，導致背景跳出無窮等待的 GUI 錯誤對話框（Modal Dialog）而卡死行程（`process_ctd_cnv.py` 亦內建純 Python `ctypes` Win32 對話框擷取與逾時保護）。
- **自動 PSA 生成規範 (`DatCnv.psa`)**：
  - `Depth`（`CalcID="17"`）內部必須包含 `<Latitude value="25.000000" />` 子元素。
  - `PAR/Logarithmic, Satlantic` 之 `CalcID="201"`、`UnitID="-1"`，必須包含 `<PAR_Units value="0" />`。
  - 若 PSA 格式不符合 XML 序列化要求，`DatCnvW.exe` 會跳出 `Program Setup File Serialization Error (Bad elements: CalcArray)`。

---

## 4. 地形資料來源優先級與匹配準則 (Bathymetry Priority)

1. **來源優先級**：
   - **第 1 優先**：使用者指定之 `bathy_tif` 或 `gebco_tif`，支援 [GEBCO 2023](https://www.gebco.net/data_and_products/gridded_bathymetry_data/) 全球 15 角秒網格（GeoTIFF / NetCDF）。
   - **第 2 優先**：自動連線網路裁切 GEBCO Cloud-Optimized GeoTIFF 或全球公開海床網格。
   - **第 3 備援**：連線 NOAA ERDDAP 下載 ETOPO 2022 15″ 格網（`ETOPO_2022_v1_15s`）。
2. **實測水深錨定與海床遮罩準則 (Seafloor Masking & Ground Truth Calibration)**：
   - 以 CR Table 之船載測深實測值（`Bottom_Depth`）動態校準公開海床地形，確保斷面圖海床線與現場實測水深完全一致。
   - 繪圖時僅遮蔽真實海床以下岩層；海床上方未採樣水層保持 DIVAnd 自然二維變分同化，並在無地形處由 CPME 誤差邊界呈現自然圓弧擴散。

---

## 5. Julia `DIVAnd` 二維變分內插規範 (詳細請參閱 docs/divand_algorithm.zh-TW.md)

- **演算法核心與參數文件**：詳細數學目標函數、參數設定與海洋物理考量，請參閱 [Julia DIVAnd 演算法與參數解析文件](../docs/divand_algorithm.zh-TW.md)。
- **背景均值中心化 (Anomaly Inversion)**：
  - 在變分分析前先扣除該參數之觀測平均值 $v_{\text{anom}} = v_{\text{obs}} - \bar{v}$，完成內插後再補回 $\bar{v}$。這能確保如鹽度（約 34.5 psu）在觀測邊緣平滑收斂至環境均值，避免邊界震盪。
- **相關長度 (Correlation Lengths)**：
  - 水平長度 $L_x$：動態設為橫軸跨距之 15%（$\text{span}_x \times 0.15$），且不小於網格間距之 3 倍。
  - 垂直長度 $L_y$：預設 $18 \sim 20\text{ m}$（溫鹽/溶氧 $20\text{ m}$，葉綠素/PAR $18\text{ m}$ 以抑制光學高頻雜訊並避免底部過早斷點）。
- **CPME 誤差遮罩**：
  - 利用 `DIVAnd_cpme` 計算預報誤差矩陣，凡誤差值超過門檻（預設 `cpme_limit = 0.35`）之外推區域自動以 `NA` 遮蔽，在開闊外海呈現平滑圓弧邊界。

---

## 6. ODV 繪圖規範與物理邊界防護

- **經典 ODV 配色**：
  - 使用由冷至暖的 7 色漸層：`#feb483`, `#d31f2a`, `#ffc000`, `#27ab19`, `#0db5e6`, `#7139fe`, `#d16cfa`。
- **物理邊界保護（強制 Clamp）**：
  - **透光率 (Beam Transmission)**：上限絕對不可超過 $100\%$。
  - **光量子 (PAR)、螢光 (Fluorescence)、溶氧 (Oxygen)**：下限絕對不可小於 $0$。
- **等值線標記防呆**：
  - 表層 $5\text{ m}$ 以內排除等值線數值標籤，防止頂部邊界與測站引線堆疊。
  - 測站標籤（`St.X`）統一排列於水表上方之負水深白色區域，以垂直引線指向海表。

