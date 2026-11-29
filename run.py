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
import random
import shutil
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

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
def make_titles(camp, streamer):
    hook = random.choice(camp["title_templates"]).format(streamer=streamer)
    tags = camp.get("hashtags", [])
    title_tags = " ".join(t for t in tags if t.lower() in [x.lower() for x in camp.get("title_hashtags", ["#shorts"])])
    title = f"{hook} {title_tags}".strip()
    desc = camp["description"].format(streamer=streamer) + "\n\n" + " ".join(tags)
    return hook, title, desc


def add_clips(con, cfg, camp, vod_url, picks, streamer, offset=0.0):
    for s, e, score in picks:
        hook, title, desc = make_titles(camp, streamer)
        credit = camp.get("credit", "@{streamer}").format(streamer=streamer)
        con.execute("INSERT INTO clips(campaign,channel,vod_url,start,end,score,hook,title,description,tags,credit)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (camp["name"], channel_of(cfg, camp), vod_url, s + offset, e + offset, score,
                     hook, title, desc, ",".join(camp.get("hashtags", [])), credit))
    con.commit()


def find_picks(cfg, camp, media: Path):
    c = {**cfg["clips"], **(camp.get("clips") or {})}
    return highlights.find(media, c["per_vod"], c["min_seconds"], c["max_seconds"],
                           c["pre_roll"], c["min_gap"])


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
            key = f"{src['url']}#{src['start']:.0f}-{src['end'] or 0:.0f}"
            row = con.execute("SELECT * FROM vods WHERE url=?", (key,)).fetchone()
            if row and (row["done"] or row["attempts"] >= MAX_ATTEMPTS):
                continue
            con.execute("INSERT OR IGNORE INTO vods(url,campaign) VALUES(?,?)", (key, camp["name"]))
            tmp = Path(tempfile.mkdtemp())
            try:
                print(f"plan: {camp['name']} {src['url']} [{src['start']:.0f}-{src['end'] or 'end'}]")
                audio = fetch.audio_only(src["url"], tmp, src["start"], src["end"])
                picks = find_picks(cfg, camp, audio)
                add_clips(con, cfg, camp, src["url"], picks, src["streamer"], offset=src["start"])
                con.execute("UPDATE vods SET done=1, error=NULL WHERE url=?", (key,))
                report["planned"].append((src["streamer"], len(picks)))
            except Exception as e:
                con.execute("UPDATE vods SET attempts=attempts+1, error=? WHERE url=?", (str(e)[:500], key))
                report["errors"].append(f"Could not read VOD {src['url']}: {str(e)[:200]}")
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
    q, args = "SELECT * FROM clips WHERE video_id IS NULL AND fails < ?", [MAX_ATTEMPTS]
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
        except Exception as e:
            report["errors"].append(f"{ch.get('label', ch_name)}: {e}")
            continue
        for row in rows:
            tmp = Path(tempfile.mkdtemp())
            try:
                print(f"post[{ch_name}]: clip {row['id']} {row['start']:.0f}-{row['end']:.0f}s")
                video = render(cfg, row, tmp / f"clip_{row['id']}.mp4")
                vid = upload.upload(yt, video, row["title"], row["description"],
                                    row["tags"].split(",") if row["tags"] else [], u)
                now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                con.execute("UPDATE clips SET video_id=?, posted_at=?, error=NULL, channel=? WHERE id=?",
                            (vid, now, ch_name, row["id"]))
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
        locked = sum(1 for d in data.values() if d["privacy"] == "private")
        if locked and cfg["upload"].get("privacy", "public") != "private":
            report["warnings"].append(
                f"{info.get('name', ch_name)}: {locked} Short(s) stuck on PRIVATE — Google locks uploads from "
                "unaudited API projects. Submit the free audit form (README → Troubleshooting).")


def build_message(con, cfg, report) -> str:
    now = datetime.now(IST).strftime("%d %b %H:%M IST")
    L = [f"<b>🎬 AutoClipper</b> · {now}"]
    for p in report["posted"]:
        L.append(f"✅ <b>{esc(p['channel'])}</b>: <a href=\"https://youtube.com/shorts/{p['vid']}\">{esc(p['title'])}</a>")
        if p["submit"]:
            L.append(f"   ⏱ <b>Submit this link on Content Rewards ({esc(p['campaign'])}) within 30 min!</b>\n"
                     f"   <code>https://youtube.com/shorts/{p['vid']}</code>")
    for streamer, n in report["planned"]:
        L.append(f"🔎 Found {n} new highlights ({esc(streamer)})")

    prev = int(db.get_meta(con, "last_total_views", 0))
    for info in report.get("channels", []):
        key = info["key"]
        t = con.execute("SELECT COUNT(*) n, COALESCE(SUM(views),0) v FROM clips "
                        "WHERE video_id IS NOT NULL AND COALESCE(channel, ?) = ?", (key, key)).fetchone()
        q = len(pending(con, 10000, key))
        L.append(f"\n📺 <b>{esc(info.get('name', key))}</b> — {info.get('subs', 0):,} subs · "
                 f"{t['v']:,} clip views · {t['n']} Shorts · 📦 {q} queued")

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
    p.add_argument("command", choices=["ci", "plan", "post", "stats", "preview", "auth", "telegram-test"])
    p.add_argument("--file")
    p.add_argument("--campaign")
    p.add_argument("--channel", help="channel key from config.yaml (for auth)")
    p.add_argument("-n", type=int, default=3)
    args = p.parse_args()

    if args.command == "telegram-test":
        return cmd_telegram_test()
    cfg = load_cfg()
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

    report = {"posted": [], "planned": [], "warnings": [], "errors": [], "channels": []}
    steps = {"ci": [cmd_plan, cmd_post, cmd_stats], "plan": [cmd_plan],
             "post": [cmd_post], "stats": [cmd_stats]}[args.command]
    if args.command in ("ci", "plan") and not any(campaign_active(c) and runs_here(c) for c in cfg["campaigns"]):
        if ON_GITHUB and any(campaign_active(c) for c in cfg["campaigns"]):
            return print("GitHub: all active campaigns are local_only (YouTube sources) — they run from your PC. Nothing to do here.")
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
