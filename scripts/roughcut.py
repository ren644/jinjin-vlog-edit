#!/usr/bin/env python3
"""Build a local rough cut from separate image, sync sound and dialogue tracks."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess as sp
import sys
import tempfile

FF = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-xerror", "-filter_threads", "3"]
HLG = ("zscale=t=linear:npl=220,format=gbrpf32le,zscale=p=bt709,"
       "tonemap=tonemap=hable:desat=1.5:peak=10,zscale=t=bt709:m=bt709:r=tv,")
RATE = 48000


def check(ok, msg):
    if not ok:
        raise ValueError(msg)


def number(x):
    check(type(x) in (float, int) and math.isfinite(x) and x >= 0, "时间或倍率需为非负数字")
    return x


def fields(obj, allowed):
    check(isinstance(obj, dict) and not set(obj).difference(allowed.split()), "字段无效，请对照格式说明")


def track(plan, kind):
    cuts = plan[kind]
    check(isinstance(cuts, list) and cuts, kind + " 不能为空")
    last = 0
    for i, cut in enumerate(cuts, 1):
        where = f"{kind} 第 {i} 段"
        fields(cut, "src to at speed" if kind == "picture" else "src to at")
        end = round(number(cut["to"]) * plan["fps"])
        check(last < end, where + " 的成片出点须递增，至少相隔一帧")
        if cut["src"] is None:
            check(kind == "sound" and "at" not in cut, where + " 只有静音段能省略来源，不填 at")
            yield end - last, None, [], 1
        else:
            src = plan["media"][cut["src"]]
            check(kind != "sound" or src.get("sound") is True, where + " 的来源未明确允许取音")
            speed = number(cut.get("speed", 1))
            check(0.1 <= speed <= 8, where + " 的 speed 超出 0.1–8")
            args = ["-protocol_whitelist", "file", "-threads", "4", "-ss",
                    f'{number(cut["at"]):.9f}', "-i", src["path"]]
            yield end - last, src, args, speed
        last = end


def stamp(ms, ass=False):
    h, tail = divmod(ms, 3600000)
    m, tail = divmod(tail, 60000)
    s, rest = divmod(tail, 1000)
    if ass:
        return f"{h}:{m:02}:{s:02}.{rest // 10:02}"
    return f"{h:02}:{m:02}:{s:02},{rest:03}"


def subtitles(plan, work, length):
    w, h = plan["size"]
    font = plan.get("font", "Heiti SC" if sys.platform == "darwin" else "Noto Sans CJK SC")
    check(isinstance(font, str) and re.fullmatch(r"[\w .-]{1,64}", font) and font.strip(), "字体名称无效")
    short = min(w, h)
    size, bottom = round(short * .066), round(h * (.12 if h < w else .18))
    ass = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
ScaledBorderAndShadow: yes
WrapStyle: 0

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Talk,{font},{size},&H00FFFFFF,&H00FFFFFF,&H48201B14,&H58201B14,-1,0,0,0,100,100,0,0,1,{short/480:.2f},{short/360:.2f},2,{w//16},{w//16},{bottom},1

[Events]
Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
"""
    previous, srt = 0, []
    for i, cue in enumerate(plan.get("captions", []), 1):
        fields(cue, "start end text em")
        a, b = number(cue["start"]), number(cue["end"])
        start, end = round(a * 100) * 10, round(b * 100) * 10
        check(previous <= a < b <= length + .00051 and start < end, f"第 {i} 条对白重叠、过短或越界")
        previous = b
        line, em = cue["text"], cue.get("em", "")
        check(isinstance(line, str) and line.strip() and not re.search(r"[{}\\\x00-\x1f]", line)
              and line.isprintable(), f"第 {i} 条对白需为单行纯文字，不含 ASS 指令")
        check(isinstance(em, str) and em in line, f"第 {i} 条强调词不在原句中")
        srt.append(f"{i}\n{stamp(round(a*1000))} --> {stamp(round(b*1000))}\n{line}\n\n")
        if em:
            line = line.replace(em, r"{\1c&H80DCFF&}" + em + r"{\r}", 1)
        ass += f"Dialogue: 0,{stamp(start,True)},{stamp(end,True)},Talk,,0,0,0,,{line}\n"
    (work / "dialogue.srt").write_text("".join(srt), encoding="utf-8")
    (work / "dialogue.ass").write_text(ass, encoding="utf-8")


def audio(cuts, fps, work):
    with (work / "sound.pcm").open("wb") as pcm:
        for i, (frames, src, args, _) in enumerate(cuts, 1):
            samples = frames * RATE // fps
            if src is None:
                pcm.seek(samples * 4, os.SEEK_CUR)
                pcm.truncate()
                continue
            pos = pcm.tell()
            sp.run(FF + args + ["-map", "0:a:0", "-af", f"aresample={RATE},atrim=end_sample={samples}",
                                "-ac", "2", "-f", "s16le", "pipe:1"], stdout=pcm, check=True)
            check(pcm.tell() - pos == samples * 4, f"原声第 {i} 段源长度不足，请核对入点")


def render(plan, video, work):
    w, h = plan["size"]
    fps = plan["fps"]
    resize = (f"scale='max(2,trunc(min({w},{h}*dar)/2)*2)':'max(2,trunc(min({h},{w}/dar)/2)*2)',"
              f"setsar=1,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,format=yuv420p")
    cmd = FF + ["-f", "rawvideo", "-pixel_format", "yuv420p", "-s", f"{w}x{h}",
                "-framerate", str(fps), "-i", "pipe:0", "-f", "s16le", "-ar", str(RATE),
                "-ac", "2", "-i", "sound.pcm", "-map", "0:v:0", "-map", "1:a:0"]
    if plan.get("captions"):
        cmd += ["-vf", "ass=dialogue.ass"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "preview.mp4"]
    with (work / "encode.log").open("wb") as log, sp.Popen(
            cmd[:4] + ["info", "-nostats"] + cmd[5:], stdin=sp.PIPE, stderr=log, cwd=work) as encoder:
        for i, (frames, src, args, speed) in enumerate(video, 1):
            vf = f"settb=AVTB,setpts=(PTS-STARTPTS)/{speed},fps={fps},"
            vf += ("hflip," if src.get("flip") else "") + (HLG if src.get("hlg") else "") + resize
            decode = FF + args + ["-map", "0:v:0", "-an", "-vf", vf, "-frames:v", str(frames),
                                  "-f", "rawvideo", "pipe:1"]
            sent = 0
            with sp.Popen(decode, stdout=sp.PIPE) as reader:
                while True:
                    chunk = reader.stdout.read(1024 * 256)
                    if not chunk:
                        break
                    sent += encoder.stdin.write(chunk)
            check(not reader.returncode and sent == frames * w * h * 3 // 2,
                  f"画面第 {i} 段解码失败或素材不足，请核对入点和速度")
        encoder.stdin.close()
    with (work / "encode.log").open("rb") as log:
        for line in log:
            check(b"fontselect: failed" not in line.lower(),
                  "当前字体缺字，请把 font 改为此机器上可用的中文字体并检查原文")
    check(encoder.returncode == 0, "预览编码失败，请检查 FFmpeg 的 libx264、AAC 及 libass 支持")


def build(path, dest):
    check(not os.path.lexists(dest), "目标已存在，请指定新的预览目录")
    plan = json.loads(path.read_text(encoding="utf-8-sig"))
    fields(plan, "fps size font media picture sound captions")
    fps = plan["fps"]
    check(type(fps) is int and fps in (25, 30), "fps 只支持 25 或 30")
    w, h = plan["size"]
    check(all(type(d) is int and 240 <= d <= 1280 and d % 2 == 0 for d in (w,h)),
          "预览宽高均需为 240 至 1280 之间的偶数")
    check(isinstance(plan.get("captions", []), list), "captions 应为数组")
    for src in plan["media"].values():
        fields(src, "path sound flip hlg")
        check(all(type(v) is bool for k, v in src.items() if k != "path"), "素材开关必须为布尔值")
        file = (path.parent / src["path"]).resolve(strict=True)
        check(file.is_file(), "请指定本地音视频文件")
        src["path"] = str(file)
    picture, sound = [list(track(plan, kind)) for kind in ("picture", "sound")]
    frames = sum(c[0] for c in picture)
    check(frames == sum(c[0] for c in sound), "画面和声音的总帧数不一致")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        subtitles(plan, work, frames / fps)
        audio(sound, fps, work)
        render(plan, picture, work)
        dest.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name in ("dialogue.ass", "dialogue.srt", "preview.mp4"):
            with (work / name).open("rb") as source, (dest / name).open("xb") as target:
                shutil.copyfileobj(source, target)
    print(f"{dest / 'preview.mp4'}  {frames} 帧  {frames / fps:.3f} 秒")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("new_dir", type=Path)
    opts = parser.parse_args()
    try:
        build(opts.plan.resolve(), opts.new_dir)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ArithmeticError, sp.SubprocessError) as e:
        sys.exit(f"粗剪失败，{e}")
