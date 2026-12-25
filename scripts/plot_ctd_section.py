#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plot_ctd_section.py
全海域通用 CTD 標準斷面圖繪製腳本 (Pure Python + Matplotlib)
支援：
- 空間變化斷面 (橫軸：經度 Longitude °E、緯度 Latitude °N、或沿航線累積距離 Distance km)
- 時間變化剖面 (橫軸：施放時間 Time / Cast)
- 讀取 Julia DIVAnd 變分內插與 CPME 誤差遮罩矩陣
- 動態適應任意海域之色階範圍與等值線間距 (亦支援使用者於 job_config.json 自訂覆寫)
- 自動結合 GEBCO/ETOPO 地形檔 (.tif) 或 CR Table 實測水深繪製海床遮罩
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
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.ticker import FormatStrFormatter, FuncFormatter, MaxNLocator, MultipleLocator
from scipy.interpolate import RegularGridInterpolator, UnivariateSpline

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from download_bathymetry import read_geotiff_grid  # noqa: E402
from plot_style import (  # noqa: E402
    FIGURE_DPI,
    SPINE_LW,
    apply_journal_rcparams,
    format_degree_tick,
    format_station_labels,
)

ODV_COLOURS = ["#feb483", "#d31f2a", "#ffc000", "#27ab19", "#0db5e6", "#7139fe", "#d16cfa"]

DEFAULT_LABELS: dict[str, dict[str, Any]] = {
    "temperature": {
        "title": "Temperature (°C)",
        "legend": "Temperature\n(°C)",
        "clamp_zero": False,
    },
    "salinity": {
        "title": "Salinity (psu)",
        "legend": "Salinity\n(psu)",
        "clamp_zero": False,
    },
    "fluorescence": {
        "title": "Fluorescence (mg/m³)",
        "legend": "Fluorescence\n(mg/m³)",
        "clamp_zero": True,
    },
    "oxygen": {
        "title": "Dissolved oxygen (mg/L)",
        "legend": "Dissolved oxygen\n(mg/L)",
        "clamp_zero": True,
    },
    "par": {
        "title": "PAR (μE/m²/s)",
        "legend": "PAR\n(μE/m²/s)",
        "clamp_zero": True,
    },
    "beamTransmission": {
        "title": "Beam Transmission (%)",
        "legend": "Beam Transmission\n(%)",
        "clamp_zero": True,
    },
    "sigmaTheta": {
        "title": r"$\sigma_\theta$ (kg/m³)",
        "legend": "$\\sigma_\\theta$\n(kg/m³)",
        "clamp_zero": False,
    },
}


def _configure_journal_style() -> None:
    apply_journal_rcparams()


def haversine_km(lon1: Any, lat1: Any, lon2: Any, lat2: Any) -> Any:
    """Great-circle distance in km between (lon1, lat1) and (lon2, lat2)."""
    r_earth = 6371.0
    to_rad = math.pi / 180.0
    dlon = (np.asarray(lon2, dtype=float) - np.asarray(lon1, dtype=float)) * to_rad
    dlat = (np.asarray(lat2, dtype=float) - np.asarray(lat1, dtype=float)) * to_rad
    lat1_r = np.asarray(lat1, dtype=float) * to_rad
    lat2_r = np.asarray(lat2, dtype=float) * to_rad
    a = np.sin(dlat / 2.0) ** 2 + np.cos(lat1_r) * np.cos(lat2_r) * np.sin(dlon / 2.0) ** 2
    c = 2.0 * np.arctan2(np.sqrt(a), np.sqrt(np.maximum(0.0, 1.0 - a)))
    res = r_earth * c
    if np.ndim(res) == 0:
        return float(res)
    return res


def _sample_polyline(lons: np.ndarray, lats: np.ndarray, n_samples: int = 500) -> tuple[np.ndarray, np.ndarray]:
    """Sample n_samples regularly spaced points along a (lon, lat) polyline."""
    seg_len = np.hypot(np.diff(lons), np.diff(lats))
    cum_len = np.concatenate([[0.0], np.cumsum(seg_len)])
    total = float(cum_len[-1])
    if total <= 0.0:
        return np.full(n_samples, lons[0]), np.full(n_samples, lats[0])
    s_grid = np.linspace(0.0, total, n_samples)
    return np.interp(s_grid, cum_len, lons), np.interp(s_grid, cum_len, lats)


def _interp_dedup(x: np.ndarray, y: np.ndarray, xout: np.ndarray) -> np.ndarray:
    """Linearly interpolate y(x) onto xout, averaging duplicate x values and clamping edges."""
    df_tmp = pd.DataFrame({"x": x, "y": y}).groupby("x", as_index=False)["y"].mean().sort_values("x")
    xu = df_tmp["x"].to_numpy(dtype=float)
    yu = df_tmp["y"].to_numpy(dtype=float)
    if len(xu) == 0:
        return np.full_like(xout, np.nan, dtype=float)
    if len(xu) == 1:
        return np.full_like(xout, yu[0], dtype=float)
    return np.interp(xout, xu, yu, left=yu[0], right=yu[-1])


def _smooth_profile(x: np.ndarray, y: np.ndarray, x_eval: np.ndarray, spar: float = 0.5) -> np.ndarray:
    """Smooth 1D bathymetry profile with spline, falling back to linear interpolation on overshoot."""
    df_tmp = pd.DataFrame({"x": x, "y": y}).groupby("x", as_index=False)["y"].mean().sort_values("x")
    xu = df_tmp["x"].to_numpy(dtype=float)
    yu = df_tmp["y"].to_numpy(dtype=float)
    if len(xu) < 4:
        return np.interp(x_eval, xu, yu, left=yu[0], right=yu[-1])
    try:
        y_var = float(np.var(yu))
        s_val = len(xu) * max(y_var, 1e-6) * (0.05 * max(0.05, float(spar)))
        sp = UnivariateSpline(xu, yu, s=s_val, k=3)
        return sp(x_eval)
    except Exception:
        return np.interp(x_eval, xu, yu, left=yu[0], right=yu[-1])


def build_bottom_polygon(
    station_meta: pd.DataFrame,
    x_axis_type: str,
    section_mode: str,
    max_plot_depth: float,
    bathy_tif: str | None = None,
    spar: float = 0.5,
) -> pd.DataFrame:
    """Build smoothed seabed depth profile along the section transect."""
    st = station_meta.sort_values("X_Coord").reset_index(drop=True)

    if (
        section_mode == "spatial"
        and bathy_tif
        and Path(bathy_tif).is_file()
        and len(st) >= 2
    ):
        try:
            glon, glat, gz = read_geotiff_grid(bathy_tif)
            if glat[0] > glat[-1]:
                glat = glat[::-1]
                gz = gz[::-1, :]
            if glon[0] > glon[-1]:
                glon = glon[::-1]
                gz = gz[:, ::-1]

            st_lons = st["Longitude"].to_numpy(dtype=float)
            st_lats = st["Latitude"].to_numpy(dtype=float)
            pts_lon, pts_lat = _sample_polyline(st_lons, st_lats, n_samples=400)

            interp = RegularGridInterpolator(
                (glat, glon), gz, method="linear", bounds_error=False, fill_value=np.nan
            )
            z_vals = interp(np.column_stack([pts_lat, pts_lon]))
            depth_vec = np.abs(z_vals.astype(float))

            if np.all(np.isfinite(depth_vec)):
                if x_axis_type == "lat":
                    x_vec = pts_lat
                elif x_axis_type == "dist":
                    x_origin = float(st["X_Coord"].iloc[0])
                    d0 = haversine_km(st_lons[0], st_lats[0], pts_lon[0], pts_lat[0])
                    seg_km = haversine_km(pts_lon[:-1], pts_lat[:-1], pts_lon[1:], pts_lat[1:])
                    x_vec = x_origin + d0 + np.concatenate([[0.0], np.cumsum(seg_km)])
                else:
                    x_vec = pts_lon

                ord_idx = np.argsort(x_vec)
                x_vec = x_vec[ord_idx]
                depth_vec = depth_vec[ord_idx]

                st_x = st["X_Coord"].to_numpy(dtype=float)
                st_cr_depth = st["Bottom_Depth"].to_numpy(dtype=float)
                d_pred = depth_vec
                st_gebco_pred = _interp_dedup(x_vec, depth_vec, st_x)

                st_offset = st_cr_depth - st_gebco_pred
                if len(np.unique(st_x)) >= 2:
                    offset_vec = _interp_dedup(st_x, st_offset, x_vec)
                else:
                    offset_vec = np.full_like(x_vec, float(np.mean(st_offset)))

                combined_vals = np.concatenate([depth_vec, st_cr_depth])
                obs_min = max(float(np.nanmin(combined_vals)), 0.0)
                obs_max = float(np.nanmax(combined_vals))
                d_calibrated = np.clip(d_pred + offset_vec, obs_min, obs_max)

                print(f"[Bathymetry] 使用 GEBCO 地形檔 (經 CR Table 實測水深校準): {Path(bathy_tif).name}", flush=True)
                return pd.DataFrame({
                    "X_Coord": x_vec,
                    "depth_smooth": d_calibrated,
                    "ymin": max_plot_depth,
                })
        except Exception:
            print("[Bathymetry] GEBCO 地形檔讀取或範圍不符，改用 CR Table 測站實測水深連線。", flush=True)

    st_x = st["X_Coord"].to_numpy(dtype=float)
    st_bdep = st["Bottom_Depth"].to_numpy(dtype=float)
    x_seq = np.linspace(float(np.min(st_x)), float(np.max(st_x)), 300)
    obs_min = max(float(np.nanmin(st_bdep)), 0.0)
    obs_max = float(np.nanmax(st_bdep))

    if len(np.unique(st_x)) < 2:
        d_smooth = np.full_like(x_seq, obs_max)
    else:
        d_lin = _interp_dedup(st_x, st_bdep, x_seq)
        if len(st) >= 4 and len(np.unique(st_x)) >= 4:
            d_raw = _smooth_profile(st_x, st_bdep, x_seq, spar=0.4)
            if np.any(d_raw < obs_min) or np.any(d_raw > obs_max):
                d_smooth = d_lin
            else:
                d_smooth = d_raw
        else:
            d_smooth = d_lin

    return pd.DataFrame({
        "X_Coord": x_seq,
        "depth_smooth": np.clip(d_smooth, obs_min, obs_max),
        "ymin": max_plot_depth,
    })


def compute_par_1percent_curve(
    profiles_csv: str | Path,
    station_meta: pd.DataFrame,
    max_plot_depth: float,
) -> pd.DataFrame | None:
    """Compute 1% surface PAR euphotic depth per station."""
    p = Path(profiles_csv)
    if not p.is_file():
        return None
    prof = pd.read_csv(p, encoding="utf-8-sig")
    if not {"Station_Cast", "Depth", "par"}.issubset(prof.columns):
        return None

    rows: list[dict[str, Any]] = []
    st_ord = station_meta.sort_values("X_Coord")
    for _, st_row in st_ord.iterrows():
        cid = str(st_row["Station_Cast"])
        xval = float(st_row["X_Coord"])
        sub = prof[prof["Station_Cast"].astype(str) == cid].copy()
        sub["Depth"] = pd.to_numeric(sub["Depth"], errors="coerce")
        sub["par"] = pd.to_numeric(sub["par"], errors="coerce")
        sub = sub.dropna(subset=["Depth", "par"]).sort_values("Depth")
        if len(sub) < 2:
            continue
        z = sub["Depth"].to_numpy(dtype=float)
        pp = sub["par"].to_numpy(dtype=float)
        if not np.isfinite(pp[0]) or pp[0] <= 0:
            continue
        threshold = 0.01 * pp[0]
        cross_idx = np.where((pp[:-1] > threshold) & (pp[1:] <= threshold))[0]
        if len(cross_idx) == 0:
            continue
        j = int(cross_idx[0])
        z_cross = z[j] + (z[j + 1] - z[j]) * (threshold - pp[j]) / (pp[j + 1] - pp[j])
        if np.isfinite(z_cross):
            rows.append({"Station_Cast": cid, "X_Coord": xval, "Depth_1pct": float(z_cross)})

    if not rows:
        return None
    out_df = pd.DataFrame(rows).sort_values("X_Coord").reset_index(drop=True)
    summary_txt = ", ".join(f"{r['Station_Cast']}={r['Depth_1pct']:.1f}m" for _, r in out_df.iterrows())
    print(f"[Plot] 1% PAR euphotic depth ({len(out_df)}/{len(st_ord)} stations): {summary_txt}", flush=True)
    return out_df[out_df["Depth_1pct"] <= max_plot_depth].reset_index(drop=True)


def compute_station_depth_envelope(
    profiles_csv: str | Path | None,
    station_meta: pd.DataFrame,
    xgrid: np.ndarray | list[float],
) -> np.ndarray | None:
    """Linearly interpolate maximum cast depth across xgrid."""
    st_ord = station_meta.sort_values("X_Coord").reset_index(drop=True)
    if "Max_Cast_Depth" in st_ord.columns:
        st_max_depth = pd.to_numeric(st_ord["Max_Cast_Depth"], errors="coerce").to_numpy(dtype=float)
    else:
        st_max_depth = np.full(len(st_ord), np.nan, dtype=float)

    if profiles_csv and Path(profiles_csv).is_file() and "Station_Cast" in st_ord.columns:
        prof = pd.read_csv(profiles_csv, encoding="utf-8-sig")
        if {"Station_Cast", "Depth"}.issubset(prof.columns):
            prof["Depth"] = pd.to_numeric(prof["Depth"], errors="coerce")
            prof_max = prof.dropna(subset=["Depth"]).groupby("Station_Cast")["Depth"].max()
            for idx, cid in enumerate(st_ord["Station_Cast"].astype(str)):
                if cid in prof_max.index and np.isfinite(prof_max[cid]):
                    st_max_depth[idx] = float(prof_max[cid])

    st_x_all = pd.to_numeric(st_ord["X_Coord"], errors="coerce").to_numpy(dtype=float)
    valid = np.isfinite(st_x_all) & np.isfinite(st_max_depth)
    st_x = st_x_all[valid]
    st_d = st_max_depth[valid]
    xg = np.asarray(xgrid, dtype=float)
    if len(st_x) == 0:
        return None
    if len(np.unique(st_x)) < 2:
        return np.full_like(xg, float(np.max(st_d)), dtype=float)
    df_tmp = pd.DataFrame({"x": st_x, "d": st_d}).groupby("x", as_index=False)["d"].max().sort_values("x")
    xu = df_tmp["x"].to_numpy(dtype=float)
    du = df_tmp["d"].to_numpy(dtype=float)
    return np.interp(xg, xu, du, left=du[0], right=du[-1])


def compute_default_depth_tick_by(max_plot_depth: float) -> float:
    """Choose adaptive depth axis tick interval based on max_plot_depth."""
    if not np.isfinite(max_plot_depth) or max_plot_depth <= 0:
        return 25.0
    if max_plot_depth < 50:
        return 5.0 if max_plot_depth <= 25 else 10.0
    if max_plot_depth <= 200:
        return 25.0
    if max_plot_depth <= 500:
        return 50.0
    raw = max_plot_depth / 6.0
    mag = 10.0 ** math.floor(math.log10(raw))
    norm = raw / mag
    if norm <= 1.5:
        return 1.0 * mag
    if norm <= 3.5:
        return 2.0 * mag
    if norm <= 7.5:
        return 5.0 * mag
    return 10.0 * mag


def resolve_plot_options(cfg: dict[str, Any], section_mode: str, max_plot_depth: float) -> dict[str, Any]:
    """Resolve section plot options with safe defaults."""
    station_envelope_mask = bool(cfg.get("station_envelope_mask", False))
    default_tick_by = compute_default_depth_tick_by(max_plot_depth)

    depth_tick_by = default_tick_by
    if cfg.get("depth_tick_by") is not None:
        try:
            val = float(cfg["depth_tick_by"])
            if np.isfinite(val) and val > 0:
                depth_tick_by = val
        except (TypeError, ValueError):
            pass

    raw_color = str(cfg.get("station_label_color") or "").strip()
    station_label_color = raw_color if raw_color else "#b91c1c"

    x_decimals: int | None = None
    if cfg.get("x_decimals") is not None:
        try:
            val_int = int(cfg["x_decimals"])
            if val_int >= 0:
                x_decimals = val_int
        except (TypeError, ValueError):
            pass

    n_breaks = int(math.floor(max_plot_depth / depth_tick_by)) + 1
    depth_breaks = [round(i * depth_tick_by, 6) for i in range(n_breaks) if i * depth_tick_by <= max_plot_depth + 1e-9]

    return {
        "station_envelope_mask": station_envelope_mask,
        "depth_tick_by": depth_tick_by,
        "depth_breaks": depth_breaks,
        "station_label_color": station_label_color,
        "x_decimals": x_decimals,
    }


def _make_contour_levels(vmin: float, vmax: float, step: float) -> np.ndarray:
    if not np.isfinite(step) or step <= 0 or vmax <= vmin:
        return np.array([], dtype=float)
    start = math.ceil((vmin - 1e-9) / step) * step
    stop = math.floor((vmax + 1e-9) / step) * step
    if stop < start:
        return np.array([], dtype=float)
    n = int(round((stop - start) / step)) + 1
    if n > 500:
        return np.array([], dtype=float)
    return np.linspace(start, stop, n)


def _resolve_odv_limits_and_step(
    p_name: str,
    bm_val: list[float],
    clamp_zero: bool,
    is_custom_bm: bool,
) -> tuple[float, float, float]:
    """Return clean rounded (vmin, vmax, major_step) for ODV-style colorbars and contours."""
    vmin, vmax = float(bm_val[1]), float(bm_val[0])
    major_step = float(bm_val[2]) if len(bm_val) > 2 and bm_val[2] > 0 else 1.0
    p_low = p_name.lower()

    if not is_custom_bm:
        if "temp" in p_low:
            major_step = 2.5
            round_step = 5.0
        elif "sal" in p_low:
            major_step = 0.2
            round_step = 0.2
        elif "sigma" in p_low or "dens" in p_low:
            major_step = 0.5
            round_step = 0.5
        else:
            round_step = major_step

        vmin = math.floor((vmin + 1e-9) / round_step) * round_step
        vmax = math.ceil((vmax - 1e-9) / round_step) * round_step
        if clamp_zero or any(k in p_low for k in ("par", "fluo", "oxy")):
            vmin = max(0.0, vmin)
        if "transmission" in p_low or "cstar" in p_low:
            vmax = min(100.0, vmax)

    if vmax <= vmin:
        vmax = vmin + max(major_step, 1e-6)
    return round(vmin, 6), round(vmax, 6), major_step


def _render_section_panel(
    fig: plt.Figure,
    ax: plt.Axes,
    p_name: str,
    xgrid: np.ndarray,
    ygrid: np.ndarray,
    grid_vals: np.ndarray,
    bm_val: list[float],
    lbl_cfg: dict[str, Any],
    x_label: str,
    x_axis_type: str,
    max_plot_depth: float,
    bottom_y: np.ndarray,
    station_meta: pd.DataFrame,
    plot_opts: dict[str, Any],
    par_1pct_df: pd.DataFrame | None,
    bottle_pts: pd.DataFrame | None,
    is_combined: bool = False,
) -> None:
    """Render one oceanographic section panel onto ax."""
    odv_cmap = LinearSegmentedColormap.from_list("odv_section", list(reversed(ODV_COLOURS)), N=256)
    odv_cmap.set_bad(color=(1.0, 1.0, 1.0, 0.0))
    odv_cmap.set_under(odv_cmap(0.0))
    odv_cmap.set_over(odv_cmap(1.0))

    vmin, vmax = float(bm_val[1]), float(bm_val[0])
    if vmax <= vmin:
        vmax = vmin + 1e-6

    # grid_vals has shape (ny, nx)
    xx, yy = np.meshgrid(xgrid, ygrid)
    mesh = ax.pcolormesh(
        xx,
        yy,
        grid_vals,
        cmap=odv_cmap,
        vmin=vmin,
        vmax=vmax,
        shading="gouraud",
        rasterized=True,
        zorder=1,
    )

    # Major contours only at clean intervals (thin solid black lines, sparse labels)
    major_levels = _make_contour_levels(vmin, vmax, float(bm_val[2]))

    if len(major_levels) > 0:
        cs_maj = ax.contour(
            xgrid,
            ygrid,
            grid_vals,
            levels=major_levels,
            colors="#111111",
            alpha=0.85,
            linewidths=0.55,
            zorder=3,
        )
        # Place 1 clean label per target contour comfortably inside open water
        if "temp" in p_name.lower():
            label_levels = [lv for lv in major_levels if abs((lv / 5.0) - round(lv / 5.0)) < 1e-6]
            if not label_levels:
                label_levels = list(major_levels[::2] if len(major_levels) > 8 else major_levels)
        elif "sigma" in p_name.lower() or "dens" in p_name.lower():
            label_levels = [lv for lv in major_levels if abs(lv - round(lv)) < 1e-6]
            if not label_levels:
                label_levels = list(major_levels[::2] if len(major_levels) > 8 else major_levels)
        else:
            label_levels = list(major_levels[::2] if len(major_levels) > 10 else major_levels)

        x_span = float(xgrid[-1] - xgrid[0]) if len(xgrid) > 1 else 1.0
        x_lo_lbl = float(xgrid[0]) + 0.10 * x_span
        x_hi_lbl = float(xgrid[-1]) - 0.10 * x_span
        y_top_clear = max(18.0, 0.04 * max_plot_depth)
        y_bot_clear = 0.04 * max_plot_depth
        halo_c = [pe.withStroke(linewidth=2.4, foreground="white")]
        placed_pts: list[tuple[float, float]] = []

        for lv_idx, (lv, segs) in enumerate(zip(cs_maj.levels, cs_maj.allsegs)):
            if not any(abs(float(lv) - float(t_lv)) < 1e-6 for t_lv in label_levels):
                continue
            best_pt: tuple[float, float] | None = None
            best_score = -1.0
            for seg in segs:
                if len(seg) < 2:
                    continue
                xs_s = seg[:, 0]
                ys_s = seg[:, 1]
                b_at_x = np.interp(xs_s, xgrid, bottom_y)
                valid_mask = (
                    (xs_s >= x_lo_lbl)
                    & (xs_s <= x_hi_lbl)
                    & (ys_s >= y_top_clear)
                    & (ys_s <= np.minimum(max_plot_depth - y_bot_clear, b_at_x - y_bot_clear))
                )
                valid_idx = np.where(valid_mask)[0]
                if len(valid_idx) == 0:
                    continue
                # Stagger fractional position along valid segment to avoid vertical label stacking
                frac = 0.35 + 0.30 * ((lv_idx % 3) / 2.0)
                pick_pos = valid_idx[min(len(valid_idx) - 1, int(frac * len(valid_idx)))]
                px, py = float(xs_s[pick_pos]), float(ys_s[pick_pos])
                # Prefer longer segments and points well separated from already-placed labels
                min_dist = min(
                    (math.hypot((px - ox) / max(x_span, 1e-6), (py - oy) / max(max_plot_depth, 1e-6)) for ox, oy in placed_pts),
                    default=1.0,
                )
                score = min(min_dist, 0.25) * 100.0 + len(valid_idx) * 0.01
                if score > best_score:
                    best_score = score
                    best_pt = (px, py)
            if best_pt is not None:
                placed_pts.append(best_pt)
                ax.text(
                    best_pt[0],
                    best_pt[1],
                    f"{float(lv):g}",
                    ha="center",
                    va="center",
                    fontsize=7.8 if is_combined else 8.8,
                    fontweight="semibold",
                    color="#111111",
                    path_effects=halo_c,
                    zorder=3.5,
                )

    # Seabed polygon (deep charcoal #3a3a3a)
    ax.fill_between(
        xgrid,
        np.minimum(bottom_y, max_plot_depth),
        max_plot_depth,
        facecolor="#3a3a3a",
        edgecolor="none",
        zorder=4,
    )

    # Sea surface reference line at Depth = 0
    ax.axhline(0.0, color="#1a1a1a", linewidth=0.7, zorder=4.5)

    # Station cast trajectory dotted lines & bottom triangles
    st_x = station_meta["X_Coord"].to_numpy(dtype=float)
    st_maxd = np.minimum(station_meta["Max_Cast_Depth"].to_numpy(dtype=float), max_plot_depth)
    for xv, dv in zip(st_x, st_maxd):
        ax.plot([xv, xv], [0.0, dv], linestyle=":", color="#404040", linewidth=0.8, zorder=5)
    ax.scatter(
        st_x,
        st_maxd,
        marker="v",
        s=20,
        facecolor="#1a1a1a",
        edgecolor="#1a1a1a",
        zorder=5.5,
    )

    # Top margin station labels with vertical leader lines
    top_margin_y = -0.13 * max_plot_depth
    if "Station" in station_meta.columns and "Cast" in station_meta.columns:
        unified_labels = format_station_labels(station_meta["Station"].tolist(), station_meta["Cast"].tolist())
    elif "Station_Cast" in station_meta.columns:
        unified_labels = format_station_labels(station_meta["Station_Cast"].tolist())
    else:
        unified_labels = [str(r.get("Label") or "") for _, r in station_meta.iterrows()]

    n_st = len(station_meta)
    x_lo, x_hi = float(xgrid[0]), float(xgrid[-1])
    x_span = max(x_hi - x_lo, 1e-9)
    min_gap = 0.09 if is_combined else 0.06
    keep_label_indices: set[int] = set()
    if n_st > 0:
        keep_label_indices.add(0)
        keep_label_indices.add(n_st - 1)
        last_kept_frac = (float(station_meta.iloc[0]["X_Coord"]) - x_lo) / x_span
        end_frac = (float(station_meta.iloc[-1]["X_Coord"]) - x_lo) / x_span
        for idx_st in range(1, n_st - 1):
            frac = (float(station_meta.iloc[idx_st]["X_Coord"]) - x_lo) / x_span
            if (frac - last_kept_frac) >= min_gap and (end_frac - frac) >= min_gap * 0.85:
                keep_label_indices.add(idx_st)
                last_kept_frac = frac

    for idx_st, (_, st_row) in enumerate(station_meta.iterrows()):
        if idx_st not in keep_label_indices:
            continue
        xv = float(st_row["X_Coord"])
        lbl = unified_labels[idx_st]
        ax.plot([xv, xv], [0.0, top_margin_y * 0.35], color="#555555", linewidth=0.6, zorder=6)
        ax.text(
            xv,
            top_margin_y * 0.65,
            lbl,
            ha="center",
            va="center",
            fontsize=8.0 if is_combined else 9.5,
            fontweight="bold",
            color=plot_opts["station_label_color"],
            bbox=dict(
                boxstyle="round,pad=0.2",
                facecolor="white",
                edgecolor="#cbd5e1",
                linewidth=0.6,
                alpha=0.95,
            ),
            zorder=6.5,
            clip_on=False,
        )

    # 1% PAR euphotic depth dashed curve
    if p_name.lower() == "par" and par_1pct_df is not None and len(par_1pct_df) >= 2:
        ax.plot(
            par_1pct_df["X_Coord"].to_numpy(dtype=float),
            par_1pct_df["Depth_1pct"].to_numpy(dtype=float),
            linestyle="--",
            color="#111111",
            linewidth=1.3,
            label="1% PAR (Euphotic depth)",
            zorder=6.8,
        )
        leg = ax.legend(
            loc="lower right",
            frameon=True,
            facecolor="white",
            framealpha=0.88,
            edgecolor="#cccccc",
            fontsize=7.8 if is_combined else 8.5,
        )
        leg.set_zorder(8)

    # Bottle sampling points overlay
    if bottle_pts is not None and len(bottle_pts) > 0:
        ax.scatter(
            bottle_pts["X_Coord"].to_numpy(dtype=float),
            bottle_pts["Depth"].to_numpy(dtype=float),
            marker="D",
            s=42 if is_combined else 56,
            facecolor="white",
            edgecolor="#111111",
            linewidth=0.9,
            zorder=7,
        )

    # Axes formatting (ODV 4-sided frame + subtle reference gridlines)
    ax.set_xlim(float(xgrid[0]), float(xgrid[-1]))
    ax.set_ylim(max_plot_depth, top_margin_y)
    ax.set_yticks(plot_opts["depth_breaks"])
    x_span_deg = float(xgrid[-1] - xgrid[0]) if len(xgrid) > 1 else 0.0
    if plot_opts["x_decimals"] is not None:
        if x_axis_type == "lon" and 0.8 <= x_span_deg <= 4.5:
            ax.xaxis.set_major_locator(MultipleLocator(0.5))
        ax.xaxis.set_major_formatter(FormatStrFormatter(f"%.{plot_opts['x_decimals']}f"))
    elif x_axis_type == "lon":
        if 0.8 <= x_span_deg <= 4.5:
            ax.xaxis.set_major_locator(MultipleLocator(0.5))
        else:
            ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: format_degree_tick(x, "x")))
    elif x_axis_type == "lat":
        ax.xaxis.set_major_locator(MaxNLocator(nbins=6))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: format_degree_tick(x, "y")))
    else:
        ax.xaxis.set_major_locator(MaxNLocator(nbins=6))

    ax.set_xlabel(x_label, fontweight="bold", fontsize=10.5 if is_combined else 11.5)
    ax.set_ylabel("Depth (m)", fontweight="bold", fontsize=10.5 if is_combined else 11.5)
    ax.set_title(lbl_cfg["title"], fontweight="bold", fontsize=11.5 if is_combined else 12.5, pad=8)

    ax.tick_params(axis="both", which="major", direction="out", length=4, width=0.8, labelsize=9.0 if is_combined else 9.5, color="#1a1a1a")
    for sp_name in ("top", "bottom", "left", "right"):
        ax.spines[sp_name].set_visible(True)
        ax.spines[sp_name].set_linewidth(SPINE_LW)
        ax.spines[sp_name].set_color("#1a1a1a")
    ax.grid(True, which="major", linestyle=":", linewidth=0.5, color="#334155", alpha=0.22, zorder=2.5)

    cb = fig.colorbar(
        mesh,
        ax=ax,
        extend="both",
        fraction=0.028 if is_combined else 0.024,
        pad=0.015 if is_combined else 0.02,
        shrink=0.80 if is_combined else 0.92,
        aspect=24,
    )
    cb.set_label(lbl_cfg["legend"], fontweight="bold", fontsize=9.0 if is_combined else 9.5)
    cb.ax.tick_params(labelsize=8.5, direction="out", length=3, width=0.7)
    cb.outline.set_linewidth(0.8)


def run_plot_section(config_path: str | Path) -> None:
    """Main entry point: render per-parameter and combined CTD section PNGs."""
    _configure_journal_style()
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    out_dir = Path(cfg["output_dir"])
    selected_params = list(cfg.get("selected_params") or [])
    section_mode = str(cfg.get("section_mode") or "spatial")
    x_axis_type = str(cfg.get("x_axis_type") or "lon")
    cpme_limit = float(
        cfg["cpme_limit"]
        if cfg.get("cpme_limit") is not None
        else (cfg["cpme_threshold"] if cfg.get("cpme_threshold") is not None else 0.35)
    )
    bathy_tif = cfg.get("bathy_tif") or cfg.get("gebco_tif")
    if not bathy_tif or not Path(str(bathy_tif)).is_file():
        for cand_bathy in [out_dir / "bathy.tif", *sorted(out_dir.glob("bathymetry_*.tif"))]:
            if cand_bathy.is_file():
                bathy_tif = str(cand_bathy)
                break
    bathy_spar = float(cfg["bathy_spar"]) if cfg.get("bathy_spar") is not None else 0.5
    show_par_1percent = bool(cfg.get("show_par_1percent", True))
    raw_title = str(cfg.get("plot_title") or "").strip()
    plot_title = raw_title if raw_title else None

    station_meta = pd.read_csv(out_dir / "station_summary.csv", encoding="utf-8-sig")
    param_ranges = json.loads((out_dir / "param_ranges.json").read_text(encoding="utf-8"))

    xgrid = np.loadtxt(out_dir / "diva_xgrid.csv", delimiter=",", dtype=float)
    ygrid = np.loadtxt(out_dir / "diva_ygrid.csv", delimiter=",", dtype=float)
    xgrid = np.atleast_1d(xgrid)
    ygrid = np.atleast_1d(ygrid)
    nx = len(xgrid)
    ny = len(ygrid)
    max_plot_depth = float(np.nanmax(ygrid))
    plot_opts = resolve_plot_options(cfg, section_mode, max_plot_depth)

    envelope_y: np.ndarray | None = None
    if plot_opts["station_envelope_mask"]:
        envelope_y = compute_station_depth_envelope(
            out_dir / "ctd_1m_profiles.csv",
            station_meta,
            xgrid,
        )
        if envelope_y is not None:
            print(
                f"[Plot] Station depth envelope mask enabled (range: {np.nanmin(envelope_y):.1f}-{np.nanmax(envelope_y):.1f} m)",
                flush=True,
            )

    bottom_path = build_bottom_polygon(
        station_meta,
        x_axis_type,
        section_mode,
        max_plot_depth,
        bathy_tif=bathy_tif,
        spar=bathy_spar,
    )
    bottom_y = _interp_dedup(
        bottom_path["X_Coord"].to_numpy(dtype=float),
        bottom_path["depth_smooth"].to_numpy(dtype=float),
        xgrid,
    )

    x_label_map = {
        "lon": "Longitude",
        "lat": "Latitude",
        "dist": "Distance along transect (km)",
        "time": "Elapsed Time (hours)",
    }
    x_label = x_label_map.get(x_axis_type, "Longitude")

    bottle_pts: pd.DataFrame | None = None
    raw_bp = str(cfg.get("bottle_points_csv") or "").strip()
    if raw_bp:
        bp_path = Path(raw_bp)
        if not bp_path.is_file():
            raise FileNotFoundError(f"bottle_points_csv file not found: {bp_path}")
        bp_df = pd.read_csv(bp_path, encoding="utf-8-sig")
        missing_cols = {"X_Coord", "Depth"} - set(bp_df.columns)
        if missing_cols:
            raise ValueError(
                f"bottle_points_csv missing required column(s): {', '.join(sorted(missing_cols))} "
                f"(found: {', '.join(bp_df.columns)})"
            )
        bp_df["X_Coord"] = pd.to_numeric(bp_df["X_Coord"], errors="coerce")
        bp_df["Depth"] = pd.to_numeric(bp_df["Depth"], errors="coerce")
        bp_plotted = bp_df.dropna(subset=["X_Coord", "Depth"])
        bp_plotted = bp_plotted[bp_plotted["Depth"] <= max_plot_depth].reset_index(drop=True)
        print(
            f"[Plot] Loaded bottle points from {bp_path.name}: {len(bp_df)} total, "
            f"{len(bp_plotted)} plotted (Depth <= {max_plot_depth:.1f} m)",
            flush=True,
        )
        bottle_pts = bp_plotted

    par_1pct_df: pd.DataFrame | None = None
    if show_par_1percent and any(p.lower() == "par" for p in selected_params):
        par_1pct_df = compute_par_1percent_curve(
            out_dir / "ctd_1m_profiles.csv",
            station_meta,
            max_plot_depth,
        )

    prepared_panels: list[tuple[str, np.ndarray, list[float], dict[str, Any]]] = []
    yy_mat = np.broadcast_to(ygrid[:, None], (ny, nx))
    bottom_mat = np.broadcast_to(bottom_y[None, :], (ny, nx))

    for p_name in selected_params:
        int_path = out_dir / f"diva_int_{p_name}.csv"
        err_path = out_dir / f"diva_err_{p_name}.csv"
        if not int_path.is_file():
            continue

        int_mat = np.loadtxt(int_path, delimiter=",", dtype=float)
        err_mat = np.loadtxt(err_path, delimiter=",", dtype=float)
        int_mat = np.atleast_2d(int_mat)
        err_mat = np.atleast_2d(err_mat)

        lbl_cfg = DEFAULT_LABELS.get(
            p_name,
            {"title": p_name, "legend": p_name, "clamp_zero": False},
        )
        if lbl_cfg["clamp_zero"]:
            int_mat = np.where(int_mat < 0.0, 0.0, int_mat)

        custom_bm = cfg.get("custom_bm") or {}
        is_custom_bm = isinstance(custom_bm, dict) and p_name in custom_bm and custom_bm[p_name] is not None
        if is_custom_bm:
            bm_val = [float(v) for v in custom_bm[p_name]]
        else:
            bm_val = [float(v) for v in param_ranges[p_name]["recommended_bm"]]

        if "transmission" in p_name.lower() or "cstar" in p_name.lower():
            bm_val[0] = min(bm_val[0], 100.0)
        if lbl_cfg["clamp_zero"] or any(k in p_name.lower() for k in ("par", "fluo", "oxy")):
            bm_val[1] = max(bm_val[1], 0.0)

        vmin_odv, vmax_odv, step_odv = _resolve_odv_limits_and_step(
            p_name, bm_val, bool(lbl_cfg["clamp_zero"]), is_custom_bm
        )
        bm_val = [vmax_odv, vmin_odv, step_odv, bm_val[3] if len(bm_val) > 3 else step_odv / 5.0]

        # Transpose (nx, ny) -> (ny, nx) for Depth-vs-X plotting
        int_t = np.clip(int_mat.T, bm_val[1], bm_val[0])
        grid_vals = int_t.copy()
        grid_vals[err_mat.T > cpme_limit] = np.nan
        dy = float(np.median(np.diff(ygrid))) if ny > 1 else 1.0
        for col_j in range(nx):
            finite_rows = np.where(np.isfinite(grid_vals[:, col_j]))[0]
            int_finite = np.where(np.isfinite(int_t[:, col_j]))[0]
            if len(finite_rows) == 0 or len(int_finite) == 0:
                continue
            deepest_int = int(int_finite[-1])
            if bottom_y[col_j] <= max_plot_depth and ygrid[deepest_int] >= bottom_y[col_j] - max(6.0 * dy, 25.0):
                nan_mask = np.isnan(grid_vals[: deepest_int + 1, col_j])
                grid_vals[: deepest_int + 1, col_j][nan_mask] = int_t[: deepest_int + 1, col_j][nan_mask]
                fill_val = grid_vals[deepest_int, col_j]
                for row_i in range(deepest_int + 1, ny):
                    if ygrid[row_i] > bottom_y[col_j] + dy:
                        break
                    grid_vals[row_i, col_j] = fill_val
        # Fill any residual isolated 1-2 cell NaN holes near the seabed boundary
        for _pass in range(2):
            nan_r, nan_c = np.where(np.isnan(grid_vals) & (yy_mat <= bottom_mat + dy))
            if len(nan_r) == 0:
                break
            updates: list[tuple[int, int, float]] = []
            for r_i, c_j in zip(nan_r, nan_c):
                nbrs = []
                for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    rr, cc = r_i + dr, c_j + dc
                    if 0 <= rr < ny and 0 <= cc < nx and np.isfinite(grid_vals[rr, cc]):
                        nbrs.append(float(grid_vals[rr, cc]))
                if len(nbrs) >= 2:
                    updates.append((int(r_i), int(c_j), float(np.mean(nbrs))))
            if not updates:
                break
            for r_i, c_j, val_f in updates:
                grid_vals[r_i, c_j] = val_f
        grid_vals[yy_mat > bottom_mat + dy] = np.nan
        if envelope_y is not None:
            env_mat = np.broadcast_to(envelope_y[None, :], (ny, nx))
            grid_vals[yy_mat > (env_mat + 1.0)] = np.nan
        else:
            # Propagate deepest valid water value downward beneath the seabed polygon so
            # pcolormesh(shading="gouraud") has finite quad corners along steep slopes.
            for col_j in range(nx):
                fin = np.where(np.isfinite(grid_vals[:, col_j]))[0]
                if len(fin) > 0:
                    last_r = int(fin[-1])
                    if last_r + 1 < ny:
                        grid_vals[last_r + 1 :, col_j] = grid_vals[last_r, col_j]

        grid_vals = np.clip(grid_vals, bm_val[1], bm_val[0])

        # Render individual section figure
        fig, ax = plt.subplots(figsize=(11.0, 5.5), dpi=FIGURE_DPI)
        _render_section_panel(
            fig=fig,
            ax=ax,
            p_name=p_name,
            xgrid=xgrid,
            ygrid=ygrid,
            grid_vals=grid_vals,
            bm_val=bm_val,
            lbl_cfg=lbl_cfg,
            x_label=x_label,
            x_axis_type=x_axis_type,
            max_plot_depth=max_plot_depth,
            bottom_y=bottom_y,
            station_meta=station_meta,
            plot_opts=plot_opts,
            par_1pct_df=par_1pct_df,
            bottle_pts=bottle_pts,
            is_combined=False,
        )
        fig.tight_layout()
        single_file = out_dir / f"section_{p_name}.png"
        fig.savefig(single_file, dpi=FIGURE_DPI, bbox_inches="tight", pad_inches=0.1, facecolor="white")
        plt.close(fig)
        print(f"[Plot] 已輸出單張斷面圖: {single_file}", flush=True)

        prepared_panels.append((p_name, grid_vals, bm_val, lbl_cfg))

    if len(prepared_panels) > 1:
        if cfg.get("combined_ncol") is not None:
            ncol_grid = max(1, int(cfg["combined_ncol"]))
        else:
            ncol_grid = min(3, len(prepared_panels))
        nrow_grid = int(math.ceil(len(prepared_panels) / ncol_grid))

        fig_c, axes = plt.subplots(
            nrow_grid,
            ncol_grid,
            figsize=(8.2 * ncol_grid, 5.0 * nrow_grid),
            dpi=FIGURE_DPI,
            squeeze=False,
        )
        axes_flat = axes.ravel()
        for idx, (p_name, grid_vals, bm_val, lbl_cfg) in enumerate(prepared_panels):
            _render_section_panel(
                fig=fig_c,
                ax=axes_flat[idx],
                p_name=p_name,
                xgrid=xgrid,
                ygrid=ygrid,
                grid_vals=grid_vals,
                bm_val=bm_val,
                lbl_cfg=lbl_cfg,
                x_label=x_label,
                x_axis_type=x_axis_type,
                max_plot_depth=max_plot_depth,
                bottom_y=bottom_y,
                station_meta=station_meta,
                plot_opts=plot_opts,
                par_1pct_df=par_1pct_df,
                bottle_pts=bottle_pts,
                is_combined=True,
            )
        for idx in range(len(prepared_panels), len(axes_flat)):
            axes_flat[idx].set_visible(False)

        if plot_title:
            fig_c.suptitle(plot_title, fontweight="bold", fontsize=14.0, y=0.995)
            fig_c.tight_layout(rect=[0.0, 0.0, 1.0, 0.96], w_pad=2.8, h_pad=2.0)
        else:
            fig_c.tight_layout(w_pad=2.8, h_pad=2.0)

        combined_file = out_dir / "section_ALL_combined.png"
        fig_c.savefig(combined_file, dpi=FIGURE_DPI, bbox_inches="tight", pad_inches=0.12, facecolor="white")
        plt.close(fig_c)
        print(f"[Plot] 已輸出合併斷面大圖: {combined_file}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Plot CTD section diagrams in pure Python.")
    parser.add_argument("--config", required=True, help="Path to job_config.json")
    args = parser.parse_args()
    run_plot_section(args.config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
