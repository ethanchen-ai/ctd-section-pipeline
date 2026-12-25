# Sea-Bird SBE Data Processing 整合與防呆機制

[English](sbe_processing.md) | **繁體中文**

本文件說明 `ctd-section-pipeline` 如何從 Python 自動化呼叫 Windows **Sea-Bird SBE Data Processing** CLI 模組、系統支援的兩種處理模式（`standard_sbe` 與 `datcnv_only`），以及內建的品質檢核與即時中止（fail-fast）防呆機制。

---

## 1. Python CLI 調度與安全防護

### 執行入口
- **`scripts/run_pipeline.py`**：主調度腳本，於 Step 1（`cnv`）階段呼叫 `scripts/process_ctd_cnv.py --config <resolved_config.json>`。
- **`scripts/ensure_seabird_cli.py --check`**：於轉檔開始前，自動搜尋 `SEABIRD_DIR`、`SBE_CLI_DIR`、`sbe_cli_dir` 或預設 `Program Files` 安裝路徑，確認所需的 Windows `.exe` 模組皆已就緒。

### 命令列參數語法（嚴禁使用冒號）
所有 SBE 模組皆以非互動式參數呼叫，開關**嚴禁使用冒號** [1]：

```powershell
<ModuleW.exe> /p"<psa_path>" /c"<xmlcon_path>" /i"<input_path>" /o"<out_dir>" /f"<out_name>" /s
```

- `/p`：程式設定檔（`.psa`）
- `/c`：儀器組態檔（`.XMLCON` / `.con`）
- `/i`：輸入檔（`DatCnvW.exe` 對應 `.hex`，後續模組對應上游 `.cnv`）
- `/o`：輸出資料夾
- `/f`：輸出檔名
- `/s`：立即開始處理並於完成後自動結束

若誤用 `/c:"..."` 或 `/p:"..."` 冒號語法，Sea-Bird 會將冒號視為非法檔名並跳出阻斷式錯誤對話框（Modal Dialog），導致背景行程卡死。

### 純 Python `ctypes` Win32 對話框擷取與逾時保護
Sea-Bird GUI CLI 工具在遇到 `.psa` XML 格式異常或缺少感測器通道時，可能會跳出 Windows 強制對話框而非輸出至 `stderr`。`scripts/process_ctd_cnv.py` 為每次 SBE 子行程呼叫加上雙重保護：
1. **單步逾時保護（Timeout Protection）**：防止背景 GUI 行程無限期卡死。
2. **純 Python `ctypes.windll.user32` 視窗列舉**：透過 `EnumWindows`、`GetWindowThreadProcessId`、`GetClassNameW` 與 `GetWindowTextW` 偵測子行程 PID 所屬的 `#32770` 對話框，擷取視窗標題與錯誤文字後自動終止卡死的行程，並將明確的錯誤訊息回傳給 Python。

---

## 2. 處理模式：`standard_sbe` 與 `datcnv_only`

可於 `job_config.json` 中設定 `sbe_processing_mode`：

### `standard_sbe`（預設 — 7 步驟標準處理鏈）
使用內建 `templates/psa/`（或透過 `sbe_psa_dir` 指定自訂 `.psa` 目錄），依序執行 Sea-Bird SBE Data Processing 7 步驟標準處理鏈 [1]：

| 步驟 | 執行檔 | 用途說明 |
|---|---|---|
| 1 | `DatCnvW.exe` | 將原始 `.hex` + `.XMLCON` 掃描資料轉換為工程物理單位（`.cnv`） |
| 2 | `FilterW.exe` | 對壓力、溫度、電導度執行低通濾波，抑制高頻雜訊 |
| 3 | `AlignCTDW.exe` | 相對於壓力校正溫度、電導度與溶氧通道的時間延遲 |
| 4 | `CellTMW.exe` | 修正電導度感測器之熱慣性（Thermal Mass）效應 |
| 5 | `LoopEditW.exe` | 將船體搖晃或上提造成之壓力反轉掃描標記為 `bad_flag` |
| 6 | `DeriveW.exe` | 計算衍生水文參數（鹽度、位密異常 $\sigma_\theta$ 與溶氧） |
| 7 | `BinAvgW.exe` | 將有效下放段資料分層平均至 1 米水深網格（`BinType = 2`，公尺） |

**`.XMLCON` 動態感測器偵測**：
在執行 `AlignCTDW`、`DeriveW` 等步驟前，`process_ctd_cnv.py` 會解析每個測站的 `.XMLCON` 感測器清單。若測站未搭載 SBE 43 溶氧感測器，系統會自動從執行期 `.psa` 中略過溶氧相關設定，確保無溶氧測站亦可順利完成轉檔。

### `datcnv_only`（舊版／快速檢視／預先平均氣候態模式）
僅執行 Step 1（`DatCnvW.exe`），並於 Python 中進行下放段擷取與 1 米水深網格化。適用於快速檢視或預先平均／合成之 `.hex` 資料集（例如 `examples/odb_ctd15moa/job_config.json`）。

---

## 3. 自動化檢核與即時中止（Fail-Fast）防呆機制

1. **7 模組執行檔預檢**：在 `standard_sbe` 模式下，`process_ctd_cnv.py` 會於啟動任何測站轉檔前，先確認全部 7 個執行檔（`DatCnvW.exe`、`FilterW.exe`、`AlignCTDW.exe`、`CellTMW.exe`、`LoopEditW.exe`、`DeriveW.exe`、`BinAvgW.exe`）皆存在。
2. **輸入與輸出非空檢核**：每個階段皆會確認輸入 `.hex`/`.XMLCON`（或 `.cnv`）存在，且各中介 `.cnv` 輸出檔非空並包含有效觀測資料列，才繼續下一步。
3. **`# bad_flag` 無效值過濾**：自動讀取 `.cnv` 檔頭之 `# bad_flag = ...`（例如 `-9.99e-29`），於分層平均與 `DIVAnd` 匯出前將對應無效旗標轉為 `NaN` 排除。
4. **`# binavg_` 檔頭偵測（避免重複分層）**：解析 `.cnv` 檔頭之 `# binavg_bintype` 與 `# binavg_binsize`。若檔案已以公尺完成 1 m 分層（`binavg_bintype=meters`、`binavg_binsize=1`），Python 會直接保留原始 1 m 網格而不再重複分層；若僅以分巴（`binavg_bintype=decibars`）分層，Python 仍會執行壓力轉深度之 1 m 網格化。
5. **最低測站覆蓋率保護（`< 2` 有效站中止）**：分層完成後，若單一參數之有效測站數少於 2 站，系統會發出警告並將該參數自二維 `DIVAnd` 內插移除；若整體有效測站不足 2 站，則於呼叫 Julia `DIVAnd` 前即時中止。

---

## 4. 參考文獻 (References)

1. Sea-Bird Scientific — *Seasoft V2: SBE Data Processing Manual (Version 7.26.8)*. [manual-Seassoft_DataProcessing_7268.pdf](https://242648281.fs1.hubspotusercontent-na2.net/hubfs/242648281/Product%20Assets/SBE%2049/Manuals/manual-Seassoft_DataProcessing_7268.pdf)
