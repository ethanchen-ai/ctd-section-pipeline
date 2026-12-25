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
  - 於圖例中顯示各測站相對於上游水團包絡線之命中率與平均辣度異常。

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

## 3. 上游參考包絡線與測站水團親和度量化

### 包絡線建構（`build_upstream_envelopes`）
- 讀取 `ts_upstream_ref_csv`（預設為 `references/ne_taiwan_upstream_summer_ts.csv`），依 `water_mass` 分組（支援任意自訂 `water_mass` 名稱，亦相容無 `water_mass` 欄位之舊版單一水團 CSV）。
- 於各參考測站重疊之 $\sigma_\theta$ 區間內建立 100 點等間距密度網格並內插，逐密度層擷取 $[S_{\min}, S_{\max}]$ 與 $[\pi_{\min}, \pi_{\max}]$ 邊界，再以高斯核函數平滑化（`bw = 0.12`）。
- 當觀測最低鹽度 $\ge 33.20\text{ psu}$ 時，自動略過低鹽沖淡水羽流包絡線（`CDW` / `CCW_CDW`）。

### 測站水團親和度計算（`compute_multi_wm_metrics`）
針對每個測站（對深層／大洋水團如 `Kuroshio` 與 `SCSW`，當測站具備深層資料時僅評估 `Depth >= 50 m` 或 $\sigma_\theta \ge 23.0\text{ kg/m}^3$ 之觀測點）：
- **包絡線命中率（`%`）**：測站觀測點落於該水團 $[S_{\min}(\sigma_\theta), S_{\max}(\sigma_\theta)]$ 包絡線內的比例。
- **平均等密度面辣度異常 ($\Delta\pi$)**：測站 $\pi$ 相對於 `Kuroshio` $[\pi_{\min}(\sigma_\theta), \pi_{\max}(\sigma_\theta)]$ 包絡線之平均有號偏移量 (落於包絡線內記為 $0$)，用以量化相對於上游黑潮核心之淡化冷卻 ($\Delta\pi < 0$) 或增溫增鹽 ($\Delta\pi > 0$) 程度。

---

## 4. 參考文獻

1. Flament, P. (2002). A state variable for characterizing water masses and their diffusive stability: spiciness. *Progress in Oceanography*, 54(1–4), 493–501. https://doi.org/10.1016/S0079-6611(02)00065-4
2. McDougall, T. J., & Krzysik, O. A. (2015). Spiciness. *Journal of Marine Research*, 73(5), 141–152. https://doi.org/10.1357/002224015816665589
3. IOC, SCOR, and IAPSO (2010). *The international thermodynamic equation of seawater – 2010: Calculation and use of thermodynamic properties*. IOC Manuals and Guides No. 56, UNESCO.
4. Fofonoff, N. P., & Millard, R. C. Jr. (1983). *Algorithms for computation of fundamental properties of seawater*. UNESCO Technical Papers in Marine Science No. 44.
5. Bryden, H. L. (1973). New polynomials for thermal expansion, adiabatic temperature gradient and potential temperature of sea water. *Deep Sea Research and Oceanographic Abstracts*, 20(4), 401–408. https://doi.org/10.1016/0011-7471(73)90063-6
