#!/bin/sh
# 在乾淨的 Linux 容器驗證輕量模式：無套件時的 plan，加裝 numpy 後的 loop（用假合成器產生 wav）
set -e
cd /tmp
echo '[{"id":"a","text":"這個行業很大，請重新調整。"}]' > l.json
python /skill/scripts/va.py doctor
python /skill/scripts/va.py plan --in l.json --out p.json --engine plain --policy proactive
pip install -q --root-user-action=ignore numpy
cat > "fake tts.py" <<'P'
import math, struct, sys, wave
f = wave.open(sys.argv[2], "wb"); f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
f.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i / 11)) if 3200 < i < 51200 else 0) for i in range(54400))); f.close()
P
python /skill/scripts/va.py loop --light --plan p.json --synth-cmd 'python "/tmp/fake tts.py" {text_file} {out}' --out-dir out || test $? -eq 2
ls out
