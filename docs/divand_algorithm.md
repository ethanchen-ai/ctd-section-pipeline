# DIVAnd Algorithm & Parameters Guide

**English** | [繁體中文](divand_algorithm.zh-TW.md)

> Technical guide to **Ocean Data View (ODV)** 2D variational assimilation, its objective cost functional, and sensor-specific parameter settings.

---

## 1. What Is DIVAnd?

**DIVAnd (Data-Interpolating Variational Analysis in n-dimensions)** is a variational interpolation framework developed by the GeoHydrodynamics and Environment Research (GHER) group at the University of Liège, and serves as the core spatial gridding engine behind **Ocean Data View (ODV)**.

### Why DIVAnd Instead of Traditional Objective Analysis (OA)?
- **Computational Scaling**: Classical Objective Analysis / Kriging requires inverting a dense $N \times N$ covariance matrix at $\mathcal{O}(N^3)$ complexity, which becomes slow and memory-intensive for large hydrographic datasets.
- **Sparse Linear Solver**: DIVAnd reformulates interpolation as a continuous variational optimization discretized on a finite-difference grid, solving a sparse linear system at $\mathcal{O}(M)$ complexity ($M$ = number of grid points) for orders-of-magnitude faster execution [1].
- **Physical Boundary Conditions**: Traditional methods struggle with irregular coastlines and seabed topography, often leaking water properties across peninsulas or into the seafloor. DIVAnd naturally enforces impermeable Neumann boundary conditions ($\alpha_{bc} = 2$) along the seabed mask [1].

---

## 2. Mathematical Cost Function

DIVAnd solves for the optimal smooth hydrographic field $\phi(\mathbf{x})$ by minimizing the cost functional $J(\phi)$ [1]:

$$J(\phi) = \sum_{i=1}^{N} \frac{\left(\phi(\mathbf{x}_i) - d_i\right)^2}{\epsilon^2 \sigma_i^2} + \int_{\Omega} \left[ \alpha_0 \phi^2 + \alpha_1 \|\nabla \phi\|^2 + \alpha_2 (\Delta \phi)^2 + \dots \right] d\Omega$$

- **Data Misfit Term**: Constrains the analyzed field $\phi$ to stay close to observations $d_i$, weighted by the observation-to-background error variance ratio $\epsilon^2$.
- **Smoothness Regularization**: Penalizes first-order spatial gradients ($\nabla \phi$) and second-order Laplacian curvature ($\Delta \phi$), ensuring smooth transitions in unsampled deep layers without non-physical numerical oscillations.

---

## 3. Core Parameters & Physical Meaning

| Parameter | Config Key | Default | Physical Meaning & Tuning Guide |
| :--- | :--- | :--- | :--- |
| **Horizontal Correlation Length** | `len_x_ratio` | `0.24` (`<= 6` stations) / `0.15` (`> 6` stations) | Controls lateral station influence ($L_x = \text{span}_x \times \text{ratio}$). Automatically widens to `0.24` on sparse transects (`<= 6` stations) to prevent deep-water bull's-eye artifacts. |
| **Vertical Correlation Length** | `len_y_m` | `15.0 ~ 20.0 m` | Controls vertical mixing scale. Recommended: `18–20 m` for temperature/salinity and `15–18 m` for fluorescence. Values $< 10\text{ m}$ can induce horizontal striping in optical sensors. |
| **Error Variance Ratio** | `epsilon2` ($\epsilon^2$) | `0.02 ~ 0.05` | Inverse signal-to-noise ratio ($\epsilon^2 = 1/\text{SNR}$). `0.02` (ODV $\text{SNR} = 50$) is the default for Temperature; `0.05` applies stronger smoothing for salinity and optical sensors. |
| **Seabed Boundary Condition** | `alphabc` | `2` (Neumann) | Enforces $\partial \phi / \partial n = 0$ (impermeable seabed), preventing hydrographic values from leaking into seafloor rock. |
| **Relative Error Threshold** | `cpme_limit` | `0.35` | DIVAnd CPME (Cutoff for Relative Error; also accepts `cpme_threshold`). Extrapolated regions exceeding this threshold are masked, yielding natural rounded open-ocean boundaries. |

---

## 4. Sensor-Specific Parameter Settings

For each oceanographic sensor, `scripts/process_ctd_cnv.py` dynamically generates `diva_settings.csv`:

| Parameter | Length Ratio (`len_x_ratio`) | Vertical Length (`len_y_m`) | Error Ratio (`epsilon2`) | Physical Rationale |
| :--- | :---: | :---: | :---: | :--- |
| **Temperature** | `0.24` (`<= 6` stns) / `0.15` (`> 6` stns) | `15.0 m` | `0.02` | Matches ODV $\text{SNR} = 50$ and preserves sharp thermocline gradients while avoiding deep-water bull's-eye artifacts. |
| **Salinity** | `0.24` (`<= 6` stns) / `0.15` (`> 6` stns) | `20.0 m` | `0.05` | Captures large-scale water-mass advection and stabilizes salinity cores. |
| **Fluorescence** | `0.24` (`<= 6` stns) / `0.15` (`> 6` stns) | `18.0 m` | `0.05` | Suppresses 1 m high-frequency particulate noise while resolving the euphotic DCM peak. |
| **PAR** | `0.24` (`<= 6` stns) / `0.15` (`> 6` stns) | `18.0 m` | `0.05` | Matches exponential surface attenuation and prevents premature bottom cutoffs. |
| **Dissolved Oxygen** | `0.24` (`<= 6` stns) / `0.15` (`> 6` stns) | `20.0 m` | `0.05` | Resolves surface saturation layers and the deep oxygen minimum zone (OMZ). |

---

## 5. References

1. Barth, A., Beckers, J. M., Troupin, C., Alvera-Azcárate, A., & Vandenbulcke, L. (2014). *divand-1.0: n-dimensional variational analysis of irregularly located observations*. **Geoscientific Model Development**, 7(1), 225–241. https://doi.org/10.5194/gmd-7-225-2014
2. **DIVAnd.jl Repository**: [https://github.com/gher-ulg/DIVAnd.jl](https://github.com/gher-ulg/DIVAnd.jl)
3. **Ocean Data View (ODV)**: [https://odv.awi.de/](https://odv.awi.de/)
