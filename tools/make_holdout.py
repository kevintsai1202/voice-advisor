# -*- coding: utf-8 -*-
"""開發用：依 holdout.json 用 Edge TTS 合成 24 組念對／念錯音檔到 tests/holdout/（不進版控）。需要 pip install edge-tts。"""
import asyncio
import json
from pathlib import Path

import edge_tts

ROOT = Path(__file__).resolve().parent
OUT = ROOT.parent / "tests/holdout"


async def main():
    """同時最多 3 個請求，產生音檔與 cases.json。"""
    sem, jobs, cases = asyncio.Semaphore(3), [], []

    async def one(text, path):
        async with sem:
            await edge_tts.Communicate(text + "。", "zh-TW-HsiaoChenNeural").save(str(path))
    OUT.mkdir(parents=True, exist_ok=True)
    for i, (text, _, right, bad, wrong) in enumerate(json.loads((ROOT / "holdout.json").read_text(encoding="utf-8"))):
        pos = next(k for k, (a, b) in enumerate(zip(text, bad)) if a != b)
        cases.append(dict(id=f"h{i:02}", text=text, idx=pos, right=right, wrong=wrong))
        jobs += [one(text, OUT / f"h{i:02}-right.mp3"), one(bad, OUT / f"h{i:02}-wrong.mp3")]
    await asyncio.gather(*jobs)
    (OUT / "cases.json").write_text(json.dumps({"cases": cases}, ensure_ascii=False), encoding="utf-8")


asyncio.run(main())
