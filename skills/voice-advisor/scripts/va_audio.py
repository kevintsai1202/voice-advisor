# -*- coding: utf-8 -*-
"""音檔層：波形檢查、破音字讀音評分、自動重生與修正、音量拉平。

讀音評分（移植自 SubTutor 語音品管與 tts-pronunciation-check）：把要檢查的字分別換成「正確讀音的同音字」與「其他讀音的同音字」，
用 Whisper-small 算同一段音檔對兩種句子的對數機率。兩句都不是原詞，語言模型不會偏袒其中一邊，差值（margin）比的就是發音。
"""
import json
import math
import re
import shutil
import subprocess
import wave
from pathlib import Path

import numpy as np

import va_core as core

RATE = 16000
FAIL_MARGIN, REVIEW_MARGIN = -3.0, 1.0      # 沿用 SubTutor 經人耳校正的門檻
CONFUSABLE_REVIEW = 0.0                     # 常錯字的 REVIEW 門檻較寬
ORDER = {"pass": 0, "unverified": 1, "review": 2, "fail": 3}   # 越小越好


def decode(path):
    """解成 16 kHz 單聲道 float32。有 ffmpeg 就用它；沒有時只支援 16-bit PCM wav。"""
    if shutil.which("ffmpeg"):
        r = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(RATE), "-"],
                           capture_output=True, timeout=120)
        if r.returncode:
            raise RuntimeError(f"無法解碼 {path}：{r.stderr.decode('utf-8', 'replace')[:200]}")
        return np.frombuffer(r.stdout, dtype="<f4")
    with wave.open(str(path), "rb") as f:
        if f.getsampwidth() != 2:
            raise RuntimeError("沒有 ffmpeg 時只能讀 16-bit wav")
        x = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1, f.getnchannels()).mean(1) / 32768
        n = int(len(x) * RATE / f.getframerate())
        return np.interp(np.arange(n) * f.getframerate() / RATE, np.arange(len(x)), x).astype(np.float32)


# ---------- 波形 ----------
def check_wave(path, text=""):
    """檢查破音、尾端截斷、沒有語音、句中長停頓、語速異常。門檻來自 SubTutor 第 0 期量測。"""
    x, issues = decode(path), []
    n = len(x) // 160                                       # 10 ms 一格
    add = lambda code, level, value: issues.append(dict(code=code, level=level, value=round(float(value), 2)))  # noqa: E731
    db = 20 * np.log10(np.sqrt(np.mean(x[:n * 160].reshape(n, 160) ** 2, axis=1) + 1e-12)) if n else np.zeros(0)
    idx = np.nonzero((db > np.percentile(db, 95) - 35) & (db > -60))[0] if n else np.zeros(0, int)
    if len(idx) < 30:
        add("no-speech", "fail", len(idx) * 0.01)
    else:
        clip = np.mean(np.abs(x) >= 0.99)
        tail_db = db[max(0, n - 4):].max() - np.median(db[idx])
        gap = np.diff(idx).max() * 0.01
        chars = len(re.sub(r"[^\w]", "", re.sub(r"[A-Za-z]+", lambda m: "x" * max(1, len(m.group()) // 2), text)))
        rate = chars / ((idx[-1] - idx[0] + 1) * 0.01)
        if clip > 0.001:
            add("clipping", "fail", clip * 100)
        if tail_db > -12 and (n - 1 - idx[-1]) * 0.01 < 0.03:
            add("cut-off", "fail", tail_db)
        if gap > 1.5:
            add("long-pause", "review", gap)
        if chars and not 2.0 <= rate <= 7.0:
            add("speech-rate", "review", rate)
    levels = {i["level"] for i in issues}
    return dict(verdict="fail" if "fail" in levels else "review" if levels else "pass", issues=issues, seconds=round(len(x) / RATE, 2))


# ---------- 讀音 ----------
class WhisperScorer:
    """CTranslate2 INT8 的 Whisper-small（不需要 PyTorch）。第一次使用會下載約 480 MB 模型。"""

    def __init__(self, threads=4, model="small"):
        from faster_whisper import WhisperModel
        self.wm = WhisperModel(model, device="cpu", compute_type="int8", cpu_threads=threads)
        tok = self.wm.hf_tokenizer
        self.prefix = [tok.token_to_id(t) for t in ("<|startoftranscript|>", "<|zh|>", "<|transcribe|>", "<|notimestamps|>")]
        self.silence = self._encode(np.zeros(RATE, np.float32))[0]     # 靜音編碼只算一次

    def load(self, path):
        """音檔過編碼器；超過 30 秒（Whisper 視窗上限）回 None。"""
        x = decode(path)
        return None if len(x) > 30 * RATE else self._encode(x)

    def _encode(self, x):
        """樣本 → (編碼結果, 有效影格數)。"""
        import ctranslate2
        feat, size = self.wm.feature_extractor(x), self.wm.feature_extractor.nb_max_frames
        frames = min(feat.shape[-1], size)
        feat = np.pad(feat[:, :size], ((0, 0), (0, size - frames))).astype(np.float32)
        return self.wm.model.encode(ctranslate2.StorageView.from_array(np.ascontiguousarray(feat[None]))), int(frames)

    def score(self, enc, texts):
        """每個句子在這段音檔下的總對數機率，扣掉 lm_weight × 靜音時的分數（消除語言模型對罕見字的偏見）。"""
        real, silent, w = self._raw(enc, texts), self._raw((self.silence, enc[1]), texts), core.table("calibration.json")["lm_weight"]
        return {t: real[t] - w * silent[t] for t in real}

    def _raw(self, enc, texts):
        """未校正的總對數機率。"""
        out = {}
        for t in dict.fromkeys(texts):
            ids = self.wm.hf_tokenizer.encode(t, add_special_tokens=False).ids
            r = self.wm.model.align(enc[0], self.prefix, [ids], enc[1])[0]
            out[t] = sum(math.log(max(float(p), 1e-12)) for p in r.text_token_probs)
        return out


def make_scorer(threads=4):
    """載入評分器；沒裝 faster-whisper 時回 None（輕量模式）。"""
    try:
        return WhisperScorer(threads)
    except ImportError:
        return None


def check_pron(path, item, scorer):
    """檢查一句裡每個目標字的讀音。一律用原文（item['text']）比對，改寫過的句子也一樣。
    verdict：pass／review／fail／unverified（沒有模型、無法確認）。沒有代表字可比的字：非預設讀音標 review，預設讀音只記為 skipped。"""
    targets, text = item["targets"], item["text"]
    if not targets:
        return dict(verdict="pass", items=[])
    if scorer is None:
        return dict(verdict="unverified", items=[], note="沒有讀音模型，需人耳確認：" + "".join(t["char"] for t in targets))
    enc = scorer.load(path)
    if enc is None:
        return dict(verdict="review", items=[], note="超過 30 秒，未檢查；請切句")
    sub = lambda t, c: text[:t["pos"]] + c + text[t["pos"] + 1:]  # noqa: E731
    k = PROXIES
    S = scorer.score(enc, [sub(t, c) for t in targets for cs in [t["right_proxies"], *t["rivals"].values()] for c in cs[:k]])
    cal, items = core.table("calibration.json"), []
    val = lambda t, c: S[sub(t, c)] + cal["proxy_bias"].get(c, 0.0)  # noqa: E731
    for t in targets:
        base = dict(pos=t["pos"], char=t["char"], expected=t["expected"], word=t["word"])
        rivals = [(max(val(t, c) for c in cs[:k]), r) for r, cs in t["rivals"].items() if cs]
        if not t["right_proxies"] or not rivals:
            default = core.table("polyphones.json").get(t["char"], {}).get("default")
            items.append(dict(base, verdict="skipped" if t["expected"] == default else "review", note="unchecked"))
            continue
        other, heard = max(rivals)
        m = round(max(val(t, c) for c in t["right_proxies"][:k]) - other, 2)
        conf = t["source"] == "confusable"
        v = "fail" if m < FAIL_MARGIN else "review" if m < (CONFUSABLE_REVIEW if conf else REVIEW_MARGIN) else "pass"
        shaky = t["word"] and cal["unreliable"].get(t["word"]) == t["pos"] - t["start"]
        if v == "fail" and (t.get("weak") or shaky):
            v = "review"
        items.append(dict(base, heard=heard, margin=m, verdict=v))
    vs = {i["verdict"] for i in items}
    return dict(verdict="fail" if "fail" in vs else "review" if "review" in vs else "pass", items=items)


PROXIES = 1      # 每個讀音用幾個代表字評分；實測 2、3 個沒有比較準又比較慢


def check(path, item, scorer):
    """波形＋讀音。波形不合格就不跑讀音（音檔要重生）。"""
    w = check_wave(path, item["text"])
    p = check_pron(path, item, scorer) if w["verdict"] != "fail" else dict(verdict="unverified", items=[], note="波形不合格，未檢查讀音")
    verdict = max(w["verdict"], p["verdict"], key=ORDER.get)
    return dict(id=item["id"], audio=str(path), payload=item["payload"], verdict=verdict, wave=w, pron=p)


def failed_positions(result):
    """判定念錯的字的位置。"""
    return [i["pos"] for i in result["pron"]["items"] if i["verdict"] == "fail"]


def learn(item, result, library):
    """原字念錯、換寫法後通過的詞寫進錯誤庫（預先改寫的不算，因為不知道原字會不會念錯）；回新增的 [(詞, 寫法)]。"""
    ok = {i["pos"] for i in result["pron"]["items"] if i["verdict"] == "pass"}
    out = []
    for t in item["targets"]:
        if t["fix"] >= 0 and not t["proactive"] and t["pos"] in ok and t["word"]:
            k = t["pos"] - t["start"]
            speak = t["word"][:k] + t["fixes"][t["fix"]] + t["word"][k + 1:]
            library.add(t["word"], speak, item["engine"], item["model"], item["voice"])
            out.append((t["word"], speak))
    return out


def _rank(r):
    """版本好壞：先比判定，再比最差的 margin。"""
    return ORDER[r["verdict"]], -min([i["margin"] for i in r["pron"]["items"] if "margin" in i] or [0])


def produce(item, synth, out_dir, scorer, max_takes=4, library=None):
    """一句的完整迴圈：合成 → 檢查 → 念錯就換寫法、波形壞就原樣重生 → 最多 max_takes 次，回最好的版本。
    synth(payload, 輸出路徑) 由呼叫端提供。review 不重生（重抽通常不會變好），交給人聽。"""
    out_dir, takes = Path(out_dir), []
    for n in range(1, max_takes + 1):
        path = out_dir / f"{item['id']}.take{n}.wav"
        synth(item["payload"], path)
        r = check(path, item, scorer)
        r["take"] = n
        takes.append(r)
        if r["verdict"] != "fail":
            if library:
                r["learned"] = learn(item, r, library)
            break
        bad = failed_positions(r)
        if bad and not core.next_fix(item, bad):
            break                                           # 寫法都試完了
    best = min(takes, key=_rank)
    return dict(best, takes=[{k: t[k] for k in ("take", "audio", "payload", "verdict")} for t in takes])


def level(src, dst, target=-16.0):
    """把響度拉到 target LUFS（兩段式 loudnorm，線性增益；峰值上限 -1.5 dBTP）。"""
    f = f"loudnorm=I={target}:TP=-1.5:LRA=11"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(src), "-af", f + ":print_format=json", "-f", "null", "-"],
                       capture_output=True, check=True)
    found = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr.decode("utf-8", "replace"))   # JSON 之後可能還有其他輸出
    if not found:
        raise RuntimeError("ffmpeg 沒有回傳響度量測結果")
    m = json.loads(found[-1])
    f += (f":measured_I={m['input_i']}:measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}"
          f":measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(src), "-af", f, "-ar", "44100", str(dst)], check=True)
