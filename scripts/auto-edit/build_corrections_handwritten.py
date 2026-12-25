# -*- coding: utf-8 -*-
"""手写口播学校对稿生成器：逐条手写口播句 + ASR 词级时间戳按字符累计对齐，时间轴连续化。

（2026-12-02 由历次 tmp/build_corrections_z*.py 收敛成正式脚本，不再每批写一次性脚本。）
与 scripts/auto-edit/build_corrections.py 的分工：那个是「拿 OCR 草稿补空档/纠词」，
这个是「整条重新手写口播句再做字符对齐」，Z 线 2026-11-20 起固定用本方案。

用法：
  python scripts/auto-edit/build_corrections_handwritten.py seed \
      --batch runtime/auto-edit/batches/z-20261202.json \
      --overrides runtime/auto-edit/overrides/z-20261202.json
  python scripts/auto-edit/build_corrections_handwritten.py dump \
      --batch runtime/auto-edit/batches/z-20261202.json \
      --overrides runtime/auto-edit/overrides/z-20261202.json

overrides 结构：
  {"per_stem": {"<源 stem>": {"sentences": [...],             # 整句口播，自动对齐
                              "lines": [{text,start,end}],    # 显式时间行（优先于 sentences）
                              "cover": false | [{y0,y1,t0,t1}]}}}

依赖：ocr-draft-z/<stem>.json（duration）、work-z-batch/<stem>/asr.json（词级时间戳）。
"""
import argparse
import difflib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import auto_edit  # noqa: E402

DRAFT = ROOT / "runtime" / "auto-edit" / "ocr-draft-z"
CORR = ROOT / "runtime" / "auto-edit" / "corrections-z"
WORK = ROOT / "runtime" / "auto-edit" / "work-z-batch"

DEFAULT_TAG = "手写口播句按 ASR 字符累计对齐，时间轴连续化"

# ASR 尾巴幻觉/水印：从第一个命中词起的全部丢弃
JUNK_TAIL = ("感谢观看", "拜拜", "请不吝", "订阅", "咱们", "探紧", "好看", "咖啡", "主夜",
             "接着着", "接着", "优优", "独播", "短视频", "谢谢观看", "中文字幕", "作者", "下期见",
             "欢迎订阅", "奶茶", "闭嘴", "interactive", "plaisir")
SINGLE_JUNK = {"好", "啊", "哦", "嗯"}

BATCH = None
OVR = None
TAG = DEFAULT_TAG


def load_overrides():
    return json.loads(OVR.read_text(encoding="utf-8")) if OVR and OVR.exists() else {}


def get_chars(stem):
    p = WORK / stem / "asr.json"
    if not p.exists():
        return []
    chars = []
    for seg in json.loads(p.read_text(encoding="utf-8")):
        for w in seg.get("words") or []:
            t = (w.get("w") or "").strip()
            if t:
                chars.append((float(w["start"]), float(w["end"]), t))
    cut = None
    for i, (s, e, ch) in enumerate(chars):
        if any(k in ch for k in JUNK_TAIL):
            cut = i
            break
    if cut is not None:
        chars = chars[:cut]
    while chars and len(chars[-1][2]) <= 2 and chars[-1][2] in SINGLE_JUNK:
        chars.pop()
    return chars


def time_at(chars, i, is_end=False, dur=15.07):
    if not chars:
        return dur
    total = sum(len(c[2]) for c in chars)
    i = max(0, min(i, total))
    acc = 0
    for s, e, ch in chars:
        n = len(ch)
        if acc + n >= i:
            return e if is_end else s
        acc += n
    return chars[-1][1] if is_end else chars[-1][0]


def build_mapper(asr_text, my_text):
    """difflib 对齐「我写的口播」与「ASR 文本」，把 my 的字符位置映射到 asr 字符位置。

    返回 f(j) = asr 中 j 之前的字符数（0-based）。未匹配的插入字符落到相邻块边界，
    避免少字/多字（如「这儿」vs「这」）把后面的行整体推后。
    """
    sm = difflib.SequenceMatcher(None, asr_text, my_text, autojunk=False)
    blocks = sm.get_matching_blocks()

    def f(j):
        for i, jj, n in blocks:
            if jj <= j < jj + n:
                return i + (j - jj)
            if j < jj:
                return i
        return len(asr_text)

    return f


def sentences_to_lines(stem, sentences, dur):
    chars = get_chars(stem)
    texts = [auto_edit.clean_text(s) for s in sentences]
    texts = [t for t in texts if t]
    if not chars:
        total = sum(len(t) for t in texts) or 1
        pos, out = 0.0, []
        for t in texts:
            seg = dur * len(t) / total
            out.append({"text": t, "start": pos, "end": pos + seg})
            pos += seg
        return out
    asr_text = "".join(c[2] for c in chars)
    my_text = "".join(texts)
    f = build_mapper(asr_text, my_text)
    out, idx = [], 0
    for t in texts:
        s_i, e_i = idx, idx + len(t)
        idx = e_i
        a0 = f(s_i)
        a1 = max(f(e_i), a0 + 1)
        out.append({"text": t,
                    "start": time_at(chars, a0 + 1, False, dur),
                    "end": time_at(chars, a1, True, dur)})
    last_end = max(x["end"] for x in out)
    if last_end > 1.0 and last_end < dur - 0.3:
        k = dur / last_end
        if k <= 1.08:
            for x in out:
                x["start"] *= k
                x["end"] *= k
    return out


def finalize_timeline(lines, dur):
    lines = sorted(lines, key=lambda x: x["start"])
    if not lines:
        return lines
    for ln in lines:
        ln["start"] = max(0.0, min(ln["start"], dur - 0.3))
        ln["end"] = min(dur, max(ln["end"], ln["start"] + 0.2))
    lines[0]["start"] = 0.0
    for i in range(len(lines) - 1):
        lines[i]["end"] = max(lines[i]["start"] + 0.2, lines[i + 1]["start"])
        if lines[i]["end"] > lines[i + 1]["start"]:
            lines[i]["end"] = lines[i + 1]["start"]
    lines[-1]["end"] = dur
    for i in range(len(lines) - 2, -1, -1):
        cur, nxt = lines[i], lines[i + 1]
        if cur["end"] - cur["start"] >= 0.4:
            continue
        need = 0.4 - (cur["end"] - cur["start"])
        spare = (nxt["end"] - nxt["start"]) - 0.4
        if spare > 0:
            take = min(need, spare)
            nxt["start"] += take
            cur["end"] = nxt["start"]
    for i in range(1, len(lines)):
        prev, cur = lines[i - 1], lines[i]
        if cur["end"] - cur["start"] >= 0.4:
            continue
        need = 0.4 - (cur["end"] - cur["start"])
        spare = (prev["end"] - prev["start"]) - 0.4
        if spare > 0:
            take = min(need, spare)
            prev["end"] -= take
            cur["start"] = prev["end"]
    lines[0]["start"] = 0.0
    return [{"text": x["text"], "start": round(x["start"], 2), "end": round(x["end"], 2)} for x in lines]


def get_dur(stem):
    d = DRAFT / f"{stem}.json"
    if d.exists():
        try:
            v = float(json.loads(d.read_text(encoding="utf-8")).get("duration") or 0)
            if v:
                return v
        except Exception:
            pass
    return 15.07


def all_stems():
    b = json.loads(BATCH.read_text(encoding="utf-8"))
    return [s for it in b["items"] for s in it["stems"]]


def seed(stems):
    ovr = load_overrides().get("per_stem", {})
    for stem in stems:
        per = ovr.get(stem) or {}
        dur = get_dur(stem)
        if per.get("lines"):
            raw = [{"text": x["text"], "start": float(x["start"]), "end": float(x["end"])} for x in per["lines"]]
            lines = finalize_timeline(raw, dur)
        elif per.get("sentences"):
            lines = finalize_timeline(sentences_to_lines(stem, per["sentences"], dur), dur)
        else:
            print(f"[skip] {stem} 未配置 sentences/lines")
            continue
        payload = {"lines": lines, "note": TAG}
        if per.get("cover") is not None:
            payload["cover"] = per["cover"]
        CORR.mkdir(parents=True, exist_ok=True)
        (CORR / f"{stem}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"== {stem}  {len(lines)} 行  {dur:.2f}s")
        for ln in lines:
            print(f"   {ln['start']:5.2f}-{ln['end']:5.2f}  {ln['text']}")


def dump(stems):
    for stem in stems:
        p = CORR / f"{stem}.json"
        if not p.exists():
            print(f"=== {stem} [无]")
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        print(f"=== {stem} cover={d.get('cover')}")
        for ln in d["lines"]:
            print(f"   {ln['start']:5.2f}-{ln['end']:5.2f}  {ln['text']}")


def main():
    global BATCH, OVR, TAG
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["seed", "dump"])
    ap.add_argument("--batch", required=True, help="批次清单 JSON（含 items[].stems）")
    ap.add_argument("--overrides", required=True, help="逐条手写口播句/cover 的 JSON")
    ap.add_argument("--stems", help="只处理指定 stem（逗号分隔）")
    ap.add_argument("--tag", default=DEFAULT_TAG, help="写进校对稿 note 的说明")
    args = ap.parse_args()
    BATCH = ROOT / args.batch
    OVR = ROOT / args.overrides
    TAG = args.tag
    stems = [s for s in (args.stems.split(",") if args.stems else all_stems()) if s]
    seed(stems) if args.cmd == "seed" else dump(stems)


if __name__ == "__main__":
    main()
