# -*- coding: utf-8 -*-
"""文字層測試：破音字判讀、改寫、修正迴圈、錯誤庫（不需要模型與網路）。"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent / "skills/voice-advisor"
sys.path.insert(0, str(ROOT / "scripts"))
import va_core as core  # noqa: E402


def item(text, engine="plain", policy="minimal", **kw):
    """建一句的計畫。"""
    return core.plan_line({"id": "t", "text": text}, engine=engine, policy=policy, **kw)


def reading(it, ch):
    """取某字判定的讀音。"""
    return next(t["expected"] for t in it["targets"] if t["char"] == ch)


@pytest.mark.parametrize("text,ch,exp", [
    ("我去銀行領錢", "行", "hang2"), ("他的步行速度很快", "行", "xing2"), ("她在會計部門上班", "會", "kuai4"),
    ("明天召開大會計劃討論", "會", "hui4"), ("請再重新開始一次", "重", "chong2"), ("昨晚睡了一覺", "覺", "jiao4"),
    ("用尺量一下桌子", "量", "liang2"), ("這個很便宜", "便", "pian2"), ("一行程式就搞定", "行", "hang2")])
def test_phrase_reading(text, ch, exp):
    assert reading(item(text), ch) == exp


def test_ambiguous_goes_to_pending():
    """同長度的詞互相衝突（進行／行業）或詞庫沒有，都要請 LLM 判讀，不能猜。"""
    it = item("我們正在進行業務整合")
    assert it["status"] == "pending"
    p = it["pending"][0]
    assert (p["char"], set(p["candidates"])) == ("行", {"xing2", "hang2"})
    assert item("那一行寫錯了")["status"] == "pending"


def test_decision_resolves_and_validates():
    it = item("那一行寫錯了", decisions={2: "hang2"})
    assert it["status"] == "ready" and reading(it, "行") == "hang2"
    with pytest.raises(ValueError):
        item("那一行寫錯了", decisions={2: "zhong4"})


def test_decision_overrides_phrase():
    assert reading(item("他會將領到的錢存起來", decisions={2: "jiang1"}), "將") == "jiang1"


def test_minimal_keeps_text_proactive_rewrites_non_default():
    assert item("我去銀行領錢")["payload"] == "我去銀行領錢"
    assert item("我去銀行領錢", policy="proactive")["payload"] == "我去銀航領錢"
    assert item("他的步行速度很快", policy="proactive")["payload"] == "他的步行速度很快"


def test_markup_preserved_for_fish_and_stripped_for_plain():
    raw = "[calm] 我去銀行領錢。(break)"
    it = item(raw, "fish", "proactive")
    assert it["payload"] == "[calm] 我去銀航領錢。(break)" and it["text"] == "我去銀行領錢。"
    assert item(raw, "plain")["payload"] == "我去銀行領錢。"


def test_azure_uses_sub_alias_and_escapes():
    it = item("A&B 銀行", "azure", "proactive")
    assert it["payload"] == 'A&amp;B <sub alias="銀航">銀行</sub>'


def test_next_fix_order_then_human():
    """FAIL → 依序換同音字、（Fish）拼音標記，用完就交給人。"""
    it = item("我去銀行領錢", "fish")
    pos = 3
    seen = []
    while core.next_fix(it, [pos]):
        seen.append(it["payload"])
    assert seen[0] == "我去銀航領錢" and seen[-1] == "我去銀<|phoneme_start|>hang2<|phoneme_end|>領錢"
    assert len(set(seen)) == len(seen) and it["status"] == "human"


def test_library_scoped_to_voice_and_applied(tmp_path):
    lib = core.Library(tmp_path / "lib.json")
    lib.add("橫向", "衡向", engine="fish", model="s2", voice="narrator")
    kw = dict(library=lib, model="s2")
    assert item("橫向比較", "fish", voice="narrator", **kw)["payload"] == "衡向比較"
    assert item("橫向比較", "fish", voice="other", **kw)["payload"] == "橫向比較"


def test_library_bad_fix_is_skipped(tmp_path):
    lib = core.Library(tmp_path / "lib.json")
    lib.add("橫向", "衡向", engine="fish")
    lib.add("橫向", "恆向", engine="fish")
    lib.mark("橫向", "恆向", False, engine="fish")
    assert item("橫向比較", "fish", library=lib)["payload"] == "衡向比較"


def test_failed_library_fix_is_dropped_in_line(tmp_path):
    lib = core.Library(tmp_path / "lib.json")
    lib.add("銀行", "銀杭", engine="fish")
    it = item("我去銀行領錢", "fish", library=lib)
    assert it["payload"] == "我去銀杭領錢"
    core.next_fix(it, [3])
    assert it["payload"] == "我去銀航領錢"


def test_import_subtutor(tmp_path):
    src = tmp_path / "pron-errors.json"
    src.write_text(json.dumps({"entries": [
        {"term": "橫幅", "voice": "narrator", "model": "s2", "seed": "x", "wrongAs": [], "fixes": [{"speak": "衡幅", "ok": None}]},
        {"term": "停用", "voice": "narrator", "model": "s2", "disabled": True, "fixes": [{"speak": "挺用", "ok": None}]}]}), encoding="utf-8")
    lib = core.Library(tmp_path / "lib.json")
    assert lib.import_subtutor(src) == 1
    assert lib.table("fish", "s2", "narrator") == {"橫幅": "衡幅"}


def test_lexicon_overrides():
    it = item("重樓是一種藥材", lexicon={"重樓": "chong2 lou2"})
    assert reading(it, "重") == "chong2"


def test_all_table_words_resolve_consistently():
    """詞庫自我檢查：每個詞單獨輸入時，該字要判成它登記的讀音。"""
    bad = []
    for ch, ent in core.table("polyphones.json").items():
        for r, words in ent["words"].items():
            for w in words:
                got = [t["expected"] for t in item(w)["targets"] if t["char"] == ch]
                if not got or set(got) != {r}:
                    bad.append((ch, r, w, got))
    assert not bad


def test_cli_plan_decide_roundtrip(tmp_path):
    lines, plan, dec = tmp_path / "l.json", tmp_path / "p.json", tmp_path / "d.json"
    lines.write_text(json.dumps([{"id": "a", "text": "那一行寫錯了"}]), encoding="utf-8")
    cmd = [sys.executable, str(ROOT / "scripts/va.py"), "--home", str(tmp_path), "plan", "--in", str(lines), "--out", str(plan), "--engine", "fish"]
    assert subprocess.run(cmd).returncode == 3
    dec.write_text(json.dumps([{"id": "a", "pos": 2, "reading": "hang2"}]), encoding="utf-8")
    assert subprocess.run(cmd + ["--decisions", str(dec)]).returncode == 0
    assert json.loads(plan.read_text(encoding="utf-8"))["lines"][0]["status"] == "ready"


def test_decision_keeps_confusable_rivals():
    t = item("知識就是力量", decisions={1: "shi4"})["targets"][0]
    assert t["source"] == "confusable" and t["rivals"]


# ---------- SubTutor 預設表 ----------
DEFAULTS = core.table("default_rewrites.json") if (ROOT / "data/default_rewrites.json").exists() else {}


def test_default_rewrites_apply_to_any_voice(tmp_path):
    lib = core.Library(tmp_path / "lib.json", defaults=DEFAULTS)
    assert len(DEFAULTS) == 23
    assert item("橫向比較民調", "fish", voice="任何聲音", library=lib)["payload"] == "衡向比較民掉"
    assert item("橫向比較民調", "azure", library=lib)["payload"].startswith('<sub alias="衡向">橫向</sub>')


def test_user_library_beats_defaults(tmp_path):
    lib = core.Library(tmp_path / "lib.json", defaults=DEFAULTS)
    lib.add("橫向", "恆向", engine="fish", voice="a")
    assert item("橫向", "fish", voice="a", library=lib)["payload"] == "恆向"
    assert item("橫向", "fish", voice="b", library=lib)["payload"] == "衡向"


def test_default_can_be_disabled_per_voice(tmp_path):
    lib = core.Library(tmp_path / "lib.json", defaults=DEFAULTS)
    assert lib.mark("橫向", "衡向", False, engine="fish", voice="a")
    assert item("橫向", "fish", voice="a", library=lib)["payload"] == "橫向"
    assert item("橫向", "fish", voice="b", library=lib)["payload"] == "衡向"


@pytest.mark.parametrize("text,ch,exp", [
    ("這是常識", "識", "shi4"), ("自我意識", "識", "shi4"), ("剪頭髮", "髮", "fa3"), ("質量很好", "質", "zhi2"),
    ("他被當成人質", "質", "zhi4"), ("我和你", "和", "he2"), ("這是稽查員", "稽", "ji1"), ("來一份炸雞", "炸", "zha2"),
    ("炸彈爆炸", "炸", "zha4"), ("左右對稱", "稱", "chen4"), ("他答應了", "答", "da1")])
def test_subtutor_readings_are_builtin(text, ch, exp):
    assert reading(item(text), ch) == exp


def test_cli_uses_defaults_unless_disabled(tmp_path):
    (tmp_path / "l.json").write_text(json.dumps([{"id": "a", "text": "橫幅"}]), encoding="utf-8")
    cmd = [sys.executable, str(ROOT / "scripts/va.py"), "--home", str(tmp_path), "plan", "--in", str(tmp_path / "l.json"), "--out", str(tmp_path / "p.json")]
    get = lambda: json.loads((tmp_path / "p.json").read_text(encoding="utf-8"))["lines"][0]["payload"]  # noqa: E731
    assert subprocess.run(cmd).returncode == 0 and get() == "衡幅"
    assert subprocess.run(cmd + ["--no-defaults"]).returncode == 0 and get() == "橫幅"


@pytest.mark.parametrize("text,decisions", [
    ("他說服務很好", None), ("通知居民調整時間", {4: "tiao2"}), ("經過大量測試", {3: "liang4"})])
def test_rewrite_skipped_when_it_crosses_words(tmp_path, text, decisions):
    """「居民調整」裡的「民調」不是民調：讀音和該詞本身不同時不能套用改寫。"""
    lib = core.Library(tmp_path / "lib.json", defaults=DEFAULTS)
    assert item(text, library=lib, decisions=decisions)["payload"] == text


def test_rewrite_still_applies_to_real_word(tmp_path):
    lib = core.Library(tmp_path / "lib.json", defaults=DEFAULTS)
    assert item("他說服了大家看民調", library=lib)["payload"] == "他稅服了大家看民掉"
