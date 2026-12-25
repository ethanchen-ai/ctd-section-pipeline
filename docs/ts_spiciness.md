# T–S Diagram & Isopycnal Spiciness Methodology

**English** | [繁體中文](ts_spiciness.zh-TW.md)

This document describes the scientific methodology and implementation of `scripts/plot_ts_diagram.py`, which generates publication-ready Temperature–Salinity (T–S) and isopycnal spiciness ($\pi$) diagnostics (`ts_diagram.png`) [1], [2].

---

## 1. Dual-Panel Design

- **Panel (a) — T–S Diagram & Upstream Envelopes**:
  - Plots practical salinity ($S$, psu) vs. in-situ temperature ($T$, °C) colored by depth (m), with surface-to-bottom cast trajectories and surface station tags.
  - Overlays potential density anomaly ($\sigma_\theta$, kg/m³) contours at $0.5\text{ kg/m}^3$ intervals and highlighted key isopycnals ($23.0, 24.6, 26.6\text{ kg/m}^3$).
  - Renders translucent, outlined upstream water-mass reference envelopes when `ts_upstream_envelope` is enabled, plus a lower-left geographic inset map with true $1/\cos(\text{lat})$ aspect ratio, coastlines, station transect, and upstream reference locations.
- **Panel (b) — Isopycnal Spiciness ($\pi$) vs. $\sigma_\theta$** (optional via `enable_spiciness_panel`, default `true`):
  - Projects water-mass thermohaline structure onto orthogonal $(\pi, \sigma_\theta)$ coordinates so warm/salty vs. cool/fresh variations along the same isopycnal are directly separated.
  - Displays a clean station-only legend (`Stations`) to keep the plot uncluttered while quantitative diagnostics are exported to CSV.

---

## 2. Thermodynamic Computation

`compute_sigma_and_spice()` in `scripts/plot_ts_diagram.py` supports two thermodynamic backends:

1. **TEOS-10 (`gsw`, preferred when installed)** [3]:
   - Converts practical salinity $S_P$ and in-situ temperature $t$ to Absolute Salinity ($S_A$) and Conservative Temperature ($\Theta$) via `gsw.SA_from_SP` and `gsw.CT_from_t` [3].
   - Computes surface-referenced potential density anomaly $\sigma_0$ (`gsw.sigma0`) [3] and spiciness $\pi_0$ (`gsw.spiciness0`) [2], [3].
2. **Pure-NumPy UNESCO EOS-80 + Flament (2002) Fallback (zero extra dependencies)** [1], [4]:
   - When `gsw` is not installed, integrates potential temperature $\theta$ from in-situ pressure using Bryden's (1973) adiabatic lapse rate and 4-step Runge–Kutta integration [5], then evaluates UNESCO EOS-80 1-atm density (`unesco_sigma0`) [4].
   - Evaluates Flament's (2002) 5th-order polynomial isopycnal spiciness $\pi(\theta, S)$ (`flament_spiciness`) [1], ensuring identical out-of-the-box behavior in standard scientific Python environments.

---

## 3. Upstream Reference Envelopes & Continuous Isopycnal Anomalies

### Envelope Construction (`build_upstream_envelopes`)
- Reads `ts_upstream_ref_csv` (default `references/ne_taiwan_upstream_summer_ts.csv`), grouping profiles by `water_mass` (supports arbitrary custom `water_mass` names or legacy single-water-mass CSVs without a `water_mass` column).
- Interpolates each reference station onto a common 100-point $\sigma_\theta$ grid over the overlapping density range across stations, extracts $[S_{\min}, S_{\max}]$, $[\pi_{\min}, \pi_{\max}]$ bounds, and per-isopycnal median curves ($S_{\text{med}}, \pi_{\text{med}}$), and smooths both envelope boundaries and median curves with a Gaussian kernel (`bw = 0.12`).
- Conditionally skips low-salinity river-plume envelopes (`CDW` / `CCW_CDW`) when the minimum observed salinity is $\ge 33.20\text{ psu}$.

### Continuous Isopycnal Anomaly Diagnostics (`compute_multi_wm_metrics`)
For every `(Station_Cast, water_mass)` pair present in `env_stats`, `plot_ts_diagram.py` evaluates all observations falling within the overlapping $\sigma_\theta$ range of that reference water mass (without forcing a `Depth >= 50 m` cutoff so shallow shelf casts properly match shallow water masses such as `TSW` while deep casts span their full density overlap) and computes continuous anomalies against the water mass's smoothed median curve:
- **Mean Isopycnal Spiciness Anomaly (`mean_dpi`, $\Delta\pi$)**: $\text{mean}(\pi_{\text{obs}}(\sigma_\theta) - \pi_{\text{med,ref}}(\sigma_\theta))$, quantifying freshening/cooling ($\Delta\pi < 0$) or warming/salinification ($\Delta\pi > 0$) along isopycnals.
- **Mean Isopycnal Salinity Anomaly (`mean_dS`, $\Delta S$)**: $\text{mean}(S_{\text{obs}}(\sigma_\theta) - S_{\text{med,ref}}(\sigma_\theta))$.
- Exports all `(Station_Cast, water_mass)` rows (`Station_Cast`, `water_mass`, `n_points`, `sigma_min`, `sigma_max`, `mean_dpi`, `mean_dS`) to `output/ts_spiciness_metrics.csv` alongside `ts_diagram.png` (recording `n_points = 0` and `NaN` for metrics when there is no density overlap). Panel (b) keeps a clean station-only legend.

> **Scientific Note**: These metrics (`mean_dpi`, `mean_dS`) are **continuous isopycnal anomaly diagnostics** relative to a chosen reference median curve, not mass-conserving water-mass mixing fractions. Quantitative end-member mixing fractions require formal Optimum Multiparameter (OMP) analysis [6].

---

## 4. References

1. Flament, P. (2002). A state variable for characterizing water masses and their diffusive stability: spiciness. *Progress in Oceanography*, 54(1–4), 493–501. https://doi.org/10.1016/S0079-6611(02)00065-4
2. McDougall, T. J., & Krzysik, O. A. (2015). Spiciness. *Journal of Marine Research*, 73(5), 141–152. https://doi.org/10.1357/002224015816665589
3. IOC, SCOR, and IAPSO (2010). *The international thermodynamic equation of seawater – 2010: Calculation and use of thermodynamic properties*. IOC Manuals and Guides No. 56, UNESCO.
4. Fofonoff, N. P., & Millard, R. C. Jr. (1983). *Algorithms for computation of fundamental properties of seawater*. UNESCO Technical Papers in Marine Science No. 44.
5. Bryden, H. L. (1973). New polynomials for thermal expansion, adiabatic temperature gradient and potential temperature of sea water. *Deep Sea Research and Oceanographic Abstracts*, 20(4), 401–408. https://doi.org/10.1016/0011-7471(73)90063-6
6. Tomczak, M. (1981). A multi-parameter extension of temperature/salinity diagram techniques for the analysis of non-isopycnal mixing. *Progress in Oceanography*, 10(3), 147–171. https://doi.org/10.1016/0079-6611(81)90010-0
