"""Turn a highlight (start/end in the VOD) into a finished vertical Short."""
import subprocess
from pathlib import Path

from . import captions


def _run(cmd, cwd=None):
    subprocess.run(cmd, check=True, cwd=cwd, capture_output=True)


def make_short(vod: Path, start: float, end: float, out: Path, title: str,
               credit: str, cfg: dict) -> Path:
    w, h = cfg["width"], cfg["height"]
    work = out.parent
    work.mkdir(parents=True, exist_ok=True)
    raw = work / f"{out.stem}_raw.mp4"
    ass = work / f"{out.stem}.ass"

    # 1) cut the segment (re-encode for frame-accurate cuts)
    _run(["ffmpeg", "-y", "-v", "error", "-ss", f"{start:.2f}", "-i", str(vod),
          "-t", f"{end - start:.2f}", "-c:v", "libx264", "-preset", "veryfast",
          "-crf", "20", "-c:a", "aac", "-b:a", "160k", str(raw)])

    # 2) captions + title + credit
    words = []
    if cfg.get("captions", True):
        try:
            words = captions.transcribe_words(raw, cfg.get("whisper_model", "small"),
                                              cfg.get("language"))
        except Exception as e:  # never lose a clip because captions failed
            print(f"    ! captions skipped: {e}")
    captions.write_ass(ass, words, end - start, title, credit, w, h,
                       cfg.get("font", "Arial"), cfg.get("title_overlay", True))

    # 3) vertical layout
    if cfg.get("layout", "blur") == "crop":
        vf = f"scale=-2:{h},crop={w}:{h},ass={ass.name}"
        filt = ["-vf", vf]
    else:
        fc = (f"[0:v]split[a][b];"
              f"[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=25:3,eq=brightness=-0.08[bg];"
              f"[b]scale={w}:-2[fg];"
              f"[bg][fg]overlay=(W-w)/2:(H-h)/2-80,ass={ass.name}[v]")
        filt = ["-filter_complex", fc, "-map", "[v]", "-map", "0:a?"]

    _run(["ffmpeg", "-y", "-v", "error", "-i", raw.name, *filt,
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
          "-r", "30", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart",
          out.name], cwd=work)

    raw.unlink(missing_ok=True)
    ass.unlink(missing_ok=True)
    return out
