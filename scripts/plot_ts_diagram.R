# plot_ts_diagram.R
# T-S (Temperature-Salinity) + Isopycnal Spiciness Diagram plotting script for ctd-section-pipeline
# Reads ctd_1m_profiles.csv + resolved_config.json (or job_config.json) and outputs ts_diagram.png.
# Uses only existing pipeline R packages: oce, tidyverse, metR, ggrepel, scales, jsonlite, patchwork.

suppressPackageStartupMessages({
  library(oce)
  library(tidyverse)
  library(metR)
  library(ggrepel)
  library(scales)
  library(jsonlite)
  library(patchwork)
})

is_truthy <- function(val, default = TRUE) {
  if (is.null(val) || length(val) == 0 || is.na(val[1])) return(default)
  if (is.logical(val)) return(isTRUE(val[1]))
  if (is.numeric(val)) return(val[1] != 0)
  tolower(trimws(as.character(val[1]))) %in% c("true", "1", "yes", "y")
}

find_col_ci <- function(df, target) {
  hits <- names(df)[tolower(names(df)) == tolower(target)]
  if (length(hits) > 0) hits[1] else NULL
}

get_script_dir <- function() {
  cmd_args <- commandArgs(trailingOnly = FALSE)
  file_arg <- cmd_args[grep("^--file=", cmd_args)]
  if (length(file_arg) > 0) {
    return(dirname(normalizePath(sub("^--file=", "", file_arg[1]), winslash = "/", mustWork = FALSE)))
  }
  getwd()
}

resolve_upstream_ref_path <- function(cfg) {
  if (!is.null(cfg$ts_upstream_ref_csv) && nzchar(trimws(as.character(cfg$ts_upstream_ref_csv)))) {
    return(as.character(cfg$ts_upstream_ref_csv))
  }
  script_dir <- get_script_dir()
  cand1 <- file.path(dirname(script_dir), "references", "ne_taiwan_upstream_summer_ts.csv")
  if (file.exists(cand1)) return(cand1)
  file.path("references", "ne_taiwan_upstream_summer_ts.csv")
}

build_upstream_envelopes <- function(ref_path) {
  if (!file.exists(ref_path)) {
    message("[T-S] 找不到上游水團參考檔，略過包絡線圖層: ", ref_path)
    return(NULL)
  }
  ref_raw <- tryCatch(
    read.csv(ref_path, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM"),
    error = function(e) NULL
  )
  if (is.null(ref_raw) || nrow(ref_raw) < 2) {
    message("[T-S] 上游水團參考檔無有效資料，略過包絡線圖層: ", ref_path)
    return(NULL)
  }
  names(ref_raw) <- sub("^\\ufeff", "", names(ref_raw))

  wm_col <- find_col_ci(ref_raw, "water_mass")
  sid_col <- find_col_ci(ref_raw, "station_id")
  if (is.null(sid_col)) sid_col <- find_col_ci(ref_raw, "profile_id")
  dep_col <- find_col_ci(ref_raw, "depth")
  if (is.null(dep_col)) dep_col <- find_col_ci(ref_raw, "pressure")
  temp_col <- find_col_ci(ref_raw, "temperature")
  sal_col <- find_col_ci(ref_raw, "salinity")

  if (is.null(sid_col) || is.null(dep_col) || is.null(temp_col) || is.null(sal_col)) {
    message("[T-S] 上游水團參考檔缺少必要欄位，略過包絡線圖層: ", ref_path)
    return(NULL)
  }

  ref_df <- ref_raw %>%
    transmute(
      water_mass = if (!is.null(wm_col)) as.character(.data[[wm_col]]) else "Kuroshio",
      station_id = as.character(.data[[sid_col]]),
      depth = as.numeric(.data[[dep_col]]),
      temperature = as.numeric(.data[[temp_col]]),
      salinity = as.numeric(.data[[sal_col]])
    ) %>%
    filter(is.finite(depth), is.finite(temperature), is.finite(salinity)) %>%
    mutate(
      sigma_theta = oce::swSigmaTheta(
        salinity = salinity,
        temperature = temperature,
        pressure = depth,
        referencePressure = 0
      ),
      spice = oce::swSpice(salinity = salinity, temperature = temperature, pressure = 0)
    ) %>%
    arrange(water_mass, station_id, sigma_theta)

  wm_list <- unique(ref_df$water_mass)
  stats_list <- list()
  ts_poly_list <- list()
  sp_poly_list <- list()

  for (wm in wm_list) {
    sub_wm <- ref_df %>% filter(water_mass == wm)
    if (n_distinct(sub_wm$station_id) < 2) next

    prof_ranges <- sub_wm %>%
      group_by(station_id) %>%
      summarise(smin = min(sigma_theta), smax = max(sigma_theta), .groups = "drop")
    sig_lo <- max(prof_ranges$smin)
    sig_hi <- min(prof_ranges$smax)
    if (!is.finite(sig_lo) || !is.finite(sig_hi) || sig_hi <= sig_lo) next

    sig_grid <- seq(sig_lo, sig_hi, length.out = 100)
    interp_list <- lapply(split(sub_wm, sub_wm$station_id), function(sub_df) {
      sub_u <- sub_df %>%
        group_by(sigma_theta) %>%
        summarise(
          salinity = mean(salinity),
          temperature = mean(temperature),
          spice = mean(spice),
          .groups = "drop"
        ) %>%
        arrange(sigma_theta)
      if (nrow(sub_u) < 2) return(NULL)
      data.frame(
        sigma_theta = sig_grid,
        salinity = approx(sub_u$sigma_theta, sub_u$salinity, xout = sig_grid, rule = 1)$y,
        temperature = approx(sub_u$sigma_theta, sub_u$temperature, xout = sig_grid, rule = 1)$y,
        spice = approx(sub_u$sigma_theta, sub_u$spice, xout = sig_grid, rule = 1)$y
      )
    })
    interp_all <- bind_rows(interp_list) %>% filter(is.finite(salinity), is.finite(temperature), is.finite(spice))
    if (nrow(interp_all) < 4) next

    env_stats <- interp_all %>%
      group_by(sigma_theta) %>%
      summarise(
        S_min = min(salinity),
        T_min = temperature[which.min(salinity)],
        S_max = max(salinity),
        T_max = temperature[which.max(salinity)],
        pi_min = min(spice),
        pi_max = max(spice),
        .groups = "drop"
      ) %>%
      arrange(sigma_theta) %>%
      mutate(water_mass = wm)

    stats_list[[wm]] <- env_stats
    ts_poly_list[[wm]] <- bind_rows(
      data.frame(water_mass = wm, salinity = env_stats$S_min, temperature = env_stats$T_min),
      data.frame(water_mass = wm, salinity = rev(env_stats$S_max), temperature = rev(env_stats$T_max))
    )
    sp_poly_list[[wm]] <- bind_rows(
      data.frame(water_mass = wm, spice = env_stats$pi_min, sigma_theta = env_stats$sigma_theta),
      data.frame(water_mass = wm, spice = rev(env_stats$pi_max), sigma_theta = rev(env_stats$sigma_theta))
    )
  }

  if (length(stats_list) == 0) return(NULL)
  list(
    stats = bind_rows(stats_list),
    ts_polygons = bind_rows(ts_poly_list),
    sp_polygons = bind_rows(sp_poly_list)
  )
}

compute_multi_wm_metrics <- function(df, env_stats) {
  df_sig <- df %>%
    mutate(
      sigma_theta = oce::swSigmaTheta(salinity = salinity, temperature = temperature, pressure = Depth, referencePressure = 0),
      spice = oce::swSpice(salinity = salinity, temperature = temperature, pressure = 0)
    )

  wms <- unique(env_stats$water_mass)
  stations <- sort(unique(df_sig$Station_Cast))
  out_rows <- list()

  for (stn in stations) {
    sub_stn <- df_sig %>% filter(Station_Cast == stn)
    sub_deep <- sub_stn %>% filter(Depth >= 50 | sigma_theta >= 23.0)
    wm_hits <- list()
    kuro_ds <- NA_real_
    kuro_dpi <- NA_real_

    for (wm in wms) {
      ewm <- env_stats %>% filter(water_mass == wm)
      eval_pts <- if (wm %in% c("Kuroshio", "SCSW") && nrow(sub_deep) > 0) sub_deep else sub_stn
      eval_pts <- eval_pts %>% filter(sigma_theta >= min(ewm$sigma_theta), sigma_theta <= max(ewm$sigma_theta))
      if (nrow(eval_pts) == 0) {
        wm_hits[[wm]] <- NA_real_
        next
      }
      s_lo <- approx(ewm$sigma_theta, ewm$S_min, xout = eval_pts$sigma_theta, rule = 1)$y
      s_hi <- approx(ewm$sigma_theta, ewm$S_max, xout = eval_pts$sigma_theta, rule = 1)$y
      in_env <- eval_pts$salinity >= s_lo & eval_pts$salinity <= s_hi
      wm_hits[[wm]] <- round(100 * mean(in_env, na.rm = TRUE))

      if (wm == "Kuroshio") {
        ds <- ifelse(eval_pts$salinity < s_lo, eval_pts$salinity - s_lo,
                     ifelse(eval_pts$salinity > s_hi, eval_pts$salinity - s_hi, 0.0))
        pi_lo <- approx(ewm$sigma_theta, ewm$pi_min, xout = eval_pts$sigma_theta, rule = 1)$y
        pi_hi <- approx(ewm$sigma_theta, ewm$pi_max, xout = eval_pts$sigma_theta, rule = 1)$y
        dpi <- ifelse(eval_pts$spice < pi_lo, eval_pts$spice - pi_lo,
                      ifelse(eval_pts$spice > pi_hi, eval_pts$spice - pi_hi, 0.0))
        kuro_ds <- mean(ds, na.rm = TRUE)
        kuro_dpi <- mean(dpi, na.rm = TRUE)
      }
    }

    out_rows[[stn]] <- data.frame(
      Station_Cast = stn,
      kuro_hit = if ("Kuroshio" %in% names(wm_hits)) wm_hits[["Kuroshio"]] else NA_real_,
      scsw_hit = if ("SCSW" %in% names(wm_hits)) wm_hits[["SCSW"]] else if ("TSWW" %in% names(wm_hits)) wm_hits[["TSWW"]] else NA_real_,
      cdw_hit = if ("CDW" %in% names(wm_hits)) wm_hits[["CDW"]] else if ("CCW_CDW" %in% names(wm_hits)) wm_hits[["CCW_CDW"]] else NA_real_,
      kuro_ds = kuro_ds,
      kuro_dpi = kuro_dpi,
      stringsAsFactors = FALSE
    )
  }

  bind_rows(out_rows)
}

detect_deep_extrema <- function(df) {
  if (!all(c("Station_Cast", "Depth", "temperature", "salinity") %in% names(df))) {
    return(list(smax = NULL, smin = NULL))
  }

  stn_stats <- df %>%
    group_by(Station_Cast) %>%
    summarise(max_d = max(Depth, na.rm = TRUE), .groups = "drop")

  deep_for_smax <- stn_stats %>% filter(max_d >= 150) %>% pull(Station_Cast)
  smax_df <- NULL
  if (length(deep_for_smax) > 0) {
    cand_smax <- df %>%
      filter(Station_Cast %in% deep_for_smax, Depth >= 20) %>%
      group_by(Station_Cast) %>%
      slice_max(order_by = salinity, n = 1, with_ties = FALSE) %>%
      ungroup()
    if (nrow(cand_smax) > 0) {
      smax_df <- cand_smax %>%
        slice_max(order_by = salinity, n = 1, with_ties = FALSE) %>%
        mutate(
          kind = "Observed Smax",
          label = sprintf("Obs. Smax (%s)\n%.2f psu @ %d m", Station_Cast, salinity, round(Depth))
        )
    }
  }

  deep_for_smin <- stn_stats %>% filter(max_d >= 400) %>% pull(Station_Cast)
  smin_df <- NULL
  if (length(deep_for_smin) > 0) {
    smin_cands <- lapply(deep_for_smin, function(sc) {
      sub_sc <- df %>% filter(Station_Cast == sc) %>% arrange(Depth)
      sub_20 <- sub_sc %>% filter(Depth >= 20)
      if (nrow(sub_20) < 5) return(NULL)
      smax_depth <- sub_20$Depth[which.max(sub_20$salinity)]
      below <- sub_sc %>% filter(Depth > smax_depth)
      if (nrow(below) < 3) return(NULL)
      min_row <- below %>% slice_min(order_by = salinity, n = 1, with_ties = FALSE)
      if (min_row$Depth < max(sub_sc$Depth) - 20) return(min_row)
      NULL
    })
    smin_bound <- bind_rows(smin_cands)
    if (nrow(smin_bound) > 0) {
      smin_df <- smin_bound %>%
        slice_min(order_by = salinity, n = 1, with_ties = FALSE) %>%
        mutate(
          kind = "Observed Smin",
          label = sprintf("Obs. Smin (%s)\n%.2f psu @ %d m", Station_Cast, salinity, round(Depth))
        )
    }
  }

  list(smax = smax_df, smin = smin_df)
}

run_plot_ts_diagram <- function(config_path) {
  cfg <- fromJSON(config_path, simplifyVector = TRUE)
  out_dir <- cfg$output_dir
  if (is.null(out_dir) || !nzchar(out_dir)) {
    stop("job_config.json 缺少 output_dir")
  }

  if (!is_truthy(cfg$enable_ts_diagram, default = TRUE)) {
    message("[T-S] enable_ts_diagram = false，略過 T-S 圖繪製。")
    return(invisible(NULL))
  }

  profiles_path <- file.path(out_dir, "ctd_1m_profiles.csv")
  if (!file.exists(profiles_path)) {
    message("[T-S] 找不到 ctd_1m_profiles.csv，略過 T-S 圖繪製: ", profiles_path)
    return(invisible(NULL))
  }

  raw_df <- read.csv(profiles_path, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM")
  names(raw_df) <- sub("^\\ufeff", "", names(raw_df))

  temp_col <- find_col_ci(raw_df, "temperature")
  sal_col <- find_col_ci(raw_df, "salinity")
  depth_col <- find_col_ci(raw_df, "Depth")
  cast_col <- find_col_ci(raw_df, "Station_Cast")

  if (is.null(temp_col) || is.null(sal_col) || is.null(depth_col) || is.null(cast_col)) {
    message("[T-S] ctd_1m_profiles.csv 缺少必要欄位 (temperature/salinity/Depth/Station_Cast)，安全略過 T-S 圖繪製。")
    return(invisible(NULL))
  }

  df <- raw_df %>%
    transmute(
      Station_Cast = as.character(.data[[cast_col]]),
      Depth = as.numeric(.data[[depth_col]]),
      temperature = as.numeric(.data[[temp_col]]),
      salinity = as.numeric(.data[[sal_col]])
    ) %>%
    filter(is.finite(Depth), is.finite(temperature), is.finite(salinity)) %>%
    mutate(
      sigma_theta = oce::swSigmaTheta(salinity = salinity, temperature = temperature, pressure = Depth, referencePressure = 0),
      spice = oce::swSpice(salinity = salinity, temperature = temperature, pressure = 0)
    ) %>%
    arrange(Station_Cast, Depth)

  if (nrow(df) < 2) {
    message("[T-S] 有效溫鹽觀測點不足 (< 2)，安全略過 T-S 圖繪製。")
    return(invisible(NULL))
  }

  ts_water_masses <- if (!is.null(cfg$ts_water_masses) && nzchar(cfg$ts_water_masses)) {
    tolower(as.character(cfg$ts_water_masses))
  } else {
    "ne_taiwan_kuroshio"
  }
  ts_season_overlay <- if (!is.null(cfg$ts_season_overlay) && nzchar(cfg$ts_season_overlay)) {
    tolower(as.character(cfg$ts_season_overlay))
  } else {
    "both"
  }
  ts_upstream_envelope <- is_truthy(cfg$ts_upstream_envelope, default = (ts_water_masses == "ne_taiwan_kuroshio"))
  enable_spiciness_panel <- is_truthy(cfg$enable_spiciness_panel, default = TRUE)

  upstream_env <- NULL
  env_metrics <- NULL
  if (ts_upstream_envelope) {
    ref_path <- resolve_upstream_ref_path(cfg)
    upstream_env <- build_upstream_envelopes(ref_path)
    if (!is.null(upstream_env)) {
      env_metrics <- compute_multi_wm_metrics(df, upstream_env$stats)
    }
  }

  wm_palette <- c(
    "Kuroshio" = "#1d4ed8",
    "SCSW" = "#ea580c",
    "CDW" = "#059669",
    "TSWW" = "#ea580c",
    "CCW_CDW" = "#059669"
  )
  wm_labels <- c(
    "Kuroshio" = "Kuroshio (E. Taiwan)",
    "SCSW" = "SCSW (S. Taiwan Strait)",
    "CDW" = "CDW (Yangtze Plume)",
    "TSWW" = "TSWW (Taiwan Strait)",
    "CCW_CDW" = "CCW/CDW (Min-Zhe Coast)"
  )

  # Axis limits for Panel A (keep 5 stations wide while showing SCSW & CDW envelopes clearly)
  s_rng <- range(df$salinity, na.rm = TRUE)
  t_rng <- range(df$temperature, na.rm = TRUE)
  s_span <- max(diff(s_rng), 0.4)
  t_span <- max(diff(t_rng), 2.0)

  s_lo_use <- s_rng[1] - 0.14 * s_span
  if (!is.null(upstream_env)) {
    env_s_min <- min(upstream_env$ts_polygons$salinity, na.rm = TRUE)
    s_lo_use <- min(s_lo_use, max(env_s_min - 0.05, s_rng[1] - 0.62))
  }
  xlim_use <- c(s_lo_use, s_rng[2] + 0.14 * s_span)
  ylim_use <- c(t_rng[1] - 0.08 * t_span, t_rng[2] + 0.10 * t_span)

  # Isopycnal grid
  s_grid <- seq(xlim_use[1] - 0.1, xlim_use[2] + 0.1, length.out = 160)
  t_grid <- seq(ylim_use[1] - 1.0, ylim_use[2] + 1.0, length.out = 160)
  iso_grid <- expand.grid(salinity = s_grid, temperature = t_grid)
  iso_grid$sigma_theta <- oce::swSigmaTheta(
    salinity = iso_grid$salinity,
    temperature = iso_grid$temperature,
    pressure = 0,
    referencePressure = 0
  )
  sig_rng <- range(iso_grid$sigma_theta, na.rm = TRUE)
  reg_breaks <- seq(floor(sig_rng[1] * 2) / 2, ceiling(sig_rng[2] * 2) / 2, by = 0.5)
  key_breaks <- c(23.0, 24.6, 26.6)
  key_breaks_in <- key_breaks[key_breaks >= sig_rng[1] & key_breaks <= sig_rng[2]]
  reg_breaks <- setdiff(reg_breaks, key_breaks_in)

  stn_labels <- df %>%
    group_by(Station_Cast) %>%
    slice_min(order_by = Depth, n = 1, with_ties = FALSE) %>%
    ungroup()
  extrema <- detect_deep_extrema(df)

  # ===========================================================================
  # Panel A: T-S Diagram
  # ===========================================================================
  p_ts <- ggplot()

  if (ts_season_overlay %in% c("summer", "both")) {
    summer_boxes <- data.frame(
      xmin = c(xlim_use[1], 34.25),
      xmax = c(33.90, 34.62),
      ymin = c(25.0, 16.0),
      ymax = c(ylim_use[2], 21.8),
      label = c("Summer: CDW\n(Low-S plume)", "Summer: Cold Dome\n(Upwelling)")
    )
    p_ts <- p_ts +
      geom_rect(
        data = summer_boxes,
        aes(xmin = xmin, xmax = xmax, ymin = ymin, ymax = ymax),
        fill = "#f97316", alpha = 0.06, colour = "#ea580c", linetype = "dashed", linewidth = 0.4,
        inherit.aes = FALSE
      ) +
      geom_text(
        data = summer_boxes,
        aes(
          x = c((xlim_use[1] + 33.90) / 2, 34.435),
          y = c(pmin(ymax[1], ylim_use[2]) - 0.35, 16.35),
          vjust = c(1, 0),
          label = label
        ),
        colour = "#c2410c", size = 2.9, fontface = "italic", lineheight = 0.9,
        inherit.aes = FALSE
      )
  }

  if (ts_season_overlay %in% c("winter", "both")) {
    winter_box <- data.frame(
      xmin = xlim_use[1],
      xmax = 34.15,
      ymin = ylim_use[1],
      ymax = 19.5,
      label = "Winter: CCW\n(Cold, low-S mixing)"
    )
    p_ts <- p_ts +
      geom_rect(
        data = winter_box,
        aes(xmin = xmin, xmax = xmax, ymin = ymin, ymax = ymax),
        fill = "#0284c7", alpha = 0.06, colour = "#0369a1", linetype = "dotted", linewidth = 0.5,
        inherit.aes = FALSE
      ) +
      geom_text(
        data = winter_box,
        aes(x = (xlim_use[1] + 34.15) / 2, y = 19.1, label = label),
        colour = "#0369a1", size = 2.9, fontface = "italic", vjust = 1, lineheight = 0.9,
        inherit.aes = FALSE
      )
  }

  if (!is.null(upstream_env)) {
    poly_ts <- upstream_env$ts_polygons %>%
      mutate(water_mass = factor(water_mass, levels = intersect(names(wm_palette), unique(water_mass))))
    p_ts <- p_ts +
      geom_polygon(
        data = poly_ts,
        aes(x = salinity, y = temperature, fill = water_mass, colour = water_mass, group = water_mass),
        alpha = 0.14, linewidth = 0.45,
        inherit.aes = FALSE
      ) +
      scale_fill_manual(name = "Upstream Envelopes", values = wm_palette, labels = wm_labels) +
      scale_colour_manual(name = "Upstream Envelopes", values = wm_palette, labels = wm_labels, guide = "none")
  }

  if (length(reg_breaks) > 0) {
    p_ts <- p_ts +
      geom_contour(
        data = iso_grid,
        aes(x = salinity, y = temperature, z = sigma_theta),
        breaks = reg_breaks, colour = "grey78", linewidth = 0.32
      )
  }
  if (length(key_breaks_in) > 0) {
    p_ts <- p_ts +
      geom_contour(
        data = iso_grid,
        aes(x = salinity, y = temperature, z = sigma_theta),
        breaks = key_breaks_in, colour = "grey38", linetype = "longdash", linewidth = 0.6
      ) +
      metR::geom_text_contour(
        data = iso_grid,
        aes(x = salinity, y = temperature, z = sigma_theta),
        breaks = key_breaks_in,
        colour = "grey25", size = 3.1, fontface = "bold",
        stroke = 0.15, stroke.colour = "white",
        label.placer = metR::label_placer_fraction(frac = 0.12),
        skip = 0
      )
  }

  # Station trajectory lines + depth-colored points (use ggnewscale-free trick: colour mapped via fill? No, points use colour, polygons use fill! Wait: polygons already used colour for border! So use colour for points after? Better: use fixed border or separate colour scale only for Depth! Let's keep polygon border via fill+alpha or colour=NA? Wait: keeping border is nice; we can draw polygon borders with fixed colour per group or use shape=21 with fill=Depth? Even cleaner: draw polygon with fill=water_mass and colour=NA, then draw geom_path for envelope outline or use colour for Depth!)
  # Let's rebuild Panel A layer cleanly so colour is exclusively Depth (m) and fill is Upstream Envelopes!
  p_ts <- ggplot()
  if (ts_season_overlay %in% c("summer", "both")) {
    p_ts <- p_ts +
      geom_rect(
        data = summer_boxes,
        aes(xmin = xmin, xmax = xmax, ymin = ymin, ymax = ymax),
        fill = "#f97316", alpha = 0.06, colour = "#ea580c", linetype = "dashed", linewidth = 0.4,
        inherit.aes = FALSE
      ) +
      geom_text(
        data = summer_boxes,
        aes(
          x = c((xlim_use[1] + 33.90) / 2, 34.435),
          y = c(pmin(ymax[1], ylim_use[2]) - 0.35, 16.35),
          vjust = c(1, 0),
          label = label
        ),
        colour = "#c2410c", size = 2.9, fontface = "italic", lineheight = 0.9,
        inherit.aes = FALSE
      )
  }
  if (ts_season_overlay %in% c("winter", "both")) {
    p_ts <- p_ts +
      geom_rect(
        data = winter_box,
        aes(xmin = xmin, xmax = xmax, ymin = ymin, ymax = ymax),
        fill = "#0284c7", alpha = 0.06, colour = "#0369a1", linetype = "dotted", linewidth = 0.5,
        inherit.aes = FALSE
      ) +
      geom_text(
        data = winter_box,
        aes(x = (xlim_use[1] + 34.15) / 2, y = 19.1, label = label),
        colour = "#0369a1", size = 2.9, fontface = "italic", vjust = 1, lineheight = 0.9,
        inherit.aes = FALSE
      )
  }
  if (!is.null(upstream_env)) {
    poly_ts <- upstream_env$ts_polygons %>%
      mutate(water_mass = factor(water_mass, levels = intersect(names(wm_palette), unique(water_mass))))
    p_ts <- p_ts +
      geom_polygon(
        data = poly_ts,
        aes(x = salinity, y = temperature, fill = water_mass, group = water_mass),
        alpha = 0.16, colour = "grey45", linewidth = 0.3,
        inherit.aes = FALSE
      ) +
      scale_fill_manual(name = "Upstream Envelopes", values = wm_palette, labels = wm_labels)
  }
  if (length(reg_breaks) > 0) {
    p_ts <- p_ts +
      geom_contour(data = iso_grid, aes(x = salinity, y = temperature, z = sigma_theta),
                   breaks = reg_breaks, colour = "grey78", linewidth = 0.32)
  }
  if (length(key_breaks_in) > 0) {
    p_ts <- p_ts +
      geom_contour(data = iso_grid, aes(x = salinity, y = temperature, z = sigma_theta),
                   breaks = key_breaks_in, colour = "grey38", linetype = "longdash", linewidth = 0.6) +
      metR::geom_text_contour(
        data = iso_grid, aes(x = salinity, y = temperature, z = sigma_theta),
        breaks = key_breaks_in, colour = "grey25", size = 3.1, fontface = "bold",
        stroke = 0.15, stroke.colour = "white",
        label.placer = metR::label_placer_fraction(frac = 0.12), skip = 0
      )
  }

  p_ts <- p_ts +
    geom_path(data = df, aes(x = salinity, y = temperature, group = Station_Cast),
              colour = "grey30", linewidth = 0.5, alpha = 0.65) +
    geom_point(data = df, aes(x = salinity, y = temperature, colour = Depth),
               size = 1.8, alpha = 0.9) +
    scale_color_viridis_c(
      option = "viridis", direction = -1, name = "Depth (m)",
      guide = guide_colorbar(reverse = TRUE, barheight = unit(4.5, "cm"))
    )

  if (ts_water_masses == "ne_taiwan_kuroshio") {
    wm_df <- data.frame(
      salinity = c(34.50, 34.77, 34.68, 34.52, 33.88),
      temperature = c(26.6, 19.6, 13.0, 6.2, 22.8),
      name = c("KSW", "KTW\n(Smax)", "WNPCW", "KIW\n(Smin)", "SMW / ECSW")
    ) %>%
      filter(salinity >= xlim_use[1], salinity <= xlim_use[2], temperature >= ylim_use[1], temperature <= ylim_use[2])
    if (nrow(wm_df) > 0) {
      p_ts <- p_ts +
        geom_label(
          data = wm_df, aes(x = salinity, y = temperature, label = name),
          fill = alpha("white", 0.85), colour = "#1e293b",
          size = 2.9, fontface = "bold", linewidth = 0.25,
          label.padding = unit(0.16, "lines"), lineheight = 0.9, inherit.aes = FALSE
        )
    }
  }

  obs_ext <- bind_rows(extrema$smax, extrema$smin)
  if (!is.null(obs_ext) && nrow(obs_ext) > 0) {
    p_ts <- p_ts +
      geom_point(data = obs_ext, aes(x = salinity, y = temperature, shape = kind),
                 size = 3.4, fill = "#ef4444", colour = "black", stroke = 0.8, inherit.aes = FALSE) +
      scale_shape_manual(name = "Observed Extrema", values = c("Observed Smax" = 24, "Observed Smin" = 25)) +
      ggrepel::geom_label_repel(
        data = obs_ext, aes(x = salinity, y = temperature, label = label),
        size = 2.8, fontface = "bold", colour = "#991b1b",
        fill = alpha("white", 0.88), label.size = 0.25,
        box.padding = 0.4, point.padding = 0.25, min.segment.length = 0, seed = 42, inherit.aes = FALSE
      )
  }

  p_ts <- p_ts +
    ggrepel::geom_label_repel(
      data = stn_labels, aes(x = salinity, y = temperature, label = Station_Cast),
      size = 3.1, fontface = "bold", colour = "#0f172a",
      fill = alpha("white", 0.90), label.size = 0.28,
      box.padding = 0.32, point.padding = 0.22, min.segment.length = 0, seed = 123, inherit.aes = FALSE
    ) +
    coord_cartesian(xlim = xlim_use, ylim = ylim_use, expand = FALSE) +
    labs(
      title = "A. T-S Diagram & Multi-Water-Mass Envelopes",
      x = expression(bold("Salinity (psu)")),
      y = expression(bold("Temperature ("*degree*"C)"))
    ) +
    theme_bw(base_size = 12) +
    theme(
      plot.title = element_text(hjust = 0.5, size = 12.5, face = "bold"),
      axis.title = element_text(size = 12, face = "bold"),
      axis.text = element_text(size = 10.5, colour = "black"),
      panel.grid.minor = element_blank(),
      panel.grid.major = element_line(colour = "grey92", linewidth = 0.3),
      legend.title = element_text(size = 9.5, face = "bold"),
      legend.text = element_text(size = 8.8),
      legend.position = if (enable_spiciness_panel) "bottom" else "right",
      legend.box = if (enable_spiciness_panel) "horizontal" else "vertical"
    )
  if (enable_spiciness_panel) {
    p_ts <- p_ts + guides(
      fill = guide_legend(ncol = 1, order = 1),
      shape = guide_legend(ncol = 1, order = 2),
      colour = guide_colorbar(reverse = TRUE, barwidth = unit(3.2, "cm"), barheight = unit(0.45, "cm"), direction = "horizontal", order = 3)
    )
  }

  # ===========================================================================
  # Panel B: Method 2 Isopycnal Spiciness (pi vs. sigma_theta)
  # ===========================================================================
  stn_palette <- c("N1-1" = "#e11d48", "N2-1" = "#f97316", "N3-1" = "#eab308", "N4-1" = "#0ea5e9", "N5-1" = "#1e3a8a")
  extra_stns <- setdiff(sort(unique(df$Station_Cast)), names(stn_palette))
  if (length(extra_stns) > 0) {
    extra_cols <- scales::hue_pal()(length(extra_stns))
    names(extra_cols) <- extra_stns
    stn_palette <- c(stn_palette, extra_cols)
  }

  stn_leg_labels <- setNames(sort(unique(df$Station_Cast)), sort(unique(df$Station_Cast)))
  if (!is.null(env_metrics) && nrow(env_metrics) > 0) {
    for (i in seq_len(nrow(env_metrics))) {
      r <- env_metrics[i, ]
      if (is.finite(r$kuro_dpi)) {
        stn_leg_labels[r$Station_Cast] <- sprintf("%s (dPi=%+.2f, KU=%d%%)", r$Station_Cast, r$kuro_dpi, round(r$kuro_hit))
      } else if (is.finite(r$cdw_hit) || is.finite(r$scsw_hit)) {
        stn_leg_labels[r$Station_Cast] <- sprintf("%s (SCSW=%s%%, CDW=%s%%)",
                                                  r$Station_Cast,
                                                  ifelse(is.finite(r$scsw_hit), round(r$scsw_hit), "-"),
                                                  ifelse(is.finite(r$cdw_hit), round(r$cdw_hit), "-"))
      }
    }
  }

  sp_xlim <- range(df$spice, na.rm = TRUE)
  if (!is.null(upstream_env)) {
    env_sp_rng <- range(upstream_env$sp_polygons$spice, na.rm = TRUE)
    sp_xlim <- c(min(sp_xlim[1], max(env_sp_rng[1], sp_xlim[1] - 1.2)), max(sp_xlim[2], env_sp_rng[2]))
  }
  sp_xlim <- sp_xlim + c(-0.3, 0.3)
  sig_ylim <- c(max(df$sigma_theta, na.rm = TRUE) + 0.3, min(df$sigma_theta, na.rm = TRUE) - 0.3)

  p_sp <- ggplot()
  if (!is.null(upstream_env)) {
    poly_sp <- upstream_env$sp_polygons %>%
      mutate(water_mass = factor(water_mass, levels = intersect(names(wm_palette), unique(water_mass))))
    p_sp <- p_sp +
      geom_polygon(
        data = poly_sp,
        aes(x = spice, y = sigma_theta, fill = water_mass, group = water_mass),
        alpha = 0.16, colour = "grey45", linewidth = 0.3, inherit.aes = FALSE
      ) +
      scale_fill_manual(name = "Upstream Envelopes", values = wm_palette, labels = wm_labels, guide = "none")
  }
  for (kb in key_breaks) {
    if (kb <= sig_ylim[1] && kb >= sig_ylim[2]) {
      p_sp <- p_sp +
        geom_hline(yintercept = kb, colour = "grey45", linetype = "dashed", linewidth = 0.5) +
        annotate("text", x = sp_xlim[1] + 0.08, y = kb - 0.08, label = sprintf("sigma_theta = %.1f", kb),
                 hjust = 0, vjust = 0, size = 2.8, colour = "grey30")
    }
  }
  p_sp <- p_sp +
    geom_path(data = df, aes(x = spice, y = sigma_theta, colour = Station_Cast, group = Station_Cast),
              linewidth = 1.0, alpha = 0.9) +
    geom_point(data = stn_labels, aes(x = spice, y = sigma_theta, colour = Station_Cast),
               size = 2.4, shape = 16) +
    scale_colour_manual(name = "Stations (Subsurf dPi & Kuroshio Hit)", values = stn_palette, labels = stn_leg_labels) +
    scale_y_reverse() +
    coord_cartesian(xlim = sp_xlim, ylim = sig_ylim, expand = FALSE) +
    labs(
      title = expression(bold("B. Isopycnal Spiciness ("*pi*") vs. "*sigma[theta])),
      x = expression(bold("Isopycnal Spiciness "*pi*" (kg/m"^3*", Flament 2002)")),
      y = expression(bold("Potential Density Anomaly "*sigma[theta]*" (kg/m"^3*")"))
    ) +
    theme_bw(base_size = 12) +
    theme(
      plot.title = element_text(hjust = 0.5, size = 12.5, face = "bold"),
      axis.title = element_text(size = 12, face = "bold"),
      axis.text = element_text(size = 10.5, colour = "black"),
      panel.grid.minor = element_blank(),
      panel.grid.major = element_line(colour = "grey92", linewidth = 0.3),
      legend.title = element_text(size = 9.5, face = "bold"),
      legend.text = element_text(size = 8.6),
      legend.position = "bottom"
    ) +
    guides(colour = guide_legend(ncol = 1))

  # Title, subtitle, and multi-water-mass caption
  plot_title <- if (!is.null(cfg$plot_title) && nzchar(trimws(cfg$plot_title))) {
    paste0(trimws(cfg$plot_title), " — T-S & Spiciness")
  } else {
    "Temperature-Salinity (T-S) & Isopycnal Spiciness Diagram"
  }

  cfg_blob <- paste(c(cfg$ctd_dir, cfg$cr_table_csv, cfg$plot_title, config_path), collapse = " ")
  is_odb_clim <- grepl("odb_ctd15moa|ctd15moa", cfg_blob, ignore.case = TRUE)
  is_odb_summer <- is_odb_clim && (ts_season_overlay == "summer" || grepl("summer", cfg_blob, ignore.case = TRUE))
  clim_label <- if (is_odb_summer) {
    "Data: Summer Climatology (ODB ctd15moa, time_period=15, Jun-Aug)"
  } else if (is_odb_clim) {
    "Data: ODB ctd15moa climatology"
  } else {
    ""
  }
  subtitle_txt <- paste0(
    sprintf("%d casts | Depth: %d-%d m", n_distinct(df$Station_Cast), round(min(df$Depth)), round(max(df$Depth))),
    if (nzchar(clim_label)) paste0("  |  ", clim_label) else "",
    if (ts_season_overlay != "none") sprintf("  |  Seasonal overlay: %s", ts_season_overlay) else ""
  )

  caption_txt <- "Dashed contours: sigma-theta = 23.0, 24.6, 26.6 kg/m^3 (p_ref = 0 dbar). Non-exclusive envelope hits reflect multi-stage shelf-break mixing (Hsu et al. 2021)."
  if (!is.null(env_metrics) && nrow(env_metrics) > 0) {
    metric_lines <- vapply(seq_len(nrow(env_metrics)), function(i) {
      r <- env_metrics[i, ]
      parts <- c()
      if (is.finite(r$kuro_hit)) parts <- c(parts, sprintf("KU=%d%% (dS=%+.2f, dPi=%+.2f)", round(r$kuro_hit), r$kuro_ds, r$kuro_dpi))
      if (is.finite(r$scsw_hit)) parts <- c(parts, sprintf("SCSW=%d%%", round(r$scsw_hit)))
      if (is.finite(r$cdw_hit)) parts <- c(parts, sprintf("CDW=%d%%", round(r$cdw_hit)))
      sprintf("%s [%s]", r$Station_Cast, paste(parts, collapse = ", "))
    }, character(1))
    msg_summary <- paste("Upstream Env. Hit Summary ->", paste(metric_lines, collapse = " | "))
    message("[T-S] ", msg_summary)
    mid_idx <- ceiling(length(metric_lines) / 2)
    line1 <- paste(metric_lines[seq_len(mid_idx)], collapse = "  |  ")
    line2 <- if (length(metric_lines) > mid_idx) paste(metric_lines[(mid_idx + 1):length(metric_lines)], collapse = "  |  ") else ""
    caption_txt <- paste0(
      "Upstream Envelope Hits (KU & SCSW: Depth>=50m/sig>=23; CDW: full profile):\n",
      line1,
      if (nzchar(line2)) paste0("\n", line2) else "",
      "\n", caption_txt
    )
  }

  out_file <- file.path(out_dir, "ts_diagram.png")
  if (enable_spiciness_panel) {
    combined <- patchwork::wrap_plots(p_ts, p_sp, ncol = 2, widths = c(1.12, 1.0)) +
      patchwork::plot_annotation(
        title = plot_title,
        subtitle = subtitle_txt,
        caption = caption_txt,
        theme = theme(
          plot.title = element_text(hjust = 0.5, size = 15, face = "bold"),
          plot.subtitle = element_text(hjust = 0.5, size = 10, colour = "grey30"),
          plot.caption = element_text(hjust = 0.5, size = 8.5, colour = "grey35", lineheight = 1.15)
        )
      )
    ggsave(filename = out_file, plot = combined, width = 16, height = 8.6, dpi = 220)
  } else {
    p_single <- p_ts +
      labs(title = plot_title, subtitle = subtitle_txt, caption = caption_txt) +
      theme(
        plot.title = element_text(hjust = 0.5, size = 15, face = "bold"),
        plot.subtitle = element_text(hjust = 0.5, size = 10, colour = "grey30"),
        plot.caption = element_text(hjust = 0.5, size = 8.5, colour = "grey35", lineheight = 1.15)
      )
    ggsave(filename = out_file, plot = p_single, width = 11, height = 8, dpi = 300)
  }
  message("[T-S] 已輸出 T-S 圖: ", out_file)
  invisible(out_file)
}

args <- commandArgs(trailingOnly = TRUE)
if ("--config" %in% args) {
  idx <- which(args == "--config")
  run_plot_ts_diagram(args[idx + 1])
} else {
  cat("Usage:\n  Rscript plot_ts_diagram.R --config <job_config.json>\n")
}
