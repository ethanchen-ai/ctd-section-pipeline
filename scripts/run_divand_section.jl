# run_divand_section.jl
# 讀取 process_ctd_cnv.R 產生的網格與觀測點，對所有選定之 CTD 參數執行 DIVAnd 二維變分插值與 CPME 誤差計算。

using Pkg
using DIVAnd
using DelimitedFiles

struct ParamDiagnostics
    obs_min::Float64
    obs_max::Float64
    fi_min::Float64
    fi_max::Float64
    below_obs_count::Int
    above_obs_count::Int
    overshoot_detected::Bool
end

function _json_escape(s::AbstractString)
    io = IOBuffer()
    write(io, '"')
    for c in s
        if c == '"'
            write(io, "\\\"")
        elseif c == '\\'
            write(io, "\\\\")
        elseif c == '\n'
            write(io, "\\n")
        elseif c == '\r'
            write(io, "\\r")
        elseif c == '\t'
            write(io, "\\t")
        elseif UInt32(c) < 0x20
            write(io, "\\u", lpad(string(UInt32(c), base=16), 4, '0'))
        else
            write(io, c)
        end
    end
    write(io, '"')
    return String(take!(io))
end

_json_num(x::Real) = isfinite(x) ? string(Float64(x)) : "null"

function write_diagnostics_json(out_dir::AbstractString, entries::Vector{Pair{String, ParamDiagnostics}}, tol::Float64)
    overshoot_params = [k for (k, v) in entries if v.overshoot_detected]
    io = IOBuffer()
    println(io, "{")
    println(io, "  \"tolerance\": ", _json_num(tol), ",")
    println(io, "  \"any_overshoot\": ", isempty(overshoot_params) ? "false" : "true", ",")
    println(io, "  \"overshoot_params\": [", join([_json_escape(p) for p in overshoot_params], ", "), "],")
    println(io, "  \"parameters\": {")
    for (idx, (p_name, st)) in enumerate(entries)
        comma = idx < length(entries) ? "," : ""
        println(io, "    ", _json_escape(p_name), ": {")
        println(io, "      \"obs_min\": ", _json_num(st.obs_min), ",")
        println(io, "      \"obs_max\": ", _json_num(st.obs_max), ",")
        println(io, "      \"fi_min\": ", _json_num(st.fi_min), ",")
        println(io, "      \"fi_max\": ", _json_num(st.fi_max), ",")
        println(io, "      \"below_obs_count\": ", st.below_obs_count, ",")
        println(io, "      \"above_obs_count\": ", st.above_obs_count, ",")
        println(io, "      \"overshoot_detected\": ", st.overshoot_detected ? "true" : "false")
        println(io, "    }", comma)
    end
    println(io, "  }")
    println(io, "}")
    diag_tmp = joinpath(out_dir, ".diva_diagnostics.json.tmp")
    open(diag_tmp, "w") do f
        write(f, String(take!(io)))
    end
    mv(diag_tmp, joinpath(out_dir, "diva_diagnostics.json"); force=true)
end

function main()
    if length(ARGS) < 1
        error("Usage: julia run_divand_section.jl <output_dir> [len_x_ratio] [len_y_m] [epsilon2]")
    end

    out_dir = isfile(ARGS[1]) ? dirname(ARGS[1]) : ARGS[1]
    len_x_ratio = length(ARGS) >= 2 ? parse(Float64, ARGS[2]) : 0.15
    len_y_m     = length(ARGS) >= 3 ? parse(Float64, ARGS[3]) : 20.0
    epsilon2    = length(ARGS) >= 4 ? parse(Float64, ARGS[4]) : 0.05

    println("[DIVAnd] 載入網格與遮罩: ", out_dir)
    xgrid = vec(readdlm(joinpath(out_dir, "diva_xgrid.csv"), ',', Float64))
    ygrid = vec(readdlm(joinpath(out_dir, "diva_ygrid.csv"), ',', Float64))
    mask_raw = readdlm(joinpath(out_dir, "diva_mask.csv"), ',', Float64)
    mask = BitMatrix(mask_raw .> 0.5)

    xi_grid, yi_grid = ndgrid(xgrid, ygrid)
    dx = abs(xgrid[2] - xgrid[1])
    dy = abs(ygrid[2] - ygrid[1])
    pm1 = fill(1.0 / dx, size(xi_grid))
    pm2 = fill(1.0 / dy, size(xi_grid))

    # 跨軸長度基準
    x_span = maximum(xgrid) - minimum(xgrid)

    # #5 優化：讀取自訂或動態個別參數之 DIVAnd 設定檔 (diva_settings.csv)
    settings_map = Dict{String, Tuple{Float64, Float64, Float64}}()
    settings_file = joinpath(out_dir, "diva_settings.csv")
    if isfile(settings_file)
        lines = readlines(settings_file)[2:end]
        for line in lines
            p_parts = split(strip(line), ',')
            if length(p_parts) >= 4
                p_id = replace(strip(p_parts[1]), "\"" => "")
                try
                    lx = parse(Float64, strip(p_parts[2]))
                    ly = parse(Float64, strip(p_parts[3]))
                    ep = parse(Float64, strip(p_parts[4]))
                    settings_map[lowercase(p_id)] = (lx, ly, ep)
                catch
                end
            end
        end
    end

    # 讀取觀測資料表頭與內容
    obs_path = joinpath(out_dir, "diva_obs.csv")
    header_line = readline(obs_path)
    col_names = [replace(strip(c), "\"" => "") for c in split(header_line, ',')]
    raw_lines = readlines(obs_path)[2:end]

    n_rows = length(raw_lines)
    n_cols = length(col_names)
    data_mat = fill(NaN, n_rows, n_cols)

    for (r_idx, line) in enumerate(raw_lines)
        parts = split(line, ',')
        for c_idx in 1:min(length(parts), n_cols)
            val_str = strip(parts[c_idx])
            if val_str != "" && uppercase(val_str) != "NA" && uppercase(val_str) != "NAN"
                val = tryparse(Float64, val_str)
                if val !== nothing
                    data_mat[r_idx, c_idx] = val
                end
            end
        end
    end

    xobs_all = data_mat[:, 1]
    yobs_all = data_mat[:, 2]
    overshoot_tol = 1e-6
    diag_entries = Pair{String, ParamDiagnostics}[]

    for c_idx in 3:n_cols
        param_name = col_names[c_idx]
        vobs_all = data_mat[:, c_idx]
        valid = .!isnan.(xobs_all) .& .!isnan.(yobs_all) .& .!isnan.(vobs_all)

        xobs = xobs_all[valid]
        yobs = yobs_all[valid]
        vobs = vobs_all[valid]

        if length(vobs) < 3
            println("[DIVAnd] 警告: 參數 ", param_name, " 有效觀測點不足，略過內插。")
            continue
        end

        # 取得當前參數之專屬 DIVAnd 配置 (自訂 > 預設)
        p_key = lowercase(param_name)
        cur_lx_ratio, cur_ly_m, cur_eps2 = get(settings_map, p_key, get(settings_map, "default", (len_x_ratio, len_y_m, epsilon2)))

        len_x_val = max(x_span * cur_lx_ratio, dx * 3.0)
        len_x = fill(len_x_val, size(xi_grid))
        len_y = fill(cur_ly_m, size(xi_grid))

        println("[DIVAnd] 正在計算參數: ", param_name, " (N = ", length(vobs), ", len_x = ", round(len_x_val, digits=4), ", len_y = ", cur_ly_m, " m, epsilon2 = ", cur_eps2, ")...")
        # 使用背景均值中心化 (Anomaly) 進行變分反演，確保水文變數(如鹽度 34 psu)在邊界自然收斂
        v_mean = sum(vobs) / length(vobs)
        v_anom = vobs .- v_mean

        fi_anom, _ = DIVAndrun(mask, (pm1, pm2), (xi_grid, yi_grid), (xobs, yobs), v_anom, (len_x, len_y), cur_eps2; alphabc = 2)
        fi = fi_anom .+ v_mean
        erri = DIVAnd_cpme(mask, (pm1, pm2), (xi_grid, yi_grid), (xobs, yobs), v_anom, (len_x, len_y), cur_eps2)

        obs_min = minimum(vobs)
        obs_max = maximum(vobs)
        valid_fi = fi[mask .& isfinite.(fi)]
        fi_min = isempty(valid_fi) ? NaN : minimum(valid_fi)
        fi_max = isempty(valid_fi) ? NaN : maximum(valid_fi)
        below_obs_count = count(v -> v < obs_min - overshoot_tol, valid_fi)
        above_obs_count = count(v -> v > obs_max + overshoot_tol, valid_fi)
        overshoot_detected = (below_obs_count > 0) || (above_obs_count > 0)

        push!(diag_entries, param_name => ParamDiagnostics(
            obs_min, obs_max, fi_min, fi_max, below_obs_count, above_obs_count, overshoot_detected
        ))
        if overshoot_detected
            println(
                "[DIVAnd] WARNING: overshoot detected for ", param_name,
                " (obs=[", round(obs_min, digits=4), ", ", round(obs_max, digits=4), "], ",
                "fi=[", round(fi_min, digits=4), ", ", round(fi_max, digits=4), "], ",
                "below=", below_obs_count, ", above=", above_obs_count, ")"
            )
        end

        int_tmp = joinpath(out_dir, ".diva_int_$(param_name).csv.tmp")
        err_tmp = joinpath(out_dir, ".diva_err_$(param_name).csv.tmp")
        writedlm(int_tmp, fi, ',')
        writedlm(err_tmp, erri, ',')
        mv(int_tmp, joinpath(out_dir, "diva_int_$(param_name).csv"); force=true)
        mv(err_tmp, joinpath(out_dir, "diva_err_$(param_name).csv"); force=true)
    end

    write_diagnostics_json(out_dir, diag_entries, overshoot_tol)
    println("[DIVAnd] 所有參數變分內插與 CPME 誤差矩陣計算完成！")
end

main()
