"""AutoClipper — clip permitted streamer VODs into Shorts, post them to one or more
YouTube channels, and report to Telegram.

Setup (on your PC, once per channel):
  python run.py auth --channel english       sign in, pick the channel, creates its token file
  python run.py telegram-test                finds your Telegram chat id, sends a test message

Daily use (GitHub Actions runs `ci` automatically):
  python run.py ci               plan new VODs + post next Short per channel + Telegram stats
  python run.py plan             find highlights in new VODs (audio only, fast)
  python run.py post             render + upload the best pending Short(s)
  python run.py stats            refresh views + Telegram report
  python run.py preview [-n 3] [--campaign NAME]   render pending Shorts into output/ (no upload)
  python run.py preview --file x.mp4 --campaign NAME   clip a local video file
"""
import argparse
import os
import subprocess
import random
import shutil
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml


def _find_ffmpeg():
    """Windows: if ffmpeg isn't on PATH, look where winget / C:\\ffmpeg put it and add it for this run."""
    if shutil.which("ffmpeg") or os.name != "nt":
        return
    roots = [Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WinGet" / "Packages",
             Path("C:/ffmpeg"), Path("C:/Program Files/ffmpeg")]
    for root in roots:
        if root.exists():
            hit = next(root.rglob("ffmpeg.exe"), None)
            if hit:
                os.environ["PATH"] = str(hit.parent) + os.pathsep + os.environ.get("PATH", "")
                return


_find_ffmpeg()

from clipper import db, edit, highlights, telegram
from clipper.telegram import esc

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output"
IST = timezone(timedelta(hours=5, minutes=30))
MAX_ATTEMPTS = 3
DEFAULT_CHANNEL = {"token_secret": "YT_TOKEN_JSON", "token_file": "token.json", "label": "Channel"}


# ---------------------------------------------------------------- config helpers
def load_cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def campaigns(cfg):
    return {c["name"]: c for c in cfg["campaigns"]}


def channels(cfg):
    return cfg.get("channels") or {"main": DEFAULT_CHANNEL}


def channel_of(cfg, camp):
    chs = channels(cfg)
    return camp.get("channel") or next(iter(chs))


def secs(t) -> float:
    """'1:02:03' / '14:58' / 90 -> seconds"""
    if t is None or t == "":
        return 0.0
    if isinstance(t, (int, float)):
        return float(t)
    parts = [float(p) for p in str(t).split(":")]
    total = 0.0
    for p in parts:
        total = total * 60 + p
    return total


def sources(camp):
    """Normalise sources to dicts: {url, start, end, streamer}."""
    out = []
    for s in camp.get("sources") or []:
        if isinstance(s, str):
            s = {"url": s}
        url = (s.get("url") or "").strip()
        if not url or "XXXXXXXX" in url:
            continue
        out.append({"url": url.split("?t=")[0], "start": secs(s.get("start")),
                    "end": secs(s.get("end")) or None,
                    "streamer": s.get("streamer") or camp["streamer"]})
    return out


ON_GITHUB = os.environ.get("GITHUB_ACTIONS") == "true"


def runs_here(camp):
    """local_only campaigns (YouTube sources) are skipped on GitHub, where YouTube blocks downloads."""
    return camp.get("enabled", True) and not (ON_GITHUB and camp.get("local_only", False))


def campaign_active(camp):
    return camp.get("enabled", True) and sources(camp)


# ---------------------------------------------------------------- planning
def pick_template(con, camp) -> str:
    """Random headline template, skipping the ones used for this campaign's most recent clips."""
    temps = camp["title_templates"]
    recent = [r["hook_tpl"] for r in con.execute(
        "SELECT hook_tpl FROM clips WHERE campaign=? AND hook_tpl IS NOT NULL ORDER BY id DESC LIMIT ?",
        (camp["name"], max(len(temps) - 3, 0)))] if con else []
    fresh = [t for t in temps if t not in recent] or temps
    return random.choice(fresh)


def make_titles(camp, streamer, topic=None, tags=None, extra_desc="", hook=None, template=None):
    """tags: hashtags for this source (campaign + description + comments). topic: e.g. 'GTA VI'.
    hook: ready headline (e.g. from a viewer comment); otherwise `template` is filled in."""
    tags = tags or camp.get("hashtags", [])
    topic = topic or camp.get("default_topic", "stream")
    if not hook:
        hook = (template or random.choice(camp["title_templates"])).format(streamer=streamer, topic=topic)
    want = [x.lower() for x in camp.get("title_hashtags", ["#shorts"])]
    title_tags = [t for t in tags if t.lower() in want]
    base = {t.lower() for t in camp.get("hashtags", [])}
    cand = [t for t in tags if t.lower() not in want and t.lower() not in hook.lower()]
    cand = [t for t in cand if t.lower() not in base] + [t for t in cand if t.lower() in base]   # source tags first
    extra = cand[:camp.get("title_extra_tags", 1)]
    title = f"{hook} {' '.join(title_tags + extra)}".strip()
    if len(title) > 100:
        title = hook[:100]
    desc = camp["description"].format(streamer=streamer, topic=topic).rstrip()
    if extra_desc:
        desc += "\n" + extra_desc
    desc += "\n\n" + " ".join(tags)
    return hook, title, desc


EMOJI = ["😂", "🤣", "💀", "😳", "🔥", "😭", "🤯"]


def add_clips(con, cfg, camp, vod_url, picks, streamer, offset=0.0, tags=None, topic=None, extra_desc="",
              comment_hooks=None, pool=None):
    """comment_hooks: [(abs_seconds, headline, likes)] — a clip containing that moment uses the comment as headline."""
    tags = tags or camp.get("hashtags", [])
    used = set()
    for s, e, score in picks:
        a, b = s + offset, e + offset
        hook, tpl = None, None
        for t, text, _ in comment_hooks or []:
            if a - 15 <= t <= b and text not in used:
                used.add(text)
                hook = text if any(ch in text for ch in EMOJI) else f"{text} {random.choice(EMOJI)}"
                break
        while not hook and pool:                      # popular comments / description lines
            text = pool.pop(0)
            if text not in used:
                used.add(text)
                hook = text if any(ch in text for ch in EMOJI) else f"{text} {random.choice(EMOJI)}"
        if not hook:
            tpl = pick_template(con, camp)
        hook, title, desc = make_titles(camp, streamer, topic, tags, extra_desc, hook=hook, template=tpl)
        credit = camp.get("credit", "@{streamer}").format(streamer=streamer)
        con.execute("INSERT INTO clips(campaign,channel,vod_url,start,end,score,hook,hook_tpl,title,description,tags,credit)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (camp["name"], channel_of(cfg, camp), vod_url, a, b, score,
                     hook, tpl, title, desc, ",".join(tags), credit))
        con.commit()


def find_picks(cfg, camp, media: Path, per_vod=None, boost=None):
    c = {**cfg["clips"], **(camp.get("clips") or {})}
    if per_vod:
        c["per_vod"] = per_vod
    return highlights.find(media, c["per_vod"], c["min_seconds"], c["max_seconds"],
                           c["pre_roll"], c["min_gap"], boost)


def cmd_plan(con, cfg, report):
    from clipper import fetch
    if not shutil.which("ffmpeg"):
        report["errors"].append("ffmpeg not found. Install it (winget install Gyan.FFmpeg), "
                                "then CLOSE and reopen PowerShell and check `ffmpeg -version`.")
        return
    for camp in cfg["campaigns"]:
        if not runs_here(camp):
            continue
        for src in sources(camp):
            plan_source(con, cfg, camp, src, report)


def plan_source(con, cfg, camp, src, report, per_vod=None, force=False, meta_info=None) -> int:
    """Find highlights in one source and queue them. Returns number of clips queued."""
    from clipper import fetch
    key = f"{src['url']}#{src['start']:.0f}-{src['end'] or 0:.0f}"
    row = con.execute("SELECT * FROM vods WHERE url=?", (key,)).fetchone()
    if row and not force and (row["done"] or row["attempts"] >= MAX_ATTEMPTS):
        return 0
    con.execute("INSERT OR IGNORE INTO vods(url,campaign) VALUES(?,?)", (key, camp["name"]))
    tmp = Path(tempfile.mkdtemp())
    try:
        print(f"plan: {camp['name']} {src['url']} [{src['start']:.0f}-{src['end'] or 'end'}] "
              "(downloading audio + finding highlights, can take a while)...")
        audio = fetch.audio_only(src["url"], tmp, src["start"], src["end"])
        mi = meta_info or {}
        boost = [t - src["start"] for t in mi.get("marks", []) if t >= src["start"] + 60]
        if boost:
            print(f"using {len(boost)} timestamps from viewer comments as highlight hints")
        picks = find_picks(cfg, camp, audio, per_vod, boost)
        add_clips(con, cfg, camp, src["url"], picks, src["streamer"], offset=src["start"],
                  tags=mi.get("tags"), topic=mi.get("topic"), extra_desc=mi.get("extra_desc", ""),
                  comment_hooks=mi.get("hooks"), pool=list(mi.get("pool") or []))
        con.execute("UPDATE vods SET done=1, error=NULL WHERE url=?", (key,))
        report["planned"].append((src["streamer"], len(picks)))
        print(f"found {len(picks)} highlights")
        return len(picks)
    except Exception as e:
        con.execute("UPDATE vods SET attempts=attempts+1, error=? WHERE url=?", (str(e)[:500], key))
        report["errors"].append(f"Could not read VOD {src['url']}: {str(e)[:200]}")
        return 0
    finally:
        con.commit()
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- rendering
def render(cfg, row, out: Path) -> Path:
    camp = campaigns(cfg).get(row["campaign"], {})
    hook = row["hook"] or row["title"].replace("#shorts", "").strip()
    credit = row["credit"] or f"@{camp.get('streamer', '')}"
    ecfg = {**cfg["edit"], **(camp.get("edit") or {})}
    url = row["vod_url"]
    if url.startswith("file://"):
        return edit.make_short(Path(url[7:]), row["start"], row["end"], out, hook, credit, ecfg)
    from clipper import fetch
    tmp = Path(tempfile.mkdtemp())
    try:
        part = fetch.section(url, row["start"], row["end"], tmp)
        dur = highlights.duration(part)
        return edit.make_short(part, 0, dur, out, hook, credit, ecfg)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def pending(con, n, channel=None, campaign=None):
    q, args = ("SELECT * FROM clips WHERE video_id IS NULL AND COALESCE(ig_only, 0) = 0 AND fails < ?",
               [MAX_ATTEMPTS])
    if channel:
        q += " AND COALESCE(channel, ?) = ?"
        args += [channel, channel]
    if campaign:
        q += " AND campaign = ?"
        args.append(campaign)
    return con.execute(q + " ORDER BY score DESC LIMIT ?", args + [n]).fetchall()


def cmd_post(con, cfg, report):
    from clipper import upload
    u = cfg["upload"]
    camps = campaigns(cfg)
    for ch_name, ch in channels(cfg).items():
        n = int(ch.get("per_run", u.get("per_run", 1)))
        rows = [r for r in pending(con, n * 20, ch_name) if runs_here(camps.get(r["campaign"], {}))][:n]
        if not rows:
            if any(channel_of(cfg, c) == ch_name and runs_here(c) for c in cfg["campaigns"]):
                report["warnings"].append(f"{ch.get('label', ch_name)}: no clips left to post — add VOD links.")
            continue
        try:
            yt = upload.service(ch)
            if not upload.channel(yt):
                raise RuntimeError(f"login is an account WITHOUT a YouTube channel — run "
                                   f"`python run.py auth --channel {ch_name}` and pick the channel's account")
        except Exception as e:
            report["errors"].append(f"{ch.get('label', ch_name)}: {e}")
            continue
        from clipper import trends
        try:
            trending = trends.get(con, yt)
        except Exception:
            trending = []
        for row in rows:
            tmp = Path(tempfile.mkdtemp())
            try:
                print(f"post[{ch_name}]: clip {row['id']} {row['start']:.0f}-{row['end']:.0f}s")
                video = render(cfg, row, tmp / f"clip_{row['id']}.mp4")
                desc, tags = yt_extras(row, trending)
                vid = upload.upload(yt, video, row["title"], desc, tags, u)
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                con.execute("UPDATE clips SET video_id=?, posted_at=?, error=NULL, channel=? WHERE id=?",
                            (vid, now, ch_name, row["id"]))
                con.commit()
                park_for_instagram(con, cfg, ch_name, ch, row, video, report,
                                   music=music_opts(ig_cfg(cfg, ch_name) or {}))   # posted by the instagram step
                camp = camps.get(row["campaign"], {})
                report["posted"].append({"title": row["title"], "vid": vid, "channel": ch.get("label", ch_name),
                                         "submit": camp.get("submit_reminder", False),
                                         "campaign": camp.get("display_name", row["campaign"])})
            except Exception as e:
                con.execute("UPDATE clips SET fails=fails+1, error=? WHERE id=?", (str(e)[:500], row["id"]))
                msg = str(e)
                if "quotaExceeded" in msg or "uploadLimitExceeded" in msg:
                    report["errors"].append(f"{ch.get('label', ch_name)}: YouTube daily upload limit reached — retrying next run.")
                    break
                report["errors"].append(f"{ch.get('label', ch_name)} clip {row['id']} failed: {msg[:200]}")
            finally:
                con.commit()
                shutil.rmtree(tmp, ignore_errors=True)



# ---------------------------------------------------------------- instagram (cross-post)
def ig_cfg(cfg, ch_name):
    ig = (channels(cfg).get(ch_name) or {}).get("instagram") or {}
    return ig if ig.get("enabled") else None


CTA_IG = ["Aapke saath kabhi aisa hua hai? Comment mein batao 👇",
          "Tag karo us dost ko jo bilkul aise khelta hai 😂",
          "Isko 1-10 mein kitna doge? 👇",
          "Last wala part dobara dekho 😳 Comment karo kya dikha 👇",
          "Agla part chahiye? Comment mein 'YES' likho 👇",
          "Save kar lo, baad mein dost ko dikhana 😂"]
CTA_YT = ["Comment mein batao aapka reaction 👇", "Aise aur clips ke liye Subscribe karo 🔔",
          "Agla part chahiye? Comment karo 👇", "Dost ko share karo jo aise khelta hai 😂"]


def cta(ig: dict | None, kind: str = "ig") -> str:
    lines = (ig or {}).get("engagement") or (CTA_IG if kind == "ig" else CTA_YT)
    return random.choice(lines)


def ig_caption(row, ig: dict | None = None, trending: list | None = None) -> str:
    """Hook, a comment prompt, the credit line, then max ~12 hashtags (clip's own + trending)."""
    hook = row["hook"] or row["title"]
    tags = [t for t in (row["tags"] or "").split(",") if t and t.lower() != "#shorts"]
    if trending:
        from clipper import trends
        tags = trends.pick(trending, f"{hook} {row['title']} {' '.join(tags)}", tags, 5) + tags
    tags = tags + [t for t in ("#reels", "#reelsindia") if t.lower() not in {x.lower() for x in tags}]
    tags = list(dict.fromkeys(tags))[:12]
    desc = [l for l in (row["description"] or "").splitlines()
            if l.strip() and not all(w.startswith("#") for w in l.split()) and "http" not in l][:2]
    follow = (ig or {}).get("follow_line", "Roz naye gaming moments ke liye follow karo 🎮")
    parts = [hook, cta(ig, "ig"), "\n".join(desc), follow, " ".join(tags)]
    return "\n\n".join(p for p in parts if p and p.strip())


def yt_extras(row, trending: list | None, ig: dict | None = None) -> tuple[str, list[str]]:
    """YouTube description + tags with a comment prompt and today's trending tags added."""
    tags = [t for t in (row["tags"] or "").split(",") if t]
    extra = []
    if trending:
        from clipper import trends
        extra = trends.pick(trending, f"{row['hook'] or ''} {row['title']} {' '.join(tags)}", tags, 4)
    desc = (row["description"] or "").rstrip()
    lines = desc.split("\n\n")
    body = "\n\n".join(lines[:-1]) if len(lines) > 1 and lines[-1].startswith("#") else desc
    tagline = " ".join(list(dict.fromkeys(tags[:2] + extra + tags[2:]))[:15])
    desc = f"{body}\n\n{cta(None, 'yt')}\n\n{tagline}".strip()
    return desc[:5000], tags + extra


def trending_tags(con, ch) -> list[str]:
    """Today's trending tags (cached daily); [] if YouTube can't be reached."""
    from clipper import trends, upload
    try:
        yt = upload.service(ch)
    except Exception:
        yt = None
    try:
        return trends.get(con, yt)
    except Exception:
        return []


def music_opts(ig: dict, args=None) -> dict | None:
    """Song settings for the Instagram copy: CLI flags win over config (instagram: music: ...)."""
    m = dict(ig.get("music") or {}) if isinstance(ig.get("music"), dict) else (
        {"song": ig["music"]} if ig.get("music") else {})
    cli = getattr(args, "music", None) if args else None
    if cli is not None:
        if cli.strip().lower() in ("", "none", "off", "no"):
            return None
        m["song"] = cli
    if not m.get("song"):
        return None
    for k, a in (("volume", "music_volume"), ("original", "original_volume"), ("start", "music_start")):
        v = getattr(args, a, None) if args else None
        if v is not None:
            m[k] = v
    return m


def park_for_instagram(con, cfg, ch_name, ch, row, video: Path, report, music=None, strict=False) -> bool:
    """Save the rendered clip to Google Drive so GitHub can post it to Instagram at publish time.
    `music` (from music_opts) mixes a song under the Instagram copy only."""
    ig = ig_cfg(cfg, ch_name)
    if not ig:
        if strict:
            raise RuntimeError(f"Instagram is not enabled for channel '{ch_name}' in config.yaml")
        return False
    from clipper import gdrive, upload
    try:
        audio = None
        if music:
            from clipper import music as mus
            song = mus.pick(music["song"], ROOT)
            mixed = video.with_name(video.stem + "_ig.mp4")
            mus.mix(video, song, mixed, float(music.get("volume", 0.25)), float(music.get("original", 1.0)),
                    None if music.get("start") in (None, "random") else secs(str(music["start"])))
            video, audio = mixed, mus.song_name(song)
            print(f"    song for Instagram: {audio}")
        fid = gdrive.put(upload.drive_service(ch), video, f"clip_{row['id']}.mp4")
        con.execute("UPDATE clips SET drive_id=?, ig_audio=? WHERE id=?", (fid, audio, row["id"]))
        con.commit()
        print("    saved to Google Drive for Instagram")
        return True
    except Exception as e:
        if strict:
            raise
        msg = f"Instagram copy not saved for clip {row['id']}: {str(e)[:160]}"
        if msg not in report["warnings"]:
            report["warnings"].append(msg)
        return False


def cmd_instagram(con, cfg, report, max_per_run=None):
    """Post Reels whose publish time has arrived (clips parked in Drive by `schedule`/`post`)."""
    from clipper import gdrive, instagram, upload
    now_iso = utc_iso(datetime.now(timezone.utc))
    report.setdefault("ig_posted", [])
    for ch_name, ch in channels(cfg).items():
        ig = ig_cfg(cfg, ch_name)
        if not ig:
            continue
        tok = instagram.token(ig)
        if not tok:
            continue   # token only lives on GitHub; PC runs skip silently
        try:
            prof = instagram.me(ig, tok)
        except Exception as e:
            report["errors"].append(f"Instagram login failed ({ig.get('token_secret', 'IG_TOKEN')}): {str(e)[:200]}")
            continue
        report.setdefault("ig_profiles", []).append(prof)
        ig_id = str(prof.get("user_id") or prof.get("id"))
        _ig_token_age(con, ig, tok, report)
        n = max_per_run or int(ig.get("per_run", 3))
        late = utc_iso(datetime.now(timezone.utc) - timedelta(hours=float(ig.get("max_late_hours", 48))))
        stale = con.execute("SELECT id, drive_id FROM clips WHERE drive_id IS NOT NULL AND ig_media_id IS NULL "
                            "AND COALESCE(channel, ?) = ? AND COALESCE(ig_at, publish_at) IS NOT NULL "
                            "AND COALESCE(ig_at, publish_at) < ?",
                            (ch_name, ch_name, late)).fetchall()
        if stale:
            from clipper import gdrive as _gd
            drv = upload.drive_service(ch)
            for r in stale:
                _gd.delete(drv, r["drive_id"])
                con.execute("UPDATE clips SET drive_id=NULL, ig_error='skipped: too late' WHERE id=?", (r["id"],))
            con.commit()
            report["warnings"].append(f"Instagram: skipped {len(stale)} Reel(s) that were more than "
                                      f"{ig.get('max_late_hours', 48)}h late — run `python run.py ig-catchup` "
                                      "on your PC to queue them again.")
        rows = con.execute(
            "SELECT * FROM clips WHERE drive_id IS NOT NULL AND ig_media_id IS NULL AND ig_fails < 3 "
            "AND COALESCE(channel, ?) = ? AND (COALESCE(ig_at, publish_at) IS NULL OR COALESCE(ig_at, publish_at) <= ?) "
            "ORDER BY COALESCE(ig_at, publish_at, posted_at) LIMIT ?", (ch_name, ch_name, now_iso, n)).fetchall()
        if not rows:
            continue
        trending = trending_tags(con, ch) if ig.get("trending_tags", True) else []
        drive = upload.drive_service(ch)
        for row in rows:
            tmp = Path(tempfile.mkdtemp())
            try:
                print(f"instagram: clip {row['id']}")
                video = gdrive.get(drive, row["drive_id"], tmp / "reel.mp4")
                res = instagram.publish_reel(ig, tok, ig_id, video, ig_caption(row, ig, trending),
                                             audio_name=row["ig_audio"])
                con.execute("UPDATE clips SET ig_media_id=?, ig_permalink=?, ig_posted_at=?, ig_error=NULL WHERE id=?",
                            (res["id"], res["permalink"], now_iso, row["id"]))
                con.commit()
                gdrive.delete(drive, row["drive_id"])
                con.execute("UPDATE clips SET drive_id=NULL WHERE id=?", (row["id"],))
                report["ig_posted"].append({"title": row["hook"] or row["title"], "link": res["permalink"],
                                            "account": prof.get("username", "instagram")})
            except Exception as e:
                con.execute("UPDATE clips SET ig_fails=ig_fails+1, ig_error=? WHERE id=?", (str(e)[:500], row["id"]))
                report["errors"].append(f"Instagram clip {row['id']} failed: {str(e)[:200]}")
                if "limit" in str(e).lower():
                    break
            finally:
                con.commit()
                shutil.rmtree(tmp, ignore_errors=True)


def _ig_token_age(con, ig, tok, report):
    """Track when this token was first seen, refresh weekly, warn before the 60-day expiry."""
    from clipper import instagram
    if ig.get("token_never_expires"):
        return
    fp = instagram.token_fingerprint(tok)
    if db.get_meta(con, "ig_token_fp") != fp:
        db.set_meta(con, "ig_token_fp", fp)
        db.set_meta(con, "ig_token_since", utc_iso(datetime.now(timezone.utc)))
        db.set_meta(con, "ig_token_refreshed", "")
    since = parse_utc(db.get_meta(con, "ig_token_since"))
    last = db.get_meta(con, "ig_token_refreshed") or ""
    age = datetime.now(timezone.utc) - since
    if age > timedelta(days=1) and (not last or datetime.now(timezone.utc) - parse_utc(last) > timedelta(days=7)):
        try:
            r = instagram.refresh(ig, tok)
            db.set_meta(con, "ig_token_refreshed", utc_iso(datetime.now(timezone.utc)))
            if r.get("access_token") == tok:   # same token, expiry extended
                db.set_meta(con, "ig_token_since", utc_iso(datetime.now(timezone.utc)))
                age = timedelta(0)
        except Exception:
            pass
    if age > timedelta(days=50):
        report["warnings"].append(f"Instagram token is {age.days} days old (expires at 60). Generate a new one in "
                                  "your Meta app and update the IG_TOKEN GitHub secret.")


def ig_stats(con, cfg, report):
    from clipper import instagram
    for ch_name, ch in channels(cfg).items():
        ig = ig_cfg(cfg, ch_name)
        tok = instagram.token(ig) if ig else None
        if not tok:
            continue
        if not report.get("ig_profiles"):
            try:
                report.setdefault("ig_profiles", []).append(instagram.me(ig, tok))
            except Exception:
                continue
        rows = con.execute("SELECT id, ig_media_id FROM clips WHERE ig_media_id IS NOT NULL "
                           "ORDER BY ig_posted_at DESC LIMIT 60").fetchall()
        for r in rows:
            st = instagram.media_stats(ig, tok, r["ig_media_id"])
            con.execute("UPDATE clips SET ig_views=?, ig_likes=? WHERE id=?", (st["views"], st["likes"], r["id"]))
        con.commit()


# ---------------------------------------------------------------- scheduling (YouTube native)
def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(s: str) -> datetime:
    return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def day_slots(per_day: int, start: str, end: str) -> list[tuple[int, int]]:
    """per_day evenly spaced (hour, minute) times between start and end (IST)."""
    h1, m1 = map(int, start.split(":"))
    h2, m2 = map(int, end.split(":"))
    a, b = h1 * 60 + m1, h2 * 60 + m2
    if per_day <= 1:
        return [(h1, m1)]
    step = (b - a) / (per_day - 1)
    return [divmod(int(round(a + i * step)), 60) for i in range(per_day)]


def next_publish_times(con, channel: str, count: int, per_day: int, start: str, end: str,
                       every: int | None = None) -> list[str]:
    """Free publish slots after now and after anything already scheduled on this channel.
    every=N  -> one Short every N minutes (inside the daily start-end window)."""
    lead = timedelta(minutes=every if every else 30)
    now = datetime.now(IST) + timedelta(minutes=15)
    last = con.execute("SELECT MAX(m) m FROM (SELECT MAX(publish_at) m FROM clips WHERE COALESCE(channel, ?) = ? "
                       "UNION ALL SELECT MAX(publish_at) FROM stories WHERE channel = ?)",
                       (channel, channel, channel)).fetchone()["m"]
    after = max(now, parse_utc(last).astimezone(IST) + (lead if every else timedelta(0))) if last else now
    if every:
        h1, m1 = map(int, start.split(":"))
        h2, m2 = map(int, end.split(":"))
        out, t = [], after.replace(second=0, microsecond=0)
        if t.minute % 5:                                   # round up to a tidy :x0 / :x5 minute
            t += timedelta(minutes=5 - t.minute % 5)
        while len(out) < count:
            day_start = t.replace(hour=h1, minute=m1)
            day_end = t.replace(hour=h2, minute=m2)
            if t < day_start:
                t = day_start
            if t > day_end:
                t = day_start + timedelta(days=1)
                continue
            out.append(utc_iso(t))
            t += timedelta(minutes=every)
        return out
    out, day = [], after.date()
    times = day_slots(per_day, start, end)
    while len(out) < count:
        for h, m in times:
            slot = datetime(day.year, day.month, day.day, h, m, tzinfo=IST)
            if slot > after and len(out) < count:
                out.append(utc_iso(slot))
        day += timedelta(days=1)
    return out


def source_meta(cfg, url) -> dict:
    """Description, tags and comments of a YouTube source via the API (any logged-in channel works)."""
    from clipper import meta, upload
    vid = meta.video_id(url)
    if not vid:
        return {}
    for ch in channels(cfg).values():
        try:
            m = meta.fetch(upload.service(ch), vid)
            if m:
                return m
        except Exception:
            continue
    return {}


def campaign_for_source(cfg, m):
    """The campaign whose `source_channels` allow-list contains this video's channel."""
    if not m:
        return None
    names = {m.get("channel", "").lower(), m.get("channel_id", "").lower()}
    for c in cfg["campaigns"]:
        allowed = {x.lower().lstrip("@") for x in c.get("source_channels", [])}
        if allowed & {n.lstrip("@") for n in names if n}:
            return c
    return None


def cmd_schedule(con, cfg, args, report):
    from clipper import meta, upload
    camps = campaigns(cfg)
    camp = camps.get(args.campaign) if args.campaign else None
    if args.campaign and not camp:
        sys.exit(f"--campaign must be one of {list(camps)}")
    m = source_meta(cfg, args.url) if args.url else {}
    if m:
        print(f"source: \"{m['title']}\" by {m['channel']} — {len(m['comments'])} comments read")
    if not camp and m:
        camp = campaign_for_source(cfg, m)
    if not camp and args.url and "generic-hindi" in camps:
        # no campaign for this channel: use the generic Hindi titles, credited to the video's channel
        camp = camps["generic-hindi"]
        if not args.streamer:
            args.streamer = (m or {}).get("channel") or camp["streamer"]
    if not camp:   # no link: resume pending clips of the first local campaign
        camp = next((c for c in cfg["campaigns"] if c.get("enabled", True) and c.get("local_only")), None) \
            or next(c for c in cfg["campaigns"] if c.get("enabled", True))
    ch_name = args.channel or channel_of(cfg, camp)
    ch = channels(cfg)[ch_name]
    sc = cfg.get("schedule", {})
    per_day = args.per_day or int(sc.get("per_day", 10))
    start, end = args.start or sc.get("start", "09:00"), args.end or sc.get("end", "23:00")

    if args.url:
        if not shutil.which("ffmpeg"):
            sys.exit("ffmpeg not found — install it and reopen PowerShell (see README).")
        streamer = args.streamer or camp["streamer"]
        src = {"url": args.url.split("&t=")[0].split("?t=")[0], "start": secs(args.from_time),
               "end": secs(args.to_time) or None, "streamer": streamer}
        mi = {}
        if m:
            mi = {"marks": meta.timestamp_marks(m), "tags": meta.tags(m, camp.get("hashtags", [])),
                  "hooks": meta.comment_hooks(m), "pool": meta.headline_pool(m),
                  "topic": meta.topic(m),
                  "extra_desc": f"🎥 Full video: {m['title']} — {m['channel']}\nhttps://www.youtube.com/watch?v={m['id']}"}
            print(f"topic: {mi['topic']} | tags: {' '.join(mi['tags'][:10])}")
        plan_source(con, cfg, camp, src, report, per_vod=args.clips, force=True, meta_info=mi)

    rows = [r for r in pending(con, 10000, ch_name) if r["campaign"] == camp["name"] or not args.url]
    if args.url:
        rows = [r for r in rows if r["vod_url"] == src["url"]]
    if args.limit:
        rows = rows[:args.limit]
    if not rows:
        report["warnings"].append("Nothing to schedule (no new highlights found).")
        return
    rows = sorted(rows, key=lambda r: r["start"])   # keep the story order of the stream
    if getattr(args, "spread", None):
        args.slots = spread_slots(con, ch_name, len(rows), args.spread, args.jitter)
    slots = getattr(args, "slots", None) or next_publish_times(con, ch_name, len(rows), per_day, start, end, args.every)
    rows = rows[:len(slots)]
    only = getattr(args, "only", None)
    ig = ig_cfg(cfg, ch_name)
    music = music_opts(ig or {}, args)
    if only == "instagram":
        return schedule_instagram_only(con, cfg, args, report, ch_name, ch, rows, slots, music,
                                       per_day, start, end)
    if music and only != "youtube" and ig:
        print(f"Instagram copies get a song: {music['song']}")
    yt = upload.service(ch)
    info = upload.channel(yt)
    if not info:
        report["errors"].append(
            f"The YouTube login for '{ch.get('label', ch_name)}' is an account WITHOUT a YouTube channel "
            f"(wrong Google account). Run: python run.py auth --channel {ch_name}  and choose the channel's "
            "account (e.g. raj.viveknew999) / the channel itself. Nothing was rendered; your clips are saved.")
        return
    print(f"Logged in as channel: {info['name']}")
    from clipper import trends
    try:
        trending = trends.get(con, yt)
        print(f"Trending now: {' '.join('#' + t for t in trending[:8])}")
    except Exception:
        trending = []
    plan = (f"spread over {args.spread:g}h at random times" if getattr(args, "spread", None)
            else f"one every {args.every} min" if args.every else f"{per_day}/day")
    print(f"Scheduling {len(rows)} Shorts on {info['name']}: {plan} between {start}-{end} IST")
    done = []
    for i, (row, slot) in enumerate(zip(rows, slots), 1):
        tmp = Path(tempfile.mkdtemp())
        try:
            when = parse_utc(slot).astimezone(IST).strftime("%d %b %H:%M")
            print(f"[{i}/{len(rows)}] rendering clip {row['id']} ({row['start']:.0f}-{row['end']:.0f}s) -> {when} IST")
            video = render(cfg, row, tmp / f"clip_{row['id']}.mp4")
            desc, tags = yt_extras(row, trending)
            vid = upload.upload(yt, video, row["title"], desc, tags, cfg["upload"], slot)
            con.execute("UPDATE clips SET video_id=?, posted_at=?, publish_at=?, channel=?, error=NULL WHERE id=?",
                        (vid, utc_iso(datetime.now(timezone.utc)), slot, ch_name, row["id"]))
            con.commit()
            done.append((vid, slot, row["title"]))
            print(f"    scheduled https://youtube.com/shorts/{vid}")
            if only != "youtube":
                park_for_instagram(con, cfg, ch_name, ch, row, video, report, music=music)
        except Exception as e:
            con.execute("UPDATE clips SET fails=fails+1, error=? WHERE id=?", (str(e)[:500], row["id"]))
            con.commit()
            msg = str(e)
            if "youtubeSignupRequired" in msg or "401" in msg or "invalid_grant" in msg:
                con.execute("UPDATE clips SET fails=fails-1 WHERE id=?", (row["id"],))
                con.commit()
                report["errors"].append(f"YouTube login problem — run `python run.py auth --channel {ch_name}` again. ({msg[:120]})")
                break
            if "quotaExceeded" in msg or "uploadLimitExceeded" in msg or "rateLimitExceeded" in msg:
                con.execute("UPDATE clips SET fails=fails-1 WHERE id=?", (row["id"],))  # not the clip's fault
                con.commit()
                left = len(rows) - len(done)
                report["errors"].append(f"YouTube's daily upload limit reached after {len(done)} uploads. "
                                        f"{left} clips are saved — run `.\\run_local.ps1 schedule` tomorrow to upload the rest.")
                break
            report["errors"].append(f"Clip {row['id']} failed: {msg[:200]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    report["scheduled"] = {"channel": ch.get("label", ch_name), "items": done,
                           "per_day": (f"spread over {args.spread:g}h" if getattr(args, "spread", None)
                                       else f"every {args.every} min" if args.every else f"{per_day}/day")}


def schedule_instagram_only(con, cfg, args, report, ch_name, ch, rows, slots, music, per_day, start, end):
    """--only instagram: render each clip and queue it as a Reel at its slot. Nothing goes to YouTube."""
    if not ig_cfg(cfg, ch_name):
        sys.exit(f"Instagram is not enabled for channel '{ch_name}' in config.yaml")
    if music:
        print(f"Song: {music['song']}")
    plan = (f"spread over {args.spread:g}h" if getattr(args, "spread", None)
            else f"every {args.every} min" if args.every else f"{per_day}/day")
    print(f"Queuing {len(rows)} Reels for Instagram only ({plan}, {start}-{end} IST). "
          "GitHub posts each one at its time.")
    done = []
    for i, (row, slot) in enumerate(zip(rows, slots), 1):
        tmp = Path(tempfile.mkdtemp())
        try:
            when = parse_utc(slot).astimezone(IST).strftime("%d %b %H:%M")
            print(f"[{i}/{len(rows)}] rendering clip {row['id']} ({row['start']:.0f}-{row['end']:.0f}s) -> {when} IST")
            video = render(cfg, row, tmp / f"clip_{row['id']}.mp4")
            park_for_instagram(con, cfg, ch_name, ch, row, video, report, music=music, strict=True)
            con.execute("UPDATE clips SET ig_only=1, publish_at=?, posted_at=?, channel=?, error=NULL WHERE id=?",
                        (slot, utc_iso(datetime.now(timezone.utc)), ch_name, row["id"]))
            con.commit()
            done.append((None, slot, row["title"]))
            print(f"    queued for Instagram at {when} IST")
        except Exception as e:
            con.execute("UPDATE clips SET fails=fails+1, error=? WHERE id=?", (str(e)[:500], row["id"]))
            con.commit()
            report["errors"].append(f"Clip {row['id']} (Instagram) failed: {str(e)[:200]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    report["scheduled"] = {"channel": "Instagram " + ch.get("label", ch_name), "items": done, "per_day": plan}


def ig_slots(n: int, every_min: int, start: str, end: str) -> list[str]:
    """n times (UTC iso) every `every_min` minutes from ~15 min from now, only between start-end IST."""
    sh, sm = map(int, start.split(":"))
    eh, em = map(int, end.split(":"))
    t = datetime.now(IST) + timedelta(minutes=15)
    out = []
    while len(out) < n:
        day_start = t.replace(hour=sh, minute=sm, second=0, microsecond=0)
        day_end = t.replace(hour=eh, minute=em, second=0, microsecond=0)
        if t < day_start:
            t = day_start
        if t > day_end:
            t = day_start + timedelta(days=1)
            continue
        out.append(utc_iso(t + timedelta(minutes=random.randint(-7, 7))))
        t += timedelta(minutes=every_min)
    return out


def cmd_ig_catchup(con, cfg, args, report):
    """Queue again the Reels that never went live on Instagram (skipped because GitHub ran late).
    Re-renders each clip from its source on this PC, adds the song if given, posts at new times."""
    chs = channels(cfg)
    ch_name = args.channel or next((k for k in chs if ig_cfg(cfg, k)), None)
    if not ch_name or not ig_cfg(cfg, ch_name):
        sys.exit("Instagram is not enabled for any channel in config.yaml")
    ch, ig = chs[ch_name], ig_cfg(cfg, ch_name)
    rows = con.execute(
        "SELECT * FROM clips WHERE COALESCE(channel, ?) = ? AND ig_media_id IS NULL AND drive_id IS NULL "
        "AND (ig_error LIKE 'skipped%' OR ig_fails >= 3) ORDER BY views DESC, score DESC LIMIT ?",
        (ch_name, ch_name, args.limit or 1000)).fetchall()
    if not rows:
        print("Nothing to catch up — every clip already went to Instagram.")
        return
    sc = cfg.get("schedule", {})
    start, end = args.start or sc.get("start", "09:00"), args.end or sc.get("end", "23:00")
    every = args.every or 90
    slots = ig_slots(len(rows), every, start, end)
    music = music_opts(ig, args)
    print(f"Re-queuing {len(rows)} Reels for Instagram, one every ~{every} min ({start}-{end} IST)"
          + (f", song: {music['song']}" if music else ""))
    done = []
    for i, (row, slot) in enumerate(zip(rows, slots), 1):
        tmp = Path(tempfile.mkdtemp())
        try:
            when = parse_utc(slot).astimezone(IST).strftime("%d %b %H:%M")
            print(f"[{i}/{len(rows)}] clip {row['id']} -> Instagram {when} IST")
            video = render(cfg, row, tmp / f"clip_{row['id']}.mp4")
            park_for_instagram(con, cfg, ch_name, ch, row, video, report, music=music, strict=True)
            con.execute("UPDATE clips SET ig_at=?, ig_error=NULL, ig_fails=0 WHERE id=?", (slot, row["id"]))
            con.commit()
            done.append((row["video_id"], slot, row["title"]))
        except Exception as e:
            report["errors"].append(f"Clip {row['id']} (Instagram catch-up) failed: {str(e)[:200]}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    report["scheduled"] = {"channel": "Instagram " + ch.get("label", ch_name), "items": done,
                           "per_day": f"every ~{every} min"}


# ---------------------------------------------------------------- AI pet stories (clips you generate)
def cmd_story(con, cfg, args, report):
    from clipper import story, upload
    target = Path(args.url or "stories")
    folders = [target] if (target / "story.yaml").exists() else sorted(
        p for p in target.iterdir() if (p / "story.yaml").exists()) if target.exists() else []
    if not folders:
        sys.exit(f"No story folders found in {target}. Each story needs a story.yaml (see stories/README.md).")
    posted = {r["slug"] for r in con.execute("SELECT slug FROM stories WHERE video_id IS NOT NULL")}
    ready = []
    for f in folders:
        if f.name in posted and not args.preview:
            continue
        miss = story.missing(f)
        if miss:
            print(f"- {f.name}: waiting for clips {', '.join(map(str, miss))}.mp4")
            continue
        ready.append(f)
    if args.limit:
        ready = ready[:args.limit]
    if not ready:
        report["warnings"].append("No stories ready — generate the scene clips and save them as 1.mp4, 2.mp4 … "
                                  "inside the story folder.")
        return
    if args.preview:
        OUT.mkdir(exist_ok=True)
        for f in ready:
            out = OUT / f"story_{f.name}.mp4"
            print(f"building {out.name} ...")
            story.build(f, out, cfg["edit"].get("font", "Arial"))
        print(f"done — check the {OUT} folder")
        if os.name == "nt":
            os.startfile(OUT)
        return

    scfg = cfg.get("stories", {})
    ch_name = args.channel or scfg.get("channel") or next(iter(channels(cfg)))
    ch = channels(cfg)[ch_name]
    sc = cfg.get("schedule", {})
    per_day = args.per_day or int(sc.get("per_day", 10))
    start, end = args.start or sc.get("start", "09:00"), args.end or sc.get("end", "23:00")
    yt = upload.service(ch)
    info = upload.channel(yt)
    if not info:
        report["errors"].append(f"YouTube login for '{ch_name}' has no channel — run `python run.py auth --channel {ch_name}`.")
        return
    slots = next_publish_times(con, ch_name, len(ready), per_day, start, end, args.every)
    done = []
    for f, slot in zip(ready, slots):
        st = story.load(f)
        tmp = Path(tempfile.mkdtemp())
        try:
            when = parse_utc(slot).astimezone(IST).strftime("%d %b %H:%M")
            print(f"story {f.name}: building -> {when} IST")
            video = story.build(f, tmp / f"{f.name}.mp4", cfg["edit"].get("font", "Arial"))
            tags = st.get("hashtags") or scfg.get("hashtags", ["#shorts"])
            title = f"{st['title']} #shorts" if "#shorts" not in st["title"].lower() else st["title"]
            desc = (st.get("description", "").strip() + "\n\n" +
                    scfg.get("footer", "This story is AI-generated (fictional).").strip() + "\n\n" + " ".join(tags))
            vid = upload.upload(yt, video, title, desc, tags, cfg["upload"], slot, synthetic=True,
                                category=str(st.get("category", scfg.get("category_id", "15"))))
            con.execute("INSERT OR REPLACE INTO stories(slug,title,channel,video_id,publish_at) VALUES(?,?,?,?,?)",
                        (f.name, st["title"], ch_name, vid, slot))
            con.commit()
            done.append((vid, slot, st["title"]))
            print(f"    scheduled https://youtube.com/shorts/{vid}")
        except Exception as e:
            report["errors"].append(f"Story {f.name} failed: {str(e)[:200]}")
            if "quotaExceeded" in str(e) or "uploadLimitExceeded" in str(e):
                break
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    report["scheduled"] = {"channel": info["name"], "items": done,
                           "per_day": f"every {args.every} min" if args.every else f"{per_day}/day"}


# ---------------------------------------------------------------- random spread scheduling
def spread_slots(con, ch_name: str, count: int, hours: float, jitter: float = 20) -> list[str]:
    """`count` publish times spread over `hours`, each shifted randomly by ±jitter minutes,
    starting after anything already scheduled on this channel."""
    now = datetime.now(timezone.utc)
    horizon = con.execute("SELECT MAX(m) m FROM (SELECT MAX(publish_at) m FROM clips WHERE COALESCE(channel, ?) = ? "
                          "UNION ALL SELECT MAX(publish_at) FROM stories WHERE channel = ?)",
                          (ch_name, ch_name, ch_name)).fetchone()["m"]
    interval = hours * 60 / max(count, 1)
    after = max(now + timedelta(minutes=20),
                parse_utc(horizon) + timedelta(minutes=interval / 2) if horizon else now)
    slots, last = [], None
    for i in range(count):
        t = after + timedelta(minutes=interval * i + random.uniform(-jitter, jitter))
        t = max(t, now + timedelta(minutes=16), (last or t) + timedelta(minutes=10))
        t = t.replace(second=0, microsecond=0)
        slots.append(utc_iso(t))
        last = t
    return slots


# ---------------------------------------------------------------- stats
def cmd_stats(con, cfg, report):
    from clipper import upload
    report["channels"] = []
    for ch_name, ch in channels(cfg).items():
        try:
            yt = upload.service(ch)
        except Exception as e:
            if any(channel_of(cfg, c) == ch_name and c.get("enabled", True) for c in cfg["campaigns"]):
                report["warnings"].append(f"{ch.get('label', ch_name)}: not logged in yet ({ch.get('token_secret')}).")
            continue
        rows = con.execute("SELECT * FROM clips WHERE video_id IS NOT NULL AND COALESCE(channel, ?) = ?",
                           (ch_name, ch_name)).fetchall()
        data = upload.stats(yt, [r["video_id"] for r in rows]) if rows else {}
        for r in rows:
            d = data.get(r["video_id"])
            if d:
                con.execute("UPDATE clips SET views=?, likes=?, comments=?, privacy=? WHERE id=?",
                            (d["views"], d["likes"], d["comments"], d["privacy"], r["id"]))
        con.commit()
        info = upload.channel(yt)
        info["key"] = ch_name
        report["channels"].append(info)
        now_iso = utc_iso(datetime.now(timezone.utc))
        locked = sum(1 for r in rows if (data.get(r["video_id"]) or {}).get("privacy") == "private"
                     and (not r["publish_at"] or r["publish_at"] < now_iso))
        if locked and cfg["upload"].get("privacy", "public") != "private":
            report["warnings"].append(
                f"{info.get('name', ch_name)}: {locked} Short(s) still PRIVATE after their publish time — Google locks "
                "uploads from unaudited API projects. Submit the free audit form (README → Troubleshooting).")


def cmd_stats_all(con, cfg, report):
    cmd_stats(con, cfg, report)
    try:
        ig_stats(con, cfg, report)
    except Exception as e:
        report["warnings"].append(f"Instagram stats: {str(e)[:150]}")


def build_message(con, cfg, report) -> str:
    now = datetime.now(IST).strftime("%d %b %H:%M IST")
    L = [f"<b>🎬 AutoClipper</b> · {now}"]
    for p in report["posted"]:
        L.append(f"✅ <b>{esc(p['channel'])}</b>: <a href=\"https://youtube.com/shorts/{p['vid']}\">{esc(p['title'])}</a>")
        if p["submit"]:
            L.append(f"   ⏱ <b>Submit this link on Content Rewards ({esc(p['campaign'])}) within 30 min!</b>\n"
                     f"   <code>https://youtube.com/shorts/{p['vid']}</code>")
    for p in report.get("ig_posted", []):
        link = f"<a href=\"{p['link']}\">{esc(p['title'][:60])}</a>" if p.get("link") else esc(p["title"][:60])
        L.append(f"📸 <b>Instagram @{esc(p['account'])}</b>: {link}")
    for streamer, n in report["planned"]:
        L.append(f"🔎 Found {n} new highlights ({esc(streamer)})")
    sch = report.get("scheduled")
    if sch and sch["items"]:
        first = parse_utc(sch["items"][0][1]).astimezone(IST).strftime("%d %b %H:%M")
        last = parse_utc(sch["items"][-1][1]).astimezone(IST).strftime("%d %b %H:%M")
        L.append(f"🗓 <b>Scheduled {len(sch['items'])} Shorts on {esc(sch['channel'])}</b> "
                 f"({sch['per_day']}) — {first} → {last} IST")
        for vid, slot, title in sch["items"][:12]:
            t = parse_utc(slot).astimezone(IST).strftime("%d %b %H:%M")
            L.append(f"   • {t} — <a href=\"https://youtube.com/shorts/{vid}\">{esc(title[:50])}</a>")
        if len(sch["items"]) > 12:
            L.append(f"   … and {len(sch['items']) - 12} more")

    prev = int(db.get_meta(con, "last_total_views", 0))
    for info in report.get("channels", []):
        key = info["key"]
        t = con.execute("SELECT COUNT(*) n, COALESCE(SUM(views),0) v FROM clips "
                        "WHERE video_id IS NOT NULL AND COALESCE(channel, ?) = ?", (key, key)).fetchone()
        q = len(pending(con, 10000, key))
        now_iso = utc_iso(datetime.now(timezone.utc))
        up = con.execute("SELECT COUNT(*) n, MIN(publish_at) a, MAX(publish_at) b FROM clips "
                         "WHERE COALESCE(channel, ?) = ? AND publish_at > ?", (key, key, now_iso)).fetchone()
        live = con.execute("SELECT COUNT(*) FROM clips WHERE video_id IS NOT NULL AND COALESCE(channel, ?) = ? "
                           "AND (publish_at IS NULL OR publish_at <= ?)", (key, key, now_iso)).fetchone()[0]
        L.append(f"\n📺 <b>{esc(info.get('name', key))}</b> — {info.get('subs', 0):,} subs · "
                 f"{t['v']:,} clip views · {live} Shorts live")
        if up["n"]:
            nxt = parse_utc(up["a"]).astimezone(IST).strftime("%d %b %H:%M")
            end = parse_utc(up["b"]).astimezone(IST).strftime("%d %b")
            L.append(f"   🗓 {up['n']} scheduled · next {nxt} · runs until {end}")
            if parse_utc(up["b"]) - datetime.now(timezone.utc) < timedelta(days=1):
                L.append("   👉 Schedule ends within a day — run <code>.\\run_local.ps1 schedule &lt;new stream link&gt;</code>")
        elif q:
            L.append(f"   📦 {q} clips waiting to be scheduled/posted")

    for prof in report.get("ig_profiles", []):
        it = con.execute("SELECT COUNT(*) n, COALESCE(SUM(ig_views),0) v, COALESCE(SUM(ig_likes),0) l FROM clips "
                         "WHERE ig_media_id IS NOT NULL").fetchone()
        waiting = con.execute("SELECT COUNT(*) FROM clips WHERE drive_id IS NOT NULL AND ig_media_id IS NULL").fetchone()[0]
        L.append(f"\n📸 <b>Instagram @{esc(prof.get('username', ''))}</b> — {int(prof.get('followers_count', 0)):,} followers · "
                 f"{it['n']} Reels · {it['v']:,} views · ❤️ {it['l']:,}" + (f" · ⏳ {waiting} waiting" if waiting else ""))
    tot = con.execute("SELECT COALESCE(SUM(views),0) v FROM clips WHERE video_id IS NOT NULL").fetchone()["v"]
    db.set_meta(con, "last_total_views", tot)
    L.append(f"\n📈 All clip views: <b>{tot:,}</b> (+{max(tot - prev, 0):,} since last run)")

    top = con.execute("SELECT title, video_id, views FROM clips WHERE video_id IS NOT NULL "
                      "ORDER BY views DESC LIMIT 3").fetchall()
    if top and top[0]["views"]:
        L.append("🏆 <b>Top Shorts</b>")
        for i, t in enumerate(top, 1):
            L.append(f"{i}. <a href=\"https://youtube.com/shorts/{t['video_id']}\">{esc(t['title'][:55])}</a> — {t['views']:,}")

    for w in report["warnings"]:
        L.append(f"⚠️ {esc(w)}")
    for e in report["errors"]:
        L.append(f"❌ {esc(e)}")
    return "\n".join(L)


# ---------------------------------------------------------------- local helpers
def cmd_preview(con, cfg, args):
    OUT.mkdir(exist_ok=True)
    if args.file:
        camp = campaigns(cfg).get(args.campaign) or sys.exit(f"--campaign must be one of {list(campaigns(cfg))}")
        path = Path(args.file).resolve()
        add_clips(con, cfg, camp, f"file://{path}", find_picks(cfg, camp, path), camp["streamer"])
    else:
        # find highlights in any new VODs first, so there is something to preview
        report = {"posted": [], "planned": [], "warnings": [], "errors": [], "channels": []}
        cmd_plan(con, cfg, report)
        for streamer, n in report["planned"]:
            print(f"found {n} highlights ({streamer})")
        for e in report["errors"]:
            print(f"ERROR: {e}")
    rows = pending(con, args.n, campaign=args.campaign)
    if not rows:
        print("No clips queued. If an ERROR is shown above, send it to Claude.")
        return
    for row in rows:
        out = OUT / f"clip_{row['id']}.mp4"
        if not out.exists():
            print(f"rendering {out.name} ({row['start']:.0f}-{row['end']:.0f}s) {row['title']}")
            render(cfg, row, out)
    print(f"done — check the {OUT} folder")


def cmd_telegram_test():
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        sys.exit("Set TELEGRAM_BOT_TOKEN first (README step 3).")
    chats = telegram.find_chat_ids()
    if not chats:
        sys.exit("No chats found. Open your bot in Telegram, press START / send 'hi', then run this again.")
    for cid, name in chats:
        print(f"chat id: {cid}   ({name})")
    os.environ.setdefault("TELEGRAM_CHAT_ID", chats[-1][0])
    telegram.send("✅ AutoClipper is connected. Reports will arrive here.")
    print("Test message sent. Save the chat id above as the TELEGRAM_CHAT_ID secret.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["ci", "plan", "post", "stats", "preview", "auth", "telegram-test",
                                        "schedule", "instagram", "story", "ig-catchup"])
    p.add_argument("url", nargs="?", help="(schedule) stream/video link to clip; (story) story folder or stories dir")
    p.add_argument("--preview", action="store_true", help="(story) build into output/ without uploading")
    p.add_argument("--per-day", type=int, help="(schedule) Shorts published per day (default from config, 10)")
    p.add_argument("--every", type=int, help="(schedule) publish one Short every N minutes, e.g. --every 30")
    p.add_argument("--spread", type=float, help="(schedule) spread the clips over N hours at random times, e.g. --spread 24")
    p.add_argument("--jitter", type=float, default=20, help="(schedule --spread) random shift in minutes (default 20)")
    p.add_argument("--clips", type=int, help="(schedule) max clips to take from this link (default from campaign)")
    p.add_argument("--limit", type=int, help="(schedule) upload at most this many now")
    p.add_argument("--start", help="(schedule) first publish time of the day, IST, e.g. 09:00")
    p.add_argument("--end", help="(schedule) last publish time of the day, IST, e.g. 23:00")
    p.add_argument("--streamer", help="(schedule) streamer name for titles/credit (default from campaign)")
    p.add_argument("--from", dest="from_time", help="(schedule) only clip from this time in the stream, e.g. 5:00")
    p.add_argument("--to", dest="to_time", help="(schedule) only clip until this time, e.g. 3:30:00")
    p.add_argument("--file")
    p.add_argument("--campaign")
    p.add_argument("--channel", help="channel key from config.yaml (for auth)")
    p.add_argument("--drive", action="store_true", help="(auth) log in to Google Drive (for Instagram cross-posting)")
    p.add_argument("-n", type=int, default=3)
    p.add_argument("--only", choices=["youtube", "instagram"],
                   help="(schedule) post to only one platform (default: YouTube + Instagram)")
    p.add_argument("--music", help="(schedule) song for the Instagram copies: YouTube link, mp3 file, "
                                   "or folder (random song); 'none' = no song")
    p.add_argument("--music-volume", type=float, help="song loudness, 0-1 (default 0.25)")
    p.add_argument("--original-volume", type=float, help="clip's own sound, 0-1 (default 1.0)")
    p.add_argument("--music-start", help="start the song at this time, e.g. 1:05 (default: random)")
    args = p.parse_args()

    if args.command == "telegram-test":
        return cmd_telegram_test()
    cfg = load_cfg()
    if args.command == "auth" and args.drive:
        from clipper import upload
        print("Logging in to Google DRIVE (any of your Google accounts, e.g. raj.viveknew999).")
        path = upload.login_drive()
        print(f"Saved {path.name}.\nOn GitHub, paste the WHOLE content of {path.name} into the repo secret GDRIVE_TOKEN_JSON.")
        return
    if args.command == "auth":
        from clipper import upload
        chs = channels(cfg)
        key = args.channel or next(iter(chs))
        if key not in chs:
            sys.exit(f"--channel must be one of {list(chs)}")
        print(f"Logging in for channel '{key}'. In the Google window, pick the account/channel "
              f"'{chs[key].get('label', key)}'.")
        path = upload.login_interactive(chs[key])
        print(f"Saved {path.name}.\nOn GitHub, paste the WHOLE content of {path.name} into the "
              f"repo secret {chs[key]['token_secret']}.")
        return

    con = db.connect(ROOT / "autoclipper.db")
    if args.command == "preview":
        return cmd_preview(con, cfg, args)
    if args.command == "story" and args.preview:
        rep = {"warnings": [], "errors": []}
        cmd_story(con, cfg, args, rep)
        for w in rep["warnings"] + rep["errors"]:
            print(w)
        return

    report = {"posted": [], "planned": [], "warnings": [], "errors": [], "channels": []}
    if args.command in ("schedule", "story", "ig-catchup"):
        try:
            {"schedule": cmd_schedule, "story": cmd_story, "ig-catchup": cmd_ig_catchup}[args.command](
                con, cfg, args, report)
        except SystemExit:
            raise
        except Exception as e:
            traceback.print_exc()
            report["errors"].append(f"schedule: {str(e)[:300]}")
        try:
            cmd_stats_all(con, cfg, report)
        except Exception as e:
            report["warnings"].append(f"stats: {str(e)[:200]}")
        msg = build_message(con, cfg, report)
        print(msg)
        telegram.send(msg)
        return
    if args.command == "instagram":   # hourly on GitHub: quiet unless something was posted or failed
        try:
            cmd_instagram(con, cfg, report)
        except Exception as e:
            traceback.print_exc()
            report["errors"].append(f"instagram: {str(e)[:300]}")
        if report.get("ig_posted") or report["errors"]:
            report["ig_profiles"] = report.get("ig_profiles", [])
            msg = build_message(con, cfg, report)
            print(msg)
            telegram.send(msg)
        else:
            print("instagram: nothing due")
        return
    steps = {"ci": [cmd_plan, cmd_post, cmd_instagram, cmd_stats_all], "plan": [cmd_plan],
             "post": [cmd_post, cmd_instagram], "stats": [cmd_stats_all]}[args.command]
    if args.command in ("ci", "plan") and not any(campaign_active(c) and runs_here(c) for c in cfg["campaigns"]):
        if not any(campaign_active(c) for c in cfg["campaigns"]):
            report["warnings"].append("No active campaign with VOD links in config.yaml yet.")
    for step in steps:
        try:
            step(con, cfg, report)
        except Exception as e:
            traceback.print_exc()
            report["errors"].append(f"{step.__name__[4:]} step: {str(e)[:300]}")
    msg = build_message(con, cfg, report)
    print(msg)
    telegram.send(msg)


if __name__ == "__main__":
    main()
