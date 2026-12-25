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
  - Displays per-station affinity metrics in the legend.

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

## 3. Upstream Reference Envelopes & Station Affinity

### Envelope Construction (`build_upstream_envelopes`)
- Reads `ts_upstream_ref_csv` (default `references/ne_taiwan_upstream_summer_ts.csv`), grouping profiles by `water_mass` (supports arbitrary custom `water_mass` names or legacy single-water-mass CSVs without a `water_mass` column).
- Interpolates each reference station onto a common 100-point $\sigma_\theta$ grid over the overlapping density range across stations, extracts $[S_{\min}, S_{\max}]$ and $[\pi_{\min}, \pi_{\max}]$ bounds per isopycnal, and smooths the envelope boundaries with a Gaussian kernel (`bw = 0.12`).
- Conditionally skips low-salinity river-plume envelopes (`CDW` / `CCW_CDW`) when the minimum observed salinity is $\ge 33.20\text{ psu}$.

### Station Affinity Quantification (`compute_multi_wm_metrics`)
For each station (restricting deep/oceanic water masses such as `Kuroshio` and `SCSW` to `Depth >= 50 m` or $\sigma_\theta \ge 23.0\text{ kg/m}^3$ when available):
- **Envelope Hit Percentage (`%`)**: Fraction of observations falling within the water mass's $[S_{\min}(\sigma_\theta), S_{\max}(\sigma_\theta)]$ envelope.
- **Mean Isopycnal Spiciness Anomaly ($\Delta\pi$)**: Mean signed distance of station $\pi$ outside the `Kuroshio` $[\pi_{\min}(\sigma_\theta), \pi_{\max}(\sigma_\theta)]$ envelope ($0$ when inside), quantifying freshening/cooling ($\Delta\pi < 0$) or warming/salinification ($\Delta\pi > 0$) relative to the upstream core.

---

## 4. References

1. Flament, P. (2002). A state variable for characterizing water masses and their diffusive stability: spiciness. *Progress in Oceanography*, 54(1–4), 493–501. https://doi.org/10.1016/S0079-6611(02)00065-4
2. McDougall, T. J., & Krzysik, O. A. (2015). Spiciness. *Journal of Marine Research*, 73(5), 141–152. https://doi.org/10.1357/002224015816665589
3. IOC, SCOR, and IAPSO (2010). *The international thermodynamic equation of seawater – 2010: Calculation and use of thermodynamic properties*. IOC Manuals and Guides No. 56, UNESCO.
4. Fofonoff, N. P., & Millard, R. C. Jr. (1983). *Algorithms for computation of fundamental properties of seawater*. UNESCO Technical Papers in Marine Science No. 44.
5. Bryden, H. L. (1973). New polynomials for thermal expansion, adiabatic temperature gradient and potential temperature of sea water. *Deep Sea Research and Oceanographic Abstracts*, 20(4), 401–408. https://doi.org/10.1016/0011-7471(73)90063-6
