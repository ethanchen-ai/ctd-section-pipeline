# CTD 斷面繪圖成果交付報告 (Delivery Report Template)

本次 CTD 轉檔與二維變分斷面內插繪圖已全數完成，產出清單與數據對照如下：

---

### 一、測站與點位檢核表
完整檢核檔案：`[station_check.csv](file:///<output_dir>/station_check.csv)`

| 測站 (Cast) | 日期 時間 | 緯度 (°N) | 經度 (°E) | CR 水深 (m) | 地形水深 (m) | 最大下放深度 (m) |
|---|---|---|---|---|---|---|
| {{STATION_ROWS}} |

---

### 二、產出檔案清單

1. **原始轉換與 1m 剖面資料**：
   - 轉檔 CNV 目錄：`[cnv/](file:///<output_dir>/cnv/)`
   - 1m 標準化剖面：`[ctd_1m_profiles.csv](file:///<output_dir>/ctd_1m_profiles.csv)`
   - 測站摘要表：`[station_summary.csv](file:///<output_dir>/station_summary.csv)`
   - 參數動態極值表：`[param_ranges.json](file:///<output_dir>/param_ranges.json)`

2. **地形與航線圖**：
   - 測站航線圖：`![station_map](file:///<output_dir>/station_map.png)`
   - 地形 GeoTIFF：`[<bathy_tif_name>](file:///<output_dir>/<bathy_tif_name>)`

3. **Julia DIVAnd 變分內插矩陣**：
   - 空間網格：`[diva_xgrid.csv](file:///<output_dir>/diva_xgrid.csv)`、`[diva_ygrid.csv](file:///<output_dir>/diva_ygrid.csv)`
   - 水體遮罩：`[diva_mask.csv](file:///<output_dir>/diva_mask.csv)`
   - 內插值與誤差矩陣：`diva_int_<param>.csv`、`diva_err_<param>.csv`

4. **出版級斷面圖檔 (ODV 配色, 300 DPI)**：
   - **合併總圖**：`![combined](file:///<output_dir>/section_ALL_combined.png)`
   - **T–S 與等密度面辣度圖**（啟用 `enable_ts_diagram` 時）：`[ts_diagram.png](file:///<output_dir>/ts_diagram.png)`
   - **獨立參數圖**：
     - Temperature: `[section_temperature.png](file:///<output_dir>/section_temperature.png)`
     - Salinity: `[section_salinity.png](file:///<output_dir>/section_salinity.png)`
     - Fluorescence: `[section_fluorescence.png](file:///<output_dir>/section_fluorescence.png)`
     - Dissolved Oxygen: `[section_oxygen.png](file:///<output_dir>/section_oxygen.png)`
     - PAR: `[section_par.png](file:///<output_dir>/section_par.png)`
     - Beam Transmission: `[section_beamTransmission.png](file:///<output_dir>/section_beamTransmission.png)`
     - Density $\sigma_\theta$: `[section_sigmaTheta.png](file:///<output_dir>/section_sigmaTheta.png)`


---

### 三、交付前獨立驗收檢核（Evidence Checklist）

- [ ] `<output_dir>/pipeline_state.json` 所有執行步驟狀態為 `ok` 且無 `verification_failed`
- [ ] `station_summary.csv` 測站數與深度範圍符合使用者確認清單
- [ ] `section_ALL_combined.png` 與各參數 `section_<param>.png` 檔案存在、非空且已檢視成像無誤
