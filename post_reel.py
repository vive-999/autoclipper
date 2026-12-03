"""Post one video to Instagram (@viralhardin) as a Reel, right now.

    python post_reel.py <url or file>
    python post_reel.py <url> --caption "Carry ka reaction 😳 #carryminati"
    python post_reel.py <url> --dry-run        # upload + check, but don't publish
    python post_reel.py <url> --music "https://youtube.com/watch?v=SONG"   # add a song underneath
    python post_reel.py <url> --music music --music-volume 0.3             # random song from a folder

<url> can be a YouTube / Shorts link, a direct .mp4 link, Google Drive, Twitch clip...
(anything yt-dlp can download) or a video file on this PC.

Token: the IG_TOKEN environment variable, or the first line of intstoken.txt in this
folder (gitignored). Account settings come from config.yaml → channels → viralhardin → instagram.
"""
import argparse
import os
import re
import sys
import tempfile
from pathlib import Path

import yaml

from clipper import instagram

ROOT = Path(__file__).resolve().parent


def load_ig(channel: str) -> dict:
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    ig = ((cfg.get("channels") or {}).get(channel) or {}).get("instagram") or {}
    if not ig:
        sys.exit(f"No instagram settings for channel '{channel}' in config.yaml")
    return ig


def load_token(ig: dict) -> str:
    raw = os.environ.get(ig.get("token_secret", "IG_TOKEN")) or ""
    f = ROOT / "intstoken.txt"
    if not raw.strip() and f.exists():
        raw = f.read_text(encoding="utf-8")
    tok = next((l.strip() for l in raw.splitlines() if l.strip()), "")   # first line only
    if not tok:
        sys.exit("No token. Put it in intstoken.txt (first line) or set $env:IG_TOKEN.")
    return tok


def download(url: str, out: Path) -> tuple[Path, dict]:
    import yt_dlp
    opts = {"outtmpl": str(out / "reel.%(ext)s"), "quiet": True, "no_warnings": True, "noprogress": True,
            "format": "bv*[ext=mp4][height<=1920]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b",
            "merge_output_format": "mp4"}
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
    files = sorted(out.glob("reel.*"), key=lambda p: p.stat().st_size, reverse=True)
    if not files:
        sys.exit("Download failed — no video file.")
    return files[0], info or {}


def make_caption(info: dict) -> str:
    title = re.sub(r"(?i)\s*#shorts\b", "", info.get("title") or "").strip()
    desc_lines = [l for l in (info.get("description") or "").splitlines()
                  if l.strip() and not all(w.startswith("#") for w in l.split())]
    tags = re.findall(r"#\w+", info.get("description") or "")
    tags = [t for t in dict.fromkeys(tags) if t.lower() != "#shorts"]
    tags += [t for t in ("#reels", "#reelsindia") if t not in tags]
    body = "\n".join(desc_lines[:3]).strip()
    return "\n\n".join(x for x in (title, body, " ".join(tags[:30])) if x)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("source", help="video URL or local file")
    p.add_argument("--caption", help="caption to use (default: video title + tags)")
    p.add_argument("--channel", default="viralhardin", help="channel key in config.yaml")
    p.add_argument("--no-feed", action="store_true", help="Reels tab only, not the profile grid")
    p.add_argument("--dry-run", action="store_true", help="upload and check, but don't publish")
    p.add_argument("--music", help="song: YouTube link, audio file, or folder (random); 'none' = no song")
    p.add_argument("--music-volume", type=float, default=0.25, help="song loudness 0-1 (default 0.25)")
    p.add_argument("--original-volume", type=float, default=1.0, help="video's own sound 0-1 (default 1.0)")
    p.add_argument("--music-start", help="start the song at e.g. 1:05 (default: random)")
    p.add_argument("--audio-name", help="name shown for the Reel's audio (default: song name)")
    a = p.parse_args()

    ig = load_ig(a.channel)
    tok = load_token(ig)
    prof = instagram.me(ig, tok)
    ig_id = str(prof.get("user_id") or prof.get("id"))
    print(f"Account: @{prof.get('username')}")

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(a.source.strip('"'))
        if src.exists():
            video, info = src, {"title": src.stem}
        else:
            print("Downloading ...")
            video, info = download(a.source, Path(tmp))
        audio = a.audio_name
        if a.music and a.music.strip().lower() not in ("none", "off", "no"):
            from clipper import music as mus
            song = mus.pick(a.music, ROOT)
            start = None
            if a.music_start:
                parts = [float(x) for x in a.music_start.split(":")]
                start = sum(v * 60 ** i for i, v in enumerate(reversed(parts)))
            print(f"Adding song: {mus.song_name(song)}")
            video = mus.mix(video, song, Path(tmp) / "reel_music.mp4", a.music_volume, a.original_volume, start)
            audio = audio or mus.song_name(song)
        size_mb = video.stat().st_size / 1e6
        caption = a.caption if a.caption is not None else make_caption(info)
        print(f"Video: {video.name} ({size_mb:.1f} MB)")
        print(f"Caption:\n---\n{caption}\n---")
        if size_mb > 300:
            sys.exit("Too big for a Reel (max ~300 MB).")
        print("Uploading to Instagram (processing can take a minute) ...")
        res = instagram.publish_reel(ig, tok, ig_id, video, caption,
                                     share_to_feed=not a.no_feed, publish=not a.dry_run,
                                     audio_name=audio)
    if a.dry_run:
        print("Dry run OK — Instagram accepted the video. Nothing was published.")
    else:
        print(f"Posted! {res.get('permalink') or res['id']}")


if __name__ == "__main__":
    try:
        main()
    except instagram.IGError as e:
        sys.exit("Instagram error: " + re.sub(r"EA[A-Za-z0-9]{40,}", "***", str(e)))
