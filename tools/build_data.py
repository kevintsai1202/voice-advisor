# -*- coding: utf-8 -*-
"""開發用：產生 skills/voice-advisor/data/homophones.json，並檢查 polyphones.json 的讀音是否合法。

homophones.json＝讀音 → 同音字（最多 6 個，越前面越常用），改寫念法與強制評分的代表字都用它。
條件：台灣讀音（g2pW 字典）只有這一個讀音、pypinyin 首選讀音相同、Big5 常用字（繁體）；
pypinyin 另列罕見讀音的字排在後面。
只有重建資料時才需要 g2pw、pypinyin、jieba、opencc；技能執行時不需要。
用法：python tools/build_data.py
"""
import json
from pathlib import Path

import g2pw
import opencc
import jieba
from pypinyin import Style, pinyin

DATA = Path(__file__).resolve().parent.parent / "skills/voice-advisor" / "data"
G2 = Path(g2pw.__file__).parent
OLD = Path(__file__).resolve().parent / "manual_proxies.json"          # 已實測過的人工代表字
MAX_PER_READING = 6
MIN_FREQ = 300          # jieba 字頻下限
MODEL = Path.home() / ".cache/g2pw/G2PWModel"
# 找不到單音字時的替代：以最常見讀音就是該音的字代替
EXTRA = {"chai1": "拆釵", "de5": "的", "le5": "了", "zhe5": "著", "gei3": "給",
         "piao4": "票", "shuai4": "帥蟀", "qiang3": "搶", "dang1": "噹", "pi3": "匹", "tiao3": "窕", "tiao1": "佻", "liao3": "瞭", "ning4": "濘佞", "bo4": "擘"}
# 不適合當同音字：虛詞、會變調或語意太強的字
AVOID = set("一不的了著得地個們子麼嗎呢吧啊死屎屁")


def big5_common(ch):
    """是否為 Big5 常用字區（繁體常用 5401 字）。"""
    try:
        b = ch.encode("big5")
    except UnicodeEncodeError:
        return False
    return len(b) == 2 and 0xA4 <= b[0] <= 0xC6


def main():
    """產生同音字表並驗證破音字表。"""
    bpmf = json.loads((G2 / "bopomofo_to_pinyin_wo_tune_dict.json").read_text(encoding="utf-8"))
    def conv(b):
        """注音（數字調）轉拼音（數字調，ü 記 v）。"""
        base = bpmf.get(b.rstrip("12345"), "?").replace("ü", "v").replace("u:", "v")
        return base + (b[-1] if b[-1].isdigit() else "5")
    tw = {}                                                 # 單音字 → 台灣讀音
    for line in (MODEL / "MONOPHONIC_CHARS.txt").read_text(encoding="utf-8").splitlines():
        ch, _, b = line.partition("\t")
        tw[ch] = conv(b)
    poly_tw = {}                                            # 多音字 → 台灣讀音清單（驗證用）
    for line in (MODEL / "POLYPHONIC_CHARS.txt").read_text(encoding="utf-8").splitlines():
        ch, _, b = line.partition("\t")
        if b:
            poly_tw.setdefault(ch, []).append(conv(b))
    # 常用度：jieba 詞頻逐字加總（簡體），繁體字用其簡體查
    freq = {}
    for line in (Path(jieba.__file__).parent / "dict.txt").read_text(encoding="utf-8").splitlines():
        w, n, *_ = line.split(" ")
        for c in w:
            freq[c] = freq.get(c, 0) + int(n)
    t2s, s2t = opencc.OpenCC("t2s"), opencc.OpenCC("s2tw")
    table = {k: [v] for k, v in json.loads(OLD.read_text(encoding="utf-8")).items()
             if not k.startswith("_") and big5_common(v)}
    cand = {}
    for ch, r in tw.items():
        if ch in AVOID or not big5_common(ch) or s2t.convert(ch) != ch:
            continue
        py = [p.replace("ü", "v") if p[-1].isdigit() else p.replace("ü", "v") + "5" for p in
              pinyin(ch, style=Style.TONE3, heteronym=True, neutral_tone_with_five=True)[0]]
        n = freq.get(t2s.convert(ch), 0)
        if py[0] != r or n < MIN_FREQ:                      # 兩岸讀音不同、太罕見的字不用
            continue
        cand.setdefault(r, []).append((-n, ch))
    for r, lst in cand.items():
        have = table.setdefault(r, [])
        have += [c for _, c in sorted(lst) if c not in have][:MAX_PER_READING - len(have)]
    for r, chars in EXTRA.items():                          # 沒有單音字可用的讀音，人工指定
        table.setdefault(r, list(chars))
    lines = [f" {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(table.items())]
    (DATA / "homophones.json").write_text("{\n" + ",\n".join(lines) + "\n}\n", encoding="utf-8")
    print("讀音數", len(table), "涵蓋字數", sum(map(len, table.values())))
    poly = json.loads((DATA / "polyphones.json").read_text(encoding="utf-8"))
    for ch, e in poly.items():
        if ch.startswith("_"):
            continue
        for r in {e["default"], *e["words"]}:
            if r not in [x for x in poly_tw.get(ch, [])]:
                print("讀音不在台灣字典：", ch, r, poly_tw.get(ch))
            if r not in table:
                print("沒有同音字：", ch, r)
        for r, ws in e["words"].items():
            for w in ws:
                if ch not in w:
                    print("詞不含該字：", ch, w)


if __name__ == "__main__":
    main()
