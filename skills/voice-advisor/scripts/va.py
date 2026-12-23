# -*- coding: utf-8 -*-
"""voice-advisor 命令列。子命令：doctor、plan、check、fix、loop、level、library。用法見 SKILL.md。
退出碼：0 通過；1 有 FAIL；2 有 REVIEW 或未驗證；3 有破音字等待判讀；4 用法或環境錯誤。"""
import argparse
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import va_core as core

for s in (sys.stdout, sys.stderr):
    s.reconfigure(encoding="utf-8")


def read(path):
    """讀 JSON。"""
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, data):
    """寫 JSON（自動建資料夾）。"""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def library(a):
    """錯誤庫物件（含內建預設改寫，plan --no-defaults 可關）。"""
    return core.Library(Path(a.home) / "pron-library.json", {} if getattr(a, "no_defaults", False) else core.table("default_rewrites.json"))


def scorer(a):
    """依參數載入讀音評分器。"""
    import va_audio
    s = None if a.light else va_audio.make_scorer(a.threads)
    if s is None:
        print("注意：沒有讀音模型，只檢查波形，破音字標為未驗證。", file=sys.stderr)
    return s


def show(r):
    """印一句的結果，回退出碼。"""
    bad = [f"{i['char']}({i['expected']}→{i.get('heard', '未檢查')} {i.get('margin', '')})" for i in r["pron"]["items"] if i["verdict"] in ("fail", "review")]
    bad += [i["code"] for i in r["wave"]["issues"]] + ([r["pron"]["note"]] if r["pron"].get("note") else [])
    print(f"{r['verdict'].upper():10} {r['id']}  {' '.join(bad)}", flush=True)
    return {"pass": 0, "fail": 1}.get(r["verdict"], 2)


def worst(codes):
    """多句的總退出碼：FAIL 優先，其次 REVIEW。"""
    codes = set(codes)
    return 1 if 1 in codes else 2 if 2 in codes else 0


def cmd_doctor(a):
    """列出環境能跑哪種模式。"""
    has = lambda m: importlib.util.find_spec(m) is not None  # noqa: E731
    full = has("numpy") and has("faster_whisper") and bool(shutil.which("ffmpeg"))
    print(json.dumps(dict(python=sys.version.split()[0], ffmpeg=bool(shutil.which("ffmpeg")), numpy=has("numpy"), faster_whisper=has("faster_whisper"),
                          mode="full" if full else "light", suggested_policy="minimal" if full else "proactive", home=str(a.home)), ensure_ascii=False, indent=1))
    return 0


def cmd_plan(a):
    """判讀並改寫所有句子。"""
    data = read(a.input)
    lines = data["lines"] if isinstance(data, dict) else data
    ids = [str(x.get("id", i + 1)) for i, x in enumerate(lines)]
    if len(set(ids)) != len(ids):
        raise ValueError("句子 id 重複")
    dec = {}
    for d in read(a.decisions) if a.decisions else []:
        if str(d["id"]) not in ids:
            raise ValueError(f"判讀檔的 id {d['id']} 不存在")
        dec.setdefault(str(d["id"]), {})[d["pos"]] = d["reading"]
    lex = read(a.lexicon) if a.lexicon else {}
    items = [core.plan_line(dict(x, id=i), a.engine, a.policy, dec.get(i), lex, library(a), a.model, a.voice) for i, x in zip(ids, lines)]
    write(a.out, {"lines": items})
    for it in items:
        rs = " ".join(f"{t['char']}={t['expected']}" for t in it["targets"])
        print(f"{it['id']}  {it['payload']}" + (f"   [{rs}]" if rs else ""))
        for p in it["pending"]:
            print(f"  待判讀 pos={p['pos']} {p['context']}  候選 " + "；".join(f"{r}（{'、'.join(w) or '常見讀音'}）" for r, w in p["candidates"].items()))
    return 3 if any(it["pending"] for it in items) else 0


def ready(plan):
    """確認沒有待判讀的句子。"""
    if any(it["pending"] for it in plan["lines"]):
        raise ValueError("還有破音字沒判讀，先補 decisions 再重跑 plan")
    return plan["lines"]


def cmd_check(a):
    """檢查 bot 自己合成好的音檔（檔名＝<id>.<ext>）。"""
    import va_audio
    s, plan, out, codes = scorer(a), read(a.plan), [], []
    for it in ready(plan):
        path = Path(a.audio_dir) / f"{it['id']}.{a.ext}"
        if not path.is_file():
            raise ValueError(f"找不到音檔 {path}")
        r = va_audio.check(path, it, s)
        if r["verdict"] == "pass":
            r["learned"] = va_audio.learn(it, r, library(a))
        out.append(r)
        codes.append(show(r))
    write(a.out, out)
    return worst(codes)


def cmd_fix(a):
    """依檢查報告替 FAIL 的句子換寫法，更新 plan，印出要重新合成的句子。"""
    import va_audio
    plan, report = read(a.plan), {r["id"]: r for r in read(a.report)}
    human = 0
    for it in plan["lines"]:
        r = report.get(it["id"])
        if not r or r["verdict"] != "fail":
            continue
        if r["payload"] != it["payload"]:
            raise ValueError(f"{it['id']} 的報告不是這版 plan 的結果，先重新合成並檢查")
        bad = va_audio.failed_positions(r)
        if bad and not core.next_fix(it, bad):
            human += 1
            print(f"需人工 {it['id']}  寫法都試過了，請改寫句子或由人試聽")
        else:
            print(f"重生 {it['id']}  {it['payload']}")
    write(a.plan, plan)
    return 2 if human else 0


def cmd_loop(a):
    """全自動：呼叫外部合成指令，檢查並修正到通過或達到次數上限。"""
    import va_audio
    s, out_dir, results, codes = scorer(a), Path(a.out_dir), [], []
    out_dir.mkdir(parents=True, exist_ok=True)
    args = [x.strip("\"'") if os.name == "nt" else x for x in shlex.split(a.synth_cmd, posix=os.name != "nt")]
    if not any("{out}" in x for x in args) or not any("{text_file}" in x for x in args):
        raise ValueError("--synth-cmd 要含 {text_file} 與 {out}")

    def synth(payload, path):
        """文字走檔案、不經 shell，避免跳脫與注入問題。"""
        path.unlink(missing_ok=True)
        tf = path.with_suffix(".txt")
        tf.write_text(payload, encoding="utf-8")
        subprocess.run([x.replace("{text_file}", str(tf)).replace("{out}", str(path)) for x in args], check=True, timeout=a.timeout)
        if not path.is_file():
            raise RuntimeError(f"合成指令沒有產生 {path}")
    for it in ready(read(a.plan)):
        r = va_audio.produce(it, synth, out_dir, s, a.max_takes, library(a))
        final = out_dir / f"{it['id']}.wav"
        if a.level is None and shutil.which("ffmpeg"):       # 合成指令可能輸出 mp3 內容，統一轉成真正的 wav
            subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", r["audio"], str(final)], check=True)
        elif a.level is None:
            shutil.copyfile(r["audio"], final)
        else:
            va_audio.level(r["audio"], final, a.level)
        r["final"], r["subtitle"] = str(final), it["text"]
        results.append(r)
        codes.append(show(r))
        write(out_dir / "report.json", results)             # 每句都存，中斷不會白做
    return worst(codes)


def cmd_level(a):
    """拉平單一音檔音量。"""
    import va_audio
    va_audio.level(a.src, a.dst, a.target)
    return 0


def cmd_library(a):
    """錯誤庫：list／add／good／bad／import-subtutor。"""
    lib = library(a)
    if a.action == "list":
        print(f"內建預設 {len(lib.defaults)} 筆：" + "、".join(f"{k}→{v}" for k, v in lib.defaults.items()))
        for e in lib.load():
            print(f"{e['engine']}|{e['model']}|{e['voice']}  {e['term']} → " + "、".join(f"{f['speak']}({ {None: '待確認', True: '有效', False: '無效'}[f['ok']]})" for f in e["fixes"]))
        return 0
    if a.action == "import-subtutor":
        print("匯入", lib.import_subtutor(a.args[0]), "筆")
        return 0
    term, speak = a.args
    if a.action == "add":
        lib.add(term, speak, a.engine, a.model, a.voice, True)
    elif not lib.mark(term, speak, a.action == "good", a.engine, a.model, a.voice):
        raise ValueError("錯誤庫沒有這筆")
    return 0


def main():
    """解析參數並執行。"""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--home", default=os.environ.get("VOICE_ADVISOR_HOME", Path.home() / ".voice-advisor"), help="錯誤庫存放位置")
    sp = ap.add_subparsers(dest="cmd", required=True)
    voice = argparse.ArgumentParser(add_help=False)
    voice.add_argument("--engine", choices=core.ENGINES, default="plain")
    voice.add_argument("--model", default="")
    voice.add_argument("--voice", default="")
    model = argparse.ArgumentParser(add_help=False)
    model.add_argument("--light", action="store_true", help="不載入讀音模型")
    model.add_argument("--threads", type=int, default=4)
    sp.add_parser("doctor")
    p = sp.add_parser("plan", parents=[voice])
    p.add_argument("--in", dest="input", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--decisions")
    p.add_argument("--lexicon")
    p.add_argument("--policy", choices=["minimal", "proactive"], default="minimal")
    p.add_argument("--no-defaults", action="store_true", help="不套用內建預設改寫")
    p = sp.add_parser("check", parents=[model])
    p.add_argument("--plan", required=True)
    p.add_argument("--audio-dir", required=True)
    p.add_argument("--ext", default="wav")
    p.add_argument("--out", required=True)
    p = sp.add_parser("fix")
    p.add_argument("--plan", required=True)
    p.add_argument("--report", required=True)
    p = sp.add_parser("loop", parents=[model])
    p.add_argument("--plan", required=True)
    p.add_argument("--synth-cmd", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--max-takes", type=int, default=4)
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--level", type=float, help="拉平到幾 LUFS，例如 -16")
    p = sp.add_parser("level")
    p.add_argument("src")
    p.add_argument("dst")
    p.add_argument("--target", type=float, default=-16.0)
    p = sp.add_parser("library", parents=[voice])
    p.add_argument("action", choices=["list", "add", "good", "bad", "import-subtutor"])
    p.add_argument("args", nargs="*")
    a = ap.parse_args()
    try:
        return globals()["cmd_" + a.cmd](a)
    except (ValueError, RuntimeError, OSError, ImportError, subprocess.SubprocessError) as e:
        print(f"錯誤：{e}", file=sys.stderr)
        return 4
    except Exception as e:                                  # 程式錯誤也要回 4，不能和「1＝有 FAIL」混在一起
        import traceback
        traceback.print_exc()
        print(f"程式錯誤：{e}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    sys.exit(main())
