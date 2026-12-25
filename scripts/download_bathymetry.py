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


def load_cr_stations_for_overview(cr_csv: str | Path) -> list[dict[str, Any]]:
    """Read cr_metadata.csv and deduplicate by Station for pre-flight overview plotting."""
    csv_path = Path(cr_csv)
    if not csv_path.is_file():
        raise FileNotFoundError(f"找不到 cr_metadata.csv: {csv_path}")

    with open(csv_path, "r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))

    deduped: list[dict[str, Any]] = []
    seen_stations: set[str] = set()
    for r in rows:
        try:
            lat = float(r.get("Latitude", ""))
            lon = float(r.get("Longitude", ""))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(lat) and math.isfinite(lon)):
            continue

        stn = str(r.get("Station") or "").strip()
        if not stn:
            sc = str(r.get("Station_Cast") or "").strip()
            stn = sc.rsplit("-", 1)[0] if "-" in sc else sc
        if not stn or stn in seen_stations:
            continue
        seen_stations.add(stn)

        try:
            bdep = float(r.get("Bottom_Depth", "nan"))
        except (TypeError, ValueError):
            bdep = float("nan")

        deduped.append({
            "Station": stn,
            "Cast": "",
            "Station_Cast": str(r.get("Station_Cast") or stn).strip(),
            "Date": str(r.get("Date") or "").strip(),
            "Start_Time": str(r.get("Start_Time") or "").strip(),
            "Latitude": lat,
            "Longitude": lon,
            "Bottom_Depth": bdep,
            "Target_Depth": r.get("Target_Depth", ""),
        })

    if not deduped:
        raise ValueError(f"CR Table 中找不到含有效經緯度的測站: {csv_path}")
    return deduped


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


def _fetch_url_bytes(url: str, timeout: int = 120) -> bytes:
    try:
        import requests  # type: ignore

        resp = requests.get(url, timeout=timeout)
        resp.raise_for_status()
        return resp.content
    except ImportError:
        req = urllib.request.Request(url, headers={"User-Agent": "ctd-section-pipeline/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()


def download_etopo_erddap(w: float, e: float, s: float, n: float, dest: Path) -> Path:
    nc_endpoints = [
        (
            "NOAA CoastWatch GEBCO_2020 (15\")",
            "https://coastwatch.pfeg.noaa.gov/erddap/griddap/GEBCO_2020.nc"
            f"?elevation%5B({s:.4f}):1:({n:.4f})%5D%5B({w:.4f}):1:({e:.4f})%5D",
            45,
        ),
        (
            "NOAA CoastWatch SRTM15+ (15\")",
            "https://coastwatch.pfeg.noaa.gov/erddap/griddap/srtm15plus.nc"
            f"?z%5B({s:.4f}):1:({n:.4f})%5D%5B({w:.4f}):1:({e:.4f})%5D",
            45,
        ),
    ]
    tmp_nc = dest.with_suffix(".tmp.nc")
    last_err: Exception | None = None
    for label, url, tout in nc_endpoints:
        print(f"[Bathymetry] 下載 {label} : {url}", flush=True)
        try:
            payload = _fetch_url_bytes(url, timeout=tout)
            if len(payload) < 256:
                raise ValueError("ERDDAP NetCDF 回傳內容過短")
            tmp_nc.parent.mkdir(parents=True, exist_ok=True)
            tmp_nc.write_bytes(payload)
            lons, lats, z_grid = read_netcdf_grid(tmp_nc)
            if z_grid.size == 0 or not np.any(np.isfinite(z_grid)):
                raise ValueError("ERDDAP NetCDF 未包含有效高程數值")
            return write_geotiff_grid(dest, lons, lats, z_grid)
        except Exception as err:
            last_err = err
            print(f"[Bathymetry] {label} 下載失敗，嘗試備援: {err}", flush=True)
        finally:
            if tmp_nc.exists():
                try:
                    tmp_nc.unlink()
                except OSError:
                    pass

    print(
        "[Bathymetry] WARNING: 15 arc-sec GEBCO_2020/SRTM15+ endpoints failed; "
        "falling back to coarse 1 arc-min NOAA ETOPO1!",
        flush=True,
    )
    etopo1_url = (
        "https://upwell.pfeg.noaa.gov/erddap/griddap/etopo180.csv"
        f"?altitude%5B({s:.4f}):1:({n:.4f})%5D%5B({w:.4f}):1:({e:.4f})%5D"
    )
    print(f"[Bathymetry] 下載 NOAA ETOPO1 (1') : {etopo1_url}", flush=True)
    try:
        text = _fetch_url_text(etopo1_url, timeout=45)
    except Exception as err:
        raise (last_err or err)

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


def _detect_nc_var_names(keys: list[str], shapes: dict[str, tuple[int, ...]]) -> tuple[str, str, str]:
    """Auto-detect (lon_name, lat_name, z_name) in a NetCDF file."""
    lower_map = {k.lower(): k for k in keys}

    def pick_1d(candidates: tuple[str, ...]) -> str | None:
        for cand in candidates:
            k = lower_map.get(cand)
            if k and len(shapes.get(k, ())) == 1:
                return k
        return None

    lon_name = pick_1d(("lon", "longitude", "x", "x_range"))
    lat_name = pick_1d(("lat", "latitude", "y", "y_range"))
    if not lon_name or not lat_name:
        raise ValueError(f"NetCDF 檔案找不到經緯度 1D 變數 (現有變數: {keys})")

    n_lon = shapes[lon_name][0]
    n_lat = shapes[lat_name][0]
    z_name: str | None = None
    for cand in ("elevation", "z", "bathymetry", "altitude", "topo", "band1", "depth", "height"):
        k = lower_map.get(cand)
        if k and len(shapes.get(k, ())) == 2:
            z_name = k
            break
    if not z_name:
        for k in keys:
            shp = shapes.get(k, ())
            if len(shp) == 2 and shp in ((n_lat, n_lon), (n_lon, n_lat)):
                z_name = k
                break
    if not z_name:
        raise ValueError(f"NetCDF 檔案找不到 2D 高程變數 (現有變數: {keys})")
    return lon_name, lat_name, z_name


def _slice_1d_bounds(arr: np.ndarray, lo: float, hi: float) -> tuple[int, int, bool]:
    """Return (start_idx, stop_idx_exclusive, reversed_flag) covering [lo, hi]."""
    n = len(arr)
    if n == 0:
        return 0, 0, False
    is_desc = n > 1 and arr[0] > arr[-1]
    asc = arr[::-1] if is_desc else arr
    i0 = max(0, int(np.searchsorted(asc, lo, side="left")) - 1)
    i1 = min(n, int(np.searchsorted(asc, hi, side="right")) + 1)
    if is_desc:
        start = n - i1
        stop = n - i0
        return max(0, start), min(n, stop), True
    return i0, i1, False


def _apply_nc_attrs(z: np.ndarray, attrs: dict[str, Any]) -> np.ndarray:
    arr = np.asarray(z, dtype=float)
    for fv_key in ("_FillValue", "missing_value"):
        if fv_key in attrs:
            try:
                fv = float(np.asarray(attrs[fv_key]).flat[0])
                if math.isfinite(fv):
                    arr[arr == fv] = np.nan
            except (TypeError, ValueError):
                pass
    scale = float(np.asarray(attrs.get("scale_factor", 1.0)).flat[0])
    offset = float(np.asarray(attrs.get("add_offset", 0.0)).flat[0])
    if scale != 1.0 or offset != 0.0:
        arr = arr * scale + offset
    return arr


def read_netcdf_grid(
    nc_path: str | Path,
    bbox: tuple[float, float, float, float] | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Read a 2D NetCDF elevation grid via h5py (NetCDF-4) or netCDF4/scipy (NetCDF-3)."""
    p = Path(nc_path)

    def _finalize(
        lons_1d: np.ndarray,
        lats_1d: np.ndarray,
        z_2d: np.ndarray,
        lon_rev: bool,
        lat_rev: bool,
        transpose: bool,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        if transpose:
            z_2d = z_2d.T
        if lat_rev:
            lats_1d = lats_1d[::-1]
            z_2d = z_2d[::-1, :]
        if lon_rev:
            lons_1d = lons_1d[::-1]
            z_2d = z_2d[:, ::-1]
        return lons_1d, lats_1d, z_2d

    # 1. Native NetCDF-4 via h5py (zero GDAL)
    try:
        import h5py  # type: ignore

        with h5py.File(p, "r") as ds:
            keys = [k for k in ds.keys() if isinstance(ds[k], h5py.Dataset)]
            shapes = {k: tuple(ds[k].shape) for k in keys}
            lon_name, lat_name, z_name = _detect_nc_var_names(keys, shapes)
            lons_full = np.asarray(ds[lon_name][:], dtype=float)
            lats_full = np.asarray(ds[lat_name][:], dtype=float)

            if bbox is not None:
                w, e, s, n = bbox
                x0, x1, lon_rev = _slice_1d_bounds(lons_full, w, e)
                y0, y1, lat_rev = _slice_1d_bounds(lats_full, s, n)
            else:
                x0, x1, lon_rev = 0, len(lons_full), len(lons_full) > 1 and lons_full[0] > lons_full[-1]
                y0, y1, lat_rev = 0, len(lats_full), len(lats_full) > 1 and lats_full[0] > lats_full[-1]

            lons_sub = lons_full[x0:x1]
            lats_sub = lats_full[y0:y1]
            z_ds = ds[z_name]
            transpose = z_ds.shape == (len(lons_full), len(lats_full)) and len(lons_full) != len(lats_full)
            z_raw = z_ds[x0:x1, y0:y1] if transpose else z_ds[y0:y1, x0:x1]
            z_sub = _apply_nc_attrs(z_raw, dict(z_ds.attrs))
            return _finalize(lons_sub, lats_sub, z_sub, lon_rev, lat_rev, transpose)
    except ImportError:
        pass
    except OSError:
        # Not an HDF5/NetCDF-4 file; fall through to netCDF4 / scipy NetCDF-3
        pass

    # 2. Fallback: netCDF4
    try:
        import netCDF4  # type: ignore

        with netCDF4.Dataset(p, "r") as ds:
            keys = list(ds.variables.keys())
            shapes = {k: tuple(ds.variables[k].shape) for k in keys}
            lon_name, lat_name, z_name = _detect_nc_var_names(keys, shapes)
            lons_full = np.asarray(ds.variables[lon_name][:], dtype=float)
            lats_full = np.asarray(ds.variables[lat_name][:], dtype=float)
            if bbox is not None:
                w, e, s, n = bbox
                x0, x1, lon_rev = _slice_1d_bounds(lons_full, w, e)
                y0, y1, lat_rev = _slice_1d_bounds(lats_full, s, n)
            else:
                x0, x1, lon_rev = 0, len(lons_full), len(lons_full) > 1 and lons_full[0] > lons_full[-1]
                y0, y1, lat_rev = 0, len(lats_full), len(lats_full) > 1 and lats_full[0] > lats_full[-1]
            z_var = ds.variables[z_name]
            transpose = z_var.shape == (len(lons_full), len(lats_full)) and len(lons_full) != len(lats_full)
            z_raw = z_var[x0:x1, y0:y1] if transpose else z_var[y0:y1, x0:x1]
            attrs = {ak: z_var.getncattr(ak) for ak in z_var.ncattrs()}
            z_sub = _apply_nc_attrs(z_raw, attrs)
            return _finalize(lons_full[x0:x1], lats_full[y0:y1], z_sub, lon_rev, lat_rev, transpose)
    except ImportError:
        pass
    except OSError:
        pass

    # 3. Fallback: scipy.io.netcdf_file (NetCDF-3)
    from scipy.io import netcdf_file  # type: ignore

    with netcdf_file(str(p), "r", mmap=True) as ds:
        keys = list(ds.variables.keys())
        shapes = {k: tuple(ds.variables[k].shape) for k in keys}
        lon_name, lat_name, z_name = _detect_nc_var_names(keys, shapes)
        lons_full = np.asarray(ds.variables[lon_name][:], dtype=float)
        lats_full = np.asarray(ds.variables[lat_name][:], dtype=float)
        if bbox is not None:
            w, e, s, n = bbox
            x0, x1, lon_rev = _slice_1d_bounds(lons_full, w, e)
            y0, y1, lat_rev = _slice_1d_bounds(lats_full, s, n)
        else:
            x0, x1, lon_rev = 0, len(lons_full), len(lons_full) > 1 and lons_full[0] > lons_full[-1]
            y0, y1, lat_rev = 0, len(lats_full), len(lats_full) > 1 and lats_full[0] > lats_full[-1]
        z_var = ds.variables[z_name]
        transpose = z_var.shape == (len(lons_full), len(lats_full)) and len(lons_full) != len(lats_full)
        z_raw = z_var[x0:x1, y0:y1] if transpose else z_var[y0:y1, x0:x1]
        attrs = dict(getattr(z_var, "_attributes", {}))
        z_sub = _apply_nc_attrs(z_raw, attrs)
        return _finalize(lons_full[x0:x1], lats_full[y0:y1], z_sub, lon_rev, lat_rev, transpose)


def _inspect_bathy_candidate(path: Path) -> tuple[float, float, float, float, float]:
    """Return (lon_min, lon_max, lat_min, lat_max, dx_deg) for a .nc or .tif file."""
    if path.suffix.lower() == ".nc":
        try:
            import h5py  # type: ignore

            with h5py.File(path, "r") as ds:
                keys = [k for k in ds.keys() if isinstance(ds[k], h5py.Dataset)]
                shapes = {k: tuple(ds[k].shape) for k in keys}
                lon_name, lat_name, _ = _detect_nc_var_names(keys, shapes)
                lons = np.asarray(ds[lon_name][:], dtype=float)
                lats = np.asarray(ds[lat_name][:], dtype=float)
                dx = float(np.median(np.abs(np.diff(lons)))) if len(lons) > 1 else 1.0
                return float(np.min(lons)), float(np.max(lons)), float(np.min(lats)), float(np.max(lats)), dx
        except (ImportError, OSError):
            lons, lats, _ = read_netcdf_grid(path)
            dx = float(np.median(np.abs(np.diff(lons)))) if len(lons) > 1 else 1.0
            return float(np.min(lons)), float(np.max(lons)), float(np.min(lats)), float(np.max(lats)), dx

    glon, glat, _ = read_geotiff_grid(path)
    dx = float(np.median(np.abs(np.diff(glon)))) if len(glon) > 1 else 1.0
    return float(np.min(glon)), float(np.max(glon)), float(np.min(glat)), float(np.max(glat)), dx


def _tif_covers_stations(tif_path: Path, st_lons: list[float], st_lats: list[float]) -> bool:
    lon_min, lon_max, lat_min, lat_max, _ = _inspect_bathy_candidate(tif_path)
    return (
        lon_min <= min(st_lons)
        and lon_max >= max(st_lons)
        and lat_min <= min(st_lats)
        and lat_max >= max(st_lats)
    )


def ensure_bathymetry(
    cfg: dict[str, Any],
    pad: float = 0.5,
    force: bool = False,
    stations: list[dict[str, Any]] | None = None,
    bathy_filename: str = "bathy.tif",
) -> dict[str, Any]:
    st = stations if stations is not None else get_selected_stations(cfg)
    st_lons = [r["Longitude"] for r in st]
    st_lats = [r["Latitude"] for r in st]

    w = math.floor((min(st_lons) - pad) * 4.0) / 4.0
    e = math.ceil((max(st_lons) + pad) * 4.0) / 4.0
    s = math.floor((min(st_lats) - pad) * 4.0) / 4.0
    n = math.ceil((max(st_lats) + pad) * 4.0) / 4.0

    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from plot_style import ensure_map_aspect_bbox

    w, e, s, n = ensure_map_aspect_bbox(w, e, s, n)

    out_dir = Path(cfg["output_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)

    cache_dir = os.environ.get("BATHYMETRY_CACHE_DIR", "").strip()
    cached_files: list[str] = []
    if cache_dir and os.path.isdir(cache_dir):
        cache_p = Path(cache_dir)
        cached_files = [str(p) for p in sorted([*cache_p.glob("*.nc"), *cache_p.glob("*.tif")])]

    raw_candidates = [cfg.get("gebco_nc"), cfg.get("gebco_tif"), cfg.get("bathy_tif"), *cached_files]
    valid_covering: list[tuple[float, int, Path]] = []
    seen_resolved: set[Path] = set()
    for order_idx, f in enumerate(raw_candidates):
        if not f or not isinstance(f, str) or f.startswith("<"):
            continue
        p = Path(f)
        if not p.is_file():
            continue
        rp = p.resolve()
        if rp in seen_resolved:
            continue
        seen_resolved.add(rp)
        if force and rp.parent == out_dir.resolve():
            continue
        try:
            lon_min, lon_max, lat_min, lat_max, dx = _inspect_bathy_candidate(rp)
            if (
                lon_min <= w + 1e-6
                and lon_max >= e - 1e-6
                and lat_min <= s + 1e-6
                and lat_max >= n - 1e-6
            ):
                valid_covering.append((dx, order_idx, rp))
        except Exception:
            continue

    if valid_covering:
        valid_covering.sort(key=lambda item: (item[0], item[1]))
        best_dx, _, best_path = valid_covering[0]
        if best_path.suffix.lower() == ".nc":
            print(f"[Bathymetry] 讀取本地 NetCDF 地形檔 (dx={best_dx:.5f}°): {best_path}", flush=True)
            lons_sub, lats_sub, z_sub = read_netcdf_grid(best_path, bbox=(w, e, s, n))
            dest_tif = out_dir / bathy_filename
            saved_tif = write_geotiff_grid(dest_tif, lons_sub, lats_sub, z_sub)
            return {"path": str(saved_tif.resolve()), "source": "gebco", "stations": st}
        print(f"[Bathymetry] 優先使用本地地形檔 (dx={best_dx:.5f}°): {best_path}", flush=True)
        return {"path": str(best_path), "source": "gebco", "stations": st}

    dest_bathy = out_dir / bathy_filename
    if not force and dest_bathy.is_file() and _tif_covers_stations(dest_bathy, [w, e], [s, n]):
        return {"path": str(dest_bathy.resolve()), "source": "gebco_erddap", "stations": st}

    try:
        saved = download_etopo_erddap(w, e, s, n, dest_bathy)
        return {"path": str(saved.resolve()), "source": "gebco_erddap", "stations": st}
    except Exception as err:
        print(f"[Bathymetry] 遠端地形下載失敗，回退至 CR Table Bottom_Depth: {err}", flush=True)
        return {"path": None, "source": "cr_table_fallback", "stations": st}


def plot_station_map(
    bathy_path: str | None,
    st: list[dict[str, Any]],
    out_png: Path,
    x_axis_type: str = "lon",
    title: str | None = None,
    connect_line: bool = True,
) -> list[dict[str, Any]]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.patheffects as pe
    import matplotlib.pyplot as plt
    from matplotlib.colors import BoundaryNorm, ListedColormap
    from matplotlib.ticker import FuncFormatter, MultipleLocator

    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    from plot_style import (
        FIGURE_DPI,
        SPINE_LW,
        apply_journal_rcparams,
        choose_degree_tick_step,
        ensure_map_aspect_bbox,
        format_degree_tick,
        format_station_labels,
    )

    apply_journal_rcparams()

    ord_key = (lambda r: r["Latitude"]) if x_axis_type == "lat" else (lambda r: r["Longitude"])
    st_sorted = sorted(st, key=ord_key)
    st_lons = np.array([float(r["Longitude"]) for r in st_sorted], dtype=float)
    st_lats = np.array([float(r["Latitude"]) for r in st_sorted], dtype=float)
    mean_lat = float(np.mean(st_lats)) if len(st_lats) > 0 else 25.0
    cos_lat = max(0.1, math.cos(math.radians(mean_lat)))

    fig, ax = plt.subplots(figsize=(8.5, 6.2), dpi=FIGURE_DPI)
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
        lon_min, lon_max, lat_min, lat_max = ensure_map_aspect_bbox(lon_min, lon_max, lat_min, lat_max)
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
        lon_min, lon_max, lat_min, lat_max = ensure_map_aspect_bbox(lon_min, lon_max, lat_min, lat_max)
        ax.set_xlim(lon_min, lon_max)
        ax.set_ylim(lat_min, lat_max)

    ax.set_aspect(1.0 / cos_lat)

    # Transect line + high-contrast station markers
    if connect_line:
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

    # Box-free sans-serif station labels with collision-aware placement & leader lines
    halo = [pe.withStroke(linewidth=2.6, foreground="white")]
    n_st = len(st_sorted)
    has_station_col = all("Station" in r and str(r.get("Station") or "").strip() for r in st_sorted)
    if has_station_col:
        st_labels = format_station_labels(
            [r.get("Station") for r in st_sorted],
            [r.get("Cast", "") for r in st_sorted],
        )
        sc_vals = [str(r.get("Station_Cast") or "").strip() for r in st_sorted]
        if all(sc_vals) and len(set(st_labels)) < len(set(sc_vals)):
            st_labels = format_station_labels(sc_vals)
    else:
        st_labels = format_station_labels(
            [r.get("Station_Cast") or "" for r in st_sorted],
        )

    fig.canvas.draw()
    pt_per_px = 72.0 / float(fig.dpi)
    ax_bbox = ax.get_window_extent()
    ax_x0, ax_y0 = float(ax_bbox.x0) * pt_per_px, float(ax_bbox.y0) * pt_per_px
    ax_x1, ax_y1 = float(ax_bbox.x1) * pt_per_px, float(ax_bbox.y1) * pt_per_px
    dots_px = ax.transData.transform(np.column_stack([st_lons, st_lats]))
    dots_pt = dots_px * pt_per_px

    def _seg_point_dist(ax0: float, ay0: float, bx0: float, by0: float, px0: float, py0: float) -> float:
        vx, vy = bx0 - ax0, by0 - ay0
        denom = vx * vx + vy * vy
        if denom <= 1e-9:
            return math.hypot(px0 - ax0, py0 - ay0)
        t = max(0.0, min(1.0, ((px0 - ax0) * vx + (py0 - ay0) * vy) / denom))
        return math.hypot(px0 - (ax0 + t * vx), py0 - (ay0 + t * vy))

    placed_boxes: list[tuple[float, float, float, float]] = []
    angles_deg = [45, 135, 315, 225, 90, 270, 0, 180, 22.5, 67.5, 112.5, 157.5, 202.5, 247.5, 292.5, 337.5]
    radii_pt = [14.0, 20.0, 28.0] if not connect_line else [12.0, 18.0, 26.0]

    label_order = [0, n_st - 1, *range(1, n_st - 1)] if n_st >= 2 else [0]
    for i in label_order:
        r = st_sorted[i]
        is_endpoint = (i == 0 or i == n_st - 1)
        px_i, py_i = float(dots_pt[i, 0]), float(dots_pt[i, 1])
        lbl = st_labels[i]
        w_pt = max(24.0, len(lbl) * 6.0 + 4.0)
        h_pt = 12.5

        if n_st >= 2:
            i0 = max(0, i - 1)
            i1 = min(n_st - 1, i + 1)
            tx = (st_lons[i1] - st_lons[i0]) * cos_lat
            ty = st_lats[i1] - st_lats[i0]
            pref_nx, pref_ny = -ty, tx
            norm = math.hypot(pref_nx, pref_ny) or 1.0
            pref_nx, pref_ny = pref_nx / norm, pref_ny / norm
            if pref_ny < 0:
                pref_nx, pref_ny = -pref_nx, -pref_ny
        else:
            pref_nx, pref_ny = 0.0, 1.0

        best_score = float("inf")
        best_choice = (14.0, 14.0, "left", "bottom", (px_i + 14.0, py_i + 14.0, px_i + 14.0 + w_pt, py_i + 14.0 + h_pt))

        for rad in radii_pt:
            for ang in angles_deg:
                rad_ang = math.radians(ang)
                ca, sa = math.cos(rad_ang), math.sin(rad_ang)
                dx_pt, dy_pt = rad * ca, rad * sa
                ha = "center" if abs(ca) < 0.35 else ("left" if ca > 0 else "right")
                va = "center" if abs(sa) < 0.35 else ("bottom" if sa > 0 else "top")

                ax_p, ay_p = px_i + dx_pt, py_i + dy_pt
                if ha == "left":
                    bx0, bx1 = ax_p, ax_p + w_pt
                elif ha == "right":
                    bx0, bx1 = ax_p - w_pt, ax_p
                else:
                    bx0, bx1 = ax_p - 0.5 * w_pt, ax_p + 0.5 * w_pt

                if va == "bottom":
                    by0, by1 = ay_p, ay_p + h_pt
                elif va == "top":
                    by0, by1 = ay_p - h_pt, ay_p
                else:
                    by0, by1 = ay_p - 0.5 * h_pt, ay_p + 0.5 * h_pt

                score = rad * 0.25 - 0.5 * (ca * pref_nx + sa * pref_ny)

                # Penalize leaving plot axes
                if bx0 < ax_x0 + 4.0 or bx1 > ax_x1 - 4.0 or by0 < ax_y0 + 4.0 or by1 > ax_y1 - 4.0:
                    score += 10000.0

                # Penalize overlapping any station dot or crossing another dot with the leader line
                for j in range(n_st):
                    dx_box = max(bx0 - float(dots_pt[j, 0]), 0.0, float(dots_pt[j, 0]) - bx1)
                    dy_box = max(by0 - float(dots_pt[j, 1]), 0.0, float(dots_pt[j, 1]) - by1)
                    dist_box = math.hypot(dx_box, dy_box)
                    if dist_box < 8.0:
                        score += 5000.0 + (8.0 - dist_box) * 200.0
                    if j != i:
                        d_seg = _seg_point_dist(px_i, py_i, ax_p, ay_p, float(dots_pt[j, 0]), float(dots_pt[j, 1]))
                        if d_seg < 6.5:
                            score += 4000.0 + (6.5 - d_seg) * 200.0

                # Penalize overlapping previously placed label boxes
                for obx0, oby0, obx1, oby1 in placed_boxes:
                    ox = max(0.0, min(bx1 + 2.5, obx1 + 2.5) - max(bx0 - 2.5, obx0 - 2.5))
                    oy = max(0.0, min(by1 + 2.5, oby1 + 2.5) - max(by0 - 2.5, oby0 - 2.5))
                    if ox > 0.0 and oy > 0.0:
                        score += 3000.0 + ox * oy * 20.0

                if score < best_score:
                    best_score = score
                    best_choice = (dx_pt, dy_pt, ha, va, (bx0, by0, bx1, by1))

        dx_pt, dy_pt, ha, va, chosen_box = best_choice
        if n_st > 10 and not is_endpoint and best_score >= 2500.0:
            continue
        placed_boxes.append(chosen_box)
        ax.annotate(
            lbl,
            (st_lons[i], st_lats[i]),
            xytext=(dx_pt, dy_pt),
            textcoords="offset points",
            ha=ha,
            va=va,
            fontsize=9.5,
            fontweight="bold",
            color="#1a1a1a",
            path_effects=halo,
            arrowprops=dict(arrowstyle="-", color="#2c2c2c", lw=0.75, shrinkA=1.5, shrinkB=4.5),
            zorder=7,
        )

    # Formatted degree tick labels & subtle graticule
    x_tick_step = choose_degree_tick_step(lon_max - lon_min)
    y_tick_step = choose_degree_tick_step(lat_max - lat_min)
    ax.xaxis.set_major_locator(MultipleLocator(x_tick_step))
    ax.yaxis.set_major_locator(MultipleLocator(y_tick_step))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _pos: format_degree_tick(x, "x")))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda y, _pos: format_degree_tick(y, "y")))
    ax.tick_params(axis="both", which="major", direction="out", length=4, width=0.8, labelsize=9, color="#1a1a1a")
    for sp in ax.spines.values():
        sp.set_linewidth(SPINE_LW)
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
    fig.savefig(out_png, dpi=FIGURE_DPI, bbox_inches="tight", pad_inches=0.08, facecolor="white")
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
    parser.add_argument("--config", help="Path to job_config.json")
    parser.add_argument(
        "--cr-csv",
        help="Path to cr_metadata.csv for pre-flight all-stations overview map (no job_config.json needed)",
    )
    parser.add_argument(
        "--out-png",
        help="Output PNG path (default: <cr_csv_dir>/all_stations_map.png in --cr-csv mode, or <output_dir>/station_map.png)",
    )
    parser.add_argument(
        "--no-line",
        action="store_true",
        help="Suppress the red dashed transect line (automatically enabled in --cr-csv mode)",
    )
    parser.add_argument("--pad", type=float, default=0.5, help="Bounding box padding in degrees")
    parser.add_argument("--force", action="store_true", help="Force re-download")
    args = parser.parse_args()

    if not args.config and not args.cr_csv:
        parser.error("必須指定 --config 或 --cr-csv 其中之一。")

    if args.cr_csv:
        cr_csv_path = Path(args.cr_csv)
        out_png = Path(args.out_png) if args.out_png else (cr_csv_path.parent / "all_stations_map.png")
        stations = load_cr_stations_for_overview(cr_csv_path)
        overview_cfg = {"output_dir": str(out_png.parent)}
        res = ensure_bathymetry(
            overview_cfg,
            pad=args.pad,
            force=args.force,
            stations=stations,
            bathy_filename="overview_bathy.tif",
        )
        plot_station_map(
            res["path"],
            res["stations"],
            out_png,
            x_axis_type="lon",
            title=f"All Cruise Stations Overview ({len(stations)} stations)",
            connect_line=False,
        )
        return 0

    cfg_path = Path(args.config)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    res = ensure_bathymetry(cfg, pad=args.pad, force=args.force)

    if res["path"]:
        cfg["bathy_tif"] = Path(res["path"]).as_posix()
        _atomic_write_json(cfg_path, cfg)

    out_dir = Path(cfg["output_dir"])
    out_png = Path(args.out_png) if args.out_png else (out_dir / "station_map.png")
    x_axis = cfg.get("x_axis_type") or "lon"
    tab = plot_station_map(
        res["path"],
        res["stations"],
        out_png,
        x_axis_type=x_axis,
        title=cfg.get("station_map_title"),
        connect_line=not args.no_line,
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
