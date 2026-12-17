# download_bathymetry.R
# 依據 CR Table Metadata（選定測站經緯度）自動計算範圍，從網路下載海底地形 GeoTIFF，
# 並繪製「測站位置 + 航線連線」底圖供使用者確認點位。
#
# 地形來源（依序嘗試）：
#   1. NOAA ERDDAP ETOPO 2022 15 arc-second（z, 單位 m，海面下為負值）
#      https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s
#   2. GEBCO 2023 Cloud-Optimized GeoTIFF（GDAL /vsicurl/，參考 mdsumner gist）
#      https://gebco2023.s3.valeria.science/gebco_2023_land_cog.tif
#
# 用法：
#   Rscript download_bathymetry.R --config <job_config.json> [--pad 0.5] [--force]
# 輸出：
#   <output_dir>/bathymetry_<source>_n..s..w..e...tif
#   <output_dir>/station_map.png
#   並將 bathy_tif 路徑寫回 job_config.json

suppressPackageStartupMessages({
  library(terra)
  library(jsonlite)
})

get_selected_stations <- function(cfg) {
  if (is.null(cfg$cr_table_csv) || !file.exists(cfg$cr_table_csv)) {
    stop("job_config.json 缺少有效的 cr_table_csv，無法取得測站經緯度。")
  }
  cr <- read.csv(cfg$cr_table_csv, stringsAsFactors = FALSE, fileEncoding = "UTF-8-BOM", colClasses = c(Station_Cast = "character"))
  names(cr) <- sub("^\\ufeff", "", names(cr))
  if (!is.null(cfg$selected_casts)) cr <- cr[cr$Station_Cast %in% cfg$selected_casts, ]
  if (nrow(cr) == 0) stop("CR Table 中找不到 selected_casts 對應的測站。")
  cr$Latitude <- as.numeric(cr$Latitude)
  cr$Longitude <- as.numeric(cr$Longitude)
  cr
}

download_etopo_erddap <- function(w, e, s, n, dest) {
  url <- sprintf(
    "https://coastwatch.pfeg.noaa.gov/erddap/griddap/ETOPO_2022_v1_15s.nc?z%%5B(%.4f):1:(%.4f)%%5D%%5B(%.4f):1:(%.4f)%%5D",
    s, n, w, e
  )
  nc_tmp <- tempfile(fileext = ".nc")
  message("[Bathymetry] 下載 NOAA ETOPO 2022 (15\") : ", url)
  old_to <- getOption("timeout"); options(timeout = max(600, old_to))
  on.exit(options(timeout = old_to), add = TRUE)
  utils::download.file(url, nc_tmp, mode = "wb", quiet = TRUE)
  r <- terra::rast(nc_tmp)
  if (terra::nlyr(r) > 1) r <- r[[1]]
  terra::crs(r) <- "EPSG:4326"
  names(r) <- "z"
  terra::writeRaster(r, dest, overwrite = TRUE)
  dest
}

download_gebco_cog <- function(w, e, s, n, dest) {
  src <- "/vsicurl/https://gebco2023.s3.valeria.science/gebco_2023_land_cog.tif"
  message("[Bathymetry] 改用 GEBCO 2023 COG 裁切: ", src)
  r <- terra::rast(src)
  r <- terra::crop(r, terra::ext(w, e, s, n))
  names(r) <- "z"
  terra::writeRaster(r, dest, overwrite = TRUE)
  dest
}

ensure_bathymetry <- function(cfg, pad = 0.5, force = FALSE) {
  st <- get_selected_stations(cfg)
  w <- floor((min(st$Longitude) - pad) * 4) / 4
  e <- ceiling((max(st$Longitude) + pad) * 4) / 4
  s <- floor((min(st$Latitude) - pad) * 4) / 4
  n <- ceiling((max(st$Latitude) + pad) * 4) / 4

  # 1. 優先檢查使用者指定或環境快取目錄中的 GEBCO 地形檔
  cache_dir <- Sys.getenv("BATHYMETRY_CACHE_DIR", unset = "")
  cached_tifs <- if (nzchar(cache_dir) && dir.exists(cache_dir)) {
    list.files(cache_dir, pattern = "\\.tif$", full.names = TRUE, ignore.case = TRUE)
  } else {
    character(0)
  }
  gebco_candidates <- c(
    cfg$gebco_tif,
    cfg$bathy_tif,
    cached_tifs
  )
  for (f in unique(gebco_candidates)) {
    if (!force && !is.null(f) && file.exists(f)) {
      ex <- terra::ext(terra::rast(f))
      if (ex$xmin <= min(st$Longitude) && ex$xmax >= max(st$Longitude) &&
          ex$ymin <= min(st$Latitude) && ex$ymax >= max(st$Latitude)) {
        message("[Bathymetry] 優先使用 GEBCO 地形檔: ", f)
        return(list(path = f, source = "gebco", stations = st))
      }
    }
  }

  out_dir <- cfg$output_dir
  if (!dir.exists(out_dir)) dir.create(out_dir, recursive = TRUE)
  tag <- sprintf("n%.2f_s%.2f_w%.2f_e%.2f", n, s, w, e)

  # 2. 若無本地檔，優先自網路下載 GEBCO 2023
  dest_gebco <- file.path(out_dir, paste0("bathymetry_gebco2023_", tag, ".tif"))
  if (!force && file.exists(dest_gebco)) return(list(path = dest_gebco, source = "gebco2023", stations = st))
  ok_gebco <- tryCatch({ download_gebco_cog(w, e, s, n, dest_gebco); TRUE },
                       error = function(err) { message("[Bathymetry] GEBCO COG 失敗: ", conditionMessage(err)); FALSE })
  if (ok_gebco) return(list(path = dest_gebco, source = "gebco2023", stations = st))

  # 3. GEBCO 失敗時，以 NOAA ETOPO 2022 作為備援
  dest_etopo <- file.path(out_dir, paste0("bathymetry_etopo2022_", tag, ".tif"))
  if (!force && file.exists(dest_etopo)) return(list(path = dest_etopo, source = "etopo2022", stations = st))
  ok_etopo <- tryCatch({ download_etopo_erddap(w, e, s, n, dest_etopo); TRUE },
                       error = function(err) { message("[Bathymetry] ERDDAP 失敗: ", conditionMessage(err)); FALSE })
  if (ok_etopo) return(list(path = dest_etopo, source = "etopo2022", stations = st))

  stop("無法取得 GEBCO 或 ETOPO 地形資料，請確認網路連線或於 job_config.json 指定 gebco_tif。")
}

# 繪製測站位置與航線連線底圖（陸地 = 地形 z > 0）
plot_station_map <- function(bathy_path, st, out_png, x_axis_type = "lon") {
  suppressPackageStartupMessages({ library(ggplot2); library(ggrepel) })
  r <- terra::rast(bathy_path)
  if (terra::ncell(r) > 1.5e6) r <- terra::aggregate(r, fact = ceiling(sqrt(terra::ncell(r) / 1.5e6)))
  df <- as.data.frame(r, xy = TRUE, na.rm = TRUE)
  names(df) <- c("x", "y", "z")
  sea <- df[df$z <= 0, ]
  land <- df[df$z > 0, ]
  sea$depth_class <- cut(-sea$z, breaks = c(-Inf, 50, 100, 200, 1000, 3000, Inf),
                         labels = c("0-50", "50-100", "100-200", "200-1000", "1000-3000", ">3000"))
  blues <- rev(colorRampPalette(RColorBrewer::brewer.pal(9, "Blues"))(8))[2:7]
  names(blues) <- rev(levels(sea$depth_class))

  # 航線排序與 X 軸設定一致
  ord <- switch(x_axis_type, lat = order(st$Latitude), order(st$Longitude))
  st <- st[ord, ]
  st$Label <- paste0("St.", st$Station, " (", st$Station_Cast, ")")

  p <- ggplot() +
    geom_raster(data = sea, aes(x, y, fill = depth_class)) +
    geom_raster(data = land, aes(x, y), fill = "grey75") +
    scale_fill_manual(values = blues, name = "Depth (m)", drop = FALSE) +
    geom_contour(data = df, aes(x, y, z = z), breaks = c(-50, -100, -200, -1000, -2000),
                 colour = "grey30", linewidth = 0.25, alpha = 0.6) +
    geom_contour(data = df, aes(x, y, z = z), breaks = 0, colour = "black", linewidth = 0.4) +
    geom_path(data = st, aes(Longitude, Latitude), colour = "#d31f2a", linewidth = 1, linetype = "dashed") +
    geom_point(data = st, aes(Longitude, Latitude), shape = 21, fill = "#EE82EE", colour = "black", size = 4.5) +
    geom_label_repel(data = st, aes(Longitude, Latitude, label = Label), size = 4,
                     min.segment.length = 0, box.padding = 0.6, alpha = 0.9) +
    coord_quickmap(expand = FALSE) +
    labs(x = expression(bold("Longitude ("*degree*"E)")), y = expression(bold("Latitude ("*degree*"N)")),
         title = "CTD stations & transect (from CR Table metadata)",
         caption = paste0("Bathymetry: ", basename(bathy_path))) +
    theme_bw() +
    theme(plot.title = element_text(face = "bold", hjust = 0.5, size = 16),
          axis.text = element_text(size = 12, colour = "black"),
          axis.title = element_text(size = 14, face = "bold"))
  ggsave(out_png, p, width = 11, height = 8, dpi = 200)
  message("[Map] 已輸出測站航線圖: ", out_png)

  # 測站點位與 GEBCO/ETOPO 水深對照表（供確認 CR Table 手抄水深是否合理）
  st$Bathy_Depth_m <- round(-terra::extract(terra::rast(bathy_path), as.matrix(st[, c("Longitude", "Latitude")]))[, 1], 1)
  st[, c("Station_Cast", "Date", "Start_Time", "Latitude", "Longitude", "Bottom_Depth", "Bathy_Depth_m", "Target_Depth")]
}

args <- commandArgs(trailingOnly = TRUE)
if ("--config" %in% args) {
  cfg_path <- args[which(args == "--config") + 1]
  pad <- if ("--pad" %in% args) as.numeric(args[which(args == "--pad") + 1]) else 0.5
  force <- "--force" %in% args
  cfg <- fromJSON(cfg_path, simplifyVector = TRUE)
  res <- ensure_bathymetry(cfg, pad = pad, force = force)

  cfg$bathy_tif <- normalizePath(res$path, winslash = "/")
  write_json(cfg, cfg_path, auto_unbox = TRUE, pretty = TRUE)

  x_axis <- ifelse(is.null(cfg$x_axis_type), "lon", cfg$x_axis_type)
  tab <- plot_station_map(res$path, res$stations, file.path(cfg$output_dir, "station_map.png"), x_axis)
  write.csv(tab, file.path(cfg$output_dir, "station_check.csv"), row.names = FALSE)
  print(tab, row.names = FALSE)
} else {
  cat("Usage:\n  Rscript download_bathymetry.R --config <job_config.json> [--pad 0.5] [--force]\n")
}

