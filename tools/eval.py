# -*- coding: utf-8 -*-
"""開發用：用 tts-qc-eval 的 24 組對／錯音檔量測抓錯率與誤報，比較每個讀音用幾個代表字最好。
用法：python tools/eval.py <評測集資料夾> --k 1 [--threads 4]"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "skills/voice-advisor/scripts"))
import va_audio  # noqa: E402
import va_core as core  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
ap = argparse.ArgumentParser()
ap.add_argument("dir")
ap.add_argument("--k", type=int, default=va_audio.PROXIES)
ap.add_argument("--threads", type=int, default=4)
ap.add_argument("--shard", default="0/1", help="第幾份/共幾份，平行跑用")
a = ap.parse_args()
k, n = map(int, a.shard.split("/"))
va_audio.PROXIES = a.k
d, s, t0 = Path(a.dir), va_audio.WhisperScorer(a.threads), time.time()
count = {"right": {}, "wrong": {}}
for c in json.loads((d / "cases.json").read_text(encoding="utf-8"))["cases"][k::n]:
    auto = core.plan_line({"id": c["id"], "text": c["text"]})
    got = next((t["expected"] for t in auto["targets"] if t["pos"] == c["idx"]), "待判讀或預設")
    if got != c["right"]:
        print("詞庫未自動判出", c["text"], got)
    it = core.plan_line({"id": c["id"], "text": c["text"]}, decisions={c["idx"]: c["right"]})
    for tag in count:
        r = va_audio.check_pron(next((d / "audio" if (d / "audio").is_dir() else d).glob(f"{c['id']}-{tag}.*")), it, s)
        x = next(i for i in r["items"] if i["pos"] == c["idx"])
        count[tag][x["verdict"]] = count[tag].get(x["verdict"], 0) + 1
        if (x["verdict"] == "fail") != (tag == "wrong"):
            print("  ", tag, c["text"], x.get("rival"), x.get("margin"), x["verdict"])
print(f"k={a.k} 念錯的音檔 {count['wrong']}；念對的音檔 {count['right']}；{time.time() - t0:.0f} 秒")
