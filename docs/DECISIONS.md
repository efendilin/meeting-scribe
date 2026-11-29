# 設計決策紀錄

規格未定義或與實際不符的細節，依「簡單、可本機離線運作、易於除錯」原則決定。

## 專案結構
- 專案根目錄即 `Meeting_helper/`（規格中的 `meeting-scribe/`），不再多包一層。
- 重型、非必要依賴拆為 extras：`vision`（影像）、`diarize`（pyannote）、`window`（pywebview）。開發時用 `uv sync --all-extras`。
- 新增 `logging_setup.py`（規格 §10.3 的 log 設定）與 `scripts/make_fixture.py`（用 Windows 內建 zh-TW TTS 產生測試音檔）。

## Python 環境
- Python 3.11 由 uv 安裝在專案內的 `.uv-python/`（`UV_PYTHON_INSTALL_DIR`），`.venv` 以複製模式（`UV_LINK_MODE=copy`）安裝套件，不依賴 `%APPDATA%` 或 uv cache。原因：在不同帳號／權限的終端機下，`%APPDATA%` 內的 uv Python 可能看不到，`.venv` 會找不到直譯器。
- 使用者不一定有 uv：直接用 `.\.venv\Scripts\python.exe` 執行即可，不需要先啟動 venv。

## UI：PySide6 取代 FastAPI + 網頁前端（2026-10-24，使用者決定）
- GUI 改用 PySide6（LGPL）桌面視窗；不實作規格 §4.7 的 HTTP API / WebSocket，也不需要 pywebview。
- 核心流程（`recorder.py`）與 UI 無關：UI 只呼叫 `start / add_mark / stop` 並訂閱 `EventBus`。事件格式沿用規格 §4.7 的 JSON 結構，另加 `final_drop`（final 被過濾，讓 UI 清掉該句 partial）、`asr_ready`、`stopped`。
- `EventBus` 是執行緒安全的 callback 匯流排（不是 asyncio Queue）：發布者多在 capture / ASR thread；`ui/bridge.py` 以 Qt signal 轉回主執行緒。
- 「斷線重整後補回歷史欄」不適用（UI 與錄音同一行程）；當機復原仍靠 `live_transcript.jsonl`（Phase 3）。
- 輸出目錄、上次選的裝置記在 `QSettings`；資料夾選擇用原生 `QFileDialog`，不需 tkinter。
- 停止錄製在背景 thread 執行（等候剩餘 final 辨識，最多 60 秒），UI 不凍結。
- 快捷鍵：Ctrl+M 標記重點。

## 術語：預設不套用，改為可選術語集（2026-10-24，使用者需求）
- `asr.glossary` 預設為空（每次都套用的術語）；規格範例中的醫學名詞移到 `asr.glossary_presets.醫學影像`。
- 設定頁「術語集」下拉選單選擇（預設「不使用」，記住上次選擇）；CLI 用 `transcribe --preset 醫學影像`。
- prompt = `asr.glossary` + 選擇的術語集 + 本次術語（+ Phase 4 OCR 詞彙）。
- 測試音檔 `tests/fixtures` 與單元測試中的醫學字句只是測試資料，不影響程式預設。

## 不留存錄音：只存在記憶體（2026-10-24，使用者需求）
- 設定頁「保留錄音檔」勾選框（預設勾選，記在 QSettings）。
  - 勾選：照規格寫原始格式 WAV 到工作資料夾。
  - 不勾選：**完全不寫硬碟**。錄音以 16 kHz 單聲道 int16 存在記憶體（`capture/memory_audio.py`），這正是 Whisper / pyannote 的輸入格式，精修品質不受影響。用量每聲道 ~115 MB/小時。
- 上限 `storage.ram_audio_limit_mb`（預設 4096 MB，所有聲道合計，約 18 小時雙聲道）。達到上限後停止累積並提示一次；即時字幕與 `live_transcript.jsonl` 不受影響，會後精修只涵蓋上限之前。
- 記憶體錄音在停止後保留給會後精修（Phase 3），精修完成、開始下一場或關閉程式時清除。
- 取捨（使用者已確認）：程式當機或停電時記憶體錄音遺失，只能從 `live_transcript.jsonl` 產出即時版逐字稿；Windows 分頁檔理論上仍可能寫到 RAM 內容。
- `Session.discard_audio()` 保留，供日後「精修後刪除硬碟錄音」之類用途。

## 即時字幕
- VAD 用 faster-whisper 內附的 `silero_vad_v6.onnx`（不另裝 silero-vad 套件），onnxruntime CPU 單執行緒。v6 的 frame 固定 512 樣本（32ms），不是規格寫的 30ms。
- 語音判斷用遲滯：開始門檻 0.5、結束門檻 0.35；句首保留 300ms pre-roll，句尾保留 200ms 靜音。
- 超過 15 秒強制切段後直接開新句（同一段話可能被切成兩個 final）。
- partial 佇列：同聲道同一句只留最新一個；final 送出後該句殘留 partial 丟棄；partial 總數 > 3 丟最舊。
- 延遲定義：final 事件發出時間 − 該句（含 200ms 尾巴）結束時間。實測 TTS 播放：中位數 0.63 秒。
- 即時字幕的 initial_prompt = config 術語 + 本次術語 + （Phase 4）OCR 詞彙前 200 字。

## 會後精修（Phase 3）
- 步驟：1 釋放即時模型 → 2 重新辨識對方 → 3 重新辨識我 → 4 說話者分離 → 5 合併 → 6 輸出 md。摘要（Phase 5）之後加為第 7 步。
- 每步中間結果存工作資料夾（`refine_system.json`、`refine_mic.json`、`diarization.json`、`transcript.json`，皆為文字），失敗時可從該步重試，不必重做前面。`meta.json` 的 `steps` 記錄每步狀態、耗時、錯誤。
- 「略過」不算失敗：沒錄麥克風、`diarization.enabled: false`、沒有 HF token 或模型未授權。沒有分離時對方一律標「對方」。
- 精修模型找不到（例如 Breeze 未轉換）時改用即時模型並提示，不讓整個流程失敗；實際使用的模型記在 `meta.final_model_used`。
- 說話者分離模型預設 `pyannote/speaker-diarization-community-1`（安裝的 pyannote.audio 是 4.0.7，官方建議此模型；規格寫的 3.1 仍可在 `diarization.model` 指定）。取 `exclusive_speaker_diarization`（同一時間只有一位講者），word 以重疊時間最長的 turn 指派講者。
- **回音去重提前到 Phase 3**（規格原排 Phase 5）：實測 AG06 混音器會把播放聲音混回麥克風，「我」與「對方」每句重複。合併前，mic 片段與 ±2 秒內 system 文字的 `rapidfuzz.partial_ratio` > 0.7 即丟棄。目前只套用在會後精修；即時字幕的去重仍在 Phase 5。
- 合併：同講者、間隔 < 1.5 秒合併（規格），**另加單段最長 60 秒**，避免長獨白變成難讀的一大段。
- md 中講者行尾加兩個空白（Markdown 硬換行），讓「**講者** `時間`」與內容在任何檢視器都分兩行。
- 實測（Breeze-ASR-25 int8_float16 + pyannote community-1，RTX 5070）：6.9 分鐘雙聲道真實錄音，全流程 62 秒（辨識 42 秒、分離 20 秒），RTF ≈ 0.15，推估 1 小時 ≈ 9 分鐘（< 15 分鐘驗收）。兩個 TTS 語音輪流 8 句的測試音檔，8 句皆正確分到講者A / B。
- HF token 可放在專案根目錄 `hftoken.txt`（`diarization.hf_token_file`，已列入 `.gitignore`），不必寫進 config。fine-grained token 需開啟「Read access to contents of all public gated repos」，且帳號須在模型頁接受條款。
- 文字正規化：半形 `, ? ! : ;` 緊鄰中文字時轉全形（Breeze 常輸出半形）；小數點、千分位與純英文不動。
- 復原：啟動時找 `status` 為 recording / recorded / postprocessing / post_failed 的 session，每次只提示最近一場（CLI 錄的不提示）。錄製中當機的 WAV 依檔案大小修正 RIFF / data 長度；可選「重跑精修」（錄音在硬碟上時）、「產出即時版」（從 `live_transcript.jsonl`，最後一行若寫一半會忽略）、「稍後」、「不再提醒」。
- 記憶體錄音模式：精修成功才釋放記憶體；失敗時保留可重試，關閉程式前會警告。
- 未處理的例外（UI 主執行緒與背景執行緒）一律寫入 log（`logging_setup._install_excepthooks`）。GUI 以隱藏視窗啟動時 stderr 看不到，曾因此發生「停止後精修沒開始、畫面無任何錯誤」（2026-10-25，`Session.load` 收到字串路徑）。停止後若無法開始精修，會切到會後頁顯示錯誤，並保留重試／即時版按鈕。

## Phase 5（調整版，2026-10-25）
- **即時字幕回音去重**：規則與會後精修共用（`asr/echo.py`：±2 秒、partial_ratio > 0.7）。兩聲道 final 完成順序不固定：mic 晚到 → 直接不顯示；mic 先到、對方後到 → 發 `retract` 事件撤回已顯示的 mic 句子，`live_transcript.jsonl` 記一筆 retract（只能 append），讀取時套用。
- **Ollama 摘要預設關閉**：設定頁「會後產生摘要」逐場勾選（預設依 `summarize.enabled: false`）。會後處理第 7 步；Ollama 沒啟動或模型未下載 → 略過並提示 `ollama pull`。模型 `qwen3.5:latest`（本機已有；規格的 `qwen3:14b` 未下載）。只連 localhost；`think: false`（模型不支援時自動不帶）；最後一次呼叫 `keep_alive: 0` 立即釋放 VRAM。輸入附投影片標題（OCR 第一行，整段 OCR 錯字多）與 ⭐ 標記。實測 2,100 字 68 秒。
  - 逐字稿 md 在第 6 步完成時就寫入 `meta.outputs`，摘要失敗時可只從第 7 步重試，不會重複輸出逐字稿。
- **MCP server**（`python -m meeting_scribe.mcp_server`，stdio，`mcp` SDK 2.x 的 `MCPServer`）：工具 `list_meetings`、`get_transcript`（markdown / json / 時間範圍）、`get_slides`、`save_summary`、`set_tags`、`archive_meeting`。
  - 授權：每場 `meta.agent_access`，**預設不允許**（使用者未回覆時採最保守選項），在會後處理頁或歷史紀錄頁勾選，開啟時跳出警告（雲端模型會收到逐字稿）。未授權只回傳標題、時間、長度、狀態。
  - **只開放已結束的場次**（錄音中不開放）。`meeting_id` 驗證防路徑穿越。寫入只限輸出／歸檔目錄，不刪除、不覆蓋。
  - 這是規格 §1.4 經使用者逐場同意的例外。
- **歸檔**（`archive.py`，GUI 與 MCP 共用）：把該場輸出（逐字稿、摘要、srt、投影片資料夾）移到 `output.archive_dir/{年}/{月}/`，同名加 `_2`（投影片資料夾改名時同步修正 md 內連結），重建 `會議索引.md`（日期、標題、長度、標籤、逐字稿／摘要連結）。只搬 `meta.outputs` 中位於輸出目錄或歸檔目錄內的檔案。
- **歷史紀錄頁**：場次表格（日期、標題、長度、狀態、標籤、AI 存取勾選），可開啟逐字稿／摘要／資料夾、重跑精修（需錄音在硬碟上）、產生摘要（從第 7 步）、輸出即時版、編輯標籤、歸檔。CLI 錄的場次不列出。
- 錄製中不能執行會後處理（避免與即時辨識搶 GPU 與記憶體錄音）。
- pywebview 視窗模式不做（已改用 PySide6）。

## Phase 6：手機即時字幕（2026-10-28）
- 設定頁「允許手機連線」（預設關閉，記在 QSettings）。開啟時在 GUI 行程內以背景 thread 跑 FastAPI + uvicorn（`server/remote.py`），綁 `0.0.0.0:{server.port}`；關閉時不跑伺服器。伺服器模組 lazy import。
- 每個 HTTP / WebSocket 請求都檢查：**來源 IP 白名單**（10/8、172.16/12、192.168/16、127/8、::1、fc00::/7；不用 `ipaddress.is_private`，它還包含文件／測試用網段）＋ **token**（每次啟動 App 以 `secrets.token_urlsafe` 產生，`compare_digest` 比對）。手機第一次用 `?t=` 開啟後伺服器設 HttpOnly + SameSite=Strict cookie，頁面隨即把 token 從網址列移除。回應一律 `Cache-Control: no-store`。
- 事件轉送：EventBus → 每個 WebSocket 一個 asyncio.Queue（上限 500，滿了丟最舊）；`slide` 事件移除本機路徑，改給 `/api/slides/{index}`。連線時先送 `hello`（目前場次、講者名稱、所有 final、標記、投影片），斷線重連或重新整理都能補回。
- 手機圖片：原圖可能是 4K PNG（實測 620 KB，複雜投影片更大），伺服器縮到最長邊 1600 轉 JPEG 再送，依 mtime 快取。
- 連線網址用電腦的區網 IP（UDP connect 取預設網卡排第一，再列出其他私有 IP；本機有 Hyper-V/WSL 虛擬網卡時會多出 172.x 等，讓使用者在選單選）。
- **📸 手動擷取**（桌面錄製頁按鈕、Ctrl+P、手機）：有開影像模組 → 擷取所選視窗目前畫面；沒開 → 第一次擷取時才 lazy 建立 OCR，單次抓主螢幕（使用者主動、一次性，不啟動持續擷取）。與自動投影片共用編號（加鎖），不影響自動偵測的比較基準；`slides.json` 標 `manual: true`，逐字稿標題為「📸 手動擷取 N」。
- 實測（音訊裝置當時不可用，以模擬錄製事件驅動真實伺服器）：375px 手機版面、即時 partial/final、⭐ 與 📸（真實 4K 螢幕擷取＋OCR）、重新整理後完整補回、cookie 驗證、連接埠被占用時清楚報錯。

## 從清單隱藏與刪除（2026-10-26，使用者需求）
- **隱藏**（`meta.hidden`）：只是不在歷史紀錄頁與 MCP `list_meetings` 列出，不動任何檔案；歷史紀錄頁「顯示已隱藏」可看到並「取消隱藏」。隱藏不影響 AI 存取授權（已授權的場次仍可用 meeting_id 讀取）。
- **刪除**：一律移到 Windows 資源回收筒（`send2trash`），**不做永久刪除**。預設只移除工作資料夾（錄音、即時字幕紀錄、中間檔、meta）；確認視窗可勾選「同時刪除輸出的逐字稿、摘要、投影片」（預設不勾），只會動位於輸出目錄或歸檔目錄內的輸出檔。刪除後重建會議索引。
- 錄音中、會後處理中的場次不能刪。MCP 不提供刪除或隱藏工具（AI 助理不能刪會議）。

## 單一講者模式（2026-10-25，使用者需求）
- 設定頁「對方講者」：多人（會後自動分辨）／只有一位（演講、上課），後者可填講者名稱（空白 =「講者」），記在 QSettings。meta 存 `speaker_mode`（auto / single）與 `speaker_name`。
- 單一講者時會後處理第 4 步略過說話者分離（並刪除先前留下的 `diarization.json`，避免從某步重試時誤用），對方聲道一律標為講者名稱；即時字幕、狀態列、即時版逐字稿也用此名稱。麥克風聲道仍為「我」。
- 好處：不會把同一人誤拆成講者A/B，精修省下 pyannote 的時間。

## 影像模組（Phase 4）
- 只在勾選「處理影像」時才 import `vision.live`（→ windows-capture、mss、RapidOCR、imagehash、scikit-image）；`tests/test_vision_lazy.py` 以子行程驗證關閉時這些套件都不在 `sys.modules`。
- 擷取：windows-capture 只在畫面變化時送影格（`minimum_update_interval`=取樣間隔），callback 只保存最新一張；另一 thread 每秒取樣交給偵測器。未選視窗或 WGC 失敗 → mss 抓主螢幕（UI 提示）。WGC 擷取包含視窗標題列，OCR 會帶到標題文字。
- **翻頁判斷比規格多一個條件**：實測同一版型只換文字的投影片，翻頁時 phash 距離 6–20、SSIM 0.91–0.94，規格的「phash > 10 或 SSIM < 0.85」漏抓 3/5。另加「灰階差 > 25 的像素比例 > 2%」（翻頁 3.5–4.7%、多一行字 0.5%、游標 0.05%）。
- 條列逐行出現等動畫：變化像素若 ≥ 90% 落在舊畫面背景色上，視為同一張投影片 → 覆蓋圖片、重跑 OCR，不新增張數（時間保留第一次出現）。
- OCR（RapidOCR，CPU）在背景 thread；投影片一偵測到就寫入 `slides.json`（text 空白），OCR 完成再補，失敗也不影響投影片出現在逐字稿。RapidOCR 常輸出簡體，結果經 OpenCC 轉繁體。
- 術語回饋：OCR 抽出英文縮寫／含數字的專有名詞（ASCII 邊界，避免 `\b` 把中文當字母），最新投影片的在前，最多 60 個，prompt 截 200 字。
- 投影片圖片存在工作資料夾（與「不保留錄音檔」無關，該選項只管音訊）；輸出時複製到 `{輸出目錄}/{名稱}_slides/`。
- `record_video`（ffmpeg 另存 mp4）未實作：本機沒有 ffmpeg，且預設關閉。
- 實測（測試簡報視窗 5 頁、每頁 6 秒、含 0.4 秒過場）：5/5 偵測、0 誤抓；完整流程 md 含 5 段投影片與 OCR 引言，圖片相對路徑正確。

## 隱私：關閉第三方遙測（2026-10-25 發現）
- pyannote.audio 4.x **預設開啟遙測**，每次載入／執行 pipeline 會把音長、講者數、模型名稱、版本、隨機 session ID 傳到 `otel.pyannote.ai`（不含音訊或文字）。違反規格 §1.4，在 `meeting_scribe/__init__.py` 強制設定 `PYANNOTE_METRICS_ENABLED=false`（覆寫使用者環境），並設 `HF_HUB_DISABLE_TELEMETRY=1`、`DO_NOT_TRACK=1`。`tests/test_privacy.py` 驗證。修正前的說話者分離執行（開發測試與 Phase 3 驗收）已送出上述中繼資料。
- 仍會連網的情況：首次下載模型，以及 faster-whisper / pyannote 載入時向 Hugging Face 查詢模型版本（只含模型名稱與 token，不含會議資料）。

## 結束時崩潰（0xC0000409）
- 同一行程先後用過 CTranslate2（即時 turbo + 精修 Breeze）與 PyTorch（pyannote）的 CUDA 後，Python 結束時 DLL 卸載觸發 0xC0000409；`os._exit`（ExitProcess）也會。各路徑單獨執行都正常結束。崩潰發生在所有資料寫完之後，不影響檔案。
- GUI 結束時（`main.hard_exit`）先 `logging.shutdown()`，再以 `TerminateProcess` 結束，略過 DLL 卸載；實測 exit code 0。

## ASR
- `ASREngine.transcribe` 在規格簽章外多了 `beam_size`、`vad_filter` 兩個 keyword 參數：segmenter 的 partial（beam 1）/ final（beam 5）以及會後精修（vad_filter=True）都需要。
- **Breeze-ASR-25 查證結果**：HF repo `MediaTek-Research/Breeze-ASR-25`，Apache-2.0，**base model 是 `openai/whisper-large-v2`**（不是 v3，80 mel bins）。repo 含 `optimizer.bin`、`random_states_*.pkl` 等訓練殘留，`convert_model.py` 只下載 `*.json / *.txt / *.safetensors`。轉換後存於 `{model_dir}/breeze-asr-25-ct2`，權重 float16，執行時用 `int8_float16`。
- faster-whisper 一律 `condition_on_previous_text=False`，降低長段重複幻覺。
- HF 備援後端拿不到 `avg_logprob / no_speech_prob / compression_ratio`，幻覺過濾只剩黑名單與重複偵測。

## 幻覺過濾
- 黑名單比對前先做 OpenCC 繁體化並移除空白與標點，所以 config 中寫簡體或繁體都可以。
- 程式內建一組常見幻覺片語（`config.DEFAULT_BLACKLIST`），與 config 的 `hallucination_blacklist` 合併。
- 「重複 3 次以上」分兩層：(1) 單句內同一片段連續重複 ≥3 次且重複區段 ≥ 8 字、佔全文 ≥ 60%（避免誤殺「對對對」「好的好的好的」）；(2) 跨句：同一句連續出現第 3 次起丟棄。

## 音訊擷取與時間軸
- callback 只做格式轉換與入列；writer thread 負責寫 WAV、補零、降混、重取樣到 16k 並送給下游。下游例外只寫 log，不影響錄音。
- 補零規則（`clock.AudioTimeline`）：
  - 資料到達時，若 `now − (已收 + 本段) > 50ms`，先補零讓本段結尾對齊現在（loopback 從靜音恢復時）。
  - 無資料時 watchdog 每 50ms 補到 `now − 300ms`（保留餘裕避免與晚到的資料衝突）。
  - 停止時所有聲道補到同一個結束秒數，兩個 WAV 長度一致。
  - 補零與真實資料都經過同一個加鎖佇列，順序不會錯。
- WAV 存原始取樣率／聲道數，PCM_16（1 小時 48k 立體聲約 660 MB）。麥克風固定錄單聲道。
- 預設輸出裝置變更偵測：PortAudio 只有在完全 terminate 後才會重新列舉裝置，無法用另一個 PyAudio 實例輪詢，所以改用 `pycaw`（Core Audio）每 2 秒讀預設輸出裝置 ID。變更時關閉並重開 loopback；新裝置格式不同時以 soxr 轉回原檔案格式，WAV 不中斷。
- 麥克風用 sounddevice 自帶的 PortAudio，與 PyAudioWPatch 互不影響。
