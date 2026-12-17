# plot_ctd_section.R
# 全海域通用 CTD 標準斷面圖繪製腳本
# 支援：
# - 空間變化斷面 (橫軸：經度 Longitude °E、緯度 Latitude °N、或沿航線累積距離 Distance km)
# - 時間變化剖面 (橫軸：施放時間 Time / Cast)
# - 預設讀取 Julia DIVAnd 變分內插與 CPME 誤差遮罩矩陣 (若未預計算則自動呼叫 ensure_julia_divand.R 與 run_divand_section.jl)
# - 動態適應任意海域之色階範圍與等值線間距 (亦支援使用者於 job_config.json 自訂覆寫)
# - 自動結合 GEBCO 地形檔 (.tif) 或 CR Table 實測水深繪製海床遮罩

suppressPackageStartupMessages({
  library(tidyverse)
  library(terra)
  library(metR)
  library(ggrepel)
  library(patchwork)
  library(scales)
  library(jsonlite)
})

ODV_colours <- c("#feb483", "#d31f2a", "#ffc000", "#27ab19", "#0db5e6", "#7139fe", "#d16cfa")

default_labels <- list(
  temperature = list(
    title = expression(bold("Temperature ("*degree*"C)")),
    legend = expression(atop(bold("Temperature"), "( "*degree*"C )")),
    clamp_zero = FALSE
  ),
  salinity = list(
    title = expression(bold("Salinity (psu)")),
    legend = expression(atop(bold("Salinity"), "( psu )")),
    clamp_zero = FALSE
  ),
  fluorescence = list(
    title = expression(bold("Fluorescence (mg/m"^3*")")),
    legend = expression(atop(bold("Fluorescence"), "( mg/m"^3*" )")),
    clamp_zero = TRUE
  ),
  oxygen = list(
    title = expression(bold("Dissolved oxygen (mg/L)")),
    legend = expression(atop(bold("Dissolved oxygen"), "( mg/L )")),
    clamp_zero = TRUE
  ),
  par = list(
    title = expression(bold("PAR ("*mu*"E/m"^2*"/s)")),
    legend = expression(atop(bold("PAR"), "("*mu*"E/m"^2*"/s)")),
    clamp_zero = TRUE
  ),
  beamTransmission = list(
    title = expression(bold("Beam Transmission (%)")),
    legend = expression(atop(bold("Beam Transmission"), "( % )")),
    clamp_zero = TRUE
  ),
  sigmaTheta = list(
    title = expression(bold(sigma[theta]*" (kg/m"^3*")")),
    legend = expression(atop(bold(sigma[theta]), "( kg/m"^3*" )")),
    clamp_zero = FALSE
  )
)

haversine_km <- function(lon1, lat1, lon2, lat2) {
  R <- 6371.0
  to_rad <- pi / 180.0
  dlon <- (lon2 - lon1) * to_rad
  dlat <- (lat2 - lat1) * to_rad
  a <- sin(dlat / 2)^2 + cos(lat1 * to_rad) * cos(lat2 * to_rad) * sin(dlon / 2)^2
  c <- 2 * atan2(sqrt(a), sqrt(pmax(0, 1 - a)))
  R * c
}

build_bottom_polygon <- function(station_meta, x_axis_type, section_mode, max_plot_depth, bathy_tif = NULL, spar = 0.5) {
  station_meta <- station_meta[order(station_meta$X_Coord), , drop = FALSE]

  if (section_mode == "spatial" && !is.null(bathy_tif) && file.exists(bathy_tif) && nrow(station_meta) >= 2 && requireNamespace("terra", quietly = TRUE)) {
    tryCatch({
      bathy <- terra::rast(bathy_tif)
      coords_mat <- as.matrix(station_meta[, c("Longitude", "Latitude")])
      route_line <- terra::vect(coords_mat, type = "lines", crs = "EPSG:4326")
      route_pts <- terra::spatSample(route_line, size = 500, method = "regular")
      z <- terra::extract(bathy, route_pts)
      pts_xy <- terra::crds(route_pts)
      depth_vec <- abs(as.numeric(z[, 2]))

      if (all(!is.na(depth_vec))) {
        if (x_axis_type == "lat") {
          x_vec <- pts_xy[, 2]
        } else if (x_axis_type == "dist") {
          x_origin <- station_meta$X_Coord[1]
          d0 <- haversine_km(coords_mat[1, 1], coords_mat[1, 2], pts_xy[1, 1], pts_xy[1, 2])
          if (nrow(pts_xy) > 1L) {
            seg_km <- haversine_km(
              pts_xy[-nrow(pts_xy), 1], pts_xy[-nrow(pts_xy), 2],
              pts_xy[-1L, 1], pts_xy[-1L, 2]
            )
            x_vec <- x_origin + d0 + c(0, cumsum(seg_km))
          } else {
            x_vec <- x_origin + d0
          }
        } else {
          x_vec <- pts_xy[, 1]
        }
        ord <- order(x_vec)
        x_vec <- x_vec[ord]
        depth_vec <- depth_vec[ord]

        st_x <- station_meta$X_Coord
        st_cr_depth <- station_meta$Bottom_Depth
        gebco_min <- min(depth_vec)
        gebco_max <- max(depth_vec)

        if (length(unique(x_vec)) >= 4L) {
          smooth_fit <- smooth.spline(x_vec, depth_vec, spar = spar)
          d_pred <- pmin(pmax(predict(smooth_fit, x_vec)$y, gebco_min), gebco_max)
          st_gebco_pred <- pmin(pmax(predict(smooth_fit, st_x)$y, gebco_min), gebco_max)
        } else {
          gebco_fn <- approxfun(x_vec, depth_vec, rule = 2, ties = mean)
          d_pred <- gebco_fn(x_vec)
          st_gebco_pred <- gebco_fn(st_x)
        }

        st_offset <- st_cr_depth - st_gebco_pred
        # Linear station-offset interpolation prevents cubic ringing on steep shelf edges.
        offset_vec <- if (length(unique(st_x)) >= 2L) {
          approxfun(st_x, st_offset, rule = 2, ties = mean)(x_vec)
        } else {
          rep(mean(st_offset), length(x_vec))
        }

        obs_min <- max(min(c(depth_vec, st_cr_depth), na.rm = TRUE), 0)
        obs_max <- max(c(depth_vec, st_cr_depth), na.rm = TRUE)
        d_calibrated <- pmin(pmax(d_pred + offset_vec, obs_min), obs_max)

        message("[Bathymetry] 使用 GEBCO 地形檔 (經 CR Table 實測水深校準): ", basename(bathy_tif))
        return(data.frame(
          X_Coord = x_vec,
          depth_smooth = d_calibrated,
          ymin = max_plot_depth
        ))
      }
    }, error = function(e) {
      message("[Bathymetry] GEBCO 地形檔讀取或範圍不符，改用 CR Table 測站實測水深連線。")
    })
  }

  x_seq <- seq(min(station_meta$X_Coord), max(station_meta$X_Coord), length.out = 300)
  obs_min <- max(min(station_meta$Bottom_Depth, na.rm = TRUE), 0)
  obs_max <- max(station_meta$Bottom_Depth, na.rm = TRUE)
  if (length(unique(station_meta$X_Coord)) < 2L) {
    d_smooth <- rep(obs_max, length(x_seq))
  } else {
    d_lin <- approxfun(station_meta$X_Coord, station_meta$Bottom_Depth, rule = 2, ties = mean)(x_seq)
    if (nrow(station_meta) >= 4L && length(unique(station_meta$X_Coord)) >= 4L) {
      s_fit <- smooth.spline(station_meta$X_Coord, station_meta$Bottom_Depth, spar = 0.4)
      d_raw <- predict(s_fit, x_seq)$y
      # Fall back to linear interpolation when smooth.spline overshoots observed depths on steep slopes.
      d_smooth <- if (any(d_raw < obs_min) || any(d_raw > obs_max)) d_lin else d_raw
    } else {
      d_smooth <- d_lin
    }
  }
  data.frame(X_Coord = x_seq, depth_smooth = pmin(pmax(d_smooth, obs_min), obs_max), ymin = max_plot_depth)
}

compute_par_1percent_curve <- function(profiles_csv, station_meta, max_plot_depth) {
  if (!file.exists(profiles_csv)) return(NULL)
  prof <- read.csv(profiles_csv, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM")
  names(prof) <- sub("^\\ufeff", "", names(prof))
  if (!all(c("Station_Cast", "Depth", "par") %in% names(prof))) return(NULL)

  rows <- list()
  st_ord <- station_meta %>% arrange(X_Coord)
  for (i in seq_len(nrow(st_ord))) {
    cid <- st_ord$Station_Cast[i]
    xval <- st_ord$X_Coord[i]
    sub_df <- prof %>%
      filter(Station_Cast == cid, is.finite(Depth), is.finite(par)) %>%
      arrange(Depth)
    if (nrow(sub_df) < 2) next
    z <- as.numeric(sub_df$Depth)
    pp <- as.numeric(sub_df$par)
    if (!is.finite(pp[1]) || pp[1] <= 0) next
    threshold <- 0.01 * pp[1]
    cross_idx <- which(pp[-length(pp)] > threshold & pp[-1] <= threshold)
    if (length(cross_idx) == 0) next
    j <- cross_idx[1]
    z_cross <- z[j] + (z[j + 1] - z[j]) * (threshold - pp[j]) / (pp[j + 1] - pp[j])
    if (is.finite(z_cross)) {
      rows[[length(rows) + 1]] <- data.frame(
        Station_Cast = cid,
        X_Coord = xval,
        Depth_1pct = z_cross,
        stringsAsFactors = FALSE
      )
    }
  }
  if (length(rows) == 0) return(NULL)
  out_df <- bind_rows(rows) %>% arrange(X_Coord)
  summary_txt <- paste(sprintf("%s=%.1fm", out_df$Station_Cast, out_df$Depth_1pct), collapse = ", ")
  message(sprintf("[Plot] 1%% PAR euphotic depth (%d/%d stations): %s", nrow(out_df), nrow(st_ord), summary_txt))
  out_df %>% filter(Depth_1pct <= max_plot_depth)
}

compute_station_depth_envelope <- function(profiles_csv, station_meta, xgrid) {
  st_ord <- station_meta %>% arrange(X_Coord)
  st_max_depth <- if ("Max_Cast_Depth" %in% names(st_ord)) {
    as.numeric(st_ord$Max_Cast_Depth)
  } else {
    rep(NA_real_, nrow(st_ord))
  }

  if (!is.null(profiles_csv) && nzchar(profiles_csv) && file.exists(profiles_csv) && "Station_Cast" %in% names(st_ord)) {
    prof <- read.csv(profiles_csv, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM")
    names(prof) <- sub("^\\ufeff", "", names(prof))
    if (all(c("Station_Cast", "Depth") %in% names(prof))) {
      prof_max <- prof %>%
        filter(is.finite(Depth)) %>%
        group_by(Station_Cast) %>%
        summarise(obs_max_depth = max(as.numeric(Depth), na.rm = TRUE), .groups = "drop")
      matched <- prof_max$obs_max_depth[match(st_ord$Station_Cast, prof_max$Station_Cast)]
      has_obs <- is.finite(matched)
      st_max_depth[has_obs] <- matched[has_obs]
    }
  }

  valid <- is.finite(st_ord$X_Coord) & is.finite(st_max_depth)
  st_x <- as.numeric(st_ord$X_Coord[valid])
  st_d <- as.numeric(st_max_depth[valid])
  if (length(st_x) == 0L) return(NULL)
  if (length(unique(st_x)) < 2L) return(rep(max(st_d), length(xgrid)))
  approx(st_x, st_d, xout = xgrid, rule = 2, ties = max)$y
}

compute_default_depth_tick_by <- function(max_plot_depth) {
  if (!is.finite(max_plot_depth) || max_plot_depth <= 0) return(25)
  if (max_plot_depth < 50) {
    if (max_plot_depth <= 25) return(5)
    return(10)
  }
  if (max_plot_depth <= 200) return(25)
  if (max_plot_depth <= 500) return(50)
  raw <- max_plot_depth / 6
  mag <- 10^floor(log10(raw))
  norm <- raw / mag
  if (norm <= 1.5) return(1 * mag)
  if (norm <= 3.5) return(2 * mag)
  if (norm <= 7.5) return(5 * mag)
  10 * mag
}

resolve_plot_options <- function(cfg, section_mode, max_plot_depth) {
  station_envelope_mask <- isTRUE(cfg$station_envelope_mask)

  default_tick_by <- compute_default_depth_tick_by(max_plot_depth)
  depth_tick_by <- if (!is.null(cfg$depth_tick_by) && !is.na(cfg$depth_tick_by)) {
    val <- suppressWarnings(as.numeric(cfg$depth_tick_by))
    if (is.finite(val) && val > 0) val else default_tick_by
  } else {
    default_tick_by
  }

  station_label_color <- if (!is.null(cfg$station_label_color) && nzchar(trimws(as.character(cfg$station_label_color)))) {
    trimws(as.character(cfg$station_label_color))
  } else {
    "#b91c1c"
  }

  x_decimals <- if (!is.null(cfg$x_decimals) && !is.na(cfg$x_decimals)) {
    val <- suppressWarnings(as.integer(cfg$x_decimals))
    if (!is.na(val) && val >= 0L) val else NULL
  } else {
    NULL
  }

  list(
    station_envelope_mask = station_envelope_mask,
    depth_tick_by = depth_tick_by,
    depth_breaks = seq(0, max_plot_depth, by = depth_tick_by),
    station_label_color = station_label_color,
    x_decimals = x_decimals
  )
}

run_plot_section <- function(config_path) {
  cfg <- fromJSON(config_path, simplifyVector = TRUE)
  out_dir <- cfg$output_dir
  selected_params <- cfg$selected_params
  section_mode <- ifelse(is.null(cfg$section_mode), "spatial", cfg$section_mode)
  x_axis_type <- ifelse(is.null(cfg$x_axis_type), "lon", cfg$x_axis_type)
  cpme_limit <- if (!is.null(cfg$cpme_limit)) as.numeric(cfg$cpme_limit) else if (!is.null(cfg$cpme_threshold)) as.numeric(cfg$cpme_threshold) else 0.35
  bathy_tif <- if (!is.null(cfg$bathy_tif)) cfg$bathy_tif else cfg$gebco_tif
  bathy_spar <- if (!is.null(cfg$bathy_spar)) as.numeric(cfg$bathy_spar) else 0.5
  show_legend <- if (!is.null(cfg$show_legend)) isTRUE(cfg$show_legend) else TRUE
  show_par_1percent <- if (!is.null(cfg$show_par_1percent)) isTRUE(cfg$show_par_1percent) else TRUE
  plot_title <- if (!is.null(cfg$plot_title) && nzchar(trimws(as.character(cfg$plot_title)))) trimws(as.character(cfg$plot_title)) else NULL

  station_meta <- read.csv(file.path(out_dir, "station_summary.csv"), stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM")
  names(station_meta) <- sub("^\\ufeff", "", names(station_meta))
  param_ranges <- fromJSON(file.path(out_dir, "param_ranges.json"), simplifyVector = TRUE)

  # 檢查 DIVAnd 內插矩陣是否已存在，若無則自動呼叫 Julia 執行
  expected_diva <- file.path(out_dir, paste0("diva_int_", selected_params, ".csv"))
  if (!all(file.exists(expected_diva))) {
    file_arg <- grep("^--file=", commandArgs(trailingOnly = FALSE), value = TRUE)
    script_dir <- if (length(file_arg) > 0) dirname(sub("^--file=", "", file_arg[1])) else ""
    if (!nzchar(script_dir) || !file.exists(file.path(script_dir, "ensure_julia_divand.R"))) {
      candidates <- c(file.path(getwd(), "scripts"), getwd())
      hit <- candidates[file.exists(file.path(candidates, "ensure_julia_divand.R"))]
      if (length(hit) == 0) {
        stop("Cannot locate scripts directory containing ensure_julia_divand.R; run via Rscript.")
      }
      script_dir <- hit[1]
    }
    source(file.path(script_dir, "ensure_julia_divand.R"))
    julia_bin <- ensure_julia_and_divand()
    jl_script <- file.path(script_dir, "run_divand_section.jl")
    cmd <- paste(shQuote(julia_bin), shQuote(jl_script), shQuote(normalizePath(out_dir, winslash = "/")))
    system(cmd)
  }

  xgrid <- as.numeric(read.csv(file.path(out_dir, "diva_xgrid.csv"), header = FALSE)$V1)
  ygrid <- as.numeric(read.csv(file.path(out_dir, "diva_ygrid.csv"), header = FALSE)$V1)
  nx <- length(xgrid)
  ny <- length(ygrid)
  max_plot_depth <- max(ygrid, na.rm = TRUE)
  plot_opts <- resolve_plot_options(cfg, section_mode, max_plot_depth)

  envelope_y <- NULL
  if (isTRUE(plot_opts$station_envelope_mask)) {
    envelope_y <- compute_station_depth_envelope(
      file.path(out_dir, "ctd_1m_profiles.csv"),
      station_meta,
      xgrid
    )
    if (!is.null(envelope_y)) {
      message(sprintf(
        "[Plot] Station depth envelope mask enabled (range: %.1f-%.1f m)",
        min(envelope_y, na.rm = TRUE),
        max(envelope_y, na.rm = TRUE)
      ))
    }
  }

  x_labels_fn <- if (!is.null(plot_opts$x_decimals)) {
    scales::label_number(accuracy = 10^(-plot_opts$x_decimals), big.mark = "")
  } else {
    ggplot2::waiver()
  }

  bottom_path <- build_bottom_polygon(station_meta, x_axis_type, section_mode, max_plot_depth, bathy_tif, bathy_spar)
  get_bottom_topo <- approxfun(bottom_path$X_Coord, bottom_path$depth_smooth, rule = 2)

  # 確保海床多邊形完整覆蓋整個繪圖 X 軸範圍 (含 xgrid 邊緣)
  bottom_plot_df <- data.frame(
    X_Coord = xgrid,
    depth_smooth = get_bottom_topo(xgrid),
    ymin = max_plot_depth
  )

  x_label <- switch(
    x_axis_type,
    "lon" = expression(bold("Longitude ("*degree*"E)")),
    "lat" = expression(bold("Latitude ("*degree*"N)")),
    "dist" = "Distance along transect (km)",
    "time" = "Elapsed Time (hours)",
    expression(bold("Longitude ("*degree*"E)"))
  )

  bottle_pts <- NULL
  if (!is.null(cfg$bottle_points_csv) && nzchar(trimws(as.character(cfg$bottle_points_csv)))) {
    bp_path <- as.character(cfg$bottle_points_csv)
    if (!file.exists(bp_path)) {
      stop("bottle_points_csv file not found: ", bp_path)
    }
    bottle_pts <- read.csv(bp_path, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM")
    names(bottle_pts) <- sub("^\\ufeff", "", names(bottle_pts))
    missing_bp_cols <- setdiff(c("X_Coord", "Depth"), names(bottle_pts))
    if (length(missing_bp_cols) > 0) {
      stop(sprintf(
        "bottle_points_csv missing required column(s): %s (found: %s)",
        paste(missing_bp_cols, collapse = ", "),
        paste(names(bottle_pts), collapse = ", ")
      ))
    }
    bottle_pts$X_Coord <- as.numeric(bottle_pts$X_Coord)
    bottle_pts$Depth <- as.numeric(bottle_pts$Depth)
    bottle_pts_plotted <- bottle_pts %>% filter(is.finite(X_Coord), is.finite(Depth), Depth <= max_plot_depth)
    message(sprintf(
      "[Plot] Loaded bottle points from %s: %d total, %d plotted (Depth <= %.1f m)",
      basename(bp_path), nrow(bottle_pts), nrow(bottle_pts_plotted), max_plot_depth
    ))
    bottle_pts <- bottle_pts_plotted
  }

  par_1pct_df <- NULL
  if (show_par_1percent && any(tolower(selected_params) == "par")) {
    par_1pct_df <- compute_par_1percent_curve(
      file.path(out_dir, "ctd_1m_profiles.csv"),
      station_meta,
      max_plot_depth
    )
  }

  all_plots <- list()
  top_margin_y <- -0.13 * max_plot_depth

  for (p_name in selected_params) {
    int_path <- file.path(out_dir, paste0("diva_int_", p_name, ".csv"))
    err_path <- file.path(out_dir, paste0("diva_err_", p_name, ".csv"))
    if (!file.exists(int_path)) next

    int_mat <- as.matrix(read.csv(int_path, header = FALSE))
    err_mat <- as.matrix(read.csv(err_path, header = FALSE))

    lbl_cfg <- if (p_name %in% names(default_labels)) {
      default_labels[[p_name]]
    } else {
      list(title = p_name, legend = p_name, clamp_zero = FALSE)
    }

    if (isTRUE(lbl_cfg$clamp_zero)) {
      int_mat[int_mat < 0] <- 0
    }

    # CPME 預報誤差遮罩
    int_mat[err_mat > cpme_limit] <- NA

    # 取得參數 bm = c(max, min, major_bin, minor_bin) (優先使用使用者自訂，否則使用實測動態計算值)
    bm_val <- if (!is.null(cfg$custom_bm) && !is.null(cfg$custom_bm[[p_name]])) {
      as.numeric(cfg$custom_bm[[p_name]])
    } else {
      as.numeric(param_ranges[[p_name]]$recommended_bm)
    }

    # #5 物理邊界保護
    if (grepl("transmission|cstar", tolower(p_name))) {
      bm_val[1] <- min(bm_val[1], 100.0)
    }
    if (isTRUE(lbl_cfg$clamp_zero) || grepl("par|fluo|oxy", tolower(p_name))) {
      bm_val[2] <- max(bm_val[2], 0.0)
    }

    grid_df <- expand.grid(x_idx = seq_len(nx), y_idx = seq_len(ny))
    grid_df$X_Coord <- xgrid[grid_df$x_idx]
    grid_df$depth <- ygrid[grid_df$y_idx]
    grid_df$value <- as.vector(int_mat)

    # 海床地形遮罩 (僅遮蔽真實海床岩石以下區域；海床上方未觀測水層由站位觀測深度包絡線與 CPME 控制)
    grid_df$value[grid_df$depth > get_bottom_topo(grid_df$X_Coord)] <- NA
    if (!is.null(envelope_y)) {
      grid_df$value[grid_df$depth > (envelope_y[grid_df$x_idx] + 1.0)] <- NA
    }

    # 限制極端值於色階範圍內
    grid_df$value <- pmin(pmax(grid_df$value, bm_val[2]), bm_val[1])

    p <- ggplot(grid_df, aes(x = X_Coord, y = depth)) +
      geom_raster(aes(fill = value), interpolate = TRUE) +
      scale_fill_gradientn(
        colours = rev(ODV_colours),
        na.value = "transparent",
        limits = c(bm_val[2], bm_val[1]),
        name = lbl_cfg$legend
      ) +
      geom_contour(aes(z = value), binwidth = bm_val[4], colour = "grey20", alpha = 0.3, linewidth = 0.2) +
      geom_contour(aes(z = value), binwidth = bm_val[3], colour = "black", alpha = 0.4, linewidth = 0.5) +
      metR::geom_text_contour(
        data = grid_df %>% filter(depth >= 5),
        aes(z = value),
        binwidth = bm_val[3], size = 5.2, colour = "black",
        stroke = 0.1, check_overlap = TRUE, min.size = 5
      ) +
      # 海床真實地形填色 (維持經典純灰色，無黑框)
      geom_ribbon(
        data = bottom_plot_df,
        aes(x = X_Coord, ymin = max_plot_depth, ymax = pmin(depth_smooth, max_plot_depth)),
        fill = "grey50", inherit.aes = FALSE
      ) +
      # 測站實際下放觀測軌跡線 (#2 優化：ODV 經典風格，自海表直達各站 Max_Cast_Depth 之細虛線與底端標記)
      geom_segment(
        data = station_meta,
        aes(x = X_Coord, xend = X_Coord, y = 0, yend = pmin(Max_Cast_Depth, max_plot_depth)),
        colour = "grey25", linetype = "dotted", linewidth = 0.5, inherit.aes = FALSE
      ) +
      geom_point(
        data = station_meta,
        aes(x = X_Coord, y = pmin(Max_Cast_Depth, max_plot_depth)),
        shape = 25, fill = "black", colour = "black", size = 1.8, inherit.aes = FALSE
      ) +
      # 頂部測站或時間 Cast 標籤 (#1 優化：整齊排列於海面上方白色邊界，並以引線對齊各站水面)
      geom_segment(
        data = station_meta,
        aes(x = X_Coord, xend = X_Coord, y = 0, yend = top_margin_y * 0.35),
        colour = "grey35", linewidth = 0.4, inherit.aes = FALSE
      ) +
      geom_label(
        data = station_meta,
        aes(x = X_Coord, y = top_margin_y * 0.65, label = Label),
        size = 5.0, fontface = "bold", fill = "white", colour = plot_opts$station_label_color, alpha = 0.95,
        label.padding = unit(0.2, "lines"), inherit.aes = FALSE
      ) +
      labs(y = "Depth (m)", x = x_label, fill = lbl_cfg$legend, title = lbl_cfg$title) +
      scale_x_continuous(limits = range(xgrid), labels = x_labels_fn, expand = expansion(mult = c(0, 0))) +
      scale_y_reverse(limits = c(max_plot_depth, top_margin_y), breaks = plot_opts$depth_breaks, expand = expansion(mult = c(0, 0))) +
      theme_classic() +
      theme(
        plot.title = element_text(hjust = 0.5, size = 20, face = "bold"),
        text = element_text(family = "sans"),
        axis.text = element_text(size = 15, color = "black"),
        axis.title = element_text(size = 18, face = "bold"),
        legend.text = element_text(size = 13),
        legend.title = element_text(size = 14, hjust = 0.5),
        legend.key.height = unit(1.0, "cm")
      )

    if (tolower(p_name) == "par" && !is.null(par_1pct_df) && nrow(par_1pct_df) >= 2) {
      p <- p + geom_line(
        data = par_1pct_df,
        aes(x = X_Coord, y = Depth_1pct),
        colour = "black", linetype = "dashed", linewidth = 0.9, inherit.aes = FALSE
      )
    }

    if (!is.null(bottle_pts) && nrow(bottle_pts) > 0) {
      p <- p + geom_point(
        data = bottle_pts,
        aes(x = X_Coord, y = Depth),
        fill = "white", color = "black", shape = 23, size = 5, inherit.aes = FALSE
      )
    }

    single_file <- file.path(out_dir, paste0("section_", p_name, ".png"))
    ggsave(filename = single_file, plot = p, width = 14, height = 7, dpi = 300)
    message("[Plot] 已輸出單張斷面圖: ", single_file)
    all_plots[[p_name]] <- p
  }

  if (length(all_plots) > 1) {
    ncol_grid <- if (!is.null(cfg$combined_ncol) && !is.na(cfg$combined_ncol)) {
      max(1L, as.integer(cfg$combined_ncol))
    } else {
      min(3L, length(all_plots))
    }
    nrow_grid <- ceiling(length(all_plots) / ncol_grid)
    combined_plot <- wrap_plots(all_plots, ncol = ncol_grid)
    if (!is.null(plot_title)) {
      combined_plot <- combined_plot + plot_annotation(
        title = plot_title,
        theme = theme(plot.title = element_text(size = 22, face = "bold", hjust = 0.5))
      )
    }
    combined_file <- file.path(out_dir, "section_ALL_combined.png")
    ggsave(
      filename = combined_file,
      plot = combined_plot,
      width = 10 * ncol_grid,
      height = 6.5 * nrow_grid,
      dpi = 300
    )
    message("[Plot] 已輸出合併斷面大圖: ", combined_file)
  }
}

args <- commandArgs(trailingOnly = TRUE)
if ("--config" %in% args) {
  idx <- which(args == "--config")
  run_plot_section(args[idx + 1])
} else {
  cat("Usage:\n  Rscript plot_ctd_section.R --config <job_config.json>\n")
}
