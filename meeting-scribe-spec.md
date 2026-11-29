# Meeting Scribe — 線上會議即時逐字稿 App 實作規格

> 給 Claude Code 的實作文件。請依「實作階段」順序進行，每階段完成驗收條件後再進下一階段。
> 遇到本文件未定義的細節，以「簡單、可本機離線運作、易於除錯」為原則自行決定，並在 `docs/DECISIONS.md` 記錄。

---

## 1. 目標與範圍

### 1.1 目標
在 Windows 11 單機上，即時擷取任何線上會議／影片的**系統聲音、自己的麥克風、會議視窗畫面**，產生：
1. 會議中：即時字幕（區分「我」與「對方」）。**不追求極低延遲**：目前字幕區顯示正在辨識的內容，旁邊的歷史字幕欄完整保留已辨識的句子，即使慢幾秒也能隨時回看
2. 會議後：高品質逐字稿（含說話者分離、時間戳）、LLM 摘要
3. 影像處理為**可選**：開啟時偵測投影片切換並 OCR，結果插入逐字稿；關閉時完全不擷取畫面
4. 所有成果以 **md 檔輸出到使用者指定的目錄**

### 1.2 必須支援的來源
Google Meet、Zoom（原生 App 與網頁版）、Cisco Webex、YouTube，以及任何會從喇叭／耳機發出聲音的程式。
→ **因此聲音一律走 WASAPI loopback 擷取系統輸出，不綁定任何會議軟體 API。**

### 1.3 非目標（本版不做）
- 不加入會議當機器人、不使用任何雲端 ASR／LLM 服務
- 不做 macOS／Linux 支援
- 不做多人協作或伺服器部署

### 1.4 隱私原則
- 全程本機處理，任何資料不得離開本機（Ollama 也走 localhost）
- 開始錄製時 UI 顯示明顯提示：「請確認已取得所有與會者同意錄音」，需點擊確認才開始

---

## 2. 執行環境

| 項目 | 規格 |
|---|---|
| OS | Windows 11 |
| RAM | 64 GB |
| GPU | NVIDIA RTX 5070 12GB（Blackwell，sm_120） |
| Python | 3.11（用 `uv` 管理虛擬環境與套件） |
| CUDA | 需 12.8 以上（Blackwell 要求） |

### 2.1 Blackwell 相容性注意（Phase 0 必須先驗證）
- PyTorch 需安裝 cu128 版本：`--index-url https://download.pytorch.org/whl/cu128`
- faster-whisper 依賴 CTranslate2，Windows 上需要 cuBLAS／cuDNN 9 的 DLL。優先用 pip 安裝 `nvidia-cublas-cu12`、`nvidia-cudnn-cu12`，並在程式啟動時把這些套件的 `bin` 目錄加入 DLL 搜尋路徑（`os.add_dll_directory`）。
- 若 CTranslate2 在 5070 上無法使用 CUDA：改用 Hugging Face `transformers` 的 Whisper pipeline（PyTorch cu128）作為備援 ASR 後端。ASR 必須寫成可替換的介面（見 §4.3），兩種後端都要能切換。

---

## 3. 系統架構

```
┌──────────────────────── Capture Layer ────────────────────────┐
│ SystemAudioCapture (WASAPI loopback) ──┐                       │
│ MicCapture (sounddevice)  ─────────────┼─→ SessionClock 統一時間戳│
│ WindowCapture (Windows Graphics Capture)┘                      │
└─────────────┬───────────────────────────┬──────────────────────┘
              │ 16kHz mono PCM（每聲道）     │ 1 fps frames
              ▼                           ▼
   ┌─────── Realtime ASR ───────┐   ┌──── Slide Detector ────┐
   │ Silero VAD 切段             │   │ 畫面差異偵測 → 存 PNG    │
   │ → ASR Engine (partial/final)│   │ → OCR（背景執行）        │
   │ → 幻覺過濾 → OpenCC 轉繁    │   └───────────┬────────────┘
   └────────────┬───────────────┘               │
                ▼                                ▼
        EventBus（asyncio Queue）→ FastAPI WebSocket → 前端即時字幕
                │
                ▼ 停止錄製後
   ┌──────────── Post-processing Pipeline ────────────┐
   │ 1. 釋放即時 ASR 模型                               │
   │ 2. 全段重新辨識（word timestamps）                  │
   │ 3. pyannote 說話者分離（對方聲道）                   │
   │ 4. 合併雙聲道 +（可選）對齊投影片                     │
   │ 5. 逐字稿 md → 使用者指定的輸出目錄                   │
   │ 6. （可選）Ollama 摘要 → 摘要 md，同一輸出目錄         │
   └───────────────────────────────────────────────────┘
```

### 3.1 雙聲道策略（重要）
- **system 聲道** = 對方（所有會議參與者、影片聲音）
- **mic 聲道** = 我
- 兩聲道**分別**做 VAD 與 ASR，天然得到「我／對方」的分離，不需要即時 diarization。
- 會後只對 system 聲道跑 pyannote，把「對方」再細分為講者 A、B、C…

### 3.2 回音問題
若使用者用喇叭而非耳機，麥克風會收到對方聲音，造成重複逐字稿。處理：
- UI 開始前提示「建議使用耳機」
- 實作簡單去重：mic 聲道的 final 片段若與同時段（±2 秒）system 片段文字相似度 > 0.7（`rapidfuzz`），標記為 echo 並隱藏
- 提供「不錄麥克風」選項（例如看 YouTube 時）

---

## 4. 模組規格

### 4.1 專案結構
```
meeting-scribe/
├── pyproject.toml
├── config.example.yaml
├── README.md
├── docs/DECISIONS.md
├── scripts/
│   ├── check_env.py          # Phase 0 環境驗證
│   ├── list_devices.py       # 列出音訊裝置與可擷取視窗
│   └── convert_model.py      # HF Whisper 模型 → CTranslate2
├── src/meeting_scribe/
│   ├── main.py               # 進入點：啟動 FastAPI + 開瀏覽器（或 pywebview）
│   ├── config.py             # pydantic-settings 讀 config.yaml
│   ├── clock.py              # SessionClock：統一單調時鐘
│   ├── session.py            # Session 生命週期、資料夾管理、meta.json
│   ├── capture/
│   │   ├── system_audio.py   # PyAudioWPatch WASAPI loopback
│   │   ├── mic.py            # sounddevice
│   │   ├── resample.py       # soxr 重取樣到 16k mono
│   │   └── window.py         # windows-capture；fallback mss
│   ├── asr/
│   │   ├── base.py           # ASREngine Protocol
│   │   ├── faster_whisper_engine.py
│   │   ├── hf_whisper_engine.py   # 備援
│   │   ├── vad.py            # Silero VAD (onnx)
│   │   ├── segmenter.py      # 每聲道的切段狀態機
│   │   ├── filters.py        # 幻覺過濾
│   │   └── textnorm.py       # OpenCC s2twp、標點
│   ├── vision/
│   │   ├── slide_detector.py
│   │   └── ocr.py            # RapidOCR
│   ├── post/
│   │   ├── retranscribe.py
│   │   ├── diarize.py        # pyannote
│   │   ├── merge.py
│   │   ├── export.py         # md 輸出到指定目錄（srt 可選）
│   │   └── summarize.py      # Ollama
│   ├── gpu.py                # VRAM 監控與模型載入/釋放
│   ├── events.py             # EventBus
│   └── server/
│       ├── app.py            # FastAPI routes + WebSocket
│       └── static/           # index.html, app.js, style.css（原生 JS，不用框架）
└── tests/
```

### 4.2 Capture

**SystemAudioCapture（`capture/system_audio.py`）**
- 套件：`PyAudioWPatch`，預設抓「目前預設輸出裝置」的 loopback；UI 可手動選擇
- 原始音訊（通常 48kHz stereo）同時：
  1. 寫入 `audio_system.wav`（原始取樣率，會後精修用）
  2. 降混單聲道 + `soxr` 重取樣到 16kHz float32 → 送入即時 ASR 佇列
- **已知陷阱**：WASAPI loopback 在系統沒有播放聲音時**不會送出資料**。必須依 SessionClock 偵測空窗，自行補零（靜音），否則時間戳會漂移、兩聲道對不齊
- 偵測預設輸出裝置變更（例如藍牙耳機連線），自動重開串流並記錄到 log

**MicCapture（`capture/mic.py`）**
- 套件：`sounddevice`，UI 可選裝置或停用
- 同樣寫 `audio_mic.wav` + 16k 串流

**WindowCapture（`capture/window.py`）**
- 主要：`windows-capture`（Windows Graphics Capture API），依視窗標題選擇，只抓該視窗
- 備援：`mss` 抓整個螢幕
- 取樣 1 fps 送給 SlideDetector，不存所有畫面
- 可選：`record_video: true` 時用 ffmpeg 另存 mp4（預設關閉）

**SessionClock（`clock.py`）**
- 錄製開始時取 `time.perf_counter()` 為 0，所有音訊 chunk、字幕、截圖都使用此相對秒數
- 音訊時間以「已接收樣本數 / 取樣率」計算為準，perf_counter 只用於補零判斷

### 4.3 ASR

**介面（`asr/base.py`）**
```python
class ASREngine(Protocol):
    def load(self) -> None: ...
    def unload(self) -> None: ...
    def transcribe(self, audio: np.ndarray, *, prompt: str | None,
                   word_timestamps: bool = False) -> list[Segment]: ...
```

**模型選項（config 可切換）**
| 名稱 | 說明 | 預設 |
|---|---|---|
| `large-v3-turbo` | faster-whisper 官方，速度快 | 即時層預設 |
| `breeze-asr-25` | MediaTek Research 基於 Whisper 微調，針對台灣華語與中英夾雜 | 會後精修預設（需先用 `scripts/convert_model.py` 轉 CTranslate2；若 Claude Code 查證模型資訊與此不符，以實際為準並記錄） |
| `large-v3` | 官方，最準但較慢 | 備選 |

- compute_type：`int8_float16`
- language 固定 `zh`（可設定），`task=transcribe`
- `initial_prompt`：config 中的術語表 + 最近 OCR 抽出的投影片關鍵字（取前 200 字元）

**切段狀態機（`asr/segmenter.py`），每聲道各一個**
- Silero VAD（onnx 版，CPU 執行），30ms frame
- 語音開始 → 累積 buffer
- 每累積 1.5 秒新語音 → 對目前 buffer 做 **partial** 辨識（`beam_size=1`），推送 `partial` 事件
- 靜音 ≥ 600ms 或 buffer ≥ 15 秒 → **final** 辨識（`beam_size=5`），推送 `final` 事件，清空 buffer
- 低於 300ms 的語音片段丟棄
- 兩個聲道共用同一個 ASR 模型實例，以 asyncio + 單一 worker thread 排隊，final 優先於 partial；若佇列積壓 > 3 個 partial，丟棄舊的 partial

**幻覺過濾（`asr/filters.py`）**
- 丟棄 `no_speech_prob > 0.6` 且 `avg_logprob < -1.0` 的段落
- 丟棄 `compression_ratio > 2.4`
- 黑名單片語（Whisper 中文常見幻覺）：如「字幕由 Amara.org 社群提供」「請不吝點贊 訂閱 轉發」「謝謝觀看」等，放在 `config.yaml` 可擴充
- 同一句連續重複 3 次以上視為幻覺

**文字正規化（`asr/textnorm.py`）**
- `opencc` 的 `s2twp` 轉為台灣繁體（Whisper 常輸出簡體）
- 保留英文術語大小寫

### 4.4 Vision（可選模組）

- 開關：開始錄製時 UI 勾選「處理影像（投影片偵測 + OCR）」，預設值來自 `vision.enabled`
- 關閉時：不啟動 WindowCapture、SlideDetector、OCR，不載入相關套件（lazy import），逐字稿不含投影片段落
- 開啟時：必須選擇會議視窗（或選「整個螢幕」）

**SlideDetector（`vision/slide_detector.py`）**
- 每秒一張畫面，縮小至 320px 寬灰階，與上一張關鍵畫面比較（`imagehash.phash` 距離 > 10 或 SSIM < 0.85）
- 變化後需穩定 2 秒（避免動畫、滑鼠移動誤判）才存為新關鍵畫面
- 存 `slides/slide_{序號:03d}_{秒數:07.1f}.png`
- 推送 `slide` 事件到前端（縮圖）

**OCR（`vision/ocr.py`）**
- `rapidocr-onnxruntime`（Windows 安裝簡單），在背景 thread 執行，不阻塞 ASR
- 結果存 `slides/slides.json`：`[{index, t, path, text}]`
- 從 OCR 文字抽英文術語／縮寫（regex：大寫縮寫、含數字的專有名詞），更新 ASR initial_prompt 的動態詞彙

### 4.5 Post-processing（按「停止」後自動執行，前端顯示進度）

1. **釋放 VRAM**：卸載即時 ASR 模型（`gpu.py` 確認 `torch.cuda.empty_cache()`）
2. **重新辨識**：分別對 `audio_system.wav`、`audio_mic.wav` 跑精修模型，`vad_filter=True`、`word_timestamps=True`、`beam_size=5`
3. **說話者分離**：`pyannote/speaker-diarization-3.1` 跑 system 聲道（需 HF token，放 config；Windows 上設 `HF_HUB_DISABLE_SYMLINKS_WARNING=1`）。以 word 時間戳對應 speaker，標為「講者A、講者B…」；mic 聲道一律標「我」
4. **合併**：兩聲道依時間排序；同一講者相鄰且間隔 < 1.5 秒的片段合併為一段
5. **對齊投影片**（僅影像模組開啟時）：每張投影片插入其時間點之前
6. **輸出 md 到指定目錄**（見 §5）
7. **摘要**（`summarize.enabled: true` 時）：呼叫 `http://localhost:11434/api/chat`，模型由 config 指定。逐字稿過長時採 map-reduce：每 ~6000 字一塊先摘要，再彙整，寫入輸出目錄

失敗處理：任一步驟失敗不影響已產出的檔案，錯誤寫入 `meta.json` 與 log，前端顯示可重試按鈕（`POST /api/sessions/{id}/postprocess?from_step=N`）。

### 4.6 GPU 記憶體管理（`gpu.py`）
預估 12GB 分配：
| 階段 | 載入 | 估計 VRAM |
|---|---|---|
| 會議中 | turbo（int8_float16） | ~2–3 GB |
| 會後精修 | breeze-asr-25 → 釋放 → pyannote → 釋放 | 依序各 ≤ 4 GB |
| 摘要 | Ollama 自行管理 | 其餘可用空間 |

- 啟動時與每次載入模型前用 `pynvml` 記錄可用 VRAM；不足時在 UI 警告
- OCR、VAD 使用 CPU，不佔 GPU

### 4.7 Server 與 UI

**後端 API（FastAPI，綁定 `127.0.0.1:8765`，不對外）**
| Method | Path | 說明 |
|---|---|---|
| GET | `/api/devices` | 音訊裝置列表（loopback / mic） |
| GET | `/api/windows` | 可擷取視窗列表（標題 + hwnd） |
| POST | `/api/sessions` | 開始錄製 `{title, system_device, mic_device|null, window|null, glossary}` |
| POST | `/api/sessions/{id}/stop` | 停止並開始 post-processing |
| POST | `/api/sessions/{id}/postprocess` | 重跑（可指定 from_step） |
| GET | `/api/sessions` | 歷史紀錄 |
| GET | `/api/sessions/{id}` | 詳細內容 |
| WS | `/ws/live` | 即時事件 |

**WebSocket 事件格式**
```json
{"type": "partial", "channel": "system", "t0": 12.3, "t1": 14.1, "text": "..."}
{"type": "final",   "channel": "mic",    "t0": 15.0, "t1": 18.2, "text": "...", "id": "m-0007"}
{"type": "slide",   "index": 3, "t": 120.5, "thumb": "/files/.../slide_003.png"}
{"type": "status",  "recording": true, "elapsed": 301.2, "vram_free_mb": 8123, "queue": 1}
{"type": "post",    "step": 3, "total": 8, "message": "說話者分離中..."}
{"type": "error",   "message": "..."}
```

**前端（`server/static/`，原生 HTML/JS/CSS）**
- 開始前：
  - 系統音訊裝置、麥克風（可停用）、會議標題、本次術語
  - **輸出目錄**：文字欄 + 「瀏覽」按鈕（後端用 tkinter `askdirectory` 開資料夾選擇對話框），預設值來自 `output.dir`，記住上次選擇
  - **「處理影像」勾選框**：勾選後才出現會議視窗選單
  - 同意錄音確認框、耳機提示
- 錄製中，畫面分兩欄：
  ```
  ┌──────────────────────────────┬─────────────────────────┐
  │ 目前字幕（大字）              │ 歷史字幕（可捲動）       │
  │                              │ 00:12:03 講者  ……       │
  │ 對方：這個 case 的 ……（灰）   │ 00:12:10 我    ……       │
  │ 我：  ……                     │ 00:12:18 講者  ……       │
  │                              │ ⭐ 00:12:30              │
  ├──────────────────────────────┤ 📊 投影片 4（若有）      │
  │ 狀態列                        │                         │
  └──────────────────────────────┴─────────────────────────┘
  ```
  - **目前字幕區**：每個聲道顯示最新一句；partial 以灰色斜體顯示，final 到達後轉為正常字體，數秒後淡出並移入歷史欄
  - **歷史字幕欄**：所有 final 句子依時間排列，帶時間戳，「我」與「對方」不同顏色。預設自動捲到底；使用者往上捲時暫停自動捲動，並顯示「回到最新」按鈕
  - 歷史欄提供搜尋框（即時過濾關鍵字）
  - 影像模組開啟時，投影片以縮圖卡片插入歷史欄對應時間點，點擊放大
  - 狀態列：錄製時間、兩聲道音量表、VRAM、ASR 佇列長度、目前字幕延遲（秒）
  - 「標記重點」按鈕：在目前時間插入 ⭐ 標記，會後輸出時保留
  - 前端重新整理或斷線重連時，從後端 `GET /api/sessions/{id}` 取回已有的 final 片段補齊歷史欄
- 錄製後：post-processing 進度條、結果預覽、開啟資料夾按鈕
- 歷史紀錄頁
- `main.py` 預設用系統瀏覽器開啟；`--window` 參數時用 `pywebview` 包成獨立視窗

---

## 5. 輸出格式

### 5.1 兩個位置：工作資料夾 vs 輸出目錄

**工作資料夾**（`storage.sessions_dir`，程式內部用，使用者通常不需要碰）
```
sessions/2026-10-24_1400_腫瘤聯合討論會/
├── meta.json              # 設定、裝置、模型版本、輸出目錄、各步驟狀態與耗時
├── audio_system.wav
├── audio_mic.wav
├── video.mp4              # 僅 record_video: true
├── live_transcript.jsonl  # 即時 final 片段（錄製中持續 append，當機也不遺失）
├── slides/                # 僅影像模組開啟時
│   ├── slide_001_0000012.3.png
│   └── slides.json
└── transcript.json        # 精修後完整結構化資料（含 word timestamps）
```

**輸出目錄**（使用者在 UI 指定，成果都放這裡）
```
{輸出目錄}/
├── 2026-10-24_1400_腫瘤聯合討論會_逐字稿.md
├── 2026-10-24_1400_腫瘤聯合討論會_摘要.md
└── 2026-10-24_1400_腫瘤聯合討論會_slides/     # 僅影像模組開啟時，md 以相對路徑引用
    └── slide_001.png
```
- 檔名中不合法的 Windows 字元（`\ / : * ? " < > |`）替換為 `_`
- 同名檔案已存在時加 `_2`、`_3`，不覆蓋
- 錄製中若程式異常結束，下次啟動時偵測到未完成的 session，提示使用者從 `live_transcript.jsonl` 產出「即時版」逐字稿 md，或重跑精修
- 可選：`output.export_srt: true` 時額外輸出 `.srt`（預設關閉）

### 5.2 transcript.md 範本
```markdown
---
title: 腫瘤聯合討論會
date: 2026-10-24 14:00
duration: 01:02:15
speakers: [我, 講者A, 講者B]
asr_model: breeze-asr-25
tags: [meeting]
---

# 腫瘤聯合討論會

## [00:00:12] 📊 投影片 1
![投影片 1](2026-10-24_1400_腫瘤聯合討論會_slides/slide_001.png)

> OCR：Case 1 — 65 y/o M, FDG PET/CT ……

**講者A** `00:00:15`
今天第一個 case 是……

**我** `00:01:02`
這個 lesion 的 SUVmax 是……

⭐ `00:05:30` 重點標記
```
（使用標準 Markdown 相對路徑連結，任何 md 檢視器（包含 Obsidian）都能正常顯示圖片。OCR 文字以引言區塊附在投影片下方，方便全文搜尋。）

### 5.3 summary.md
LLM prompt 要求輸出：會議主旨、討論重點（條列）、決議事項、待辦事項（負責人／期限，若逐字稿中有提到）、未解決問題。Prompt 放在 `prompts/summary.md` 方便修改。

---

## 6. 設定檔（`config.example.yaml`）
```yaml
storage:
  sessions_dir: "D:/MeetingScribe/sessions"

asr:
  backend: faster_whisper        # faster_whisper | hf_whisper
  realtime_model: large-v3-turbo
  final_model: breeze-asr-25
  model_dir: "D:/MeetingScribe/models"
  language: zh
  compute_type: int8_float16
  glossary: [PET/CT, SPECT, FDG, PSMA, SUVmax, TRODAT]
  hallucination_blacklist:
    - "字幕由Amara.org社群提供"
    - "請不吝點贊 訂閱 轉發 打賞支持明鏡與點點欄目"

vad:
  min_silence_ms: 600
  max_segment_s: 15
  partial_interval_s: 1.5

output:
  dir: "D:/MeetingNotes"         # UI 可覆寫，並記住上次選擇
  export_srt: false

vision:
  enabled: false                 # UI 開始錄製時可勾選覆寫
  frame_fps: 1
  ocr: true
  record_video: false

diarization:
  enabled: true
  hf_token: ""

summarize:
  enabled: true
  ollama_url: "http://localhost:11434"
  model: "qwen3:14b"

server:
  host: 127.0.0.1
  port: 8765
```

---

## 7. 實作階段與驗收條件

### Phase 0 — 環境驗證
- `scripts/check_env.py`：檢查 Python 版本、CUDA 可用、GPU 名稱與 compute capability、PyTorch 能在 GPU 跑矩陣運算、CTranslate2 能以 CUDA 載入 tiny 模型並辨識一段測試音檔
- `scripts/list_devices.py`：列出所有 WASAPI loopback 裝置、麥克風、可擷取視窗
- ✅ 驗收：兩支腳本在使用者機器上成功執行；若 CTranslate2 失敗，記錄原因並確認 HF 備援可用

### Phase 1 — 音訊擷取 + 離線辨識
- SystemAudioCapture、MicCapture、SessionClock、WAV 寫檔、補零邏輯
- CLI：`python -m meeting_scribe.cli record --seconds 60` → 錄兩聲道；`transcribe <wav>` → 輸出文字
- ✅ 驗收：播放 YouTube 中文影片 60 秒並同時對麥克風說話，兩個 WAV 長度誤差 < 100ms，辨識結果為繁體中文

### Phase 2 — 即時字幕
- VAD、segmenter、ASR worker、幻覺過濾、OpenCC、EventBus、FastAPI + WebSocket、前端雙欄字幕頁（目前字幕 + 歷史字幕欄）
- ✅ 驗收：播放 YouTube 影片時，final 字幕延遲（語句結束到顯示）中位數 < 5 秒；歷史欄不漏句、往上捲動時不被強制拉回；斷線重整後歷史欄完整補回；連續 30 分鐘不當機、記憶體不持續成長；靜音 5 分鐘不產生幻覺文字

### Phase 3 — 會後精修
- retranscribe、diarize、merge、輸出逐字稿 md 到指定目錄（含檔名清理、不覆蓋）、進度事件、重試機制、異常中斷後的復原
- ✅ 驗收：1 小時錄音的精修總時間 < 15 分鐘；兩人對話的 YouTube 訪談能分出兩位講者；md 出現在 UI 指定的目錄

### Phase 4 — 影像（可選模組）
- 「處理影像」開關、WindowCapture、SlideDetector、OCR、投影片圖片複製到輸出目錄並插入逐字稿、OCR 詞彙回饋 ASR prompt
- ✅ 驗收：關閉時不擷取畫面、不載入相關套件；開啟時播放一段有投影片的演講影片，翻頁被正確偵測（漏抓率 < 10%，誤抓不超過翻頁數的 20%），md 中圖片能正常顯示

### Phase 5 — 摘要與整合
- Ollama 摘要（map-reduce）輸出摘要 md、歷史紀錄頁、標記重點、回音去重、pywebview 視窗模式
- ✅ 驗收：完整流程跑一場真實會議，指定目錄中出現逐字稿 md 與摘要 md

---

## 8. 測試
- `pytest` 單元測試：segmenter 狀態機（用合成音訊）、幻覺過濾、merge 邏輯、srt 時間格式、補零邏輯
- `tests/fixtures/`：放一段 30 秒中英夾雜測試音檔（由使用者提供，或用 TTS 產生）
- 整合測試腳本 `scripts/e2e_youtube.md`：手動測試步驟說明

## 9. 主要依賴套件
```
fastapi, uvicorn[standard], pydantic-settings, pyyaml
PyAudioWPatch, sounddevice, soundfile, soxr, numpy
faster-whisper, ctranslate2, nvidia-cublas-cu12, nvidia-cudnn-cu12
torch (cu128), transformers           # 備援 ASR + pyannote
silero-vad (onnx) / onnxruntime
pyannote.audio
opencc-python-reimplemented (或 opencc)
windows-capture, mss, pillow, imagehash, scikit-image
rapidocr-onnxruntime
rapidfuzz, pynvml, httpx, pywebview
pytest
```
版本以 Phase 0 實測可用為準，鎖定在 `uv.lock`。

## 10. 給 Claude Code 的工作守則
1. 每個 Phase 開始前先列出要建立／修改的檔案清單，完成後跑該階段驗收並回報結果
2. 涉及 GPU、音訊裝置的程式碼都要有清楚的錯誤訊息（例如「找不到 loopback 裝置，請確認預設輸出裝置」），不要靜默失敗
3. 所有 log 寫入 `logs/meeting_scribe.log`（rotating），同時輸出到 console
4. 錄製中任何非致命錯誤（OCR 失敗、partial 辨識逾時）都不得中斷錄音；錄音寫檔是最高優先
5. 不要自行加入任何雲端 API 呼叫
