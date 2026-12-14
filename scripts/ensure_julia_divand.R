# ensure_julia_divand.R
# 自動檢查電腦中是否已安裝 Julia 與 DIVAnd.jl 套件。
# 若未安裝 Julia，自動透過 winget 安裝；若未安裝 DIVAnd，自動透過 Julia Pkg 安裝。

find_julia_bin <- function() {
  # 1. 檢查系統 PATH
  j_path <- Sys.which("julia")
  if (nzchar(j_path) && file.exists(j_path)) {
    return(normalizePath(j_path, winslash = "/"))
  }

  # 2. 檢查 Windows 常見安裝路徑
  local_app <- Sys.getenv("LOCALAPPDATA")
  candidates <- c(
    Sys.glob(file.path(local_app, "Programs", "Julia*", "bin", "julia.exe")),
    file.path(local_app, "Microsoft", "WindowsApps", "julia.exe")
  )
  candidates <- candidates[file.exists(candidates)]
  if (length(candidates) > 0) {
    # 取版本最新者
    return(normalizePath(tail(sort(candidates), 1), winslash = "/"))
  }
  return(NULL)
}

ensure_julia_and_divand <- function() {
  julia_bin <- find_julia_bin()

  if (is.null(julia_bin)) {
    message("[DIVAnd Setup] 系統中未偵測到 Julia，正在透過 winget 自動安裝 Julia...")
    install_res <- system("winget install Julialang.Julia --accept-source-agreements --accept-package-agreements --silent")
    if (install_res != 0) {
      stop("無法透過 winget 自動安裝 Julia，請確認網路連線或手動安裝 Julia (https://julialang.org/downloads/)。")
    }
    julia_bin <- find_julia_bin()
    if (is.null(julia_bin)) {
      stop("Julia 安裝完成但無法在預設路徑找到 julia.exe，請重新啟動終端機。")
    }
  }

  message("[DIVAnd Setup] 使用 Julia 執行檔: ", julia_bin)

  # 檢查並安裝 DIVAnd 與 DelimitedFiles
  check_cmd <- paste(
    shQuote(julia_bin),
    "-e",
    shQuote('using Pkg; for p in ["DIVAnd", "DelimitedFiles"]; if Base.find_package(p) === nothing; println("Installing ", p, "..."); Pkg.add(p); end; end; using DIVAnd; println("DIVAND_READY")')
  )
  out <- system(check_cmd, intern = TRUE)
  if (!any(grepl("DIVAND_READY", out))) {
    stop("Julia DIVAnd 套件檢核或安裝失敗，輸出訊息：\n", paste(out, collapse = "\n"))
  }

  message("[DIVAnd Setup] Julia 與 DIVAnd.jl 環境已就緒！")
  return(julia_bin)
}

if (!interactive() && sys.nframe() == 0) {
  bin <- ensure_julia_and_divand()
  cat("JULIA_BIN=", bin, "\n", sep = "")
}
