"""Download footage from VODs a campaign has given you permission to clip.

GitHub runners have limited disk and time, so we never download a whole VOD's video:
  * audio_only()  -> small audio file used to find highlights
  * section()     -> only the seconds of video needed for one Short
"""
from pathlib import Path

import yt_dlp
from yt_dlp.utils import download_range_func

BASE = {"quiet": True, "no_warnings": True, "noprogress": True, "retries": 5}


def _run(url: str, opts: dict) -> Path:
    with yt_dlp.YoutubeDL({**BASE, **opts}) as ydl:
        info = ydl.extract_info(url, download=True)
        vid = info["id"]
    out_dir = Path(opts["outtmpl"]).parent
    matches = sorted(out_dir.glob(f"{vid}*"), key=lambda p: p.stat().st_mtime)
    if not matches:
        raise RuntimeError(f"download produced no file for {url}")
    return matches[-1]


def audio_only(url: str, out_dir: Path, start: float = 0, end: float | None = None) -> Path:
    """Audio of the VOD (optionally only start..end seconds). Times in the returned
    file are relative to `start`."""
    out_dir.mkdir(parents=True, exist_ok=True)
    opts = {"outtmpl": str(out_dir / "%(id)s.audio.%(ext)s"),
            "format": "audio_only/ba[abr<=96]/ba/worst"}
    if start or end:
        opts["download_ranges"] = download_range_func(None, [(start, end or float("inf"))])
    return _run(url, opts)


def section(url: str, start: float, end: float, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    return _run(url, {
        "outtmpl": str(out_dir / f"%(id)s.{int(start)}.%(ext)s"),
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "download_ranges": download_range_func(None, [(start, end)]),
        "force_keyframes_at_cuts": True,
    })
