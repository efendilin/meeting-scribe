# Meeting Scribe

Windows 11 本機離線的線上會議即時逐字稿工具：擷取系統聲音（WASAPI loopback）與麥克風，
即時字幕區分「我／對方」，會後精修、說話者分離並輸出 Markdown。規格見 `meeting-scribe-spec.md`，
設計決策見 `docs/DECISIONS.md`。

## 安裝

需要 [uv](https://docs.astral.sh/uv/)（`pip install uv`）與 NVIDIA 驅動（CUDA 12.8+，RTX 50 系列）。

```bash
uv sync --all-extras
copy config.example.yaml config.yaml
```

## 啟動 GUI

在專案資料夾點兩下 **`Meeting Scribe.lnk`**（以 pythonw 啟動，沒有主控台視窗；可複製到桌面）。或：

```powershell
.\.venv\Scripts\python.exe -m meeting_scribe.main
```

（沒有 uv 也可以：`.venv` 內已含所有套件，不需先啟動虛擬環境。）

## Phase 0：環境驗證

```bash
uv run python scripts/check_env.py
uv run python scripts/list_devices.py
```

## Phase 1：錄音與離線辨識

```bash
uv run python -m meeting_scribe.cli record --seconds 60
uv run python -m meeting_scribe.cli transcribe D:/MeetingScribe/sessions/<session>/audio_system.wav
```

會後精修模型 Breeze-ASR-25 需先轉換：

```bash
uv run python scripts/convert_model.py breeze-asr-25
```

## 說話者分離（可選）

1. 到 huggingface.co 登入，開啟 `pyannote/speaker-diarization-community-1` 頁面並接受使用條款
2. 在 Settings → Access Tokens 建立一個 Read token
3. 填入 `config.yaml` 的 `diarization.hf_token`

沒有 token 時會略過這一步，對方一律標為「對方」。

## AI 助理整合（MCP，可選）

讓 Claude Code 等 AI 助理讀取**你在 App 內授權的場次**，協助摘要、整理、歸檔：

```powershell
claude.cmd mcp add -s user meeting-scribe -- "F:\claude code\Meeting_helper\.venv\Scripts\python.exe" -m meeting_scribe.mcp_server
```

（PowerShell 請用 `claude.cmd`：直接打 `claude` 會執行 `claude.ps1`，PowerShell 會吃掉 `--`，出現 `unknown option '-m'`。在 bash 或 cmd 用 `claude` 即可。）

每場會議預設不允許；在會後處理頁勾選「允許 AI 助理（MCP）存取這場會議」，或在歷史紀錄頁的「AI 存取」欄勾選。
若 AI 助理使用雲端模型，被授權場次的逐字稿會傳到該服務商。

## 手機看即時字幕（可選）

設定頁右上勾選「允許手機連線」，按「📱 手機連線…」掃 QR code。手機需在家中 Wi-Fi，或經路由器 VPN 連回。
網址含本次啟動專用的金鑰，關閉 App 即失效。第一次開啟若 Windows 防火牆詢問，請允許「私人網路」；
VPN 連回後打不開時，請把防火牆規則的遠端位址改為「任何」或加入 VPN 網段。

## 本機摘要（Ollama，可選）

預設關閉。設定頁勾選「會後產生摘要」即可；需要 Ollama 與模型（預設 `qwen3.5:latest`）。

## 測試

```bash
uv run pytest
```
