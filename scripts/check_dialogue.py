#!/usr/bin/env python3
"""Compare two plain, single-track SRTs on the same edit. Never rewrites either file."""
import argparse
from difflib import SequenceMatcher
from pathlib import Path
import re
import sys
import unicodedata
import math

TIME = r"(\d{2,}):([0-5]\d):([0-5]\d)[,.](\d{3})"
SPAN = re.compile(TIME + r"[ \t]+-->[ \t]+" + TIME)
PAUSES = set("，。！？、；：…「」『』“”‘’!?;")
LIMIT = 20000


def ms(t):
    h, m, s, frac = map(int, t)
    return ((h * 60 + m) * 60 + s) * 1000 + frac


def label(t):
    return f"{t // 60000:02d}:{t // 1000 % 60:02d}.{t % 1000:03d}"


def read(path, limit):
    s = path.read_text(encoding="utf-8-sig").strip()
    if not s:
        raise ValueError(f"{path.name} 为空。无对白片不用此检查。")
    text, where, cues = [], [], []
    for n, block in enumerate(re.split(r"\n[ \t]*\n+", s), 1):
        lines = block.splitlines()
        if lines and lines[0].strip().isdigit():
            lines.pop(0)
        span = SPAN.fullmatch(lines[0].strip()) if lines else None
        if len(lines) < 2 or not span:
            raise ValueError(f"{path.name} 第 {n} 条不是完整的 SRT")
        a, b = ms(span.groups()[:4]), ms(span.groups()[4:])
        if b <= a or (cues and a < cues[-1][1]) or (limit is not None and b > limit):
            raise ValueError(f"{path.name} 第 {n} 条 {label(a)} 倒序、重叠或越界")
        line = unicodedata.normalize("NFC", " ".join(lines[1:]))
        if "-->" in line or re.search(r"<[^>]+>|\{\\|[\x00-\x08\x0b-\x1f]", line):
            raise ValueError(f"{path.name} 第 {n} 条请使用无样式的单轨 SRT，并检查空行")
        # Preserve decimals, units, currency, signs, ratios and technical symbols.
        raw = "".join(c for c in line if not c.isspace())
        for j, c in enumerate(raw):
            numeric = j > 0 and j + 1 < len(raw) and raw[j-1].isdigit() and raw[j+1].isdigit()
            if not numeric and c in PAUSES:
                continue
            text.append(c)
            where.append(len(cues))
        cues.append((a, b, line))
        if len(text) > LIMIT:
            raise ValueError("超过两万字，请把两份字幕按同一剪点分段后检查")
    if not text:
        raise ValueError(f"{path.name} 没有有效对白文字")
    return "".join(text), where, cues


def audit(original, exported, duration):
    if original.samefile(exported):
        raise ValueError("需要独立的同版原话稿，不能把同一个文件与自己比较")
    if duration is not None and (not math.isfinite(duration) or duration <= 0):
        raise ValueError("全片时长需为正秒数")
    limit = round(duration * 1000) if duration is not None else None
    a, ia, ca = read(original, limit)
    b, ib, cb = read(exported, limit)
    print(f"原话 {len(ca)} 条，导出 {len(cb)} 条。只比对白文字与时间，不判断画面或实际声音。")
    alerts = 0
    if a != b:
        for tag, i, j, k, l in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            alerts += 1
            if alerts <= 20:
                t = ca[ia[i]][0] if tag == "delete" else cb[ib[k]][0]
                old, new = a[i:j] or "∅", b[k:l] or "∅"
                print(f"{label(t)}  核对文字   {old[:36]} → {new[:36]}")
    else:
        # Flag only groups whose corresponding subtitle windows do not even touch.
        seen = set()
        for x, y in zip(ia, ib):
            if (x, y) not in seen and (ca[x][1] < cb[y][0] or cb[y][1] < ca[x][0]):
                alerts += 1
                if alerts <= 20:
                    print(f"{label(cb[y][0])}  对白可能错位   原稿 {label(ca[x][0])}  {cb[y][2][:24]}")
                seen.add((x, y))
    if alerts:
        print(f"共 {alerts} 处待复核，最多列出前 20 处。按原声人工判定。")
        return 1
    print("未发现明显差异。请另查抢答、口型、文字遮挡和额外图层。")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("spoken", type=Path)
    p.add_argument("subtitles", type=Path)
    p.add_argument("--duration", type=float, help="同版成片时长，秒")
    opt = p.parse_args()
    try:
        sys.exit(audit(opt.spoken, opt.subtitles, opt.duration))
    except (OSError, ValueError, OverflowError) as exc:
        print(f"无法核对，{exc}", file=sys.stderr)
        sys.exit(2)
