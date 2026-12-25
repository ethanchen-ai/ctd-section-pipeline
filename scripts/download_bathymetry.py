#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
download_bathymetry.py
依據 CR Table Metadata（選定測站經緯度）取得海底地形 GeoTIFF（若無可用網路/解碼器則回退至 CR Table Bottom_Depth），
並繪製「測站位置 + 航線連線」底圖 (station_map.png) 與輸出 station_check.csv。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import numpy as np


def _atomic_write_json(path: Path, data: dict) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp_path, path)


def get_selected_stations(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    cr_csv = cfg.get("cr_table_csv")
    if not cr_csv or not Path(cr_csv).is_file():
        raise FileNotFoundError("job_config.json 缺少有效的 cr_table_csv，無法取得測站經緯度。")

    with open(cr_csv, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    selected = cfg.get("selected_casts")
    if selected:
        sel_set = set(str(c) for c in selected)
        rows = [r for r in rows if str(r.get("Station_Cast", "")) in sel_set]

    if not rows:
        raise ValueError("CR Table 中找不到 selected_casts 對應的測站。")

    parsed: list[dict[str, Any]] = []
    for r in rows:
        item = dict(r)
        item["Latitude"] = float(r["Latitude"])
        item["Longitude"] = float(r["Longitude"])
        try:
            item["Bottom_Depth"] = float(r.get("Bottom_Depth", "nan"))
        except (TypeError, ValueError):
            item["Bottom_Depth"] = float("nan")
        parsed.append(item)
    return parsed


def read_geotiff_grid(tif_path: str | Path) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read a 2D GeoTIFF elevation grid returning (lons_1d, lats_1d, z_2d)."""
    p = Path(tif_path)
    try:
        import rasterio  # type: ignore

        with rasterio.open(p) as ds:
            z = ds.read(1).astype(float)
            nodata = ds.nodata
            if nodata is not None:
                z[z == nodata] = np.nan
            t = ds.transform
            cols = np.arange(ds.width, dtype=float)
            rows = np.arange(ds.height, dtype=float)
            lons = t.c + (cols + 0.5) * t.a
            lats = t.f + (rows + 0.5) * t.e
            return lons, lats, z
    except ImportError:
        pass

    import tifffile  # type: ignore

    with tifffile.TiffFile(p) as tif:
        page = tif.pages[0]
        z = page.asarray().astype(float)
        if z.ndim == 3:
            z = z[0]
        scale_tag = page.tags.get("ModelPixelScaleTag")
        tie_tag = page.tags.get("ModelTiepointTag")
        if scale_tag is None or tie_tag is None:
            raise ValueError(f"GeoTIFF 缺少地理參考標籤: {p}")
        sx, sy = float(scale_tag.value[0]), float(scale_tag.value[1])
        tie = tie_tag.value
        x0, y0 = float(tie[3]), float(tie[4])
        nrows, ncols = z.shape
        lons = x0 + (np.arange(ncols, dtype=float) + 0.5) * sx
        lats = y0 - (np.arange(nrows, dtype=float) + 0.5) * sy
        nodata_tag = page.tags.get("GDAL_NODATA")
        if nodata_tag is not None:
            try:
                nd = float(str(nodata_tag.value).strip("\x00 "))
                z[z == nd] = np.nan
            except ValueError:
                pass
        return lons, lats, z


def write_geotiff_grid(dest: str | Path, lons: np.ndarray, lats: np.ndarray, z: np.ndarray) -> Path:
    """Write a 2D elevation grid to a GeoTIFF using rasterio or tifffile."""
    out_p = Path(dest)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    z_f32 = np.asarray(z, dtype=np.float32)

    # Ensure north-up orientation (descending lats)
    if len(lats) > 1 and lats[0] < lats[-1]:
        lats = lats[::-1]
        z_f32 = z_f32[::-1, :]

    dx = abs(float(lons[1] - lons[0])) if len(lons) > 1 else 0.00416667
    dy = abs(float(lats[0] - lats[1])) if len(lats) > 1 else 0.00416667
    x_origin = float(lons[0]) - 0.5 * dx
    y_origin = float(lats[0]) + 0.5 * dy

    try:
        import rasterio  # type: ignore
        from rasterio.transform import from_origin  # type: ignore

        transform = from_origin(x_origin, y_origin, dx, dy)
        with rasterio.open(
            out_p,
            "w",
            driver="GTiff",
            height=z_f32.shape[0],
            width=z_f32.shape[1],
            count=1,
            dtype="float32",
            crs="EPSG:4326",
            transform=transform,
            nodata=np.nan,
        ) as dst:
            dst.write(z_f32, 1)
        return out_p
    except ImportError:
        pass

    import tifffile  # type: ignore

    extratags = [
        (33550, "d", 3, (dx, dy, 0.0), False),
        (33922, "d", 6, (0.0, 0.0, 0.0, x_origin, y_origin, 0.0), False),
        (34735, "H", 8, (1, 1, 0, 1, 1024, 0, 1, 2), False),
    ]
    tifffile.imwrite(out_p, z_f32, extratags=extratags)
    return out_p


def extract_bathy_at_points(tif_path: str | Path, lons_q: np.ndarray, lats_q: np.ndarray) -> np.ndarray:
    """Bilinearly sample elevation z (m, negative below sea level) at query lon/lat coordinates."""
    from scipy.interpolate import RegularGridInterpolator

    glon, glat, gz = read_geotiff_grid(tif_path)
    if glat[0] > glat[-1]:
        glat = glat[::-1]
        gz = gz[::-1, :]
    if glon[0] > glon[-1]:
        glon = glon[::-1]
        gz = gz[:, ::-1]
    interp = RegularGridInterpolator(
        (glat, glon),
        gz,
        method="linear",
        bounds_error=False,
        fill_value=np.nan,
    )
    pts = np.column_stack([np.asarray(lats_q, dtype=float), np.asarray(lons_q, dtype=float)])
    return interp(pts)


def _fetch_url_text(url: str, timeout: int = 120) -> str:
    try:
        import requests  # type: ignore

        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.text
    except ImportError:
        req = urllib.request.Request(url, headers={"User-Agent": "ctd-section-pipeline/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")


def download_etopo_erddap(w: float, e: float, s: float, n: float, dest: Path) -> Path:
    endpoints = [
        (
            "NOAA ETOPO 2022 (15\")",
            "https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s.csv"
            f"?z%5B({s:.4f}):1:({n:.4f})%5D%5B({w:.4f}):1:({e:.4f})%5D",
            25,
        ),
        (
            "NOAA ETOPO1 (1') mirror",
            "https://upwell.pfeg.noaa.gov/erddap/griddap/etopo180.csv"
            f"?altitude%5B({s:.4f}):1:({n:.4f})%5D%5B({w:.4f}):1:({e:.4f})%5D",
            45,
        ),
    ]
    text = ""
    last_err: Exception | None = None
    for label, url, tout in endpoints:
        print(f"[Bathymetry] 下載 {label} : {url}", flush=True)
        try:
            text = _fetch_url_text(url, timeout=tout)
            if len([ln for ln in text.splitlines() if ln.strip()]) >= 3:
                break
        except Exception as err:
            last_err = err
            print(f"[Bathymetry] {label} 連線失敗，嘗試備援鏡像: {err}", flush=True)
            text = ""
    if not text:
        raise last_err or ValueError("所有 ERDDAP 地形鏡像皆無法下載")

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if len(lines) < 3:
        raise ValueError("ERDDAP CSV 回傳資料列不足")

    lat_vals: list[float] = []
    lon_vals: list[float] = []
    z_vals: list[float] = []
    for ln in lines[2:]:
        parts = ln.split(",")
        if len(parts) < 3:
            continue
        try:
            la = float(parts[0])
            lo = float(parts[1])
            zv = float(parts[2])
        except ValueError:
            continue
        if math.isfinite(la) and math.isfinite(lo) and math.isfinite(zv):
            lat_vals.append(la)
            lon_vals.append(lo)
            z_vals.append(zv)

    if not z_vals:
        raise ValueError("ERDDAP CSV 未包含有效地形高程數值")

    uniq_lats = np.unique(lat_vals)
    uniq_lons = np.unique(lon_vals)
    grid = np.full((len(uniq_lats), len(uniq_lons)), np.nan, dtype=np.float32)
    lat_idx = {float(v): i for i, v in enumerate(uniq_lats)}
    lon_idx = {float(v): j for j, v in enumerate(uniq_lons)}
    for la, lo, zv in zip(lat_vals, lon_vals, z_vals):
        grid[lat_idx[la], lon_idx[lo]] = zv

    return write_geotiff_grid(dest, uniq_lons, uniq_lats, grid)


def _tif_covers_stations(tif_path: Path, st_lons: list[float], st_lats: list[float]) -> bool:
    glon, glat, _ = read_geotiff_grid(tif_path)
    return (
        float(np.min(glon)) <= min(st_lons)
        and float(np.max(glon)) >= max(st_lons)
        and float(np.min(glat)) <= min(st_lats)
        and float(np.max(glat)) >= max(st_lats)
    )


def ensure_bathymetry(cfg: dict[str, Any], pad: float = 0.5, force: bool = False) -> dict[str, Any]:
    st = get_selected_stations(cfg)
    st_lons = [r["Longitude"] for r in st]
    st_lats = [r["Latitude"] for r in st]

    w = math.floor((min(st_lons) - pad) * 4.0) / 4.0
    e = math.ceil((max(st_lons) + pad) * 4.0) / 4.0
    s = math.floor((min(st_lats) - pad) * 4.0) / 4.0
    n = math.ceil((max(st_lats) + pad) * 4.0) / 4.0

    cache_dir = os.environ.get("BATHYMETRY_CACHE_DIR", "").strip()
    cached_tifs: list[str] = []
    if cache_dir and os.path.isdir(cache_dir):
        cached_tifs = [str(p) for p in sorted(Path(cache_dir).glob("*.tif"))]

    candidates = [cfg.get("gebco_tif"), cfg.get("bathy_tif"), *cached_tifs]
    for f in candidates:
        if not force and f and isinstance(f, str) and not f.startswith("<") and Path(f).is_file():
            try:
                if _tif_covers_stations(Path(f), st_lons, st_lats):
                    print(f"[Bathymetry] 優先使用本地地形檔: {f}", flush=True)
                    return {"path": str(Path(f).resolve()), "source": "gebco", "stations": st}
            except Exception:
                continue

    out_dir = Path(cfg["output_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = f"n{n:.2f}_s{s:.2f}_w{w:.2f}_e{e:.2f}"
    dest_etopo = out_dir / f"bathymetry_etopo2022_{tag}.tif"

    if not force and dest_etopo.is_file():
        return {"path": str(dest_etopo.resolve()), "source": "etopo2022", "stations": st}

    try:
        saved = download_etopo_erddap(w, e, s, n, dest_etopo)
        return {"path": str(saved.resolve()), "source": "etopo2022", "stations": st}
    except Exception as err:
        print(f"[Bathymetry] 遠端地形下載失敗，回退至 CR Table Bottom_Depth: {err}", flush=True)
        return {"path": None, "source": "cr_table_fallback", "stations": st}


def plot_station_map(
    bathy_path: str | None,
    st: list[dict[str, Any]],
    out_png: Path,
    x_axis_type: str = "lon",
    title: str | None = None,
) -> list[dict[str, Any]]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patheffects as pe
    import matplotlib.pyplot as plt
    from matplotlib.colors import BoundaryNorm, ListedColormap
    from matplotlib.ticker import FuncFormatter, MultipleLocator

    ord_key = (lambda r: r["Latitude"]) if x_axis_type == "lat" else (lambda r: r["Longitude"])
    st_sorted = sorted(st, key=ord_key)
    st_lons = np.array([float(r["Longitude"]) for r in st_sorted], dtype=float)
    st_lats = np.array([float(r["Latitude"]) for r in st_sorted], dtype=float)
    mean_lat = float(np.mean(st_lats)) if len(st_lats) > 0 else 25.0
    cos_lat = max(0.1, math.cos(math.radians(mean_lat)))

    fig, ax = plt.subplots(figsize=(8.5, 6.2), dpi=300)
    bathy_depths = np.full(len(st_sorted), np.nan, dtype=float)

    if bathy_path and Path(bathy_path).is_file():
        glon, glat, gz = read_geotiff_grid(bathy_path)
        if glat[0] > glat[-1]:
            glat = glat[::-1]
            gz = gz[::-1, :]
        if glon[0] > glon[-1]:
            glon = glon[::-1]
            gz = gz[:, ::-1]

        lon_min, lon_max = float(glon[0]), float(glon[-1])
        lat_min, lat_max = float(glat[0]), float(glat[-1])
        ax.set_xlim(lon_min, lon_max)
        ax.set_ylim(lat_min, lat_max)

        ocean_vals = -gz[gz < 0]
        raw_max = float(np.nanpercentile(ocean_vals, 99)) if ocean_vals.size > 0 else 1000.0
        cand_breaks = [0, 50, 100, 200, 500, 1000, 2000, 3000, 6000]
        cut_idx = next((idx for idx, b in enumerate(cand_breaks) if idx >= 2 and b >= raw_max), len(cand_breaks) - 1)
        breaks = cand_breaks[: cut_idx + 1]
        n_bins = len(breaks) - 1

        palette_8 = ["#e6f2fa", "#c6dbef", "#9ecae1", "#6baed6", "#3182bd", "#1b5fa8", "#084594", "#052659"]
        if n_bins <= len(palette_8):
            idx_sel = np.round(np.linspace(0, len(palette_8) - 1, n_bins)).astype(int)
            colors = [palette_8[j] for j in idx_sel]
        else:
            colors = palette_8
        ocean_cmap = ListedColormap(colors)
        norm = BoundaryNorm(breaks, ocean_cmap.N)

        sea_depth = np.clip(-gz, 0.0, float(breaks[-1]))
        im = ax.imshow(
            sea_depth,
            extent=[lon_min, lon_max, lat_min, lat_max],
            origin="lower",
            cmap=ocean_cmap,
            norm=norm,
            interpolation="nearest",
            zorder=1,
        )

        # Subtle bathymetric contours + inline labels matching discrete breaks
        iso_levels = [lv for lv in breaks[1:-1] if lv >= 50]
        if iso_levels:
            cs = ax.contour(
                glon,
                glat,
                -gz,
                levels=iso_levels,
                colors="#16324f",
                linewidths=0.45,
                alpha=0.55,
                zorder=2,
            )
            ax.clabel(cs, inline=True, fontsize=7.5, fmt="%d", inline_spacing=3)

        # Seamless land fill (z >= 0) + crisp coastline (z = 0)
        z_max = float(np.nanmax(gz))
        if z_max >= 0.0:
            ax.contourf(
                glon,
                glat,
                gz,
                levels=[0.0, max(1.0, z_max + 100.0)],
                colors=["#e2dfd7"],
                extend="max",
                zorder=3,
            )
            ax.contour(glon, glat, gz, levels=[0.0], colors=["#3a3a3a"], linewidths=0.8, zorder=4)

        cb = fig.colorbar(
            im,
            ax=ax,
            boundaries=breaks,
            ticks=breaks,
            spacing="uniform",
            fraction=0.032,
            pad=0.025,
            aspect=28,
        )
        cb.ax.invert_yaxis()
        cb.set_label("Depth (m)", fontweight="bold", fontsize=9.5)
        cb.ax.tick_params(labelsize=8.5, direction="out", length=3, width=0.7)
        cb.outline.set_linewidth(0.8)
        bathy_depths = np.round(-extract_bathy_at_points(bathy_path, st_lons, st_lats), 1)
    else:
        ax.set_facecolor("#eef5fb")
        pad_x = max(0.3, (np.max(st_lons) - np.min(st_lons)) * 0.25)
        pad_y = max(0.3, (np.max(st_lats) - np.min(st_lats)) * 0.25)
        lon_min, lon_max = float(np.min(st_lons) - pad_x), float(np.max(st_lons) + pad_x)
        lat_min, lat_max = float(np.min(st_lats) - pad_y), float(np.max(st_lats) + pad_y)
        ax.set_xlim(lon_min, lon_max)
        ax.set_ylim(lat_min, lat_max)

    ax.set_aspect(1.0 / cos_lat)

    # Transect line + high-contrast station markers
    ax.plot(st_lons, st_lats, linestyle="--", color="#b2182b", linewidth=1.4, zorder=5)
    ax.scatter(
        st_lons,
        st_lats,
        s=60,
        facecolor="#c0392b",
        edgecolor="white",
        linewidth=1.0,
        zorder=6,
    )

    # Box-free sans-serif station labels offset perpendicularly from transect
    halo = [pe.withStroke(linewidth=2.6, foreground="white")]
    n_st = len(st_sorted)
    for i, r in enumerate(st_sorted):
        if n_st >= 2:
            i0 = max(0, i - 1)
            i1 = min(n_st - 1, i + 1)
            tx = (st_lons[i1] - st_lons[i0]) * cos_lat
            ty = st_lats[i1] - st_lats[i0]
            nx_v, ny_v = -ty, tx
            norm = math.hypot(nx_v, ny_v) or 1.0
            nx_v, ny_v = nx_v / norm, ny_v / norm
            if ny_v < 0:
                nx_v, ny_v = -nx_v, -ny_v
        else:
            nx_v, ny_v = 0.0, 1.0

        dx_pt = 9.0 * nx_v
        dy_pt = 9.0 * ny_v
        lbl = str(r.get("Station_Cast") or f"St.{r.get('Station', '')}")
        ax.annotate(
            lbl,
            (st_lons[i], st_lats[i]),
            xytext=(dx_pt, dy_pt),
            textcoords="offset points",
            ha="center" if abs(nx_v) < 0.3 else ("left" if nx_v > 0 else "right"),
            va="bottom" if ny_v >= 0 else "top",
            fontsize=9.5,
            fontweight="bold",
            color="#1a1a1a",
            path_effects=halo,
            zorder=7,
        )

    # Formatted degree tick labels & subtle graticule
    span_deg = max(lon_max - lon_min, lat_max - lat_min)
    tick_step = 0.5 if span_deg <= 4.0 else (1.0 if span_deg <= 10.0 else 2.0)
    ax.xaxis.set_major_locator(MultipleLocator(tick_step))
    ax.yaxis.set_major_locator(MultipleLocator(tick_step))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: f"{abs(x):.1f}\u00b0{'E' if x >= 0 else 'W'}"))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda y, _pos: f"{abs(y):.1f}\u00b0{'N' if y >= 0 else 'S'}"))
    ax.tick_params(axis="both", which="major", direction="out", length=4, width=0.8, labelsize=9, color="#1a1a1a")
    for sp in ax.spines.values():
        sp.set_linewidth(0.9)
        sp.set_color("#1a1a1a")
    ax.grid(True, linestyle=":", linewidth=0.5, color="#334155", alpha=0.22, zorder=4.5)

    # Graphic scale bar (km) in lower-left corner
    km_per_deg_lon = 111.32 * cos_lat
    map_width_km = max(1.0, (lon_max - lon_min) * km_per_deg_lon)
    target_km = map_width_km * 0.22
    nice_kms = [5, 10, 20, 25, 50, 100, 200, 500]
    bar_km = min(nice_kms, key=lambda k: abs(k - target_km))
    bar_deg = bar_km / km_per_deg_lon
    sb_x0 = lon_min + (lon_max - lon_min) * 0.05
    sb_y0 = lat_min + (lat_max - lat_min) * 0.06
    tick_h = (lat_max - lat_min) * 0.014
    ax.plot([sb_x0, sb_x0 + bar_deg], [sb_y0, sb_y0], color="#1a1a1a", linewidth=2.2, zorder=8, path_effects=halo)
    ax.plot([sb_x0, sb_x0], [sb_y0 - tick_h * 0.5, sb_y0 + tick_h], color="#1a1a1a", linewidth=1.4, zorder=8, path_effects=halo)
    ax.plot([sb_x0 + bar_deg, sb_x0 + bar_deg], [sb_y0 - tick_h * 0.5, sb_y0 + tick_h], color="#1a1a1a", linewidth=1.4, zorder=8, path_effects=halo)
    ax.text(
        sb_x0 + bar_deg * 0.5,
        sb_y0 + tick_h * 1.4,
        f"{bar_km} km",
        ha="center",
        va="bottom",
        fontsize=8.5,
        fontweight="bold",
        color="#1a1a1a",
        path_effects=halo,
        zorder=8,
    )

    # Minimalist North arrow in upper-right corner
    na_x = lon_max - (lon_max - lon_min) * 0.06
    na_y_bot = lat_max - (lat_max - lat_min) * 0.14
    na_y_top = lat_max - (lat_max - lat_min) * 0.05
    ax.annotate(
        "",
        xy=(na_x, na_y_top),
        xytext=(na_x, na_y_bot),
        arrowprops=dict(arrowstyle="-|>", color="#1a1a1a", lw=1.5, mutation_scale=13),
        zorder=8,
    )
    ax.text(
        na_x,
        na_y_bot - (lat_max - lat_min) * 0.012,
        "N",
        ha="center",
        va="top",
        fontsize=9.5,
        fontweight="bold",
        color="#1a1a1a",
        path_effects=halo,
        zorder=8,
    )

    if title and str(title).strip():
        ax.set_title(str(title).strip(), fontweight="bold", fontsize=11.5, pad=8)

    fig.tight_layout()
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=300, bbox_inches="tight", pad_inches=0.08, facecolor="white")
    plt.close(fig)
    print(f"[Map] 已輸出測站航線圖: {out_png}", flush=True)

    summary_rows: list[dict[str, Any]] = []
    for idx, r in enumerate(st_sorted):
        bd_val = bathy_depths[idx]
        summary_rows.append({
            "Station_Cast": r.get("Station_Cast", ""),
            "Date": r.get("Date", ""),
            "Start_Time": r.get("Start_Time", ""),
            "Latitude": r["Latitude"],
            "Longitude": r["Longitude"],
            "Bottom_Depth": "" if math.isnan(r["Bottom_Depth"]) else r["Bottom_Depth"],
            "Bathy_Depth_m": "" if np.isnan(bd_val) else float(bd_val),
            "Target_Depth": r.get("Target_Depth", ""),
        })
    return summary_rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Ensure bathymetry GeoTIFF and plot station map.")
    parser.add_argument("--config", required=True, help="Path to job_config.json")
    parser.add_argument("--pad", type=float, default=0.5, help="Bounding box padding in degrees")
    parser.add_argument("--force", action="store_true", help="Force re-download")
    args = parser.parse_args()

    cfg_path = Path(args.config)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    res = ensure_bathymetry(cfg, pad=args.pad, force=args.force)

    if res["path"]:
        cfg["bathy_tif"] = Path(res["path"]).as_posix()
        _atomic_write_json(cfg_path, cfg)

    out_dir = Path(cfg["output_dir"])
    x_axis = cfg.get("x_axis_type") or "lon"
    tab = plot_station_map(
        res["path"],
        res["stations"],
        out_dir / "station_map.png",
        x_axis_type=x_axis,
        title=cfg.get("station_map_title"),
    )

    check_csv = out_dir / "station_check.csv"
    cols = ["Station_Cast", "Date", "Start_Time", "Latitude", "Longitude", "Bottom_Depth", "Bathy_Depth_m", "Target_Depth"]
    with open(check_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(tab)
    return 0


if __name__ == "__main__":
    sys.exit(main())
