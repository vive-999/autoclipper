"""Background songs for Instagram Reels.

Instagram's API can't attach a song from Instagram's own music library, so the song is
mixed into the video file itself (under the original sound) before it is uploaded.

Use royalty-free / no-copyright music (YouTube Audio Library, Pixabay Music, NCS ...).
Copyrighted film or pop songs mixed in like this can get the Reel muted or blocked.
"""
import json
import random
import subprocess
from pathlib import Path

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac", ".webm"}


def from_url(url: str, cache: Path) -> Path:
    """Download a song's audio from a YouTube (or any yt-dlp) link once; reuse it afterwards."""
    import yt_dlp
    cache.mkdir(parents=True, exist_ok=True)
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "format": "bestaudio/best",
            "outtmpl": str(cache / "%(title).60s [%(id)s].%(ext)s"), "noplaylist": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        vid = info.get("id", "")
        got = [f for f in cache.glob(f"*[[]{vid}[]].*") if f.suffix.lower() in AUDIO_EXT | {".webm"}]
        if got:
            return got[0]
        print(f"    downloading song: {info.get('title')}")
        ydl.process_info(info)
        return Path(ydl.prepare_filename(info))


def pick(spec: str | Path | None, root: Path | None = None) -> Path | None:
    """`spec` is a YouTube/song link, a song file, or a folder of songs (a random one is picked).
    None/'' = no music."""
    if not spec:
        return None
    spec = str(spec).strip().strip('"')
    if spec.lower().startswith(("http://", "https://")):
        return from_url(spec, (root or Path.cwd()) / "music")
    p = Path(spec)
    if not p.is_absolute() and root is not None and not p.exists():
        p = root / p
    if p.is_dir():
        songs = sorted(f for f in p.iterdir() if f.suffix.lower() in AUDIO_EXT)
        if not songs:
            raise FileNotFoundError(f"no songs ({', '.join(sorted(AUDIO_EXT))}) in folder {p}")
        return random.choice(songs)
    if not p.exists():
        raise FileNotFoundError(f"song not found: {p}")
    return p


def _probe(path: Path) -> tuple[float, bool]:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True)
    j = json.loads(out.stdout)
    has_audio = any(s.get("codec_type") == "audio" for s in j.get("streams", []))
    return float(j["format"]["duration"]), has_audio


def mix(video: Path, song: Path, out: Path, volume: float = 0.25, original: float = 1.0,
        start: float | None = None) -> Path:
    """Write `out` = `video` with `song` underneath. volume/original are gains (1.0 = unchanged).
    start = seconds into the song to begin (None = a random point in its first half)."""
    vdur, has_audio = _probe(video)
    sdur, _ = _probe(song)
    if start is None:
        start = random.uniform(0, max(0.0, min(sdur / 2, sdur - vdur))) if sdur > vdur + 5 else 0.0
    fade = min(1.5, vdur / 4)
    song_chain = (f"[1:a]volume={volume},afade=t=in:d=0.5,"
                  f"afade=t=out:st={max(0.0, vdur - fade):.2f}:d={fade:.2f}[m]")
    if has_audio:
        fc = (f"{song_chain};[0:a]volume={original}[o];"
              f"[o][m]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[a]")
    else:
        fc = song_chain.replace("[m]", "[a]")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video),
                    "-ss", f"{start:.2f}", "-stream_loop", "-1", "-i", str(song),
                    "-filter_complex", fc, "-map", "0:v", "-map", "[a]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                    "-t", f"{vdur:.2f}", "-movflags", "+faststart", str(out)],
                   check=True, capture_output=True)
    return out


def song_name(song: Path) -> str:
    """'Alan Walker - Faded (NCS).mp3' -> 'Alan Walker - Faded (NCS)' — used as the Reel's audio name."""
    import re
    return re.sub(r"\s*\[[\w-]{6,}\]$", "", song.stem).replace("_", " ").strip()[:60]
