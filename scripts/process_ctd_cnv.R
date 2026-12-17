# process_ctd_cnv.R
# 負責：
# 1. (--inspect 模式) 掃描資料夾中的 .cnv / .hex / .XMLCON 檔案，列出所有可用感測器參數與 Sea-Bird CLI 安裝狀態，供轉檔前詢問使用者。
# 2. (--config 模式) 檢查是否已有 .cnv，若無則依據 .XMLCON 感測器配置產生 DatCnv.psa 並呼叫 Sea-Bird CLI (DatCnvW.exe) 轉檔；
#    接著讀取選定之 Cast 與指定參數（不做額外衍生計算），結合 CR Table Metadata，
#    擷取下放段並對齊 1m 水深，產生 DIVAnd 所需之網格、遮罩與觀測資料檔。

suppressPackageStartupMessages({
  library(oce)
  library(tidyverse)
  library(jsonlite)
})

haversine_km <- function(lon1, lat1, lon2, lat2) {
  R <- 6371.0
  to_rad <- pi / 180.0
  dlon <- (lon2 - lon1) * to_rad
  dlat <- (lat2 - lat1) * to_rad
  a <- sin(dlat / 2)^2 + cos(lat1 * to_rad) * cos(lat2 * to_rad) * sin(dlon / 2)^2
  c <- 2 * atan2(sqrt(a), sqrt(pmax(0, 1 - a)))
  R * c
}

# 沿斷面提取海床地形 (優先 GEBCO 並以 CR Table 實測深度校準，無地形檔則依 CR Table 水深內插)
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

        return(data.frame(
          X_Coord = x_vec,
          depth_smooth = d_calibrated,
          ymin = max_plot_depth
        ))
      }
    }, error = function(e) {
      # 忽略錯誤，回退至 CR Table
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

# 尋找系統中的 Sea-Bird DatCnvW.exe
find_datcnv_exe <- function(sbe_cli_dir = NULL) {
  env_dir <- Sys.getenv("SEABIRD_DIR", unset = "")
  candidates <- c(
    if (!is.null(sbe_cli_dir) && nzchar(sbe_cli_dir)) file.path(sbe_cli_dir, "DatCnvW.exe") else character(0),
    if (nzchar(env_dir)) file.path(env_dir, "DatCnvW.exe") else character(0),
    "C:/Program Files (x86)/Sea-Bird/SBEDataProcessing-Win32/DatCnvW.exe",
    "C:/Program Files/Sea-Bird/SBEDataProcessing-Win32/DatCnvW.exe"
  )
  found <- candidates[file.exists(candidates)]
  if (length(found) > 0) normalizePath(found[1], winslash = "/") else NA_character_
}

# 從 .XMLCON 解析掛載的感測器清單與對應 oce / SBE 參數名稱
parse_xmlcon_sensors <- function(xmlcon_path) {
  txt <- paste(readLines(xmlcon_path, warn = FALSE, encoding = "UTF-8"), collapse = "\n")
  sensors <- list()
  add_s <- function(oce_name, sbe_code, desc, calc_id, unit_id, extra_xml = "") {
    sensors[[length(sensors) + 1]] <<- list(
      oce_name = oce_name,
      sbe_code = sbe_code,
      description = desc,
      calc_id = calc_id,
      unit_id = unit_id,
      extra_xml = extra_xml
    )
  }

  if (grepl("<PressureSensor", txt)) {
    add_s("pressure", "prDM", "Pressure, Digiquartz [db]", 65L, 3L)
    add_s("depth", "depSM", "Depth [salt water, m]", 17L, 31L, "<Latitude value=\"25.000000\" />")
  }
  if (grepl("<TemperatureSensor", txt)) {
    add_s("temperature", "t090C", "Temperature [ITS-90, deg C]", 81L, 6L)
  }
  if (grepl("<ConductivitySensor", txt)) {
    add_s("salinity", "sal00", "Salinity, Practical [PSU]", 70L, 49L)
    add_s("conductivity", "c0S/m", "Conductivity [S/m]", 12L, 58L)
    add_s("sigmaTheta", "sigma-theta", "Density [sigma-theta, kg/m^3]", 15L, 53L)
  }
  if (grepl("<OxygenSensor", txt)) {
    ox_extra <- "<WindowSize value=\"2.000000\" /><ApplyHysteresisCorrection value=\"1\" /><ApplyTauCorrection value=\"1\" />"
    add_s("oxygen", "sbeox0Mg/L", "Oxygen, SBE 43 [mg/l]", 55L, 37L, ox_extra)
  }
  if (grepl("<FluoroWetlabECO_AFL_FL_Sensor", txt)) {
    add_s("fluorescence", "flECO-AFL", "Fluorescence, WET Labs ECO-AFL/FL [mg/m^3]", 93L, 38L)
  }
  if (grepl("<FluoroChelseaAqua3Sensor", txt)) {
    add_s("fluorescence", "flC", "Fluorescence, Chelsea Aqua 3 Chl Con [ug/l]", 24L, 60L)
  }
  if (grepl("<PARLog_SatlanticSensor", txt)) {
    add_s("par", "par/sat/log", "PAR/Logarithmic, Satlantic [umol photons/m^2/sec]", 201L, -1L, "<PAR_Units value=\"0\" />")
  }
  if (grepl("<WET_LabsCStar", txt)) {
    add_s("beamTransmission", "CStarTr0", "Beam Transmission, WET Labs C-Star [%]", 179L, 46L)
  }
  if (grepl("<TransChelseaSeatechWetlabCStarSensor", txt)) {
    add_s("beamTransmission", "xmiss", "Beam Transmission, Chelsea/Seatech [%]", 5L, 46L)
  }
  sensors
}

# 根據 .XMLCON 自動產生 Sea-Bird DatCnv.psa 設定檔
generate_datcnv_psa <- function(xmlcon_path, psa_out_path, in_dir, out_dir) {
  sensors <- parse_xmlcon_sensors(xmlcon_path)
  # 加入經緯度與時間欄位
  calc_items <- list(
    list(calc_id = 39L, unit_id = 4L, desc = "Latitude [deg]", extra = ""),
    list(calc_id = 40L, unit_id = 4L, desc = "Longitude [deg]", extra = ""),
    list(calc_id = 84L, unit_id = 52L, desc = "Time, Elapsed [seconds]", extra = "")
  )
  for (s in sensors) {
    calc_items[[length(calc_items) + 1]] <- list(
      calc_id = s$calc_id,
      unit_id = s$unit_id,
      desc = s$description,
      extra = s$extra_xml
    )
  }

  calc_xml_lines <- character(0)
  for (i in seq_along(calc_items)) {
    it <- calc_items[[i]]
    calc_xml_lines <- c(
      calc_xml_lines,
      sprintf("    <CalcArrayItem index=\"%d\" CalcID=\"%d\" >", i - 1L, it$calc_id),
      sprintf("      <Calc UnitID=\"%d\" Ordinal=\"0\" >", it$unit_id),
      sprintf("        <FullName value=\"%s\" />", it$desc),
      if (nzchar(it$extra)) paste0("        ", it$extra) else character(0),
      "      </Calc>",
      "    </CalcArrayItem>"
    )
  }

  psa_lines <- c(
    "<?xml version=\"1.0\" encoding=\"UTF-8\"?>",
    "<Data_Conversion >",
    "  <Version value=\"7.26.7.129\" />",
    "  <ServerName value=\"Data Conversion\" />",
    sprintf("  <InstrumentPath value=\"%s\" />", normalizePath(xmlcon_path, winslash = "\\")),
    "  <InstrumentMatch value=\"1\" />",
    sprintf("  <InputDir value=\"%s\" />", normalizePath(in_dir, winslash = "\\")),
    "  <InputFileArray size=\"0\" GrowBy=\"-1\" />",
    sprintf("  <OutputDir value=\"%s\" />", normalizePath(out_dir, winslash = "\\")),
    "  <NameAppend value=\"_c\" />",
    "  <OutputFile value=\"\" />",
    "  <LastProcessed value=\"0\" />",
    "  <ProcessScansToEnd value=\"1\" />",
    "  <ScansToSkip value=\"0\" />",
    "  <ScansToProcess value=\"1\" />",
    "  <MergeHeaderFile value=\"0\" />",
    "  <OutputFormat value=\"0\" high=\"1\" low=\"0\" initialValue=\"0\" />",
    "  <FromCast value=\"0\" high=\"1\" low=\"0\" initialValue=\"0\" />",
    "  <CreateFile value=\"0\" high=\"2\" low=\"0\" initialValue=\"0\" />",
    "  <ScanRangeSource value=\"3\" high=\"3\" low=\"0\" initialValue=\"3\" />",
    "  <ScanRangeOffset value=\"0.000000\" />",
    "  <ScanRangeDuration value=\"2.000000\" />",
    "  <StartTimeOption value=\"0\" />",
    "  <PromptForNoteAndOrStartTime value=\"0\" />",
    sprintf("  <CalcArray Size=\"%d\" >", length(calc_items)),
    calc_xml_lines,
    "  </CalcArray>",
    "  <MiscellaneousDataForCalculations >",
    "    <Latitude value=\"25.000000\" />",
    "    <Longitude value=\"122.000000\" />",
    "    <DescentRateAndAcceleration >",
    "      <WindowSize value=\"2.000000\" />",
    "    </DescentRateAndAcceleration>",
    "    <Oxygen >",
    "      <WindowSize value=\"2.000000\" />",
    "      <ApplyHysteresisCorrection value=\"1\" />",
    "      <ApplyTauCorrection value=\"1\" />",
    "    </Oxygen>",
    "    <AverageSoundVelocity >",
    "      <MinimumPressure value=\"20.000000\" />",
    "      <MinimumSalinity value=\"20.000000\" />",
    "      <PressureWindowSize value=\"20.000000\" />",
    "      <TimeWindowSize value=\"60.000000\" />",
    "    </AverageSoundVelocity>",
    "    <PlumeAnomaly >",
    "      <ThetaB value=\"0.000000\" />",
    "      <SalinityB value=\"0.000000\" />",
    "      <ThetaZSalinityZRatio value=\"0.000000\" />",
    "      <ReferencePressure value=\"0.000000\" />",
    "    </PlumeAnomaly>",
    "    <PotentialTempAnomaly >",
    "      <A0 value=\"0.000000\" />",
    "      <A1 value=\"0.000000\" />",
    "      <A1Multiplier value=\"0\" />",
    "    </PotentialTempAnomaly>",
    "  </MiscellaneousDataForCalculations>",
    "</Data_Conversion>"
  )
  writeLines(psa_lines, psa_out_path, useBytes = TRUE)
  psa_out_path
}

# 掃描資料夾中的 CTD 檔案與可用參數
inspect_ctd_folder <- function(ctd_dir) {
  all_files <- list.files(ctd_dir, full.names = TRUE, recursive = TRUE)
  cnv_files <- all_files[grepl("\\.cnv$", all_files, ignore.case = TRUE)]
  hex_files <- all_files[grepl("\\.hex$", all_files, ignore.case = TRUE)]
  xml_files <- all_files[grepl("\\.xmlcon$", all_files, ignore.case = TRUE)]

  get_cast_id <- function(paths) {
    base <- tools::file_path_sans_ext(basename(paths))
    sub("(_c_f_a|_c_f_b|_c_f|_c)$", "", base, ignore.case = TRUE)
  }

  cnv_casts <- unique(get_cast_id(cnv_files))
  hex_casts <- unique(get_cast_id(hex_files))

  sensors <- list()
  if (length(cnv_files) > 0) {
    sample_cnv <- cnv_files[1]
    lines <- readLines(sample_cnv, n = 200, warn = FALSE, encoding = "latin1")
    name_lines <- lines[grepl("^#\\s*name\\s+\\d+\\s*=", lines)]
    for (nl in name_lines) {
      m <- regmatches(nl, regexec("^#\\s*name\\s+(\\d+)\\s*=\\s*([^:]+):\\s*(.*)$", nl))[[1]]
      if (length(m) == 4) {
        sensors[[length(sensors) + 1]] <- list(
          index = as.integer(m[2]),
          sbe_code = trimws(m[3]),
          description = trimws(m[4])
        )
      }
    }
  } else if (length(xml_files) > 0) {
    xml_sensors <- parse_xmlcon_sensors(xml_files[1])
    for (i in seq_along(xml_sensors)) {
      sensors[[i]] <- list(
        index = i,
        oce_name = xml_sensors[[i]]$oce_name,
        sbe_code = xml_sensors[[i]]$sbe_code,
        description = xml_sensors[[i]]$description
      )
    }
  }

  datcnv_exe <- find_datcnv_exe()
  res <- list(
    ctd_dir = normalizePath(ctd_dir, winslash = "/"),
    sbe_cli_installed = !is.na(datcnv_exe),
    datcnv_path = if (!is.na(datcnv_exe)) datcnv_exe else NULL,
    sbe_download_url = "https://www.seabird.com/software#software-listing",
    casts_with_cnv = sort(cnv_casts),
    casts_with_hex_only = sort(setdiff(hex_casts, cnv_casts)),
    available_sensors = sensors
  )
  cat(toJSON(res, auto_unbox = TRUE, pretty = TRUE), "\n")
}

cast_id_aliases <- function(cast_id) {
  cid <- trimws(as.character(cast_id))
  aliases <- c(cid)
  if (grepl("-", cid, fixed = TRUE)) {
    stn <- sub("-.*$", "", cid)
    cst <- sub("^[^-]+-", "", cid)
    aliases <- c(aliases, paste0(stn, "d", cst))
    if (grepl("^[0-9]$", stn)) {
      aliases <- c(aliases, paste0("0", stn, "d", cst), paste0("0", stn, "-", cst))
    } else if (grepl("^0+[0-9]+$", stn)) {
      stn_unpad <- sub("^0+", "", stn)
      aliases <- c(aliases, paste0(stn_unpad, "-", cst), paste0(stn_unpad, "d", cst))
    }
  } else if (grepl("^[A-Za-z0-9]+d[0-9]+$", cid, ignore.case = TRUE)) {
    stn <- sub("d[0-9]+$", "", cid, ignore.case = TRUE)
    cst <- sub("^[A-Za-z0-9]+d", "", cid, ignore.case = TRUE)
    aliases <- c(aliases, paste0(stn, "-", cst))
    if (grepl("^[0-9]$", stn)) {
      aliases <- c(aliases, paste0("0", stn, "d", cst))
    } else if (grepl("^0+[0-9]+$", stn)) {
      stn_unpad <- sub("^0+", "", stn)
      aliases <- c(aliases, paste0(stn_unpad, "-", cst), paste0(stn_unpad, "d", cst))
    }
  }
  unique(tolower(aliases))
}

read_cnv_header_ascii <- function(cnv_path) {
  fsize <- file.info(cnv_path)$size
  if (is.na(fsize) || fsize <= 0) return(NULL)
  raw_bytes <- readBin(cnv_path, what = "raw", n = fsize)
  end_pos <- grepRaw(charToRaw("*END*"), raw_bytes, fixed = TRUE)
  hdr_raw <- if (length(end_pos) > 0 && end_pos[1] > 1L) raw_bytes[seq_len(end_pos[1] - 1L)] else raw_bytes
  hdr_clean <- hdr_raw
  bad <- (hdr_clean > as.raw(0x7f)) | (hdr_clean == as.raw(0x00))
  if (any(bad)) hdr_clean[bad] <- as.raw(0x3f)
  strsplit(rawToChar(hdr_clean), "\r?\n", perl = TRUE)[[1]]
}

cnv_has_required_params <- function(cnv_path, selected_params = NULL) {
  hdr <- read_cnv_header_ascii(cnv_path)
  if (is.null(hdr) || length(hdr) == 0) return(FALSE)

  nval_line <- hdr[grepl("^#\\s*nvalues\\s*=", hdr)]
  if (length(nval_line) > 0) {
    nval <- suppressWarnings(as.integer(sub("^#\\s*nvalues\\s*=\\s*(\\d+).*$", "\\1", trimws(nval_line[1]))))
    if (is.na(nval) || nval <= 0L) return(FALSE)
  }

  if (is.null(selected_params) || length(selected_params) == 0) return(TRUE)

  name_lines <- hdr[grepl("^#\\s*name\\s+\\d+\\s*=", hdr)]
  if (length(name_lines) == 0) return(FALSE)
  codes <- tolower(trimws(sub("^#\\s*name\\s+\\d+\\s*=\\s*([^:]+):.*$", "\\1", name_lines)))

  param_patterns <- list(
    temperature = "^(t0|t1|tv290|temp)",
    salinity = "^sal",
    fluorescence = "^fl",
    oxygen = "^(sbeox|ox)",
    par = "^par",
    beamtransmission = "^(xmiss|cstartr|bat)",
    sigmatheta = "^sigma",
    sigmat = "^sigma",
    conductivity = "^(c0|c1|cond)",
    depth = "^dep",
    pressure = "^pr"
  )

  for (p in selected_params) {
    p_low <- tolower(p)
    pat <- param_patterns[[p_low]]
    if (!is.null(pat)) {
      if (!any(grepl(pat, codes))) return(FALSE)
    } else {
      if (!any(codes == p_low | grepl(paste0("^", p_low, "/"), codes))) return(FALSE)
    }
  }
  TRUE
}

# Read raw bytes so Latin-1 header bytes (e.g. sigma-theta) never truncate oce::read.ctd.sbe() in Windows C locale.
sanitize_cnv_for_oce <- function(cnv_path) {
  fsize <- file.info(cnv_path)$size
  if (is.na(fsize) || fsize <= 0) stop("CNV file is empty or unreadable: ", cnv_path)
  raw_bytes <- readBin(cnv_path, what = "raw", n = fsize)
  end_pos <- grepRaw(charToRaw("*END*"), raw_bytes, fixed = TRUE)
  if (length(end_pos) == 0) stop("CNV file missing *END* marker: ", cnv_path)

  hdr_raw <- raw_bytes[seq_len(end_pos[1] - 1L)]
  body_raw <- raw_bytes[seq(end_pos[1], length(raw_bytes))]

  has_non_ascii <- any((hdr_raw > as.raw(0x7f)) | (hdr_raw == as.raw(0x00)))
  hdr_clean <- hdr_raw
  if (has_non_ascii) {
    hdr_clean[(hdr_clean > as.raw(0x7f)) | (hdr_clean == as.raw(0x00))] <- as.raw(0x3f)
  }
  hdr_txt <- rawToChar(hdr_clean)

  nval_match <- regmatches(hdr_txt, regexec("(?m)^#\\s*nvalues\\s*=\\s*(\\d+)", hdr_txt, perl = TRUE))[[1]]
  if (length(nval_match) >= 2) {
    nval <- suppressWarnings(as.integer(nval_match[2]))
    if (is.na(nval) || nval <= 0L) {
      stop(sprintf("CNV file has nvalues <= 0 (%s): %s", nval_match[2], cnv_path))
    }
  }

  hdr_norm <- gsub("(?m)^(#\\s*name\\s+\\d+\\s*=\\s*)sigma-[^:]+:", "\\1sigma-t00:", hdr_txt, perl = TRUE)
  needs_temp <- has_non_ascii || !identical(hdr_norm, hdr_txt)
  if (!needs_temp) {
    return(list(path = cnv_path, is_temp = FALSE))
  }

  tmp_cnv <- tempfile(pattern = "oce_sanitized_", fileext = ".cnv")
  out_raw <- c(charToRaw(hdr_norm), body_raw)
  con <- file(tmp_cnv, open = "wb")
  on.exit(close(con), add = TRUE)
  writeBin(out_raw, con)
  list(path = tmp_cnv, is_temp = TRUE)
}

resolve_or_convert_cnv <- function(cast_id, ctd_dir, out_dir, sbe_cli_dir = NULL, force_hex = FALSE, selected_params = NULL) {
  all_files <- list.files(ctd_dir, full.names = TRUE, recursive = TRUE)
  base_lower <- tolower(basename(all_files))
  aliases <- cast_id_aliases(cast_id)

  if (!isTRUE(force_hex)) {
    suffixes <- c("_c_f_a.cnv", "_c_f.cnv", "_c.cnv", ".cnv")
    for (al in aliases) {
      for (suf in suffixes) {
        target <- paste0(al, suf)
        matched <- all_files[base_lower == target]
        if (length(matched) > 0) {
          if (cnv_has_required_params(matched[1], selected_params)) {
            return(normalizePath(matched[1], winslash = "/"))
          }
          message(sprintf(
            "[CNV] 現有檔案 %s 缺少必要參數或資料列為 0，改由 .hex + .XMLCON 轉檔。",
            basename(matched[1])
          ))
        }
      }
    }
  }

  hex_match <- character(0)
  for (al in aliases) {
    m <- all_files[base_lower == paste0(al, ".hex")]
    if (length(m) > 0) {
      hex_match <- m
      break
    }
  }

  xml_match <- character(0)
  if (length(hex_match) > 0) {
    hex_dir <- dirname(hex_match[1])
    hex_stem <- tolower(tools::file_path_sans_ext(basename(hex_match[1])))
    same_dir_files <- all_files[dirname(all_files) == hex_dir]
    xml_match <- same_dir_files[tolower(basename(same_dir_files)) == paste0(hex_stem, ".xmlcon")]
  }
  if (length(xml_match) == 0) {
    for (al in aliases) {
      m <- all_files[base_lower == paste0(al, ".xmlcon")]
      if (length(m) > 0) {
        xml_match <- m
        break
      }
    }
  }

  if (length(hex_match) == 0 || length(xml_match) == 0) {
    stop(sprintf("找不到測站 %s 的完整 .cnv 檔案，亦缺少對應的 .hex 或 .XMLCON 原始檔！", cast_id))
  }

  datcnv_exe <- find_datcnv_exe(sbe_cli_dir)
  if (is.na(datcnv_exe)) {
    stop(sprintf(
      "測站 %s 僅有 .hex 檔但系統找不到 Sea-Bird CLI (DatCnvW.exe)。請先指引使用者前往 https://www.seabird.com/software#software-listing 下載 SBE Data Processing，下載完回報 AI。",
      cast_id
    ))
  }

  cnv_out_dir <- file.path(out_dir, "cnv")
  if (!dir.exists(cnv_out_dir)) dir.create(cnv_out_dir, recursive = TRUE)
  psa_path <- file.path(cnv_out_dir, paste0(cast_id, "_DatCnv.psa"))
  generate_datcnv_psa(xml_match[1], psa_path, dirname(hex_match[1]), cnv_out_dir)

  hex_stem <- tools::file_path_sans_ext(basename(hex_match[1]))
  out_name <- paste0(cast_id, "_c.cnv")
  cmd <- sprintf(
    '"%s" /p"%s" /c"%s" /i"%s" /o"%s" /f"%s" /s',
    normalizePath(datcnv_exe, winslash = "\\"),
    normalizePath(psa_path, winslash = "\\"),
    normalizePath(xml_match[1], winslash = "\\"),
    normalizePath(hex_match[1], winslash = "\\"),
    normalizePath(cnv_out_dir, winslash = "\\"),
    out_name
  )
  message("[Sea-Bird CLI] 轉換 ", basename(hex_match[1]), " -> ", out_name)
  system(cmd)
  out_cnv <- file.path(cnv_out_dir, out_name)
  if (!file.exists(out_cnv)) {
    # DatCnvW names outputs from the input .hex stem + NameAppend ("_c") when NameAppend is set.
    produced <- list.files(cnv_out_dir, full.names = TRUE)
    cand <- produced[tolower(basename(produced)) %in% tolower(c(paste0(hex_stem, "_c.cnv"), paste0(hex_stem, ".cnv")))]
    if (length(cand) > 0) {
      if (!isTRUE(file.rename(cand[1], out_cnv))) {
        out_cnv <- cand[1]
      }
    }
  }
  if (!file.exists(out_cnv)) {
    stop("Sea-Bird CLI 轉換失敗，未產生檔案: ", out_cnv)
  }
  return(normalizePath(out_cnv, winslash = "/"))
}

# 主處理流程
run_process_config <- function(config_path) {
  cfg <- fromJSON(config_path, simplifyVector = TRUE)
  ctd_dir <- cfg$ctd_dir
  out_dir <- cfg$output_dir
  if (!dir.exists(out_dir)) dir.create(out_dir, recursive = TRUE)

  selected_casts <- cfg$selected_casts
  selected_params <- cfg$selected_params
  section_mode <- ifelse(is.null(cfg$section_mode), "spatial", cfg$section_mode)
  x_axis_type <- ifelse(is.null(cfg$x_axis_type), "lon", cfg$x_axis_type)
  force_hex <- isTRUE(cfg$force_hex)

  cr_df <- NULL
  if (!is.null(cfg$cr_table_csv) && file.exists(cfg$cr_table_csv)) {
    cr_df <- read.csv(cfg$cr_table_csv, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM")
    names(cr_df) <- sub("^\\ufeff", "", names(cr_df))
  }

  profiles_list <- list()
  station_meta_list <- list()

  for (cast_id in selected_casts) {
    cnv_path <- resolve_or_convert_cnv(
      cast_id,
      ctd_dir,
      out_dir,
      cfg$sbe_cli_dir,
      force_hex = force_hex,
      selected_params = selected_params
    )
    message("讀取 CTD 檔案: ", basename(cnv_path), " (Cast: ", cast_id, ")")

    sanitized <- sanitize_cnv_for_oce(cnv_path)
    ctd_raw <- tryCatch(
      suppressWarnings(oce::read.ctd.sbe(sanitized$path)),
      finally = if (isTRUE(sanitized$is_temp)) unlink(sanitized$path)
    )
    if (length(ctd_raw@data) == 0 || length(ctd_raw@data[[1]]) == 0) {
      stop("Parsed CTD object has 0 scans (nvalues == 0): ", cnv_path)
    }
    ctd_down <- tryCatch(oce::ctdTrim(ctd_raw, method = "downcast"), error = function(e) ctd_raw)
    ctd_1m <- tryCatch(oce::ctdDecimate(ctd_down, p = 1), error = function(e) ctd_down)

    data_slot <- ctd_1m@data
    depth_vec <- if ("depth" %in% names(data_slot)) data_slot$depth else data_slot$pressure

    stn_str <- sub("-.*", "", cast_id)
    cast_str <- sub("^[^-]+-", "", cast_id)
    lat_val <- ctd_raw@metadata$latitude
    lon_val <- ctd_raw@metadata$longitude
    bot_depth <- NA_real_
    date_str <- ""
    start_time <- ""

    if (!is.null(cr_df)) {
      cr_row <- cr_df %>% filter(Station_Cast == cast_id)
      if (nrow(cr_row) > 0) {
        lat_val <- as.numeric(cr_row$Latitude[1])
        lon_val <- as.numeric(cr_row$Longitude[1])
        bot_depth <- suppressWarnings(as.numeric(cr_row$Bottom_Depth[1]))
        date_str <- as.character(cr_row$Date[1])
        st_int <- suppressWarnings(as.integer(cr_row$Start_Time[1]))
        start_time <- if (!is.na(st_int)) sprintf("%04d", st_int) else as.character(cr_row$Start_Time[1])
      }
    }

    max_cast_d <- max(depth_vec, na.rm = TRUE)
    if (is.na(bot_depth) || bot_depth <= 0) {
      bot_depth <- max_cast_d + 10
    }

    df_cast <- data.frame(
      Station_Cast = cast_id,
      Station = stn_str,
      Cast = cast_str,
      Latitude = lat_val,
      Longitude = lon_val,
      Depth = round(depth_vec, 1),
      stringsAsFactors = FALSE
    )

    for (p in selected_params) {
      if (p %in% names(data_slot)) {
        df_cast[[p]] <- as.numeric(data_slot[[p]])
      } else {
        matched_col <- names(data_slot)[
          tolower(names(data_slot)) == tolower(p) |
          grepl(paste0("^", tolower(p), "/"), tolower(names(data_slot)))
        ]
        if (length(matched_col) == 0 && tolower(p) == "sigmatheta") {
          matched_col <- names(data_slot)[tolower(names(data_slot)) %in% c("sigmat", "sigma0")]
        }
        if (length(matched_col) > 0) {
          df_cast[[p]] <- as.numeric(data_slot[[matched_col[1]]])
        } else {
          warning(sprintf("在 %s 中找不到參數 '%s'，以 NA 填補。", cast_id, p))
          df_cast[[p]] <- NA_real_
        }
      }
    }

    df_cast <- df_cast %>%
      filter(!is.na(Depth) & Depth >= 0) %>%
      mutate(Depth = round(Depth)) %>%
      group_by(Station_Cast, Station, Cast, Latitude, Longitude, Depth) %>%
      summarise(across(all_of(selected_params), ~ mean(.x, na.rm = TRUE)), .groups = "drop")

    profiles_list[[cast_id]] <- df_cast
    station_meta_list[[cast_id]] <- data.frame(
      Station_Cast = cast_id,
      Station = stn_str,
      Cast = cast_str,
      Date = date_str,
      Start_Time = start_time,
      Latitude = lat_val,
      Longitude = lon_val,
      Bottom_Depth = bot_depth,
      Max_Cast_Depth = max_cast_d,
      stringsAsFactors = FALSE
    )
  }

  station_meta <- bind_rows(station_meta_list)

  if (section_mode == "temporal" || x_axis_type == "time") {
    date_norm <- ifelse(
      grepl("^\\d{4}[-/]\\d{1,2}[-/]\\d{1,2}$", station_meta$Date),
      gsub("-", "/", station_meta$Date),
      paste0("2026/", station_meta$Date)
    )
    dt_parsed <- as.POSIXct(
      paste0(date_norm, " ", substr(station_meta$Start_Time, 1, 2), ":", substr(station_meta$Start_Time, 3, 4)),
      format = "%Y/%m/%d %H:%M",
      tz = "Asia/Taipei"
    )
    if (any(is.na(dt_parsed))) {
      station_meta$X_Coord <- seq_len(nrow(station_meta))
      station_meta$Label <- station_meta$Station_Cast
    } else {
      station_meta <- station_meta %>% arrange(dt_parsed)
      dt_parsed <- sort(dt_parsed)
      station_meta$X_Coord <- as.numeric(difftime(dt_parsed, dt_parsed[1], units = "hours"))
      station_meta$Label <- paste0(station_meta$Station_Cast, "\n(", substr(station_meta$Start_Time, 1, 2), ":", substr(station_meta$Start_Time, 3, 4), ")")
    }
  } else if (x_axis_type == "lat") {
    station_meta <- station_meta %>% arrange(Latitude)
    station_meta$X_Coord <- station_meta$Latitude
    station_meta$Label <- paste0("St.", station_meta$Station)
  } else if (x_axis_type == "dist") {
    dists <- numeric(nrow(station_meta))
    dists[1] <- 0
    if (nrow(station_meta) > 1) {
      for (i in 2:nrow(station_meta)) {
        dists[i] <- dists[i - 1] + haversine_km(
          station_meta$Longitude[i - 1], station_meta$Latitude[i - 1],
          station_meta$Longitude[i], station_meta$Latitude[i]
        )
      }
    }
    station_meta$X_Coord <- round(dists, 3)
    station_meta$Label <- paste0("St.", station_meta$Station)
  } else {
    station_meta <- station_meta %>% arrange(Longitude)
    station_meta$X_Coord <- station_meta$Longitude
    station_meta$Label <- paste0("St.", station_meta$Station)
  }

  all_profiles <- bind_rows(profiles_list) %>%
    left_join(station_meta %>% select(Station_Cast, X_Coord, Bottom_Depth, Max_Cast_Depth), by = "Station_Cast")

  max_plot_depth <- ifelse(
    !is.null(cfg$max_depth) && !is.na(cfg$max_depth),
    as.numeric(cfg$max_depth),
    max(c(station_meta$Bottom_Depth, station_meta$Max_Cast_Depth), na.rm = TRUE)
  )

  all_profiles_clipped <- all_profiles %>% filter(Depth <= max_plot_depth)

  write_atomic <- function(write_fn, target_path) {
    tmp_path <- paste0(target_path, ".tmp")
    write_fn(tmp_path)
    ok <- file.rename(tmp_path, target_path)
    if (!isTRUE(ok)) {
      if (file.exists(tmp_path)) unlink(tmp_path)
      stop("Atomic file rename failed: ", tmp_path, " -> ", target_path)
    }
  }

  write_atomic(function(p) write.csv(station_meta, p, row.names = FALSE), file.path(out_dir, "station_summary.csv"))
  write_atomic(function(p) write.csv(all_profiles_clipped, p, row.names = FALSE), file.path(out_dir, "ctd_1m_profiles.csv"))

  nx <- ifelse(!is.null(cfg$grid_nx), as.integer(cfg$grid_nx), 300L)
  ny <- ifelse(!is.null(cfg$grid_ny), as.integer(cfg$grid_ny), 300L)
  x_min <- min(station_meta$X_Coord, na.rm = TRUE)
  x_max <- max(station_meta$X_Coord, na.rm = TRUE)
  x_pad <- (x_max - x_min) * 0.04
  xgrid <- seq(x_min - x_pad, x_max + x_pad, length.out = nx)
  ygrid <- seq(0, max_plot_depth, length.out = ny)

  bathy_tif <- if (!is.null(cfg$bathy_tif)) cfg$bathy_tif else cfg$gebco_tif
  bathy_spar <- if (!is.null(cfg$bathy_spar)) as.numeric(cfg$bathy_spar) else 0.5
  bottom_topo <- build_bottom_polygon(station_meta, x_axis_type, section_mode, max_plot_depth, bathy_tif, bathy_spar)
  get_bot_fn <- approxfun(bottom_topo$X_Coord, bottom_topo$depth_smooth, rule = 2)

  # DIVAnd 遮罩：僅以真實海床 (Topography) 為不透性邊界 (水層 = 1, 海床岩石 = 0)
  # 海床上方未採樣水層保持 1，讓 DIVAnd 二維變分方程考慮地形作為實體邊界，而在開闊無地形處呈現自然圓形擴散
  mask_mat <- matrix(1L, nrow = nx, ncol = ny)
  for (ix in seq_len(nx)) {
    lim_d <- get_bot_fn(xgrid[ix])
    mask_mat[ix, ygrid > lim_d] <- 0L
  }

  write.table(xgrid, file.path(out_dir, "diva_xgrid.csv"), row.names = FALSE, col.names = FALSE, sep = ",")
  write.table(ygrid, file.path(out_dir, "diva_ygrid.csv"), row.names = FALSE, col.names = FALSE, sep = ",")
  write.table(mask_mat, file.path(out_dir, "diva_mask.csv"), row.names = FALSE, col.names = FALSE, sep = ",")

  diva_obs <- all_profiles_clipped %>% select(X_Coord, Depth, all_of(selected_params))
  write.csv(diva_obs, file.path(out_dir, "diva_obs.csv"), row.names = FALSE)

  # #5 優化：動態生成個別參數之 DIVAnd 相關長度與誤差權重設定檔 (diva_settings.csv)
  diva_cfg_list <- list(
    default = list(len_x_ratio = 0.15, len_y_m = 20.0, epsilon2 = 0.05),
    fluorescence = list(len_x_ratio = 0.15, len_y_m = 18.0, epsilon2 = 0.05),
    par = list(len_x_ratio = 0.15, len_y_m = 18.0, epsilon2 = 0.05),
    temperature = list(len_x_ratio = 0.15, len_y_m = 15.0, epsilon2 = 0.03)
  )
  if (!is.null(cfg$diva_settings) && is.list(cfg$diva_settings)) {
    for (usr_p in names(cfg$diva_settings)) {
      u_cfg <- cfg$diva_settings[[usr_p]]
      diva_cfg_list[[usr_p]] <- list(
        len_x_ratio = ifelse(!is.null(u_cfg$len_x_ratio), as.numeric(u_cfg$len_x_ratio), 0.15),
        len_y_m     = ifelse(!is.null(u_cfg$len_y_m), as.numeric(u_cfg$len_y_m), 20.0),
        epsilon2    = ifelse(!is.null(u_cfg$epsilon2), as.numeric(u_cfg$epsilon2), 0.05)
      )
    }
  }
  diva_df <- data.frame(
    param = names(diva_cfg_list),
    len_x_ratio = sapply(diva_cfg_list, function(x) x$len_x_ratio),
    len_y_m = sapply(diva_cfg_list, function(x) x$len_y_m),
    epsilon2 = sapply(diva_cfg_list, function(x) x$epsilon2),
    stringsAsFactors = FALSE
  )
  write.csv(diva_df, file.path(out_dir, "diva_settings.csv"), row.names = FALSE)

  param_ranges <- list()
  for (p in selected_params) {
    vals <- all_profiles_clipped[[p]]
    vals <- vals[is.finite(vals)]
    if (length(vals) > 0) {
      v_min <- min(vals)
      v_max <- max(vals)
      p_low <- tolower(p)

      if (grepl("transmission|cstar", p_low)) {
        v_min_clamp <- max(0, v_min)
        v_max_clamp <- min(v_max, 100)
        p_breaks <- pretty(c(v_min_clamp, v_max_clamp), n = 10)
        p_breaks <- p_breaks[p_breaks >= 0 & p_breaks <= 100]
        if (length(p_breaks) < 2) p_breaks <- c(max(0, floor(v_min_clamp)), 100)
        major_bin <- 5.0
        minor_bin <- 1.0
        rec_bm <- c(100.0, max(0.0, min(p_breaks)), major_bin, minor_bin)
      } else if (grepl("par", p_low)) {
        v_min_clamp <- max(0, v_min)
        p_breaks <- pretty(c(v_min_clamp, v_max), n = 10)
        major_bin <- min(20.0, round((p_breaks[2] - p_breaks[1]) / 2, 1))
        if (major_bin < 5) major_bin <- 10.0
        minor_bin <- major_bin / 4
        rec_bm <- c(max(p_breaks), 0.0, major_bin, minor_bin)
      } else if (grepl("fluo", p_low)) {
        v_min_clamp <- max(0, v_min)
        p_breaks <- pretty(c(v_min_clamp, v_max), n = 10)
        major_bin <- 0.5
        minor_bin <- 0.1
        rec_bm <- c(max(p_breaks), 0.0, major_bin, minor_bin)
      } else if (grepl("temp", p_low)) {
        p_breaks <- pretty(c(v_min, v_max), n = 10)
        major_bin <- 1.0
        minor_bin <- 0.25
        rec_bm <- c(max(p_breaks), min(p_breaks), major_bin, minor_bin)
      } else if (grepl("sal", p_low)) {
        p_breaks <- pretty(c(v_min, v_max), n = 10)
        major_bin <- 0.2
        minor_bin <- 0.05
        rec_bm <- c(max(p_breaks), min(p_breaks), major_bin, minor_bin)
      } else if (grepl("oxy", p_low)) {
        v_min_clamp <- max(0, v_min)
        p_breaks <- pretty(c(v_min_clamp, v_max), n = 10)
        p_breaks <- p_breaks[p_breaks >= 0]
        if (length(p_breaks) < 2) p_breaks <- c(max(0, floor(v_min_clamp * 2) / 2), ceiling(v_max * 2) / 2)
        major_bin <- 0.5
        minor_bin <- 0.1
        rec_bm <- c(max(p_breaks), max(0.0, min(p_breaks)), major_bin, minor_bin)
      } else if (grepl("sigma|dens", p_low)) {
        # 密度: 主間距 0.5，次間距 0.1
        p_breaks <- pretty(c(v_min, v_max), n = 10)
        major_bin <- 0.5
        minor_bin <- 0.1
        rec_bm <- c(max(p_breaks), min(p_breaks), major_bin, minor_bin)
      } else {
        p_breaks <- pretty(c(v_min, v_max), n = 10)
        major_bin <- round(p_breaks[2] - p_breaks[1], 4)
        minor_bin <- round(major_bin / 4, 5)
        rec_bm <- c(max(p_breaks), min(p_breaks), major_bin, minor_bin)
      }

      param_ranges[[p]] <- list(
        obs_min = round(v_min, 4),
        obs_max = round(v_max, 4),
        recommended_bm = rec_bm
      )
    }
  }
  write_atomic(function(p) write_json(param_ranges, p, auto_unbox = TRUE, pretty = TRUE), file.path(out_dir, "param_ranges.json"))
  message("[Step 1 完成] 1m 網格化檔案與 DIVAnd 輸入矩陣已輸出至: ", out_dir)
}

args <- commandArgs(trailingOnly = TRUE)
if ("--inspect" %in% args) {
  idx <- which(args == "--inspect")
  inspect_ctd_folder(args[idx + 1])
} else if ("--config" %in% args) {
  idx <- which(args == "--config")
  run_process_config(args[idx + 1])
} else {
  cat("Usage:\n  Rscript process_ctd_cnv.R --inspect <ctd_dir>\n  Rscript process_ctd_cnv.R --config <job_config.json>\n")
}
