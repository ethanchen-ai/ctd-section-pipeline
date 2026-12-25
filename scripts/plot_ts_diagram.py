#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plot_ts_diagram.py
T-S (Temperature-Salinity) + Isopycnal Spiciness (pi) Diagram plotting script (Pure Python + Matplotlib).
Reads ctd_1m_profiles.csv + resolved_config.json (or job_config.json) and outputs ts_diagram.png.
Uses only numpy, pandas, scipy, matplotlib (with optional gsw/cmocean if installed).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.patches import Polygon
from matplotlib.ticker import FuncFormatter, MaxNLocator, MultipleLocator

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from download_bathymetry import download_etopo_erddap, read_geotiff_grid
except ImportError:
    download_etopo_erddap = None  # type: ignore
    read_geotiff_grid = None  # type: ignore

# ---------------------------------------------------------------------------
# Pure-NumPy UNESCO EOS-80 Potential Density (sigma_theta) & Flament Spiciness
# ---------------------------------------------------------------------------

def _adiabatic_lapse_rate(s: np.ndarray, t: np.ndarray, p: np.ndarray) -> np.ndarray:
    """Bryden (1973) adiabatic lapse rate (degC / dbar) for S (psu), T (degC), p (dbar)."""
    s35 = s - 35.0
    return (
        3.5803e-5 + 8.5258e-6 * t - 6.8360e-8 * t**2 + 6.6228e-10 * t**3
        + s35 * (1.8932e-6 - 4.2393e-8 * t)
        + p * (
            1.8741e-8 - 6.7795e-10 * t + 8.7330e-12 * t**2 - 5.4481e-14 * t**3
            + s35 * (-1.1351e-10 + 2.7759e-12 * t)
        )
        + p**2 * (-4.6206e-13 + 1.8676e-14 * t - 2.1687e-16 * t**2)
    )


def potential_temperature(s: np.ndarray, t: np.ndarray, p: np.ndarray, pr: float = 0.0) -> np.ndarray:
    """Fofonoff (1977) / Bryden (1973) 4-step Runge-Kutta potential temperature."""
    s = np.asarray(s, dtype=float)
    t = np.asarray(t, dtype=float)
    p = np.asarray(p, dtype=float)
    h = pr - p
    xk = h * _adiabatic_lapse_rate(s, t, p)
    t = t + 0.5 * xk
    q = xk
    p = p + 0.5 * h
    xk = h * _adiabatic_lapse_rate(s, t, p)
    t = t + 0.29289322 * (xk - q)
    q = 0.58578644 * xk + 0.121320344 * q
    xk = h * _adiabatic_lapse_rate(s, t, p)
    t = t + 1.707106781 * (xk - q)
    q = 3.414213562 * xk - 4.121320344 * q
    p = p + 0.5 * h
    xk = h * _adiabatic_lapse_rate(s, t, p)
    return t + (xk - 2.0 * q) / 6.0


def unesco_sigma0(s: np.ndarray, t: np.ndarray, p: np.ndarray | float = 0.0) -> np.ndarray:
    """UNESCO (1981/1983) potential density anomaly sigma_theta (kg/m^3) referenced to 0 dbar."""
    s = np.asarray(s, dtype=float)
    t = np.asarray(t, dtype=float)
    p_arr = np.broadcast_to(np.asarray(p, dtype=float), s.shape)
    theta = potential_temperature(s, t, p_arr, pr=0.0)

    rho_w = (
        999.842594
        + 6.793952e-2 * theta
        - 9.095290e-3 * theta**2
        + 1.001685e-4 * theta**3
        - 1.120083e-6 * theta**4
        + 6.536332e-9 * theta**5
    )
    kw = (
        8.24493e-1
        - 4.0899e-3 * theta
        + 7.6438e-5 * theta**2
        - 8.2467e-7 * theta**3
        + 5.3875e-9 * theta**4
    )
    aw = -5.72466e-3 + 1.0227e-4 * theta - 1.6546e-6 * theta**2
    bw = 4.8314e-4
    rho0 = rho_w + kw * s + aw * np.power(np.maximum(s, 0.0), 1.5) + bw * s**2
    return rho0 - 1000.0


def flament_spiciness(s: np.ndarray, t: np.ndarray) -> np.ndarray:
    """Flament (2002) isopycnal spiciness pi (kg/m^3) at p=0."""
    s = np.asarray(s, dtype=float)
    t = np.asarray(t, dtype=float)
    ds = s - 35.0
    b = np.array([
        [0.0, 7.7442e-1, -5.85e-3, -9.84e-4, -2.06e-4],
        [5.1655e-2, 2.034e-3, -2.742e-4, -8.5e-6, 1.36e-5],
        [6.64783e-3, -2.4681e-4, -1.428e-5, 3.337e-5, 7.894e-6],
        [-5.4023e-5, 7.326e-6, 7.0036e-6, -3.0412e-6, -1.0853e-6],
        [3.949e-7, -3.029e-8, -3.8209e-7, 1.0012e-7, 4.7133e-8],
        [-6.36e-10, -1.309e-9, 6.048e-9, -1.1409e-9, -6.676e-10],
    ])
    sp = np.zeros_like(s, dtype=float)
    for i in range(6):
        ti = t**i
        for j in range(5):
            sp += b[i, j] * ti * (ds**j)
    return sp


def compute_sigma_and_spice(
    salinity: np.ndarray,
    temperature: np.ndarray,
    pressure: np.ndarray | float = 0.0,
    lon: float = 122.0,
    lat: float = 25.0,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute sigma_theta and spiciness using TEOS-10 (gsw) if available, else UNESCO/Flament."""
    s = np.asarray(salinity, dtype=float)
    t = np.asarray(temperature, dtype=float)
    p = np.asarray(pressure, dtype=float)
    try:
        import gsw  # type: ignore

        sa = gsw.SA_from_SP(s, p, lon, lat)
        ct = gsw.CT_from_t(sa, t, p)
        return np.asarray(gsw.sigma0(sa, ct), dtype=float), np.asarray(gsw.spiciness0(sa, ct), dtype=float)
    except ImportError:
        return unesco_sigma0(s, t, p), flament_spiciness(s, t)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_truthy(val: Any, default: bool = True) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val).strip().lower() in {"true", "1", "yes", "y"}


def _find_col_ci(df: pd.DataFrame, target: str) -> str | None:
    t_low = target.lower()
    for col in df.columns:
        if col.lower() == t_low:
            return col
    return None


def _resolve_upstream_ref_path(cfg: dict[str, Any]) -> Path:
    raw = str(cfg.get("ts_upstream_ref_csv") or "").strip()
    if raw:
        return Path(raw)
    cand1 = SCRIPT_DIR.parent / "references" / "ne_taiwan_upstream_summer_ts.csv"
    if cand1.is_file():
        return cand1
    return Path("references") / "ne_taiwan_upstream_summer_ts.csv"


def _ksmooth_normal(x: np.ndarray, y: np.ndarray, bw: float = 0.12) -> np.ndarray:
    """Gaussian kernel smoother matching R ksmooth(kernel='normal', bandwidth=bw)."""
    if len(x) < 5 or np.ptp(x) <= 0:
        return y.copy()
    # R ksmooth scales normal kernel so IQR = 0.5 * bw -> sd = bw / (2 * 0.67449) = bw * 0.37065
    sd = max(bw * 0.37065, 1e-6)
    diff = (x[:, None] - x[None, :]) / sd
    w = np.exp(-0.5 * diff**2)
    w_sum = np.sum(w, axis=1)
    return np.where(w_sum > 0, (w @ y) / w_sum, y)


def _hue_palette(n: int) -> list[str]:
    """Generate n distinct hex colors similar to ggplot2/scales::hue_pal()."""
    if n <= 0:
        return []
    cmap = plt.get_cmap("tab10" if n <= 10 else "tab20")
    return [matplotlib.colors.to_hex(cmap(i % cmap.N)) for i in range(n)]


def build_upstream_envelopes(ref_path: Path) -> dict[str, Any] | None:
    """Build per-water-mass T-S and spiciness envelopes from upstream reference CSV."""
    if not ref_path.is_file():
        print(f"[T-S] 找不到上游水團參考檔，略過包絡線圖層: {ref_path}", flush=True)
        return None
    try:
        ref_raw = pd.read_csv(ref_path, encoding="utf-8-sig")
    except Exception:
        print(f"[T-S] 上游水團參考檔無有效資料，略過包絡線圖層: {ref_path}", flush=True)
        return None
    if len(ref_raw) < 2:
        print(f"[T-S] 上游水團參考檔無有效資料，略過包絡線圖層: {ref_path}", flush=True)
        return None

    wm_col = _find_col_ci(ref_raw, "water_mass")
    sid_col = _find_col_ci(ref_raw, "station_id") or _find_col_ci(ref_raw, "profile_id")
    dep_col = _find_col_ci(ref_raw, "depth") or _find_col_ci(ref_raw, "pressure")
    lon_col = _find_col_ci(ref_raw, "lon") or _find_col_ci(ref_raw, "longitude")
    lat_col = _find_col_ci(ref_raw, "lat") or _find_col_ci(ref_raw, "latitude")
    temp_col = _find_col_ci(ref_raw, "temperature")
    sal_col = _find_col_ci(ref_raw, "salinity")

    if not all([sid_col, dep_col, temp_col, sal_col]):
        print(f"[T-S] 上游水團參考檔缺少必要欄位，略過包絡線圖層: {ref_path}", flush=True)
        return None

    ref_df = pd.DataFrame({
        "water_mass": ref_raw[wm_col].astype(str) if wm_col else "Kuroshio",
        "station_id": ref_raw[sid_col].astype(str),
        "lon": pd.to_numeric(ref_raw[lon_col], errors="coerce") if lon_col else np.nan,
        "lat": pd.to_numeric(ref_raw[lat_col], errors="coerce") if lat_col else np.nan,
        "depth": pd.to_numeric(ref_raw[dep_col], errors="coerce"),
        "temperature": pd.to_numeric(ref_raw[temp_col], errors="coerce"),
        "salinity": pd.to_numeric(ref_raw[sal_col], errors="coerce"),
    }).dropna(subset=["depth", "temperature", "salinity"]).copy()

    if len(ref_df) < 2:
        print(f"[T-S] 上游水團參考檔無有效資料，略過包絡線圖層: {ref_path}", flush=True)
        return None

    ref_df["sigma_theta"], ref_df["spice"] = compute_sigma_and_spice(
        ref_df["salinity"].to_numpy(),
        ref_df["temperature"].to_numpy(),
        ref_df["depth"].to_numpy(),
    )
    ref_df = ref_df.sort_values(["water_mass", "station_id", "sigma_theta"]).reset_index(drop=True)

    stats_list: list[pd.DataFrame] = []
    ts_poly_list: list[pd.DataFrame] = []
    sp_poly_list: list[pd.DataFrame] = []

    for wm in ref_df["water_mass"].unique():
        sub_wm = ref_df[ref_df["water_mass"] == wm]
        if sub_wm["station_id"].nunique() < 2:
            continue
        prof_ranges = sub_wm.groupby("station_id")["sigma_theta"].agg(["min", "max"])
        sig_lo = float(prof_ranges["min"].max())
        sig_hi = float(prof_ranges["max"].min())
        if not (np.isfinite(sig_lo) and np.isfinite(sig_hi) and sig_hi > sig_lo):
            continue

        sig_grid = np.linspace(sig_lo, sig_hi, 100)
        interp_frames: list[pd.DataFrame] = []
        for _, sub_df in sub_wm.groupby("station_id"):
            sub_u = (
                sub_df.groupby("sigma_theta", as_index=False)[["salinity", "temperature", "spice"]]
                .mean()
                .sort_values("sigma_theta")
            )
            if len(sub_u) < 2:
                continue
            sx = sub_u["sigma_theta"].to_numpy()
            interp_frames.append(pd.DataFrame({
                "sigma_theta": sig_grid,
                "salinity": np.interp(sig_grid, sx, sub_u["salinity"].to_numpy(), left=np.nan, right=np.nan),
                "temperature": np.interp(sig_grid, sx, sub_u["temperature"].to_numpy(), left=np.nan, right=np.nan),
                "spice": np.interp(sig_grid, sx, sub_u["spice"].to_numpy(), left=np.nan, right=np.nan),
            }))

        if not interp_frames:
            continue
        interp_all = pd.concat(interp_frames, ignore_index=True).dropna(subset=["salinity", "temperature", "spice"])
        if len(interp_all) < 4:
            continue

        rows_env: list[dict[str, Any]] = []
        for sg, grp in interp_all.groupby("sigma_theta"):
            idx_min = grp["salinity"].idxmin()
            idx_max = grp["salinity"].idxmax()
            rows_env.append({
                "sigma_theta": float(sg),
                "S_min": float(grp.loc[idx_min, "salinity"]),
                "T_min": float(grp.loc[idx_min, "temperature"]),
                "S_max": float(grp.loc[idx_max, "salinity"]),
                "T_max": float(grp.loc[idx_max, "temperature"]),
                "pi_min": float(grp["spice"].min()),
                "pi_max": float(grp["spice"].max()),
            })
        env_stats = pd.DataFrame(rows_env).sort_values("sigma_theta").reset_index(drop=True)
        sg_arr = env_stats["sigma_theta"].to_numpy()
        for col in ("S_min", "T_min", "S_max", "T_max", "pi_min", "pi_max"):
            env_stats[col] = _ksmooth_normal(sg_arr, env_stats[col].to_numpy(), bw=0.12)
        env_stats["water_mass"] = wm

        stats_list.append(env_stats)
        ts_poly_list.append(pd.DataFrame({
            "water_mass": wm,
            "salinity": np.concatenate([env_stats["S_min"].to_numpy(), env_stats["S_max"].to_numpy()[::-1]]),
            "temperature": np.concatenate([env_stats["T_min"].to_numpy(), env_stats["T_max"].to_numpy()[::-1]]),
        }))
        sp_poly_list.append(pd.DataFrame({
            "water_mass": wm,
            "spice": np.concatenate([env_stats["pi_min"].to_numpy(), env_stats["pi_max"].to_numpy()[::-1]]),
            "sigma_theta": np.concatenate([env_stats["sigma_theta"].to_numpy(), env_stats["sigma_theta"].to_numpy()[::-1]]),
        }))

    if not stats_list:
        return None

    ref_pts = ref_df.dropna(subset=["lon", "lat"])[["water_mass", "station_id", "lon", "lat"]].drop_duplicates()
    return {
        "stats": pd.concat(stats_list, ignore_index=True),
        "ts_polygons": pd.concat(ts_poly_list, ignore_index=True),
        "sp_polygons": pd.concat(sp_poly_list, ignore_index=True),
        "points": ref_pts.reset_index(drop=True),
    }


def compute_multi_wm_metrics(df: pd.DataFrame, env_stats: pd.DataFrame) -> pd.DataFrame:
    """Compute per-station envelope hit percentages and Kuroshio dS / dPi offsets."""
    wms = list(env_stats["water_mass"].unique())
    stations = sorted(df["Station_Cast"].unique())
    out_rows: list[dict[str, Any]] = []

    for stn in stations:
        sub_stn = df[df["Station_Cast"] == stn]
        sub_deep = sub_stn[(sub_stn["Depth"] >= 50.0) | (sub_stn["sigma_theta"] >= 23.0)]
        wm_hits: dict[str, float] = {}
        kuro_ds = np.nan
        kuro_dpi = np.nan

        for wm in wms:
            ewm = env_stats[env_stats["water_mass"] == wm].sort_values("sigma_theta")
            eval_pts = sub_deep if (wm in {"Kuroshio", "SCSW"} and len(sub_deep) > 0) else sub_stn
            sig_min = float(ewm["sigma_theta"].min())
            sig_max = float(ewm["sigma_theta"].max())
            eval_pts = eval_pts[(eval_pts["sigma_theta"] >= sig_min) & (eval_pts["sigma_theta"] <= sig_max)]
            if len(eval_pts) == 0:
                wm_hits[wm] = np.nan
                continue

            esig = ewm["sigma_theta"].to_numpy()
            s_lo = np.interp(eval_pts["sigma_theta"].to_numpy(), esig, ewm["S_min"].to_numpy())
            s_hi = np.interp(eval_pts["sigma_theta"].to_numpy(), esig, ewm["S_max"].to_numpy())
            sal = eval_pts["salinity"].to_numpy()
            in_env = (sal >= s_lo) & (sal <= s_hi)
            wm_hits[wm] = float(np.round(100.0 * np.mean(in_env)))

            if wm == "Kuroshio":
                ds = np.where(sal < s_lo, sal - s_lo, np.where(sal > s_hi, sal - s_hi, 0.0))
                pi_lo = np.interp(eval_pts["sigma_theta"].to_numpy(), esig, ewm["pi_min"].to_numpy())
                pi_hi = np.interp(eval_pts["sigma_theta"].to_numpy(), esig, ewm["pi_max"].to_numpy())
                sp = eval_pts["spice"].to_numpy()
                dpi = np.where(sp < pi_lo, sp - pi_lo, np.where(sp > pi_hi, sp - pi_hi, 0.0))
                kuro_ds = float(np.nanmean(ds))
                kuro_dpi = float(np.nanmean(dpi))

        scsw_hit = np.nan
        scsw_label = "TSWW"
        for cand_wm in ("TSW", "SCSW", "TSWW"):
            if cand_wm in wm_hits:
                scsw_hit = wm_hits[cand_wm]
                scsw_label = cand_wm
                break

        cdw_hit = np.nan
        for cand_wm in ("CDW", "CCW_CDW"):
            if cand_wm in wm_hits:
                cdw_hit = wm_hits[cand_wm]
                break

        out_rows.append({
            "Station_Cast": stn,
            "kuro_hit": wm_hits.get("Kuroshio", np.nan),
            "scsw_hit": scsw_hit,
            "scsw_label": scsw_label,
            "cdw_hit": cdw_hit,
            "kuro_ds": kuro_ds,
            "kuro_dpi": kuro_dpi,
        })

    return pd.DataFrame(out_rows)


def _get_depth_cmap():
    try:
        import cmocean  # type: ignore

        return cmocean.cm.deep
    except ImportError:
        return plt.get_cmap("viridis_r")


def _extract_station_coords(out_dir: Path, raw_df: pd.DataFrame, cast_col: str) -> pd.DataFrame | None:
    sum_path = out_dir / "station_summary.csv"
    if sum_path.is_file():
        try:
            sum_df = pd.read_csv(sum_path, encoding="utf-8-sig")
            if {"Station_Cast", "Longitude", "Latitude"}.issubset(sum_df.columns):
                coords = pd.DataFrame({
                    "Station_Cast": sum_df["Station_Cast"].astype(str),
                    "lon": pd.to_numeric(sum_df["Longitude"], errors="coerce"),
                    "lat": pd.to_numeric(sum_df["Latitude"], errors="coerce"),
                }).dropna(subset=["lon", "lat"])
                if len(coords) > 0:
                    return coords
        except Exception:
            pass

    lon_c = _find_col_ci(raw_df, "Longitude")
    lat_c = _find_col_ci(raw_df, "Latitude")
    if lon_c and lat_c:
        coords = pd.DataFrame({
            "Station_Cast": raw_df[cast_col].astype(str),
            "lon": pd.to_numeric(raw_df[lon_c], errors="coerce"),
            "lat": pd.to_numeric(raw_df[lat_c], errors="coerce"),
        }).dropna(subset=["lon", "lat"]).drop_duplicates()
        if len(coords) > 0:
            return coords
    return None


def _tif_covers_bbox(tif_path: Path, lon_min: float, lon_max: float, lat_min: float, lat_max: float) -> bool:
    if read_geotiff_grid is None or not tif_path.is_file():
        return False
    try:
        glon, glat, _ = read_geotiff_grid(tif_path)
        return (
            float(np.min(glon)) <= lon_min + 0.05
            and float(np.max(glon)) >= lon_max - 0.05
            and float(np.min(glat)) <= lat_min + 0.05
            and float(np.max(glat)) >= lat_max - 0.05
        )
    except Exception:
        return False


def _resolve_inset_bathy_tif(
    out_dir: Path,
    bathy_tif: str | None,
    map_xlim: tuple[float, float],
    map_ylim: tuple[float, float],
) -> str | None:
    """Return a GeoTIFF covering the full inset bbox, fetching ETOPO1 if needed."""
    w, e = map_xlim
    s, n = map_ylim
    if bathy_tif and _tif_covers_bbox(Path(bathy_tif), w, e, s, n):
        return bathy_tif

    # Snap bbox to 0.25-deg grid for reusable caching
    cw = math.floor(w * 4.0) / 4.0
    ce = math.ceil(e * 4.0) / 4.0
    cs = math.floor(s * 4.0) / 4.0
    cn = math.ceil(n * 4.0) / 4.0
    inset_tif = out_dir / f"inset_bathy_n{cn:.2f}_s{cs:.2f}_w{cw:.2f}_e{ce:.2f}.tif"
    if _tif_covers_bbox(inset_tif, w, e, s, n):
        return str(inset_tif)

    if download_etopo_erddap is not None:
        try:
            saved = download_etopo_erddap(cw, ce, cs, cn, inset_tif)
            if _tif_covers_bbox(saved, w, e, s, n):
                return str(saved)
        except Exception as err:
            print(f"[T-S] 小地圖地形下載失敗，回退至現有地形檔: {err}", flush=True)

    return bathy_tif


def _draw_inset_map(
    ax_parent: plt.Axes,
    out_dir: Path,
    stn_coords: pd.DataFrame,
    upstream_env: dict[str, Any] | None,
    wm_palette: dict[str, str],
    bathy_tif: str | None,
) -> None:
    """Draw compact location inset map in the lower-left of Panel A with true geographic aspect."""
    up_pts = upstream_env["points"] if (upstream_env and len(upstream_env.get("points", [])) > 0) else None

    all_lon = list(stn_coords["lon"].to_numpy(dtype=float))
    all_lat = list(stn_coords["lat"].to_numpy(dtype=float))
    if up_pts is not None:
        all_lon.extend(up_pts["lon"].to_numpy(dtype=float))
        all_lat.extend(up_pts["lat"].to_numpy(dtype=float))

    map_xlim = (min(all_lon) - 0.6, max(all_lon) + 0.6)
    map_ylim = (min(all_lat) - 0.5, max(all_lat) + 0.5)
    mean_lat = 0.5 * (map_ylim[0] + map_ylim[1])
    cos_lat = max(0.1, math.cos(math.radians(mean_lat)))

    ax_in = ax_parent.inset_axes([0.068, 0.035, 0.34, 0.42])
    ax_in.set_anchor("SW")
    ax_in.set_facecolor("#eef5fb")

    resolved_tif = _resolve_inset_bathy_tif(out_dir, bathy_tif, map_xlim, map_ylim)
    if resolved_tif and read_geotiff_grid is not None and Path(resolved_tif).is_file():
        try:
            glon, glat, gz = read_geotiff_grid(resolved_tif)
            if glat[0] > glat[-1]:
                glat = glat[::-1]
                gz = gz[::-1, :]
            if glon[0] > glon[-1]:
                glon = glon[::-1]
                gz = gz[:, ::-1]
            z_max = float(np.nanmax(gz))
            if z_max >= 0.0:
                ax_in.contourf(glon, glat, gz, levels=[0.0, max(1.0, z_max + 100.0)], colors=["#e2dfd7"], extend="max", zorder=1)
                ax_in.contour(glon, glat, gz, levels=[0.0], colors=["#3a3a3a"], linewidths=0.75, zorder=2)
        except Exception:
            pass

    if up_pts is not None:
        for wm, grp in up_pts.groupby("water_mass"):
            ax_in.scatter(
                grp["lon"],
                grp["lat"],
                s=14,
                color=wm_palette.get(str(wm), "#64748b"),
                zorder=3,
            )

    stn_ord = stn_coords.sort_values("lon")
    ax_in.plot(stn_ord["lon"], stn_ord["lat"], color="#0f172a", linewidth=0.9, zorder=4)
    ax_in.scatter(
        stn_ord["lon"],
        stn_ord["lat"],
        marker="D",
        s=18,
        facecolor="#fbbf24",
        edgecolor="#0f172a",
        linewidth=0.6,
        zorder=5,
    )

    ax_in.set_xlim(map_xlim)
    ax_in.set_ylim(map_ylim)
    ax_in.set_aspect(1.0 / cos_lat)
    span_deg = max(map_xlim[1] - map_xlim[0], map_ylim[1] - map_ylim[0])
    tick_step = 1.0 if span_deg <= 6.5 else 2.0
    ax_in.xaxis.set_major_locator(MultipleLocator(tick_step))
    ax_in.yaxis.set_major_locator(MultipleLocator(tick_step))
    ax_in.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: f"{abs(x):.0f}\u00b0{'E' if x >= 0 else 'W'}"))
    ax_in.yaxis.set_major_formatter(FuncFormatter(lambda y, _pos: f"{abs(y):.0f}\u00b0{'N' if y >= 0 else 'S'}"))
    ax_in.tick_params(axis="both", labelsize=6.5, length=2.5, width=0.6, pad=1.5, colors="#334155")
    ax_in.grid(True, linestyle=":", linewidth=0.4, color="#94a3b8", alpha=0.45, zorder=0)
    for sp in ax_in.spines.values():
        sp.set_linewidth(0.75)
        sp.set_color("#475569")


def _place_station_labels(ax: plt.Axes, stn_df: pd.DataFrame, xlim: tuple[float, float], ylim: tuple[float, float]) -> None:
    """Place surface station labels with simple repulsive offset to prevent overlaps."""
    halo = [pe.withStroke(linewidth=2.2, foreground="white")]
    x_span = max(xlim[1] - xlim[0], 1e-6)
    y_span = max(ylim[1] - ylim[0], 1e-6)
    placed: list[tuple[float, float]] = []

    pts = stn_df.sort_values("salinity").reset_index(drop=True)
    for idx, row in pts.iterrows():
        sx = float(row["salinity"])
        ty = float(row["temperature"])
        lbl = str(row["Station_Cast"])

        # Candidate offsets in normalized (dx, dy) axes units
        candidates = [
            (0.0, 0.04),
            (-0.04, 0.04),
            (0.04, 0.04),
            (0.0, -0.05),
            (-0.05, -0.04),
            (0.05, -0.04),
            (-0.06, 0.02),
            (0.06, 0.02),
        ]
        best_xy = (sx, ty + 0.04 * y_span)
        best_score = -1.0
        for dx_n, dy_n in candidates:
            cx = sx + dx_n * x_span
            cy = ty + dy_n * y_span
            if not (xlim[0] + 0.03 * x_span <= cx <= xlim[1] - 0.03 * x_span):
                continue
            if not (ylim[0] + 0.03 * y_span <= cy <= ylim[1] - 0.03 * y_span):
                continue
            if not placed:
                best_xy = (cx, cy)
                break
            min_d = min(math.hypot((cx - px) / x_span, (cy - py) / y_span) for px, py in placed)
            if min_d > best_score:
                best_score = min_d
                best_xy = (cx, cy)

        placed.append(best_xy)
        ax.annotate(
            lbl,
            xy=(sx, ty),
            xytext=best_xy,
            ha="center",
            va="center",
            fontsize=8.2,
            fontweight="bold",
            color="#0f172a",
            bbox=dict(boxstyle="round,pad=0.16", facecolor="white", edgecolor="#64748b", linewidth=0.5, alpha=0.92),
            arrowprops=dict(arrowstyle="-", color="#475569", lw=0.6, shrinkA=2, shrinkB=2),
            path_effects=halo,
            zorder=8,
        )


def run_plot_ts_diagram(config_path: str | Path) -> str | None:
    """Main entry point: render T-S (and optional Spiciness) diagram to ts_diagram.png."""
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": ["DejaVu Sans", "Arial", "Helvetica", "Liberation Sans"],
        "axes.unicode_minus": False,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
    })

    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    out_dir_raw = str(cfg.get("output_dir") or "").strip()
    if not out_dir_raw:
        raise ValueError("job_config.json 缺少 output_dir")
    out_dir = Path(out_dir_raw)

    if not _is_truthy(cfg.get("enable_ts_diagram"), default=True):
        print("[T-S] enable_ts_diagram = false，略過 T-S 圖繪製。", flush=True)
        return None

    profiles_path = out_dir / "ctd_1m_profiles.csv"
    if not profiles_path.is_file():
        print(f"[T-S] 找不到 ctd_1m_profiles.csv，略過 T-S 圖繪製: {profiles_path}", flush=True)
        return None

    raw_df = pd.read_csv(profiles_path, encoding="utf-8-sig")
    temp_col = _find_col_ci(raw_df, "temperature")
    sal_col = _find_col_ci(raw_df, "salinity")
    depth_col = _find_col_ci(raw_df, "Depth")
    cast_col = _find_col_ci(raw_df, "Station_Cast")

    if not all([temp_col, sal_col, depth_col, cast_col]):
        print("[T-S] ctd_1m_profiles.csv 缺少必要欄位 (temperature/salinity/Depth/Station_Cast)，安全略過 T-S 圖繪製。", flush=True)
        return None

    df = pd.DataFrame({
        "Station_Cast": raw_df[cast_col].astype(str),
        "Depth": pd.to_numeric(raw_df[depth_col], errors="coerce"),
        "temperature": pd.to_numeric(raw_df[temp_col], errors="coerce"),
        "salinity": pd.to_numeric(raw_df[sal_col], errors="coerce"),
    }).dropna(subset=["Depth", "temperature", "salinity"]).copy()

    if len(df) < 2:
        print("[T-S] 有效溫鹽觀測點不足 (< 2)，安全略過 T-S 圖繪製。", flush=True)
        return None

    df["sigma_theta"], df["spice"] = compute_sigma_and_spice(
        df["salinity"].to_numpy(),
        df["temperature"].to_numpy(),
        df["Depth"].to_numpy(),
    )
    df = df.sort_values(["Station_Cast", "Depth"]).reset_index(drop=True)

    ts_water_masses = str(cfg.get("ts_water_masses") or "ne_taiwan_kuroshio").strip().lower()
    ts_season_overlay = str(cfg.get("ts_season_overlay") or "both").strip().lower()
    ts_upstream_envelope = _is_truthy(cfg.get("ts_upstream_envelope"), default=(ts_water_masses == "ne_taiwan_kuroshio"))
    enable_spiciness_panel = _is_truthy(cfg.get("enable_spiciness_panel"), default=True)

    upstream_env: dict[str, Any] | None = None
    env_metrics: pd.DataFrame | None = None
    if ts_upstream_envelope:
        ref_path = _resolve_upstream_ref_path(cfg)
        upstream_env = build_upstream_envelopes(ref_path)
        if upstream_env is not None:
            obs_s_min = float(df["salinity"].min())
            wms_present = set(upstream_env["stats"]["water_mass"].unique())
            if np.isfinite(obs_s_min) and obs_s_min >= 33.2 and (wms_present & {"CDW", "CCW_CDW"}):
                print(f"[T-S] 觀測最低鹽度 {obs_s_min:.2f} >= 33.20 psu，自動略過 CDW/CCW 低鹽羽流包絡線。", flush=True)
                for key in ("stats", "ts_polygons", "sp_polygons", "points"):
                    sub = upstream_env.get(key)
                    if sub is not None and len(sub) > 0:
                        upstream_env[key] = sub[~sub["water_mass"].isin(["CDW", "CCW_CDW"])].reset_index(drop=True)
            if len(upstream_env["stats"]) > 0:
                env_metrics = compute_multi_wm_metrics(df, upstream_env["stats"])
            else:
                upstream_env = None

    wm_palette: dict[str, str] = {
        "Kuroshio": "#1d4ed8",
        "TSW": "#ea580c",
        "SCSW": "#ea580c",
        "CDW": "#059669",
        "TSWW": "#ea580c",
        "CCW_CDW": "#059669",
    }
    wm_labels: dict[str, str] = {
        "Kuroshio": "Kuroshio (E. Taiwan)",
        "TSW": "TSW (N. Taiwan Strait)",
        "SCSW": "SCSW (S. Taiwan Strait)",
        "CDW": "CDW (Yangtze Plume)",
        "TSWW": "TSWW (Taiwan Strait)",
        "CCW_CDW": "CCW/CDW (Min-Zhe Coast)",
    }
    if upstream_env is not None and len(upstream_env["stats"]) > 0:
        extra_wms = [w for w in upstream_env["stats"]["water_mass"].unique() if w not in wm_palette]
        for wm_name, col in zip(extra_wms, _hue_palette(len(extra_wms))):
            wm_palette[wm_name] = col
            wm_labels[wm_name] = wm_name

    # Axis limits for Panel A
    s_min, s_max = float(df["salinity"].min()), float(df["salinity"].max())
    t_min, t_max = float(df["temperature"].min()), float(df["temperature"].max())
    s_span = max(s_max - s_min, 0.4)
    t_span = max(t_max - t_min, 2.0)

    s_lo_use = s_min - 0.14 * s_span
    if upstream_env is not None and len(upstream_env["ts_polygons"]) > 0:
        env_s_min = float(upstream_env["ts_polygons"]["salinity"].min())
        s_lo_use = min(s_lo_use, max(env_s_min - 0.05, s_min - 0.62))
    xlim_use = (s_lo_use, s_max + 0.14 * s_span)
    ylim_use = (t_min - 0.08 * t_span, t_max + 0.13 * t_span)

    # Isopycnal grid
    s_grid = np.linspace(xlim_use[0] - 0.1, xlim_use[1] + 0.1, 160)
    t_grid = np.linspace(ylim_use[0] - 1.0, ylim_use[1] + 1.0, 160)
    ss, tt = np.meshgrid(s_grid, t_grid)
    sig_grid, _ = compute_sigma_and_spice(ss, tt, 0.0)
    sig_min, sig_max = float(np.nanmin(sig_grid)), float(np.nanmax(sig_grid))

    reg_start = math.floor(sig_min * 2.0) / 2.0
    reg_stop = math.ceil(sig_max * 2.0) / 2.0
    reg_breaks = np.arange(reg_start, reg_stop + 0.01, 0.5)
    key_breaks = [23.0, 24.6, 26.6]
    key_breaks_in = [kb for kb in key_breaks if sig_min <= kb <= sig_max]
    reg_breaks = [round(float(rb), 4) for rb in reg_breaks if not any(abs(rb - kb) < 1e-6 for kb in key_breaks_in)]

    stn_labels = df.sort_values("Depth").groupby("Station_Cast", as_index=False).first()

    # Titles & subtitle
    raw_ts_title = str(cfg.get("ts_plot_title") or "").strip()
    raw_plot_title = str(cfg.get("plot_title") or "").strip()
    if raw_ts_title:
        plot_title = raw_ts_title
    elif raw_plot_title:
        plot_title = f"{raw_plot_title} — T-S & Spiciness"
    elif enable_spiciness_panel:
        plot_title = "T-S & Spiciness Diagram"
    else:
        plot_title = "T-S Diagram"

    cfg_blob = " ".join(str(cfg.get(k) or "") for k in ("ctd_dir", "cr_table_csv", "plot_title")) + " " + str(config_path)
    is_odb_clim = ("odb_ctd15moa" in cfg_blob.lower()) or ("ctd15moa" in cfg_blob.lower())
    is_odb_summer = is_odb_clim and (ts_season_overlay == "summer" or "summer" in cfg_blob.lower())
    if is_odb_summer:
        clim_label = "ODB ctd15moa Summer Climatology (Jun-Aug, time_period=15)"
    elif is_odb_clim:
        clim_label = "ODB ctd15moa Climatology"
    else:
        clim_label = ""

    n_casts = int(df["Station_Cast"].nunique())
    d_lo, d_hi = int(round(df["Depth"].min())), int(round(df["Depth"].max()))
    subtitle_txt = (f"{clim_label}  |  " if clim_label else "") + f"{n_casts} casts ({d_lo}-{d_hi} m)"

    if env_metrics is not None and len(env_metrics) > 0:
        metric_lines: list[str] = []
        for _, r in env_metrics.iterrows():
            parts: list[str] = []
            if np.isfinite(r["kuro_hit"]):
                parts.append(f"KU={int(round(r['kuro_hit']))}% (dS={r['kuro_ds']:+.2f}, dPi={r['kuro_dpi']:+.2f})")
            if np.isfinite(r["scsw_hit"]):
                parts.append(f"{r['scsw_label']}={int(round(r['scsw_hit']))}%")
            if np.isfinite(r["cdw_hit"]):
                parts.append(f"CDW={int(round(r['cdw_hit']))}%")
            metric_lines.append(f"{r['Station_Cast']} [{', '.join(parts)}]")
        print(f"[T-S] Upstream Env. Hit Summary -> {' | '.join(metric_lines)}", flush=True)

    # Create figure
    if enable_spiciness_panel:
        fig, (ax_ts, ax_sp) = plt.subplots(
            1, 2, figsize=(13.6, 6.4), dpi=300, gridspec_kw={"width_ratios": [1.18, 1.0]}
        )
    else:
        fig, ax_ts = plt.subplots(1, 1, figsize=(9.6, 6.8), dpi=300)
        ax_sp = None

    # =========================================================================
    # Panel A: T-S Diagram
    # =========================================================================
    env_handles: list[Any] = []
    if upstream_env is not None and len(upstream_env["ts_polygons"]) > 0:
        poly_ts = upstream_env["ts_polygons"]
        for wm in wm_palette:
            sub_p = poly_ts[poly_ts["water_mass"] == wm]
            if len(sub_p) == 0:
                continue
            col = wm_palette[wm]
            patch = Polygon(
                np.column_stack([sub_p["salinity"].to_numpy(), sub_p["temperature"].to_numpy()]),
                closed=True,
                facecolor=matplotlib.colors.to_rgba(col, alpha=0.16),
                edgecolor=matplotlib.colors.to_rgba(col, alpha=0.65),
                linewidth=0.8,
                label=wm_labels.get(wm, wm),
                zorder=1,
            )
            ax_ts.add_patch(patch)
            env_handles.append(patch)

    if reg_breaks:
        ax_ts.contour(ss, tt, sig_grid, levels=reg_breaks, colors="#cbd5e1", linewidths=0.5, zorder=2)

    if key_breaks_in:
        cs_key = ax_ts.contour(
            ss, tt, sig_grid, levels=key_breaks_in, colors="#64748b", linestyles="--", linewidths=0.9, zorder=2.5
        )
        lbls = ax_ts.clabel(cs_key, inline=True, fmt="%.1f", fontsize=8.0, inline_spacing=4)
        halo_iso = [pe.withStroke(linewidth=2.0, foreground="white")]
        for txt in lbls:
            txt.set_color("#334155")
            txt.set_fontweight("bold")
            txt.set_path_effects(halo_iso)

    for _, grp in df.groupby("Station_Cast"):
        ax_ts.plot(grp["salinity"], grp["temperature"], color="#595959", linewidth=0.75, alpha=0.6, zorder=3)

    depth_cmap = _get_depth_cmap()
    sc = ax_ts.scatter(
        df["salinity"],
        df["temperature"],
        c=df["Depth"],
        cmap=depth_cmap,
        s=18,
        alpha=0.92,
        edgecolors="none",
        zorder=4,
    )

    _place_station_labels(ax_ts, stn_labels, xlim_use, ylim_use)

    ax_ts.set_xlim(xlim_use)
    ax_ts.set_ylim(ylim_use)
    ax_ts.set_xlabel("Salinity (psu)", fontweight="bold", fontsize=11)
    ax_ts.set_ylabel("Temperature (°C)", fontweight="bold", fontsize=11)
    ax_ts.grid(True, linestyle=":", linewidth=0.45, color="#cbd5e1", alpha=0.6, zorder=0)
    ax_ts.tick_params(axis="both", direction="out", length=4, width=0.8, labelsize=9.5, colors="#1a1a1a")
    for sp in ax_ts.spines.values():
        sp.set_linewidth(0.9)
        sp.set_color("#1a1a1a")

    cb = fig.colorbar(sc, ax=ax_ts, fraction=0.036, pad=0.025, aspect=26)
    cb.ax.invert_yaxis()
    cb.set_label("Depth (m)", fontweight="bold", fontsize=9.5)
    cb.ax.tick_params(labelsize=8.5, direction="out", length=3, width=0.7)
    cb.outline.set_linewidth(0.8)

    if env_handles:
        ax_ts.legend(
            handles=env_handles,
            title="Upstream Ref.",
            loc="upper right",
            fontsize=7.8,
            title_fontsize=8.2,
            frameon=True,
            facecolor="white",
            framealpha=0.9,
            edgecolor="#cbd5e1",
        )

    # Inset location map
    bathy_tif = cfg.get("bathy_tif") or cfg.get("gebco_tif")
    if not bathy_tif or not Path(str(bathy_tif)).is_file():
        cached_tifs = sorted(out_dir.glob("bathymetry_*.tif"))
        if cached_tifs:
            bathy_tif = str(cached_tifs[0])
    stn_coords = _extract_station_coords(out_dir, raw_df, cast_col)
    if stn_coords is not None and len(stn_coords) > 0:
        _draw_inset_map(ax_ts, out_dir, stn_coords, upstream_env, wm_palette, bathy_tif)

    # =========================================================================
    # Panel B: Isopycnal Spiciness (pi vs. sigma_theta)
    # =========================================================================
    if enable_spiciness_panel and ax_sp is not None:
        ax_ts.set_title("(a) T-S Diagram & Upstream Envelopes", loc="left", fontweight="bold", fontsize=11.5, pad=8)

        stn_palette: dict[str, str] = {
            "N1-1": "#e11d48",
            "N2-1": "#f97316",
            "N3-1": "#ca8a04",
            "N4-1": "#0284c7",
            "N5-1": "#1e3a8a",
        }
        extra_stns = [s for s in sorted(df["Station_Cast"].unique()) if s not in stn_palette]
        for s_name, col in zip(extra_stns, _hue_palette(len(extra_stns))):
            stn_palette[s_name] = col

        stn_leg_labels: dict[str, str] = {s: s for s in sorted(df["Station_Cast"].unique())}
        if env_metrics is not None and len(env_metrics) > 0:
            for _, r in env_metrics.iterrows():
                scast = str(r["Station_Cast"])
                if np.isfinite(r["kuro_dpi"]):
                    tsw_part = f", {r['scsw_label']} {int(round(r['scsw_hit']))}%" if np.isfinite(r["scsw_hit"]) else ""
                    stn_leg_labels[scast] = f"{scast} (KU {int(round(r['kuro_hit']))}%{tsw_part}, Δπ {r['kuro_dpi']:+.2f})"
                elif np.isfinite(r["cdw_hit"]) or np.isfinite(r["scsw_hit"]):
                    val_str = f"{int(round(r['scsw_hit']))}%" if np.isfinite(r["scsw_hit"]) else "-%"
                    stn_leg_labels[scast] = f"{scast} ({r['scsw_label']} {val_str})"

        sp_min, sp_max = float(df["spice"].min()), float(df["spice"].max())
        if upstream_env is not None and len(upstream_env["sp_polygons"]) > 0:
            env_sp_min = float(upstream_env["sp_polygons"]["spice"].min())
            env_sp_max = float(upstream_env["sp_polygons"]["spice"].max())
            sp_min = min(sp_min, max(env_sp_min, sp_min - 1.2))
            sp_max = max(sp_max, env_sp_max)
        sp_xlim = (sp_min - 0.3, sp_max + 0.3)
        sig_ylim = (float(df["sigma_theta"].max()) + 0.3, float(df["sigma_theta"].min()) - 0.3)

        if upstream_env is not None and len(upstream_env["sp_polygons"]) > 0:
            poly_sp = upstream_env["sp_polygons"]
            for wm in wm_palette:
                sub_p = poly_sp[poly_sp["water_mass"] == wm]
                if len(sub_p) == 0:
                    continue
                col = wm_palette[wm]
                patch = Polygon(
                    np.column_stack([sub_p["spice"].to_numpy(), sub_p["sigma_theta"].to_numpy()]),
                    closed=True,
                    facecolor=matplotlib.colors.to_rgba(col, alpha=0.16),
                    edgecolor=matplotlib.colors.to_rgba(col, alpha=0.65),
                    linewidth=0.8,
                    zorder=1,
                )
                ax_sp.add_patch(patch)

        for kb in key_breaks:
            if sig_ylim[1] <= kb <= sig_ylim[0]:
                ax_sp.axhline(kb, color="#64748b", linestyle="--", linewidth=0.8, zorder=2)
                ax_sp.text(
                    sp_xlim[0] + 0.08, kb - 0.06, f"σθ = {kb:.1f}",
                    ha="left", va="bottom", fontsize=7.8, color="#475569", zorder=2.5,
                )

        for stn_name in sorted(df["Station_Cast"].unique()):
            grp = df[df["Station_Cast"] == stn_name]
            col = stn_palette.get(stn_name, "#334155")
            ax_sp.plot(
                grp["spice"],
                grp["sigma_theta"],
                color=col,
                linewidth=1.5,
                alpha=0.92,
                label=stn_leg_labels.get(stn_name, stn_name),
                zorder=3,
            )
            surf = stn_labels[stn_labels["Station_Cast"] == stn_name]
            if len(surf) > 0:
                ax_sp.scatter(surf["spice"], surf["sigma_theta"], color=col, s=26, zorder=4)

        ax_sp.set_xlim(sp_xlim)
        ax_sp.set_ylim(sig_ylim)
        ax_sp.set_title(r"(b) Isopycnal Spiciness ($\pi$) vs. $\sigma_\theta$", loc="left", fontweight="bold", fontsize=11.5, pad=8)
        ax_sp.set_xlabel(r"Isopycnal Spiciness $\pi$ (kg/m³)", fontweight="bold", fontsize=11)
        ax_sp.set_ylabel(r"Potential Density Anomaly $\sigma_\theta$ (kg/m³)", fontweight="bold", fontsize=11)
        ax_sp.grid(True, linestyle=":", linewidth=0.45, color="#cbd5e1", alpha=0.6, zorder=0)
        ax_sp.tick_params(axis="both", direction="out", length=4, width=0.8, labelsize=9.5, colors="#1a1a1a")
        for sp in ax_sp.spines.values():
            sp.set_linewidth(0.9)
            sp.set_color("#1a1a1a")

        ax_sp.legend(
            title="Stations (≥50 m / σθ≥23)",
            loc="lower right",
            fontsize=7.6,
            title_fontsize=8.0,
            frameon=True,
            facecolor="white",
            framealpha=0.92,
            edgecolor="#cbd5e1",
        )

        fig.suptitle(plot_title, fontweight="bold", fontsize=13.5, y=0.98)
        fig.text(0.5, 0.925, subtitle_txt, ha="center", va="top", fontsize=9.5, color="#475569")
        fig.tight_layout(rect=[0.0, 0.0, 1.0, 0.90])
    else:
        ax_ts.set_title(f"{plot_title}\n{subtitle_txt}", fontweight="bold", fontsize=12.0, pad=10)
        fig.tight_layout()

    out_file = out_dir / "ts_diagram.png"
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_file, dpi=300, bbox_inches="tight", pad_inches=0.1, facecolor="white")
    plt.close(fig)
    print(f"[T-S] 已輸出 T-S 圖: {out_file}", flush=True)
    return str(out_file)


def main() -> int:
    parser = argparse.ArgumentParser(description="Plot T-S & Isopycnal Spiciness diagram in pure Python.")
    parser.add_argument("--config", required=True, help="Path to job_config.json")
    args = parser.parse_args()
    run_plot_ts_diagram(args.config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
