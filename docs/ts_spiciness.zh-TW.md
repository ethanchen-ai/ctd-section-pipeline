# T–S 溫鹽圖與等密度面辣度 ($\pi$) 科學方法與實作

[English](ts_spiciness.md) | **繁體中文**

本文件說明 `scripts/plot_ts_diagram.py` 之科學方法與實作細節，該腳本負責產出出版級溫鹽圖 (T–S Diagram) 與等密度面辣度 (Isopycnal Spiciness, $\pi$) 雙面板診斷圖 (`ts_diagram.png`) [1], [2]。

---

## 1. 雙面板架構設計

- **面板 (a) — T–S 溫鹽圖與上游水團包絡線**：
  - 繪製實用鹽度 ($S$, psu) 對現場溫度 ($T$, °C) 散佈與各測站垂直軌跡，點位依水深 (m) 著色，並於海表點標註測站名稱。
  - 疊加每隔 $0.5\text{ kg/m}^3$ 之位密異常 ($\sigma_\theta$, kg/m³) 等值線，並以虛線凸顯關鍵等密度面 ($23.0, 24.6, 26.6\text{ kg/m}^3$)。
  - 啟用 `ts_upstream_envelope` 時，繪製具半透明填色與清晰外框之上游水團參考包絡線，並於左下角嵌入具備真實 $1/\cos(\text{lat})$ 地理長寬比、海岸線、測站斷面與上游參考點位之位置小地圖。
- **面板 (b) — 等密度面辣度 ($\pi$) 對位密異常 ($\sigma_\theta$)**（可由 `enable_spiciness_panel` 控制，預設為 `true`）：
  - 將水團溫鹽結構投影至正交之 $(\pi, \sigma_\theta)$ 座標系，使同一等密度面上的暖高鹽與冷低鹽水體差異能被直接量化區分。
  - 面板圖例維持簡潔的純測站名稱 (`Stations`)，定量診斷數值則完整匯出至 CSV 報表。

---

## 2. 熱力學參數計算

`scripts/plot_ts_diagram.py` 內的 `compute_sigma_and_spice()` 支援兩種熱力學計算後端：

1. **TEOS-10（`gsw`，環境已安裝時優先採用）** [3]：
   - 透過 `gsw.SA_from_SP` 與 `gsw.CT_from_t` 將實用鹽度 $S_P$ 與現場溫度 $t$ 轉換為絕對鹽度 ($S_A$) 與保守溫度 ($\Theta$) [3]。
   - 計算參考海表壓力之位密異常 $\sigma_0$ (`gsw.sigma0`) [3] 與等密度面辣度 $\pi_0$ (`gsw.spiciness0`) [2], [3]。
2. **純 NumPy UNESCO EOS-80 + Flament (2002) 備援（零額外套件相依）** [1], [4]：
   - 當環境未安裝 `gsw` 時，依 Bryden (1973) 絕熱溫度梯度多項式與 4 階 Runge–Kutta 積分求得位溫 $\theta$ [5]，再以 UNESCO EOS-80 1 大氣壓狀態方程式計算位密異常 $\sigma_\theta$ (`unesco_sigma0`) [4]。
   - 採用 Flament (2002) 五階多項式計算等密度面辣度 $\pi(\theta, S)$ (`flament_spiciness`) [1]，確保在標準科學 Python 環境下無須額外安裝套件即可開箱即用。

---

## 3. 上游參考包絡線與連續等密度面異常診斷

### 包絡線建構（`build_upstream_envelopes`）
- 讀取 `ts_upstream_ref_csv`（預設為 `references/ne_taiwan_upstream_summer_ts.csv`），依 `water_mass` 分組（支援任意自訂 `water_mass` 名稱，亦相容無 `water_mass` 欄位之舊版單一水團 CSV）。
- 於各參考測站重疊之 $\sigma_\theta$ 區間內建立 100 點等間距密度網格並內插，逐密度層擷取 $[S_{\min}, S_{\max}]$ 、 $[\pi_{\min}, \pi_{\max}]$ 邊界與等密度面中位數曲線 ( $S_{\text{med}}, \pi_{\text{med}}$ )，再以高斯核函數平滑化（`bw = 0.12`）。
- 當觀測最低鹽度 $\ge 33.20\text{ psu}$ 時，自動略過低鹽沖淡水羽流包絡線（`CDW` / `CCW_CDW`）。

### 連續等密度面異常計算（`compute_multi_wm_metrics`）
針對 `env_stats` 中的每一組 `(Station_Cast, water_mass)` 配對，`plot_ts_diagram.py` 皆會於該測站與參考水團重疊之 $\sigma_\theta$ 區間內進行評估（不強制套用 `Depth >= 50 m` 門檻，使淺海測站能完整比對 `TSW` 等淺層水團，而深海測站亦能涵蓋完整的密度重疊範圍），並相對於該水團平滑後之中位數曲線計算連續異常指標：
- **平均等密度面辣度異常 (`mean_dpi`, $\Delta\pi$)**： $\text{mean}(\pi_{\text{obs}}(\sigma_\theta) - \pi_{\text{med,ref}}(\sigma_\theta))$ ，用以量化沿等密度面之淡化冷卻 ( $\Delta\pi < 0$ ) 或增溫增鹽 ( $\Delta\pi > 0$ ) 程度。
- **平均等密度面鹽度異常 (`mean_dS`, $\Delta S$)**： $\text{mean}(S_{\text{obs}}(\sigma_\theta) - S_{\text{med,ref}}(\sigma_\theta))$ 。
- 將所有 `(Station_Cast, water_mass)` 組合（`Station_Cast`、`water_mass`、`n_points`、`sigma_min`、`sigma_max`、`mean_dpi`、`mean_dS`）匯出至 `output/ts_spiciness_metrics.csv`（若無重疊密度點位則記錄 `n_points = 0` 與 `NaN`）；面板 (b) 圖例則維持純測站名稱以保持版面清晰。

> **科學方法說明**：上述指標（`mean_dpi`、`mean_dS`）為相對於指定基準水團中位數曲線的**連續等密度面異常診斷量**，並非質量守恆之水團混合比例；若需定量估算端元混合比例，應採用最佳多參數分析 (OMP) [6]。

---

## 4. 參考文獻

1. Flament, P. (2002). A state variable for characterizing water masses and their diffusive stability: spiciness. *Progress in Oceanography*, 54(1–4), 493–501. https://doi.org/10.1016/S0079-6611(02)00065-4
2. McDougall, T. J., & Krzysik, O. A. (2015). Spiciness. *Journal of Marine Research*, 73(5), 141–152. https://doi.org/10.1357/002224015816665589
3. IOC, SCOR, and IAPSO (2010). *The international thermodynamic equation of seawater – 2010: Calculation and use of thermodynamic properties*. IOC Manuals and Guides No. 56, UNESCO.
4. Fofonoff, N. P., & Millard, R. C. Jr. (1983). *Algorithms for computation of fundamental properties of seawater*. UNESCO Technical Papers in Marine Science No. 44.
5. Bryden, H. L. (1973). New polynomials for thermal expansion, adiabatic temperature gradient and potential temperature of sea water. *Deep Sea Research and Oceanographic Abstracts*, 20(4), 401–408. https://doi.org/10.1016/0011-7471(73)90063-6
6. Tomczak, M. (1981). A multi-parameter extension of temperature/salinity diagram techniques for the analysis of non-isopycnal mixing. *Progress in Oceanography*, 10(3), 147–171. https://doi.org/10.1016/0079-6611(81)90010-0
