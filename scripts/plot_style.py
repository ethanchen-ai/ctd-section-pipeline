#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared journal figure styling, station labels, and degree tick formatters."""

from __future__ import annotations

import math
import re
from typing import Iterable

import matplotlib.pyplot as plt

FIGURE_DPI = 300
FONT_FAMILY = ["DejaVu Sans", "Arial", "Helvetica", "Liberation Sans"]
SPINE_LW = 1.0


def apply_journal_rcparams() -> None:
    plt.rcParams.update({
        "font.family": "sans-serif",
        "font.sans-serif": FONT_FAMILY,
        "axes.unicode_minus": False,
        "figure.facecolor": "white",
        "axes.facecolor": "white",
    })


def format_station_labels(
    stations: Iterable[object],
    casts: Iterable[object] | None = None,
) -> list[str]:
    """Return unified St.<Station> labels, appending -<Cast> only when a station has >1 cast."""
    st_raw = ["" if s is None else str(s).strip() for s in stations]
    station_tok_re = re.compile(r"(?:^|[-_ ])Station[-_ ]?([A-Za-z0-9]+)", re.IGNORECASE)
    cast_tok_re = re.compile(r"(?:^|[-_ ])Cast[-_ ]?([A-Za-z0-9]+)", re.IGNORECASE)

    if casts is not None:
        cast_raw = ["" if c is None else str(c).strip() for c in casts]
    else:
        cast_raw = []
        parsed_st: list[str] = []
        for s in st_raw:
            m_st = station_tok_re.search(s)
            if m_st:
                parsed_st.append(s)
                m_cast = cast_tok_re.search(s)
                cast_raw.append(m_cast.group(1) if m_cast else "")
                continue
            if "-" in s:
                base, suffix = s.rsplit("-", 1)
                if base and suffix.isdigit():
                    parsed_st.append(base)
                    cast_raw.append(suffix)
                    continue
            parsed_st.append(s)
            cast_raw.append("")
        st_raw = parsed_st

    cores: list[str] = []
    has_station_tok: list[bool] = []
    for s in st_raw:
        c = s[3:].strip() if s.lower().startswith("st.") else s
        m_st = station_tok_re.search(c)
        if m_st:
            cores.append(m_st.group(1))
            has_station_tok.append(True)
        else:
            cores.append(c)
            has_station_tok.append(False)

    stripped_cores = [re.sub(r"^[A-Za-z]+(?=\d+$)", "", c) for c in cores]
    if len(set(stripped_cores)) == len(set(cores)):
        cores = stripped_cores

    # For long IDs (>12 chars) without an explicit Station token, extract trailing _<token>
    # if doing so preserves uniqueness across stations.
    trailing_cores: list[str] = []
    any_trailing = False
    for c, has_tok in zip(cores, has_station_tok):
        if not has_tok and len(c) > 12:
            m_tr = re.search(r"_([A-Za-z0-9]+)$", c)
            if m_tr:
                trailing_cores.append(m_tr.group(1))
                any_trailing = True
                continue
        trailing_cores.append(c)
    if any_trailing and len(set(trailing_cores)) == len(set(cores)):
        cores = trailing_cores

    casts_per_core: dict[str, set[str]] = {}
    for core, cst in zip(cores, cast_raw):
        casts_per_core.setdefault(core, set()).add(cst)

    labels: list[str] = []
    for core, cst in zip(cores, cast_raw):
        if cst and len(casts_per_core.get(core, set())) > 1:
            labels.append(f"St.{core}-{cst}")
        else:
            labels.append(f"St.{core}")
    return labels


def format_degree_tick(val: float, axis: str = "x") -> str:
    """Format lon/lat tick without trailing .0 (e.g. 121.0 -> 121°E, 25.5 -> 25.5°N)."""
    num = f"{round(abs(float(val)), 4):.4f}".rstrip("0").rstrip(".") or "0"
    if axis.lower() in ("y", "lat", "latitude"):
        hemi = "N" if val >= 0 else "S"
    else:
        hemi = "E" if val >= 0 else "W"
    return f"{num}\u00b0{hemi}"


def choose_degree_tick_step(span_deg: float) -> float:
    """Choose crisp degree tick interval based on axis span in degrees."""
    s = abs(float(span_deg))
    if s > 40.0:
        return 15.0
    if s > 20.0:
        return 10.0
    if s > 10.0:
        return 5.0
    if s > 5.0:
        return 2.0
    if s > 2.0:
        return 1.0
    if s > 0.8:
        return 0.5
    return 0.25


def ensure_map_aspect_bbox(
    w: float,
    e: float,
    s: float,
    n: float,
    min_ratio: float = 0.75,
    max_ratio: float = 1.8,
) -> tuple[float, float, float, float]:
    """Expand map bbox symmetrically so physical width/height stays within [min_ratio, max_ratio]."""
    w_f, e_f, s_f, n_f = float(w), float(e), float(s), float(n)
    mean_lat = 0.5 * (s_f + n_f)
    cos_lat = max(0.1, math.cos(math.radians(mean_lat)))
    dx = max(0.0, (e_f - w_f) * cos_lat)
    dy = max(0.0, n_f - s_f)

    if dy > 0.0 and dx < min_ratio * dy:
        target_lon_span = (min_ratio * dy) / cos_lat
        cx = 0.5 * (w_f + e_f)
        w_f = max(-180.0, cx - 0.5 * target_lon_span)
        e_f = min(180.0, cx + 0.5 * target_lon_span)
    elif dx > 0.0 and dx > max_ratio * dy:
        target_lat_span = dx / max_ratio
        cy = 0.5 * (s_f + n_f)
        s_f = max(-89.5, cy - 0.5 * target_lat_span)
        n_f = min(89.5, cy + 0.5 * target_lat_span)

    return (w_f, e_f, s_f, n_f)
