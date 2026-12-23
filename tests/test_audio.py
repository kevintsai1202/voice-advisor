# -*- coding: utf-8 -*-
"""音檔層測試：波形、讀音判定、選版本、自動修正迴圈（用假評分器，不載入模型）。"""
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent / "skills/voice-advisor"
sys.path.insert(0, str(ROOT / "scripts"))
import va_audio as audio  # noqa: E402
import va_core as core  # noqa: E402


def write_wav(path, x, rate=16000):
    """寫 16-bit 單聲道 wav。"""
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(rate)
        f.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def tone(sec, amp=0.3):
    return amp * np.sin(2 * np.pi * 220 * np.arange(int(sec * 16000)) / 16000)


def test_wave_flags(tmp_path):
    sil = np.zeros(3200)
    cases = {"ok": (np.concatenate([sil, tone(1.5), sil]), None), "silent": (np.zeros(16000), "no-speech"),
             "cut": (np.concatenate([sil, tone(1.5)]), "cut-off"), "clip": (np.concatenate([sil, tone(1.5, 3), sil]), "clipping")}
    for name, (x, code) in cases.items():
        write_wav(tmp_path / f"{name}.wav", x)
        r = audio.check_wave(tmp_path / f"{name}.wav", "一二三四五六")
        assert (r["verdict"] == "pass") if code is None else code in [i["code"] for i in r["issues"]], (name, r)


class FakeScorer:
    """假評分器：句子含 good 給高分、含 bad 給低分。"""
    def __init__(self, heard):
        self.heard = heard

    def load(self, path):
        return object()

    def score(self, enc, texts):
        return {t: (0.0 if self.heard in t else -10.0) for t in texts}


def test_pron_verdicts():
    it = core.plan_line({"id": "a", "text": "這個行業很大"}, engine="plain")
    assert audio.check_pron("x", it, FakeScorer("航"))["verdict"] == "pass"
    bad = audio.check_pron("x", it, FakeScorer("形"))
    assert bad["verdict"] == "fail" and bad["items"][0]["pos"] == 2


def test_no_proxy_is_review_not_pass():
    """沒有代表字可比時不能回報通過（舊技能的漏洞）。"""
    it = core.plan_line({"id": "a", "text": "這個行業很大"}, engine="plain")
    it["targets"][0].update(right_proxies=[])
    r = audio.check_pron("x", it, FakeScorer("航"))
    assert r["verdict"] == "review" and r["items"][0]["note"] == "unchecked"


def test_without_model_is_unverified():
    it = core.plan_line({"id": "a", "text": "這個行業很大"}, engine="plain")
    assert audio.check_pron("x", it, None)["verdict"] == "unverified"
    it2 = core.plan_line({"id": "a", "text": "今天天氣真好"}, engine="plain")
    assert audio.check_pron("x", it2, None)["verdict"] == "pass"


def test_loop_rewrites_until_pass_and_learns(tmp_path):
    """第一版念錯 → 自動換同音字重生 → 通過 → 寫進錯誤庫。"""
    it = core.plan_line({"id": "a", "text": "這個行業很大"}, engine="fish")
    sent = []

    def synth(payload, out):
        sent.append(payload)
        write_wav(out, np.concatenate([np.zeros(3200), tone(1.5), np.zeros(3200)]))
        Path(str(out) + ".txt").write_text(payload, encoding="utf-8")

    class S(FakeScorer):
        def load(self, path):
            self.heard = "航" if "航" in Path(str(path) + ".txt").read_text(encoding="utf-8") else "形"
            return object()

    lib = core.Library(tmp_path / "lib.json")
    r = audio.produce(it, synth, tmp_path, S(""), max_takes=4, library=lib)
    assert r["verdict"] == "pass" and sent == ["這個行業很大", "這個航業很大"]
    assert lib.table("fish", "", "") == {"行業": "航業"}


def test_loop_keeps_best_and_stops_at_limit(tmp_path):
    it = core.plan_line({"id": "a", "text": "這個行業很大"}, engine="fish")
    synth = lambda p, out: write_wav(out, np.concatenate([np.zeros(3200), tone(1.5), np.zeros(3200)]))  # noqa: E731
    r = audio.produce(it, synth, tmp_path, FakeScorer("形"), max_takes=3)
    assert r["verdict"] == "fail" and len(r["takes"]) == 3 and Path(r["audio"]).is_file()


def test_unreliable_word_is_review_and_bias_applied():
    """「銀行」的代表字分不出對錯：只標 REVIEW，不觸發重生；「胼」有固定補分。"""
    it = core.plan_line({"id": "a", "text": "我去銀行領錢"})
    assert audio.check_pron("x", it, FakeScorer("形"))["verdict"] == "review"

    class Flat(FakeScorer):
        def score(self, enc, texts):
            return dict.fromkeys(texts, 0.0)
    r = audio.check_pron("x", core.plan_line({"id": "a", "text": "這個很便宜"}), Flat(""))
    assert r["items"][0]["margin"] == 8.0


def test_level_reaches_target(tmp_path):
    """音量拉平要真的到目標響度（實跑 ffmpeg）。"""
    write_wav(tmp_path / "a.wav", tone(4, 0.02))
    audio.level(tmp_path / "a.wav", tmp_path / "b.wav", -16)
    log = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(tmp_path / "b.wav"), "-af", "ebur128", "-f", "null", "-"],
                         capture_output=True).stderr.decode("utf-8", "replace")
    assert abs(float(log.split("I:")[-1].split("LUFS")[0]) + 16) < 1
