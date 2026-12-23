# -*- coding: utf-8 -*-
"""端對端測試用的「會念錯」TTS：用 Edge 合成，但故意把「行業」念成「形業」。改寫成同音字後就會念對。
用法：python bad_tts.py <文字檔> <輸出檔>"""
import asyncio
import sys
from pathlib import Path

import edge_tts

text = Path(sys.argv[1]).read_text(encoding="utf-8").replace("行業", "形業")
asyncio.run(edge_tts.Communicate(text, "zh-TW-HsiaoChenNeural").save(sys.argv[2]))
