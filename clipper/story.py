"""Build a vertical Short from AI-generated scene clips + a story.yaml script.

Folder layout (one folder per story):
  stories/billu-ka-interview/
    story.yaml      title, hook, scenes (prompt + caption), hashtags
    1.mp4 2.mp4 …   the clips you generated, one per scene (any size; made vertical automatically)
    music.mp3       optional background music (YouTube Audio Library is safe)
"""
import json
import re
import subprocess
from pathlib import Path

import yaml

W, H = 1080, 1920


def load(folder: Path) -> dict:
    data = yaml.safe_load((folder / "story.yaml").read_text(encoding="utf-8"))
    data["slug"] = folder.name
    return data


def scene_files(folder: Path, n: int) -> list[Path | None]:
    out = []
    for i in range(1, n + 1):
        hit = None
        for ext in ("mp4", "mov", "webm", "mkv"):
            p = folder / f"{i}.{ext}"
            if p.exists():
                hit = p
                break
        out.append(hit)
    return out


def missing(folder: Path) -> list[int]:
    st = load(folder)
    return [i + 1 for i, f in enumerate(scene_files(folder, len(st["scenes"]))) if f is None]


def _dur(p: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(p)],
                         capture_output=True, text=True, check=True).stdout
    return float(json.loads(out)["format"]["duration"])


def _has_audio(p: Path) -> bool:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries", "stream=index",
                          "-of", "csv=p=0", str(p)], capture_output=True, text=True).stdout
    return bool(out.strip())


def _clean(t: str) -> str:
    t = re.sub(r"[^\w\s\.,!?'\"&:%#@\-ऀ-ॿ]", "", t or "")
    return t.replace("{", "(").replace("}", ")").strip()


def _ts(t: float) -> str:
    h, r = divmod(max(t, 0), 3600)
    m, s = divmod(r, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def build(folder: Path, out: Path, font: str = "Arial", ai_label: bool = True) -> Path:
    st = load(folder)
    files = scene_files(folder, len(st["scenes"]))
    if any(f is None for f in files):
        raise FileNotFoundError(f"missing scene clips: {missing(folder)} in {folder}")
    work = out.parent / f"_{st['slug']}"
    work.mkdir(parents=True, exist_ok=True)

    # 1) normalise every scene: vertical 1080x1920 (blurred fill), 30fps, with an audio track
    parts, times, t = [], [], 0.0
    for i, (src, sc) in enumerate(zip(files, st["scenes"]), 1):
        dst = work / f"s{i}.mp4"
        trim = sc.get("seconds")
        vf = (f"[0:v]split[a][b];[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
              f"boxblur=25:3[bg];[b]scale={W}:{H}:force_original_aspect_ratio=decrease[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2,fps=30,format=yuv420p[v]")
        cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
        if not _has_audio(src):
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
        cmd += ["-filter_complex", vf, "-map", "[v]", "-map", "0:a" if _has_audio(src) else "1:a",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", "-ar", "44100", "-ac", "2",
                "-shortest"]
        if trim:
            cmd += ["-t", str(trim)]
        subprocess.run(cmd + [str(dst)], check=True, capture_output=True)
        d = _dur(dst)
        parts.append(dst)
        times.append((t, t + d, sc.get("caption", "")))
        t += d
    total = t

    # 2) concatenate
    lst = work / "list.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in parts), encoding="utf-8")
    joined = work / "joined.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", lst.name,
                    "-c", "copy", joined.name], check=True, capture_output=True, cwd=work)

    # 3) captions per scene + hook title + "AI generated" label
    ass = work / "subs.ass"
    lines = [f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{font},78,&H00FFFFFF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,0,0,3,4,0,2,70,70,330,1
Style: Title,{font},76,&H0000F0FF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,6,0,8,60,60,160,1
Style: AI,{font},34,&H00FFFFFF,&H00FFFFFF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,3,2,0,9,40,40,60,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""]
    hook = st.get("hook") or st["title"]
    lines.append(f"Dialogue: 1,{_ts(0)},{_ts(min(total, st.get('hook_seconds', 4)))},Title,,0,0,0,,{_clean(hook)}")
    if ai_label:
        lines.append(f"Dialogue: 1,{_ts(0)},{_ts(total)},AI,,0,0,0,,AI generated")
    for a, b, cap in times:
        if cap:
            lines.append(f"Dialogue: 0,{_ts(a)},{_ts(b)},Cap,,0,0,0,,{_clean(cap)}")
    ass.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 4) burn subs, mix optional music under the clip audio
    music = next((folder / m for m in ("music.mp3", "music.m4a", "music.wav") if (folder / m).exists()), None)
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", joined.name]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music.resolve()),
                "-filter_complex", f"[0:v]ass={ass.name}[v];[1:a]volume={st.get('music_volume', 0.25)}[m];"
                                   f"[0:a][m]amix=inputs=2:duration=first:dropout_transition=0[a]",
                "-map", "[v]", "-map", "[a]"]
    else:
        cmd += ["-vf", f"ass={ass.name}"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", "-t", f"{total:.2f}", str(out.resolve())]
    subprocess.run(cmd, check=True, capture_output=True, cwd=work)
    for p in work.iterdir():
        p.unlink()
    work.rmdir()
    return out
