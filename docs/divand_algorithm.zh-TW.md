# Julia DIVAnd 演算法與參數解析 (DIVAnd Algorithm & Parameters Guide)

[English](divand_algorithm.md) | **繁體中文**

> **Ocean Data View (ODV)** 核心二維變分同化內插原理、目標泛函與感測器最佳實踐參數指南。

---

## 1. 什麼是 DIVAnd？

**DIVAnd (Data-Interpolating Variational Analysis in n-dimensions)** 是由比利時列日大學地球物理流體力學實驗室（GHER, University of Liège）主導研發的高效變分插值方法，同時也是國際權威海洋學軟體 **Ocean Data View (ODV)** 所採用的預設空間內插核心演算法。

### 為何 ODV 與海洋界採用 DIVAnd 而非傳統客觀分析 (OA)？
- **運算複雜度革命**：傳統客觀分析（Objective Analysis / Kriging）需要對 $N \times N$ 的稠密協方差矩陣求逆，計算複雜度高達 $\mathcal{O}(N^3)$ 級別。當觀測點數量龐大時極易耗盡記憶體且速度緩慢。
- **稀疏矩陣求解**：DIVAnd 將內插問題轉化為求解連續介質變分最優化問題，在有限差分網格上求解稀疏線性系統，運算複雜度降至 $\mathcal{O}(M)$ ($M$ 為輸出網格數)，**計算速度提升數百倍** [1]。
- **物理邊界融合**：傳統方法難以處理複雜海岸線與水下地形，常導致水文訊號穿越半島或穿透海床；DIVAnd 透過有限差分算子，能**自然將海床岩石定義為不透性 Neumann 邊界條件** ($\alpha_{bc} = 2$) [1]。

---

## 2. 數學目標函數 (Cost Function)

DIVAnd 透過最小化目標泛函 $J(\phi)$ 來求解最優平滑水文場 $\phi(\mathbf{x})$ [1]：

$$J(\phi) = \sum_{i=1}^{N} \frac{\left(\phi(\mathbf{x}_i) - d_i\right)^2}{\epsilon^2 \sigma_i^2} + \int_{\Omega} \left[ \alpha_0 \phi^2 + \alpha_1 \|\nabla \phi\|^2 + \alpha_2 (\Delta \phi)^2 + \dots \right] d\Omega$$

- **資料擬合項（Data Misfit）**：第一項約束解 $\phi$ 盡可能逼近實測值 $d_i$ ，其中 $\epsilon^2$ 為觀測誤差與背景誤差的方差比率。
- **平滑正則項（Smoothness Regularization）**：積分項懲罰流場的空間一階梯度 ($\nabla \phi$) 與二階拉普拉斯曲率 ($\Delta \phi$)，確保在無測站數據的深水層自然平滑過渡，不產生非物理性的數值震盪。

---

## 3. 核心參數與物理意義

| 參數名稱 | 程式設定變數 | 預設建議值 | 物理意涵與調整指南 |
| :--- | :--- | :--- | :--- |
| **水平相關長度** | `len_x_ratio` | `0.24`（`<= 6` 站）/ `0.15`（`> 6` 站） | 控制測站在水平斷面上的影響距離（$L_x = \text{span}_x \times \text{ratio}$）。測站數 `<= 6` 時自動放寬至 `0.24`，避免稀疏斷面深水層出現牛眼效應。 |
| **垂直相關長度** | `len_y_m` | `15.0 ~ 20.0 m` | 控制水深垂直方向的混合與關聯尺度。溫鹽大尺度建議 18~20m；葉綠素建議 15~18m。過短 ($< 10\text{ m}$) 易引發光學噪聲水平條紋。 |
| **觀測誤差比** | `epsilon2` ($\epsilon^2$) | `0.02 ~ 0.05` | 訊噪比倒數（$\epsilon^2 = 1/\text{SNR}$）。溫度預設 `0.02`（對應 ODV $\text{SNR} = 50$）；鹽度與光學感測器預設 `0.05` 以強化平滑抑制噪聲。 |
| **海床邊界條件** | `alphabc` | `2` (Neumann) | 設定為 2 代表 $\partial \phi / \partial n = 0$ (海床為固態不透水邊界)。防止海水水文訊號非物理性洩漏至海床岩層內。 |
| **相對預報誤差門檻** | `cpme_limit` | `0.35` | DIVAnd 產出的 CPME (Cutoff for Relative Error；程式亦相容 `cpme_threshold`)。超過此門檻之開闊外推海域視為不可信水體，自動呈現圓弧自然擴散邊界。 |

---

## 4. 各水文感測器參數最佳配置表

針對不同物理特性的海洋感測器，本系統於 `process_ctd_cnv.py` 動態生成專屬的 `diva_settings.csv`：

| 水文參數 | 長度比率 (`len_x_ratio`) | 垂直長度 (`len_y_m`) | 誤差比 (`epsilon2`) | 海洋動力學考量 |
| :--- | :---: | :---: | :---: | :--- |
| **溫度 (Temperature)** | `0.24`（`<= 6` 站）/ `0.15`（`> 6` 站） | `15.0 m` | `0.02` | 對應 ODV $\text{SNR} = 50$，保留斜溫層鋒面銳利度並消除稀疏斷面深水牛眼效應。 |
| **鹽度 (Salinity)** | `0.24`（`<= 6` 站）/ `0.15`（`> 6` 站） | `20.0 m` | `0.05` | 水團大規模平流特徵，大相關尺度有助於穩定鹽度核心。 |
| **葉綠素螢光 (Fluorescence)** | `0.24`（`<= 6` 站）/ `0.15`（`> 6` 站） | `18.0 m` | `0.05` | 抑制水中懸浮顆粒造成的 1m 高頻噪訊，忠實呈現真光層 DCM 峰值。 |
| **光量子 (PAR)** | `0.24`（`<= 6` 站）/ `0.15`（`> 6` 站） | `18.0 m` | `0.05` | 表層指數衰減特性，配合 18m 平滑可避免測站底部因誤差過早斷點。 |
| **溶氧 (Dissolved Oxygen)** | `0.24`（`<= 6` 站）/ `0.15`（`> 6` 站） | `20.0 m` | `0.05` | 呈現表層飽和帶與深水最低含氧層（OMZ）之宏觀分佈。 |

---

## 5. 參考文獻 (References)

1. Barth, A., Beckers, J. M., Troupin, C., Alvera-Azcárate, A., & Vandenbulcke, L. (2014). *divand-1.0: n-dimensional variational analysis of irregularly located observations*. **Geoscientific Model Development**, 7(1), 225–241. https://doi.org/10.5194/gmd-7-225-2014
2. **DIVAnd.jl 官方儲存庫**: [https://github.com/gher-ulg/DIVAnd.jl](https://github.com/gher-ulg/DIVAnd.jl)
3. **Ocean Data View (ODV) 官網**: [https://odv.awi.de/](https://odv.awi.de/)
