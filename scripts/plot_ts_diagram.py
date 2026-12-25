#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
plot_ts_diagram.py
T-S (Temperature-Salinity) Diagram plotting script (Pure Python + Matplotlib).
Reads ctd_1m_profiles.csv + resolved_config.json (or job_config.json) and outputs ts_diagram.png.
Uses only numpy, pandas, matplotlib (with optional gsw/cmocean if installed).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Iterable

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.patches import Polygon
from matplotlib.ticker import FuncFormatter, MaxNLocator, MultipleLocator
from matplotlib.transforms import Bbox

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

try:
    from download_bathymetry import download_etopo_erddap, read_geotiff_grid
except ImportError:
    download_etopo_erddap = None  # type: ignore
    read_geotiff_grid = None  # type: ignore

# ---------------------------------------------------------------------------
# Pure-NumPy UNESCO EOS-80 Potential Density (sigma_theta)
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


def compute_sigma_theta(
    salinity: np.ndarray,
    temperature: np.ndarray,
    pressure: np.ndarray | float = 0.0,
    lon: float = 122.0,
    lat: float = 25.0,
) -> np.ndarray:
    """Compute sigma_theta using TEOS-10 (gsw) if available, else UNESCO EOS-80."""
    s = np.asarray(salinity, dtype=float)
    t = np.asarray(temperature, dtype=float)
    p = np.asarray(pressure, dtype=float)
    try:
        import gsw  # type: ignore

        sa = gsw.SA_from_SP(s, p, lon, lat)
        ct = gsw.CT_from_t(sa, t, p)
        return np.asarray(gsw.sigma0(sa, ct), dtype=float)
    except ImportError:
        return unesco_sigma0(s, t, p)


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
    """Build per-water-mass T-S envelopes from upstream reference CSV."""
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

    ref_df["sigma_theta"] = compute_sigma_theta(
        ref_df["salinity"].to_numpy(),
        ref_df["temperature"].to_numpy(),
        ref_df["depth"].to_numpy(),
    )
    ref_df = ref_df.sort_values(["water_mass", "station_id", "sigma_theta"]).reset_index(drop=True)

    stats_list: list[pd.DataFrame] = []
    ts_poly_list: list[pd.DataFrame] = []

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
                sub_df.groupby("sigma_theta", as_index=False)[["salinity", "temperature"]]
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
            }))

        if not interp_frames:
            continue
        interp_all = pd.concat(interp_frames, ignore_index=True).dropna(subset=["salinity", "temperature"])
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
            })
        env_stats = pd.DataFrame(rows_env).sort_values("sigma_theta").reset_index(drop=True)
        sg_arr = env_stats["sigma_theta"].to_numpy()
        for col in ("S_min", "T_min", "S_max", "T_max"):
            env_stats[col] = _ksmooth_normal(sg_arr, env_stats[col].to_numpy(), bw=0.12)
        env_stats["water_mass"] = wm

        stats_list.append(env_stats)
        ts_poly_list.append(pd.DataFrame({
            "water_mass": wm,
            "salinity": np.concatenate([env_stats["S_min"].to_numpy(), env_stats["S_max"].to_numpy()[::-1]]),
            "temperature": np.concatenate([env_stats["T_min"].to_numpy(), env_stats["T_max"].to_numpy()[::-1]]),
        }))

    if not stats_list:
        return None

    ref_pts = ref_df.dropna(subset=["lon", "lat"])[["water_mass", "station_id", "lon", "lat"]].drop_duplicates()
    return {
        "stats": pd.concat(stats_list, ignore_index=True),
        "ts_polygons": pd.concat(ts_poly_list, ignore_index=True),
        "points": ref_pts.reset_index(drop=True),
    }


def _station_color_map(casts: list[str]) -> dict[str, str]:
    """Assign each station a maximally contrasting qualitative color (alternating hues)."""
    palette = [
        "#D62728",  # Crimson Red
        "#1F77B4",  # Royal Blue
        "#009E73",  # Emerald Teal-Green
        "#E67E22",  # Vivid Orange
        "#7B2CBF",  # Deep Purple
        "#8C564B",  # Warm Brown
        "#E377C2",  # Magenta
        "#17BECF",  # Cyan
        "#BCBD22",  # Olive
        "#34495E",  # Charcoal Slate
    ]
    return {cast: palette[i % len(palette)] for i, cast in enumerate(casts)}


def _build_display_labels(cast_values: pd.Series) -> dict[str, str]:
    """Map Station_Cast to unified St.<Station> (or St.<Station>-<Cast> if >1 cast)."""
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from plot_style import format_station_labels

    unique_casts = [str(c) for c in cast_values.dropna().unique()]
    formatted = format_station_labels(unique_casts)
    return dict(zip(unique_casts, formatted))


def _extract_station_coords(out_dir: Path, raw_df: pd.DataFrame, cast_col: str) -> pd.DataFrame | None:
    sum_path = out_dir / "station_summary.csv"
    if sum_path.is_file():
        try:
            sum_df = pd.read_csv(sum_path, encoding="utf-8-sig")
            if {"Station_Cast", "Longitude", "Latitude"}.issubset(sum_df.columns):
                data: dict[str, Any] = {
                    "Station_Cast": sum_df["Station_Cast"].astype(str),
                    "lon": pd.to_numeric(sum_df["Longitude"], errors="coerce"),
                    "lat": pd.to_numeric(sum_df["Latitude"], errors="coerce"),
                }
                if "X_Coord" in sum_df.columns:
                    data["X_Coord"] = pd.to_numeric(sum_df["X_Coord"], errors="coerce")
                coords = pd.DataFrame(data).dropna(subset=["lon", "lat"])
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


def _order_station_casts(casts: Iterable[str], stn_coords: pd.DataFrame | None) -> list[str]:
    """Order unique Station_Cast values by X_Coord ascending when available, else alphabetically."""
    unique_casts = sorted({str(c) for c in casts})
    if stn_coords is None or "X_Coord" not in stn_coords.columns:
        return unique_casts
    x_map: dict[str, float] = {}
    for _, row in stn_coords.iterrows():
        sc = str(row["Station_Cast"])
        xv = row["X_Coord"]
        if pd.notna(xv) and math.isfinite(float(xv)) and sc not in x_map:
            x_map[sc] = float(xv)
    if not x_map:
        return unique_casts
    return sorted(unique_casts, key=lambda sc: (0, x_map[sc], sc) if sc in x_map else (1, 0.0, sc))


_NE_TAIWAN_LAT_BOUNDS = (23.5, 27.5)
_NE_TAIWAN_LON_BOUNDS = (119.5, 124.5)
_SUMMER_MONTHS = {6, 7, 8}


def _parse_dates_flexible(series: pd.Series) -> pd.Series:
    """Parse date strings across common formats (YYYY-MM-DD, YYYY/MM/DD, etc.)."""
    try:
        return pd.to_datetime(series, errors="coerce", format="mixed")
    except (TypeError, ValueError):
        return pd.to_datetime(series, errors="coerce")


def _extract_valid_months(out_dir: Path, raw_df: pd.DataFrame, cast_col: str) -> list[int]:
    """Extract valid sampling months from station_summary.csv or ctd_1m_profiles.csv."""
    sum_path = out_dir / "station_summary.csv"
    if sum_path.is_file():
        try:
            sum_df = pd.read_csv(sum_path, encoding="utf-8-sig")
            date_col = _find_col_ci(sum_df, "Date")
            if date_col:
                parsed = _parse_dates_flexible(sum_df[date_col]).dropna()
                if len(parsed) > 0:
                    return parsed.dt.month.astype(int).tolist()
        except Exception:
            pass

    date_col = _find_col_ci(raw_df, "Date")
    if date_col:
        sub = raw_df[[cast_col, date_col]].drop_duplicates() if cast_col in raw_df.columns else raw_df[[date_col]]
        parsed = _parse_dates_flexible(sub[date_col]).dropna()
        if len(parsed) > 0:
            return parsed.dt.month.astype(int).tolist()
    return []


def _check_default_upstream_applicability(
    out_dir: Path,
    raw_df: pd.DataFrame,
    cast_col: str,
    explicit_enable: bool,
) -> bool:
    """Guard default NE Taiwan summer upstream reference by region and season."""
    reasons: list[str] = []

    stn_coords = _extract_station_coords(out_dir, raw_df, cast_col)
    if stn_coords is not None and len(stn_coords) > 0:
        med_lat = float(stn_coords["lat"].median())
        med_lon = float(stn_coords["lon"].median())
        lat_lo, lat_hi = _NE_TAIWAN_LAT_BOUNDS
        lon_lo, lon_hi = _NE_TAIWAN_LON_BOUNDS
        if not (lat_lo <= med_lat <= lat_hi and lon_lo <= med_lon <= lon_hi):
            reasons.append(
                f"測站中位數座標 ({med_lat:.2f}°N, {med_lon:.2f}°E) 超出預設東北台灣/南東海參考範圍 "
                f"({lat_lo:.1f}-{lat_hi:.1f}°N, {lon_lo:.1f}-{lon_hi:.1f}°E)"
            )

    months = _extract_valid_months(out_dir, raw_df, cast_col)
    if months:
        n_summer = sum(1 for m in months if m in _SUMMER_MONTHS)
        n_non_summer = len(months) - n_summer
        if n_non_summer > n_summer:
            months_str = ",".join(str(m) for m in sorted(set(months)))
            reasons.append(
                f"多數測站採樣月份 ([{months_str}]) 非預設夏季參考時段 (6-8 月，ODB ctd15moa time_period=15)"
            )

    if not reasons:
        return True

    reason_txt = "；".join(reasons)
    if explicit_enable:
        print(
            f"[T-S] 提醒：{reason_txt}，但因設定檔明確指定 ts_upstream_envelope=true，仍強制套用預設上游包絡線。",
            flush=True,
        )
        return True

    print(
        f"[T-S] 自動略過預設上游水團包絡線：{reason_txt}。"
        "若需覆寫，請於 job_config.json 設定 ts_upstream_ref_csv（自訂參考檔）或 ts_upstream_envelope: true。",
        flush=True,
    )
    return False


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


def _bboxes_overlap(a: Bbox, b: Bbox, pad: float = 2.0) -> bool:
    """Return True if two display-space bounding boxes overlap within pad pixels."""
    return not (
        a.x1 + pad <= b.x0
        or b.x1 + pad <= a.x0
        or a.y1 + pad <= b.y0
        or b.y1 + pad <= a.y0
    )


def _draw_inset_map(
    ax_parent: plt.Axes,
    out_dir: Path,
    stn_coords: pd.DataFrame,
    stn_colors: dict[str, str],
    upstream_env: dict[str, Any] | None,
    wm_palette: dict[str, str],
    bathy_tif: str | None,
    bounds: tuple[float, float, float, float] = (0.14, 0.05, 0.84, 0.48),
) -> plt.Axes:
    """Draw compact location map in the right sidebar below legends with true geographic aspect."""
    up_pts = upstream_env["points"] if (upstream_env and len(upstream_env.get("points", [])) > 0) else None

    all_lon = list(stn_coords["lon"].to_numpy(dtype=float))
    all_lat = list(stn_coords["lat"].to_numpy(dtype=float))
    if up_pts is not None:
        all_lon.extend(up_pts["lon"].to_numpy(dtype=float))
        all_lat.extend(up_pts["lat"].to_numpy(dtype=float))

    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from plot_style import choose_degree_tick_step, ensure_map_aspect_bbox, format_degree_tick

    w_box, e_box, s_box, n_box = ensure_map_aspect_bbox(
        min(all_lon) - 0.6,
        max(all_lon) + 0.6,
        min(all_lat) - 0.5,
        max(all_lat) + 0.5,
    )
    map_xlim = (w_box, e_box)
    map_ylim = (s_box, n_box)
    mean_lat = 0.5 * (map_ylim[0] + map_ylim[1])
    cos_lat = max(0.1, math.cos(math.radians(mean_lat)))

    ax_in = ax_parent.inset_axes(list(bounds))
    ax_in.set_anchor("N")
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
                s=12,
                color=wm_palette.get(str(wm), "#64748b"),
                zorder=3,
            )

    if "X_Coord" in stn_coords.columns and stn_coords["X_Coord"].notna().any():
        stn_ord = stn_coords.sort_values(["X_Coord", "lon"], kind="mergesort")
    else:
        stn_ord = stn_coords.sort_values("lon")
    ax_in.plot(stn_ord["lon"], stn_ord["lat"], color="#0f172a", linewidth=0.9, zorder=4)
    diamond_cols = [stn_colors.get(str(sc), "#fbbf24") for sc in stn_ord["Station_Cast"]]
    ax_in.scatter(
        stn_ord["lon"],
        stn_ord["lat"],
        marker="D",
        s=22,
        c=diamond_cols,
        edgecolor="#1a1a1a",
        linewidth=0.7,
        zorder=5,
    )

    ax_in.set_xlim(map_xlim)
    ax_in.set_ylim(map_ylim)
    ax_in.set_aspect(1.0 / cos_lat, adjustable="box")
    x_span = map_xlim[1] - map_xlim[0]
    y_span = map_ylim[1] - map_ylim[0]
    x_tick_step = choose_degree_tick_step(x_span)
    y_tick_step = choose_degree_tick_step(y_span)
    ax_in.xaxis.set_major_locator(MultipleLocator(x_tick_step))
    ax_in.yaxis.set_major_locator(MultipleLocator(y_tick_step))
    ax_in.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: format_degree_tick(x, "x")))
    ax_in.yaxis.set_major_formatter(FuncFormatter(lambda y, _pos: format_degree_tick(y, "y")))
    ax_in.tick_params(axis="both", labelsize=6.5, length=2.5, width=0.6, pad=1.5, colors="#334155")
    ax_in.grid(True, linestyle=":", linewidth=0.4, color="#94a3b8", alpha=0.45, zorder=0)
    for sp in ax_in.spines.values():
        sp.set_linewidth(0.75)
        sp.set_color("#475569")

    # Collision-aware station labels: try close offsets first, then leader-line offsets;
    # suppress any label that still overlaps a marker, another label, or the map border.
    fig = ax_in.figure
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    map_bbox = ax_in.get_window_extent(renderer)

    marker_bboxes: list[Bbox] = []
    for _, r in stn_ord.iterrows():
        px, py = ax_in.transData.transform((float(r["lon"]), float(r["lat"])))
        marker_bboxes.append(Bbox.from_bounds(px - 4.5, py - 4.5, 9.0, 9.0))

    candidates: list[tuple[float, float, str, str, bool]] = [
        (0.0, 5.5, "center", "bottom", False),
        (0.0, -6.5, "center", "top", False),
        (5.5, 0.0, "left", "center", False),
        (-5.5, 0.0, "right", "center", False),
        (4.5, 4.5, "left", "bottom", False),
        (-4.5, 4.5, "right", "bottom", False),
        (4.5, -5.0, "left", "top", False),
        (-4.5, -5.0, "right", "top", False),
        (0.0, 12.0, "center", "bottom", True),
        (0.0, -13.0, "center", "top", True),
        (11.0, 6.0, "left", "bottom", True),
        (-11.0, 6.0, "right", "bottom", True),
        (11.0, -7.0, "left", "top", True),
        (-11.0, -7.0, "right", "top", True),
    ]

    halo_in = [pe.withStroke(linewidth=1.8, foreground="white")]
    placed_bboxes: list[Bbox] = []
    for idx_in, (_, r) in enumerate(stn_ord.iterrows()):
        lbl_txt = str(r.get("Display_Label") or r["Station_Cast"])
        lon_v = float(r["lon"])
        lat_v = float(r["lat"])
        # Alternate vertical preference along transect for balanced visual rhythm
        ordered_cands = candidates if (idx_in % 2 == 0) else [candidates[1], candidates[0], *candidates[2:]]
        for dx_pt, dy_pt, ha_in, va_in, use_leader in ordered_cands:
            arrow_kw = dict(arrowstyle="-", color="#64748b", lw=0.6, shrinkA=0, shrinkB=2.5) if use_leader else None
            ann = ax_in.annotate(
                lbl_txt,
                xy=(lon_v, lat_v),
                xytext=(dx_pt, dy_pt),
                textcoords="offset points",
                ha=ha_in,
                va=va_in,
                fontsize=6.5,
                fontweight="bold",
                color="#0f172a",
                path_effects=halo_in,
                arrowprops=arrow_kw,
                zorder=6,
            )
            fig.canvas.draw()
            tbox = ann.get_window_extent(renderer)
            in_bounds = (
                tbox.x0 >= map_bbox.x0 + 1.5
                and tbox.x1 <= map_bbox.x1 - 1.5
                and tbox.y0 >= map_bbox.y0 + 1.5
                and tbox.y1 <= map_bbox.y1 - 1.5
            )
            if not in_bounds:
                ann.remove()
                continue
            collides_label = any(_bboxes_overlap(tbox, pb, pad=2.0) for pb in placed_bboxes)
            collides_marker = any(_bboxes_overlap(tbox, mb, pad=1.0) for mb in marker_bboxes)
            if collides_label or collides_marker:
                ann.remove()
                continue
            placed_bboxes.append(tbox)
            break

    return ax_in





def run_plot_ts_diagram(config_path: str | Path) -> str | None:
    """Main entry point: render single-panel T-S diagram to ts_diagram.png."""
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from plot_style import FIGURE_DPI, SPINE_LW, apply_journal_rcparams

    apply_journal_rcparams()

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

    df = df.sort_values(["Station_Cast", "Depth"]).reset_index(drop=True)

    ts_water_masses = str(cfg.get("ts_water_masses") or "ne_taiwan_kuroshio").strip().lower()
    ts_season_overlay = str(cfg.get("ts_season_overlay") or "both").strip().lower()
    raw_env_flag = cfg.get("ts_upstream_envelope")
    ts_upstream_envelope = _is_truthy(raw_env_flag, default=(ts_water_masses == "ne_taiwan_kuroshio"))
    has_custom_ref = bool(str(cfg.get("ts_upstream_ref_csv") or "").strip())
    explicit_enable = (raw_env_flag is not None) and _is_truthy(raw_env_flag, default=False)
    if ts_upstream_envelope and not has_custom_ref:
        ts_upstream_envelope = _check_default_upstream_applicability(
            out_dir,
            raw_df,
            cast_col,
            explicit_enable=explicit_enable,
        )

    upstream_env: dict[str, Any] | None = None
    if ts_upstream_envelope:
        ref_path = _resolve_upstream_ref_path(cfg)
        upstream_env = build_upstream_envelopes(ref_path)
        if upstream_env is not None and len(upstream_env["stats"]) == 0:
            upstream_env = None

    wm_palette: dict[str, str] = {
        "Kuroshio": "#1d4ed8",
        "TSW": "#ea580c",
        "SCSW": "#ea580c",
        "TSWW": "#ea580c",
    }
    wm_labels: dict[str, str] = {
        "Kuroshio": "Kuroshio (E. Taiwan)",
        "TSW": "TSW (N. Taiwan Strait)",
        "SCSW": "SCSW (S. Taiwan Strait)",
        "TSWW": "TSWW (Taiwan Strait)",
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
    sig_grid = compute_sigma_theta(ss, tt, 0.0)
    sig_min, sig_max = float(np.nanmin(sig_grid)), float(np.nanmax(sig_grid))
    sig_span = sig_max - sig_min
    if sig_span <= 5.0:
        iso_step = 0.5
    elif sig_span <= 12.0:
        iso_step = 1.0
    elif sig_span <= 25.0:
        iso_step = 2.0
    else:
        iso_step = 5.0

    reg_start = math.floor(sig_min / iso_step) * iso_step
    reg_stop = math.ceil(sig_max / iso_step) * iso_step
    reg_breaks_all = [round(float(rb), 4) for rb in np.arange(reg_start, reg_stop + iso_step * 0.01, iso_step)]
    if sig_span <= 8.0:
        key_breaks = [23.0, 24.6, 26.6]
        key_breaks_in = [kb for kb in key_breaks if sig_min <= kb <= sig_max]
        reg_breaks = [rb for rb in reg_breaks_all if not any(abs(rb - kb) < 1e-6 for kb in key_breaks_in)]
    else:
        key_breaks_in = []
        reg_breaks = [rb for rb in reg_breaks_all if sig_min <= rb <= sig_max]

    disp_label_map = _build_display_labels(df["Station_Cast"])
    stn_labels = df.sort_values("Depth").groupby("Station_Cast", as_index=False).first()
    stn_labels["Display_Label"] = stn_labels["Station_Cast"].map(lambda s: disp_label_map.get(str(s), str(s)))

    # Titles & subtitle
    raw_ts_title = str(cfg.get("ts_plot_title") or "").strip()
    raw_plot_title = str(cfg.get("plot_title") or "").strip()
    if raw_ts_title:
        plot_title = raw_ts_title
    elif raw_plot_title:
        plot_title = f"{raw_plot_title} — T-S Diagram"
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

    # Create two-column layout: main T-S diagram on left, dedicated right sidebar for legends + map
    fig = plt.figure(figsize=(10.6, 6.4), dpi=FIGURE_DPI)
    gs = fig.add_gridspec(1, 2, width_ratios=[2.45, 1.0], left=0.075, right=0.975, top=0.875, bottom=0.10, wspace=0.06)
    ax_ts = fig.add_subplot(gs[0])
    ax_side = fig.add_subplot(gs[1])
    ax_side.axis("off")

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
        if sig_span <= 8.0:
            ax_ts.contour(ss, tt, sig_grid, levels=reg_breaks, colors="#cbd5e1", linewidths=0.5, zorder=2)
        else:
            cs_reg = ax_ts.contour(ss, tt, sig_grid, levels=reg_breaks, colors="#94a3b8", linewidths=0.65, zorder=2)
            label_levels = reg_breaks if len(reg_breaks) <= 8 else reg_breaks[::2]
            if label_levels:
                lbls_reg = ax_ts.clabel(cs_reg, levels=label_levels, inline=True, fmt="%.1f", fontsize=8.0, inline_spacing=4)
                halo_iso = [pe.withStroke(linewidth=2.0, foreground="white")]
                for txt in lbls_reg:
                    txt.set_color("#334155")
                    txt.set_fontweight("bold")
                    txt.set_path_effects(halo_iso)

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

    stn_coords = _extract_station_coords(out_dir, raw_df, cast_col)
    stn_list = _order_station_casts(df["Station_Cast"].unique(), stn_coords)
    stn_colors = _station_color_map(stn_list)
    stn_handles: list[Any] = []
    for stn_name in stn_list:
        grp = df[df["Station_Cast"] == stn_name]
        col = stn_colors[stn_name]
        disp_lbl = disp_label_map.get(stn_name, stn_name)
        (line_h,) = ax_ts.plot(
            grp["salinity"],
            grp["temperature"],
            color=col,
            linewidth=2.2,
            alpha=0.92,
            label=disp_lbl,
            zorder=4,
        )
        stn_handles.append(line_h)
        surf = stn_labels[stn_labels["Station_Cast"] == stn_name]
        if len(surf) > 0:
            ax_ts.scatter(
                surf["salinity"],
                surf["temperature"],
                color=col,
                s=30,
                edgecolor="white",
                linewidth=0.6,
                zorder=5,
            )

    ax_ts.set_xlim(xlim_use)
    ax_ts.set_ylim(ylim_use)
    ax_ts.set_xlabel("Salinity (psu)", fontweight="bold", fontsize=11)
    ax_ts.set_ylabel("Temperature (°C)", fontweight="bold", fontsize=11)
    ax_ts.grid(True, linestyle=":", linewidth=0.45, color="#cbd5e1", alpha=0.6, zorder=0)
    ax_ts.tick_params(axis="both", direction="out", length=4, width=0.8, labelsize=9.5, colors="#1a1a1a")
    for sp in ax_ts.spines.values():
        sp.set_linewidth(SPINE_LW)
        sp.set_color("#1a1a1a")

    n_st_leg = len(stn_handles)
    stn_ncol = 2 if n_st_leg > 12 else 1
    stn_fs = 6.6 if n_st_leg > 20 else (7.0 if n_st_leg > 12 else 8.2)
    stn_title_fs = 8.2 if n_st_leg > 12 else 9.0
    stn_label_sp = 0.22 if n_st_leg > 12 else 0.4
    stn_col_sp = 0.65 if n_st_leg > 12 else 0.9
    stn_handle_len = 1.1 if n_st_leg > 12 else 1.5
    leg_stn = ax_side.legend(
        handles=stn_handles,
        title="Stations",
        bbox_to_anchor=(0.0, 1.0),
        loc="upper left",
        ncol=stn_ncol,
        columnspacing=stn_col_sp,
        handlelength=stn_handle_len,
        labelspacing=stn_label_sp,
        borderaxespad=0.0,
        fontsize=stn_fs,
        title_fontsize=stn_title_fs,
        frameon=True,
        facecolor="white",
        framealpha=0.95,
        edgecolor="#cbd5e1",
    )
    ax_side.add_artist(leg_stn)

    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    inv_side = ax_side.transAxes.inverted()
    leg_stn_bbox = leg_stn.get_window_extent(renderer).transformed(inv_side)
    sidebar_y_bottom = float(leg_stn_bbox.y0)

    if env_handles:
        leg_env = ax_side.legend(
            handles=env_handles,
            title="Upstream Ref.",
            bbox_to_anchor=(0.0, max(0.0, sidebar_y_bottom - 0.025)),
            loc="upper left",
            borderaxespad=0.0,
            fontsize=8.0,
            title_fontsize=8.5,
            frameon=True,
            facecolor="white",
            framealpha=0.95,
            edgecolor="#cbd5e1",
        )
        ax_side.add_artist(leg_env)
        fig.canvas.draw()
        leg_env_bbox = leg_env.get_window_extent(renderer).transformed(inv_side)
        sidebar_y_bottom = float(leg_env_bbox.y0)

    # Location map in lower-right sidebar strictly below legends
    bathy_tif = cfg.get("bathy_tif") or cfg.get("gebco_tif")
    if not bathy_tif or not Path(str(bathy_tif)).is_file():
        for cand_bathy in [out_dir / "bathy.tif", *sorted(out_dir.glob("bathymetry_*.tif"))]:
            if cand_bathy.is_file():
                bathy_tif = str(cand_bathy)
                break
    if stn_coords is not None and len(stn_coords) > 0:
        stn_coords["Display_Label"] = stn_coords["Station_Cast"].map(lambda s: disp_label_map.get(str(s), str(s)))
        map_bottom = 0.04
        map_top = max(map_bottom + 0.18, sidebar_y_bottom - 0.035)
        map_bounds = (0.14, map_bottom, 0.84, map_top - map_bottom)
        _draw_inset_map(ax_side, out_dir, stn_coords, stn_colors, upstream_env, wm_palette, bathy_tif, bounds=map_bounds)

    fig.suptitle(plot_title, fontweight="bold", fontsize=13.5, y=0.965)
    fig.text(0.5, 0.915, subtitle_txt, ha="center", va="top", fontsize=9.5, color="#475569")

    out_file = out_dir / "ts_diagram.png"
    out_dir.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_file, dpi=FIGURE_DPI, bbox_inches="tight", pad_inches=0.1, facecolor="white")
    plt.close(fig)
    print(f"[T-S] 已輸出 T-S 圖: {out_file}", flush=True)
    return str(out_file)


def main() -> int:
    parser = argparse.ArgumentParser(description="Plot T-S diagram in pure Python.")
    parser.add_argument("--config", required=True, help="Path to job_config.json")
    args = parser.parse_args()
    run_plot_ts_diagram(args.config)
    return 0


if __name__ == "__main__":
    sys.exit(main())
