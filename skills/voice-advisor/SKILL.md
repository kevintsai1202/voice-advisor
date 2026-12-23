---
name: voice-advisor
description: Chinese (Taiwan Mandarin) TTS pronunciation guard for polyphonic characters. Use before and after generating any Chinese voiceover, narration or podcast audio. 讓中文 AI 配音念對破音字、更穩定自然。合成前判讀破音字並改寫成 TTS 念得對的寫法，合成後用聲學評分檢查讀音（不是 ASR 轉文字），念錯自動換寫法重生，並記住每個聲音的錯誤。支援 Fish Audio、Azure、Edge、OpenAI、Gemini 等引擎，可在 Linux 容器或受限沙箱執行。凡是要產生中文語音、旁白、口白、podcast、影片配音，或提到破音字、多音字、念錯、讀音、台灣發音、配音驗證、重錄、TTS pronunciation 時使用。
---

# voice-advisor：中文配音讀音把關

**不要用「ASR 轉文字後比對」判斷破音字有沒有念對。** ASR 會自動把錯音修成通順的詞（「銀形」聽成「銀行」），文字全對不代表念對。Whisper 聽寫只適合抓漏字、多字。

以下 `$S` 是本技能 `scripts/va.py` 的完整路徑（bash：`S=<技能資料夾>/scripts/va.py`；PowerShell：`$S = "<技能資料夾>\scripts\va.py"`），指令兩邊通用；沒有 `python` 時用 `python3`。先看環境能跑哪種模式：

```powershell
python $S doctor
```

| 模式 | 需要 | 做法 |
|---|---|---|
| full | `pip install -r requirements.txt`、ffmpeg、首次下載約 480 MB 模型 | `--policy minimal`：先用原字合成（內建預設改寫除外），念錯才改寫，語氣最自然 |
| light | 只要 Python 3.11+（`check` 另需 numpy） | `--policy proactive`：合成前就把少見讀音的破音字換成同音字；音檔無法驗證讀音 |

## 流程

### 1. 判讀與改寫

`lines.json`：`[{"id":"s1","text":"那一行寫錯了。"}]`，一句一筆，每句音檔要在 30 秒內。

```powershell
python $S plan --in lines.json --out plan.json --engine fish --model s2.1-pro --voice my-voice --policy minimal
```

- `--engine`：`fish`（同音字，最後才用拼音標記）、`azure`（輸出 SSML 片段，用 `<sub alias>`；外層的 `<speak><voice>` 自己包）、`plain`（Edge、OpenAI、Gemini 等，只換字）。
- `--model`、`--voice` 要固定填同一個名稱，錯誤庫靠它們區分聲音。

**退出碼 3 代表有破音字要你判讀。** 依整段上下文決定讀音，寫成 `decisions.json` 後加上 `--decisions decisions.json` 重跑同一個指令：

```json
[{"id": "s1", "pos": 2, "reading": "hang2"}]
```

- 讀音只能從列出的候選中選；真的無法判斷（人名、專有名詞）就問使用者，不要猜。
- 詞庫自動判定的結果（輸出中的 `[行=hang2]`）也要掃一眼。詞庫只比對字串，斷詞錯誤時可用 decisions 覆寫。
- 重複出現的專有名詞用 `--lexicon lexicon.json`：`{"重樓": "chong2 lou2"}`，每個字一個讀音。

**內建預設改寫**：`data/default_rewrites.json` 有 23 筆實際配音累積的已知錯誤（例如「橫向→衡向」「民調→民掉」），對所有引擎與聲音自動套用。使用者錯誤庫優先於它。某個聲音本來就念得對時，用 `library bad "橫向" "衡向" …` 停用那一筆；要全部關閉就加 `--no-defaults`。

### 2. 合成與修正

**合成指令可由程式呼叫時（建議）**，一次跑完合成、檢查、換寫法、重生、拉平音量：

```powershell
python $S loop --plan plan.json --synth-cmd "edge-tts --voice zh-TW-HsiaoChenNeural -f {text_file} --write-media {out}" --out-dir out --level -16
```

成品是 `out/<id>.wav`，明細在 `out/report.json`。每句最多合成 `--max-takes` 次（預設 4），**會用掉 TTS 額度**，句數多時先告訴使用者。

**只能用工具或 MCP 合成時**，分步進行：
1. 用 plan.json 每句的 `payload` 合成，存成 `audio/<id>.wav`。
2. `python $S check --plan plan.json --audio-dir audio --out report.json`（mp3 加 `--ext mp3`）
3. 有 FAIL 時：`python $S fix --plan plan.json --report report.json`，它會更新 plan 並列出要重新合成的句子。只重做這些句子，再回到第 2 步。最多三輪。

字幕一律用 `text`，不要用 `payload`（裡面是同音字）。

### 3. 回報

| 結果 | 意思 | 處理 |
|---|---|---|
| PASS | 檢查範圍內沒有發現問題 | 可用 |
| REVIEW | 分數接近或無法比對 | 請使用者試聽，不要重抽 |
| FAIL | 很可能念錯 | 還有次數就修；用完就改寫句子或請人聽 |
| UNVERIFIED | 沒有模型，沒檢查讀音 | 如實告知，不可說成通過 |

告訴使用者哪些句子要聽、聽哪個字。**不要說「全部念對」**：檢查只涵蓋破音字表與常錯字表，而且仍會漏（見下）。

### 4. 記住修正

自動修正成功的詞會寫進錯誤庫，同一組引擎＋模型＋聲音下次直接套用。使用者聽完後補上結論：

```powershell
python $S library good "行業" "航業" --engine fish --model s2.1-pro --voice my-voice
python $S library bad  "行業" "航業" --engine fish --model s2.1-pro --voice my-voice
python $S library add  "橫向" "衡向" --engine fish --model s2.1-pro --voice my-voice
python $S library list
python $S library import-subtutor pron-errors.json
```

錯誤庫預設在 `~/.voice-advisor`。**雲端容器每次重置都會清空**，要用環境變數 `VOICE_ADVISOR_HOME` 指到會保留的資料夾（例如 agent 自己的 memory 資料夾）。

## 讓聲音更自然

- 同音字優先於拼音標記：Fish 的標記會造成停頓、蓋掉連續變調。
- 只改念錯的字，不要整句換字。
- 改寫後仍不順，就改句子避開那個詞（「量了一下」→「測了一下」）。
- 一句一次合成，句子長度相近；同一支作品固定同一個聲音與模型。

## 限制

- 48 組對照音檔：念錯的抓到 35 句 FAIL、10 句 REVIEW、漏 3 句；念對的誤判 FAIL 2 句。純聲調差異（量 liang2／liang4、假 jia3／jia4）最容易漏。
- 「銀行」用這個方法分不出對錯，最多標 REVIEW。
- 不檢查「一、不」的變調、輕聲，也不檢查表外的字和英文。
- 判讀以台灣讀音為準。

原理、門檻來源與擴充詞表的方法見 [references/method.md](references/method.md)。

## 環境實測筆記（2026-12-23，Linux VM）
- 系統 Python 常被 PEP 668 鎖住裝不了套件，或缺 `faster-whisper` 只能跑輕量模式。完整模式請用 venv 的 Python 執行本技能（先在 venv 裝 `requirements.txt`），`doctor` 要用同一個 Python 跑才準。
- 首次 `check` 會下載約 480 MB 模型（實測約 2 分鐘）；之後 CPU 檢查一句約 15–20 秒。句數多時先把這個時間算進去，不要逐句等。
- 下載時出現 Hugging Face 未登入警告是正常的，不影響結果。
- 報告裡的 `rival` 是「最強的競爭讀音」，不是實際聽到的讀音；判定看 `margin`（正確讀音代表字分數減競爭讀音分數，正值越大越確定）與 `verdict`。
- 錯誤庫務必用 `VOICE_ADVISOR_HOME` 指到持久目錄，雲端容器重置會清掉預設的 `~/.voice-advisor`。
- 輕聲實例（2026-12-23）：Fish 凱文大叔音色把輕聲「著」念成「住」（zhu4），換同音字「遮」（一聲）仍不自然，拼音標記 `<|phoneme_start|>zhe5<|phoneme_end|>` 最好。用 `library add "著" "<|phoneme_start|>zhe5<|phoneme_end|>"` 記給該聲音後，plan 只會套用在判讀為 zhe5 的位置，「著名／著作」不受影響（已驗證）。
