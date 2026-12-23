# voice-advisor：中文 AI 配音破音字把關

讓 Muse、Claude Code 等 AI agent 做中文配音時，把破音字念對。

AI 配音常把「行業」念成「形業」、「量一下」念成「亮一下」。用 Whisper 轉文字檢查沒有用，因為它會自動把錯音修成通順的詞，文字看起來全對。這個技能改用聲學評分，直接比較音檔「像哪個音」。

## 它做什麼

1. **合成前**：用 134 個破音字的台灣讀音詞庫判讀，判不出來的交給 agent 依上下文決定，再改寫成 TTS 念得對的寫法。字幕仍用原文。
2. **合成後**：檢查每個破音字的讀音，以及破音、截斷、長停頓。
3. **念錯時**：自動換同音字重新合成，並記住這個聲音的錯誤。

支援 Fish Audio、Azure（SSML），以及 Edge、OpenAI、Gemini 等只收純文字的引擎。

## 安裝到 Muse

把這句話傳給 Muse：

> 請安裝這個技能：https://github.com/kevintsai1202/voice-advisor 。只把 skills/voice-advisor 資料夾裝進你的自訂技能目錄，裝完執行 scripts/va.py doctor，告訴我可以用完整模式還是輕量模式。

## 安裝到 Claude Code

```powershell
git clone https://github.com/kevintsai1202/voice-advisor
Copy-Item -Recurse voice-advisor/skills/voice-advisor "$HOME/.claude/skills/voice-advisor"
```

## 兩種模式

| 模式 | 需要 | 能力 |
|---|---|---|
| 完整 | Python 3.11+、ffmpeg、`faster-whisper`，首次下載約 480 MB 模型 | 改寫、驗證讀音、自動修正 |
| 輕量 | Python 3.11+（檢查波形另需 `numpy`） | 只在合成前改寫；讀音標為「未驗證」 |

自動修正會重複合成，會用掉 TTS 額度（每句預設最多 4 次）。

## 準確度

48 組念對／念錯的音檔（2026-12-23）：

| | 判定念錯 | 請人試聽 | 判定通過 |
|---|---|---|---|
| 實際念錯 | 35 | 10 | 3 |
| 實際念對 | 2 | 5 | 41 |

評分參數參考過這批音檔，換成新聲音時可能較不準。只差聲調的字最容易漏，「銀行」用這個方法分不出對錯。重要的作品仍要用人耳聽過。

## 使用範例

裝好後直接說：「幫這段旁白配音，破音字要念對。」

技能說明在 [SKILL.md](skills/voice-advisor/SKILL.md)，原理與維護方式在 [method.md](skills/voice-advisor/references/method.md)。

## 開發

```powershell
pip install pytest numpy
python -m pytest tests
```

## 授權

MIT。同音字表由 [g2pW](https://github.com/GitYCC/g2pW)、[pypinyin](https://github.com/mozillazg/python-pinyin) 與 [jieba](https://github.com/fxsjy/jieba) 的資料整理而成。

## 環境筆記（2026-12-23 實測）

- 系統 Python 缺 `faster-whisper` 或被 PEP 668 鎖住時，用 venv 的 Python 裝 `requirements.txt` 並執行技能，`doctor` 也要用同一個 Python。
- 首次檢查下載約 480 MB 模型（約 2 分鐘），之後 CPU 檢查一句約 15–20 秒。
- 報告欄位 `rival` 是最強競爭讀音，判定看 `margin` 與 `verdict`。
