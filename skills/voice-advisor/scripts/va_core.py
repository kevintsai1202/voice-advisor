# -*- coding: utf-8 -*-
"""文字層：判斷破音字該念什麼、改寫成各 TTS 引擎念得對的寫法、管理讀音錯誤庫。只用標準函式庫。

名詞：
- raw：原稿（可含 Fish 的 [語氣]、<標籤>、(break)）；text：去掉標記後真正要念的字，所有 pos 都是 text 的位置。
- target：要檢查的字。expected＝正確讀音（數字調拼音）；fixes＝依序可試的改寫；fix＝目前用第幾個（-1＝原字）。
- payload：實際送給 TTS 的文字；字幕永遠用 text。
"""
import json
import re
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

DATA = Path(__file__).resolve().parent.parent / "data"
ENGINES = ("fish", "azure", "plain")     # plain：Edge、OpenAI、Gemini 等只能靠換字的引擎
MAX_HOMOPHONES = 3                       # 每個字最多試幾個同音字
MARKUP = re.compile(r"<\|phoneme_start\|>.*?<\|phoneme_end\|>|\[[^\]]*\]|<[^>]+>|\((?:break|long-break|breath|laugh)[^)]*\)")


@lru_cache(maxsize=None)
def table(name):
    """讀 data/ 下的 JSON 表（去掉 _ 開頭的說明鍵）。"""
    d = json.loads((DATA / name).read_text(encoding="utf-8"))
    return {k: v for k, v in d.items() if not k.startswith("_")}


def homophones(reading):
    """某讀音的同音字清單（越前面越常用）；沒有就回空清單。"""
    return table("homophones.json").get(reading, [])


def strip_markup(raw):
    """去掉標記與頭尾空白；回 (text, 每個字在 raw 的位置)。"""
    keep, pos = [], 0
    for m in MARKUP.finditer(raw):
        keep += range(pos, m.start())
        pos = m.end()
    keep += range(pos, len(raw))
    while keep and raw[keep[0]].isspace():
        keep.pop(0)
    while keep and raw[keep[-1]].isspace():
        keep.pop()
    return "".join(raw[i] for i in keep), keep


# ---------- 判讀 ----------
def _word_hits(text, ch, words):
    """找出詞庫中的詞在句子裡的命中：{字的位置: [(詞長, 讀音, 起點, 詞)]}。"""
    hits = {}
    for reading, ws in words.items():
        for w in ws:
            start = text.find(w)
            while start >= 0:
                for k, c in enumerate(w):
                    if c == ch:
                        hits.setdefault(start + k, []).append((len(w), reading, start, w))
                start = text.find(w, start + 1)
    return hits


def _target(pos, ch, expected, others, source, word=None, start=None):
    """組出一個破音字的檢查目標。"""
    return dict(pos=pos, char=ch, expected=expected, source=source, word=word, start=start,
                right_proxies=[c for c in homophones(expected) if c != ch][:MAX_HOMOPHONES],
                rivals={r: [c for c in homophones(r) if c != ch][:MAX_HOMOPHONES] for r in others if r != expected})


def analyze(text, decisions=None, lexicon=None):
    """判斷每個高風險字的讀音。優先序：人／LLM 的判讀 > 專案詞典 > 內建詞庫（長詞優先）> 預設讀音。
    回 (targets, pending, assumed)：pending＝判不出來、要 LLM 依上下文決定的字；assumed＝沒有詞庫依據、採常見讀音的字。"""
    poly, targets, pending, assumed = table("polyphones.json"), [], [], []
    decisions = {int(k): v for k, v in (decisions or {}).items()}
    forced = {}                                        # 專案詞典：位置 → (讀音, 起點, 詞)
    for w in sorted(lexicon or {}, key=len):           # 長詞後寫，蓋掉短詞
        rs = lexicon[w].split()
        if len(rs) != len(w):
            raise ValueError(f"專案詞典「{w}」的讀音數與字數不同")
        for m in re.finditer(re.escape(w), text):
            for k, r in enumerate(rs):
                forced[m.start() + k] = (r, m.start(), w)
    for pos in decisions:
        if not 0 <= pos < len(text):
            raise ValueError(f"判讀位置 {pos} 超出句子範圍")
    hits = {ch: _word_hits(text, ch, poly[ch]["words"]) for ch in set(text) if ch in poly}
    for i, ch in enumerate(text):
        ent = poly.get(ch)
        readings = list(dict.fromkeys([ent["default"], *ent["words"]])) if ent else []
        found = sorted(hits.get(ch, {}).get(i, []), key=lambda h: -h[0])
        top = [h for h in found if h[0] == found[0][0]] if found else []
        if i in decisions:
            r = decisions[i]
            if any(h[0] == i and h[2]["right"] == r for h in confusable_hits(text)):
                continue                               # 常錯字表已有同一個讀音，沿用它的比對對象
            if readings and r not in readings:
                raise ValueError(f"「{ch}」沒有 {r} 這個讀音，可選：{readings}")
            same = next((h for h in found if h[1] == r), None)      # 有對應的詞就記下，之後才能寫進錯誤庫
            targets.append(_target(i, ch, r, readings, "decision", same and same[3], same and same[2]))
        elif i in forced:
            r, start, w = forced[i]
            if ent or r != "-":
                targets.append(_target(i, ch, r, readings, "lexicon", w, start))
        elif not ent:
            continue
        elif len({h[1] for h in top}) == 1:
            _, r, start, w = top[0]
            targets.append(_target(i, ch, r, readings, "phrase", w, start))
        elif top or ent["ask"]:
            pending.append(dict(pos=i, char=ch, context=text[max(0, i - 8):i] + "【" + ch + "】" + text[i + 1:i + 9],
                                candidates={r: ent["words"].get(r, [])[:3] for r in readings}))
        else:
            assumed.append(f"{ch}@{i}={ent['default']}")
    done = {t["pos"] for t in targets}
    for pos, ch, ent, key, start in confusable_hits(text):
        if pos not in done:
            targets.append(dict(pos=pos, char=ch, expected=ent["right"], source="confusable", word=key, start=start,
                                right_proxies=ent["right_proxies"], rivals={r: [c] for r, c in ent["rivals"].items()},
                                weak=ent.get("weak", False)))
    return sorted(targets, key=lambda t: t["pos"]), pending, assumed


def confusable_hits(text):
    """常錯字表的命中：[(位置, 字, 條目, 詞, 詞起點)]，長詞優先。"""
    out = {}
    for key, val in sorted(table("confusables.json").items(), key=lambda kv: -len(kv[0])):
        for ent in val if isinstance(val, list) else [val]:
            for m in re.finditer(re.escape(key), text):
                pos = m.start() + ent.get("at", 0)
                out.setdefault(pos, (pos, text[pos], ent, key, m.start()))
    return list(out.values())


# ---------- 改寫 ----------
def _phoneme(reading):
    """Fish 的拼音標記。"""
    return f"<|phoneme_start|>{reading}<|phoneme_end|>"


def render(item):
    """依目前的改寫狀態產生 payload。"""
    raw, text, engine = item["raw"], item["text"], item["engine"]
    _, keep = strip_markup(raw)
    edits = {}                                          # 起點 → (終點, 新寫法)
    covered = set()
    for a in item["library"]:
        edits[a["start"]] = (a["start"] + len(a["term"]), a["speak"])
        covered |= set(range(a["start"], a["start"] + len(a["term"])))
    groups = {}                                         # Azure 以整個詞為單位替換，韻律較自然
    for t in item["targets"]:
        if t["fix"] < 0 or t["pos"] in covered:
            continue
        new = t["fixes"][t["fix"]]
        if engine == "azure" and t["word"]:
            groups.setdefault((t["start"], t["word"]), {})[t["pos"]] = new
        else:
            edits[t["pos"]] = (t["pos"] + 1, new)
    for (start, word), subs in groups.items():
        span = range(start, start + len(word))
        if any(p in covered for p in span) or any(s in edits for s in span):
            edits.update({p: (p + 1, n) for p, n in subs.items()})
        else:
            edits[start] = (start + len(word), "".join(subs.get(p, text[p]) for p in span))
            covered |= set(span)
    out, i = [], 0
    last = 0                                            # raw 已輸出到哪裡
    markup = lambda s: s if engine != "plain" else ""   # noqa: E731  純文字引擎會把標記念出來，要拿掉
    xml = escape if engine == "azure" else (lambda s: s)
    while i < len(text):
        out.append(markup(raw[last:keep[i]]))
        if i in edits:
            end, new = edits[i]
            src = text[i:end]
            out.append(f'<sub alias="{escape(new, {chr(34): "&quot;"})}">{xml(src)}</sub>' if engine == "azure" else new)
            i = end
        else:
            out.append(xml(text[i]))
            i += 1
        last = keep[i - 1] + 1
    out.append(markup(raw[last:]))
    return "".join(out)


def _same_reading(a, targets, pending, assumed):
    """改寫只比對字串，可能跨詞誤中（「居民調整」含「民調」）。該詞單獨念的讀音和句中判定不同、或句中還沒判定時，不套用。"""
    def readings(ts, asm):
        """位置 → 讀音。"""
        out = {int(x.split("@")[1].split("=")[0]): x.split("=")[1] for x in asm}
        out.update({t["pos"]: t["expected"] for t in ts})
        return out
    own_t, own_p, own_a = analyze(a["term"])
    own, here = readings(own_t, own_a), readings(targets, assumed)
    span = range(a["start"], a["start"] + len(a["term"]))
    if any(p["pos"] in span and p["pos"] - a["start"] not in [q["pos"] for q in own_p] for p in pending):
        return False
    return all(here.get(a["start"] + k, r) == r for k, r in own.items())


def plan_line(line, engine="plain", policy="minimal", decisions=None, lexicon=None, library=None, model="", voice=""):
    """處理一句：判讀、套錯誤庫、產生 payload。
    policy：minimal＝只改錯誤庫記過的（之後有音檔檢查把關）；proactive＝另外把「不是常見讀音」的破音字先換成同音字（沒有音檔檢查時用）。"""
    if engine not in ENGINES:
        raise ValueError(f"engine 只能是 {ENGINES}")
    raw = line["text"]
    text, _ = strip_markup(raw)
    targets, pending, assumed = analyze(text, decisions, lexicon)
    poly = table("polyphones.json")
    for t in targets:
        t["fixes"] = [c for c in t["right_proxies"] if c != t["char"]]
        if engine == "fish":
            t["fixes"].append(_phoneme(t["expected"]))
        default = poly.get(t["char"], {}).get("default")
        pre = policy == "proactive" and t["source"] != "confusable" and t["expected"] != default and bool(t["fixes"])
        t["fix"] = 0 if pre else -1
        t["proactive"] = pre
    applied = library.apply(text, engine, model, voice) if library else []
    applied = [a for a in applied if _same_reading(a, targets, pending, assumed)]
    item = dict(id=line.get("id", ""), raw=raw, text=text, engine=engine, model=model, voice=voice,
                status="pending" if pending else "ready", targets=targets, pending=pending, assumed=assumed, library=applied)
    item["payload"] = render(item)
    return item


def next_fix(item, positions):
    """這些位置念錯了，換下一個寫法。有任何字可換就回 True 並更新 payload；全部試完回 False，status 設為 human。"""
    changed = False
    for t in item["targets"]:
        if t["pos"] not in positions:
            continue
        bad = [a for a in item["library"] if a["start"] <= t["pos"] < a["start"] + len(a["term"])]
        if bad:                                        # 錯誤庫的寫法也念錯：這句不再用它，改試同音字
            item["library"] = [a for a in item["library"] if a not in bad]
            used = {c for a in bad for c in a["speak"]}
            t["fix"] = next((k for k, f in enumerate(t["fixes"]) if f not in used), -1)
            changed = True
        elif t["fix"] + 1 < len(t["fixes"]):
            t["fix"] += 1
            changed = True
        t["proactive"] = False
    if changed:
        item["payload"] = render(item)
    else:
        item["status"] = "human"
    return changed


# ---------- 讀音錯誤庫 ----------
class Library:
    """讀音錯誤庫：記「哪個引擎＋模型＋聲音把哪個詞念錯、改成什麼有效」。只套用在完全相同的組合，避免把別的聲音改壞。
    每筆：{engine, model, voice, term, fixes:[{speak, ok}]}；ok：None＝自動檢查通過、True＝人確認有效、False＝無效。"""

    def __init__(self, path, defaults=None):
        self.path, self.defaults = Path(path), defaults or {}      # defaults：內建預設改寫 {詞: 寫法}，對所有聲音生效

    def load(self):
        """讀全部項目；檔案不存在回空清單（檔案損壞會直接報錯，不默默清空）。"""
        return json.loads(self.path.read_text(encoding="utf-8"))["entries"] if self.path.exists() else []

    def _save(self, entries):
        """先寫暫存檔再換名，避免中斷時寫壞。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".part")
        tmp.write_text(json.dumps({"entries": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def _find(entries, term, engine, model, voice):
        return next((e for e in entries if (e["term"], e["engine"], e["model"], e["voice"]) == (term, engine, model, voice)), None)

    def add(self, term, speak, engine, model="", voice="", ok=None):
        """新增一個寫法（重複的移到最後＝優先使用）。"""
        if not term or not speak or term == speak:
            raise ValueError("term 與 speak 不可空白或相同")
        entries = self.load()
        e = self._find(entries, term, engine, model, voice)
        if e is None:
            e = dict(term=term, engine=engine, model=model, voice=voice, fixes=[])
            entries.append(e)
        e["fixes"] = [f for f in e["fixes"] if f["speak"] != speak] + [dict(speak=speak, ok=ok)]
        self._save(entries)

    def mark(self, term, speak, ok, engine, model="", voice=""):
        """記錄某寫法有效或無效；回是否找到。"""
        entries = self.load()
        e = self._find(entries, term, engine, model, voice)
        if e is None and self.defaults.get(term) == speak:         # 對內建預設下結論：替這個聲音建一筆
            self.add(term, speak, engine, model, voice, ok)
            return True
        hit = [f for f in (e or {"fixes": []})["fixes"] if f["speak"] == speak]
        for f in hit:
            f["ok"] = ok
        if hit:
            self._save(entries)
        return bool(hit)

    def table(self, engine, model="", voice=""):
        """這個組合可用的 {詞: 寫法}：人確認過的優先，其次最新加入的，最後是內建預設（被標為無效的不用）。"""
        out = dict(self.defaults)
        for e in self.load():
            if (e["engine"], e["model"], e["voice"]) == (engine, model, voice):
                if any(f["speak"] == out.get(e["term"]) and f["ok"] is False for f in e["fixes"]):
                    out.pop(e["term"])
                usable = [f for f in e["fixes"] if f["ok"] is not False]
                if usable:
                    out[e["term"]] = ([f for f in usable if f["ok"]] or usable)[-1]["speak"]
        return out

    def apply(self, text, engine, model="", voice=""):
        """找出句子裡要替換的詞（長詞優先、不重疊）：[{start, term, speak}]。"""
        t = self.table(engine, model, voice)
        if not t:
            return []
        pat = re.compile("|".join(re.escape(w) for w in sorted(t, key=len, reverse=True)))
        return [dict(start=m.start(), term=m.group(), speak=t[m.group()]) for m in pat.finditer(text)]

    def import_subtutor(self, path):
        """匯入 SubTutor 的 pron-errors.json（都是 Fish Audio 的聲音）；回匯入筆數。"""
        n = 0
        for e in json.loads(Path(path).read_text(encoding="utf-8-sig"))["entries"]:
            if e.get("disabled"):
                continue
            for f in e.get("fixes", []):
                if f.get("ok") is not False and f["speak"] != e["term"]:
                    self.add(e["term"], f["speak"], "fish", e.get("model", ""), e.get("voice", ""), f.get("ok"))
                    n += 1
        return n
