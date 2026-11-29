"""AutoClipper — clip permitted streamer VODs into Shorts, post them, report to Telegram.

Setup (on your PC, once):
  python run.py auth             sign in to YouTube, creates token.json
  python run.py telegram-test    finds your Telegram chat id and sends a test message

Daily use (GitHub Actions runs `ci` automatically):
  python run.py ci               plan new VODs + post next Short(s) + Telegram stats
  python run.py plan             find highlights in new VODs (audio only, fast)
  python run.py post             render + upload the best pending Short(s)
  python run.py stats            refresh views + Telegram report
  python run.py preview [-n 3]   render pending Shorts into output/ without uploading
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


def load_cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


def campaigns(cfg):
    return {c["name"]: c for c in cfg["campaigns"]}


def real_sources(camp):
    return [u for u in camp.get("sources") or [] if u and "XXXXXXXX" not in u]


# ---------------------------------------------------------------- planning
def add_clips(con, cfg, camp, vod_url, picks):
    tags = camp.get("hashtags", [])
    for s, e, score in picks:
        hook = random.choice(camp["title_templates"]).format(streamer=camp["streamer"])
        title = f"{hook} #shorts" if "#shorts" not in hook.lower() else hook
        desc = camp["description"].format(streamer=camp["streamer"]) + "\n\n" + " ".join(tags)
        con.execute("INSERT INTO clips(campaign,vod_url,start,end,score,title,description,tags)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (camp["name"], vod_url, s, e, score, title, desc, ",".join(tags)))
    con.commit()


def find_picks(cfg, media: Path):
    c = cfg["clips"]
    return highlights.find(media, c["per_vod"], c["min_seconds"], c["max_seconds"],
                           c["pre_roll"], c["min_gap"])


def cmd_plan(con, cfg, report):
    from clipper import fetch
    for camp in cfg["campaigns"]:
        for url in real_sources(camp):
            row = con.execute("SELECT * FROM vods WHERE url=?", (url,)).fetchone()
            if row and (row["done"] or row["attempts"] >= MAX_ATTEMPTS):
                continue
            con.execute("INSERT OR IGNORE INTO vods(url,campaign) VALUES(?,?)", (url, camp["name"]))
            tmp = Path(tempfile.mkdtemp())
            try:
                print(f"plan: {camp['name']} {url}")
                audio = fetch.audio_only(url, tmp)
                picks = find_picks(cfg, audio)
                add_clips(con, cfg, camp, url, picks)
                con.execute("UPDATE vods SET done=1, error=NULL WHERE url=?", (url,))
                report["planned"].append((camp["streamer"], len(picks)))
            except Exception as e:
                con.execute("UPDATE vods SET attempts=attempts+1, error=? WHERE url=?", (str(e)[:500], url))
                report["errors"].append(f"Could not read VOD {url}: {str(e)[:200]}")
            finally:
                con.commit()
                shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- rendering
def render(cfg, row, out: Path) -> Path:
    camp = campaigns(cfg)[row["campaign"]]
    hook = row["title"].replace("#shorts", "").strip()
    credit = f"@{camp['streamer']}"
    url = row["vod_url"]
    if url.startswith("file://"):
        return edit.make_short(Path(url[7:]), row["start"], row["end"], out, hook, credit, cfg["edit"])
    from clipper import fetch
    tmp = Path(tempfile.mkdtemp())
    try:
        part = fetch.section(url, row["start"], row["end"], tmp)
        dur = highlights.duration(part)
        return edit.make_short(part, 0, dur, out, hook, credit, cfg["edit"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def pending(con, n):
    return con.execute("SELECT * FROM clips WHERE video_id IS NULL AND fails < ? "
                       "ORDER BY score DESC LIMIT ?", (MAX_ATTEMPTS, n)).fetchall()


def cmd_post(con, cfg, report):
    from clipper import upload
    u = cfg["upload"]
    rows = pending(con, int(u.get("per_run", 1)))
    if not rows:
        report["warnings"].append("No clips left to post — add new VOD links to config.yaml.")
        return
    yt = upload.service()
    for row in rows:
        tmp = Path(tempfile.mkdtemp())
        try:
            print(f"post: clip {row['id']} {row['start']:.0f}-{row['end']:.0f}s")
            video = render(cfg, row, tmp / f"clip_{row['id']}.mp4")
            vid = upload.upload(yt, video, row["title"], row["description"],
                                row["tags"].split(",") if row["tags"] else [], u)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            con.execute("UPDATE clips SET video_id=?, posted_at=?, error=NULL WHERE id=?", (vid, now, row["id"]))
            report["posted"].append((row["title"], vid))
        except Exception as e:
            con.execute("UPDATE clips SET fails=fails+1, error=? WHERE id=?", (str(e)[:500], row["id"]))
            msg = str(e)
            if "quotaExceeded" in msg or "uploadLimitExceeded" in msg:
                report["errors"].append("YouTube daily upload limit reached — will retry next run.")
                break
            report["errors"].append(f"Clip {row['id']} failed: {msg[:200]}")
        finally:
            con.commit()
            shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- stats
def cmd_stats(con, cfg, report):
    from clipper import upload
    yt = upload.service()
    rows = con.execute("SELECT * FROM clips WHERE video_id IS NOT NULL").fetchall()
    data = upload.stats(yt, [r["video_id"] for r in rows]) if rows else {}
    for r in rows:
        d = data.get(r["video_id"])
        if d:
            con.execute("UPDATE clips SET views=?, likes=?, comments=?, privacy=? WHERE id=?",
                        (d["views"], d["likes"], d["comments"], d["privacy"], r["id"]))
    con.commit()
    report["channel"] = upload.channel(yt)
    locked = [r for r in con.execute(
        "SELECT * FROM clips WHERE video_id IS NOT NULL AND privacy='private'").fetchall()]
    if locked and cfg["upload"].get("privacy", "public") != "private":
        report["warnings"].append(
            f"{len(locked)} Short(s) are stuck on PRIVATE. Google locks uploads from unaudited API "
            "projects — submit the free audit form (SETUP.md, 'If videos stay private').")


def build_message(con, cfg, report) -> str:
    now = datetime.now(IST).strftime("%d %b %H:%M IST")
    L = [f"<b>🎬 AutoClipper</b> · {now}"]
    for title, vid in report["posted"]:
        L.append(f"✅ Posted: <a href=\"https://youtube.com/shorts/{vid}\">{esc(title)}</a>")
    for streamer, n in report["planned"]:
        L.append(f"🔎 Found {n} new highlights in a {esc(streamer)} VOD")

    ch = report.get("channel") or {}
    tot = con.execute("SELECT COUNT(*) n, COALESCE(SUM(views),0) v, COALESCE(SUM(likes),0) l "
                      "FROM clips WHERE video_id IS NOT NULL").fetchone()
    prev = int(db.get_meta(con, "last_total_views", 0))
    db.set_meta(con, "last_total_views", tot["v"])
    if ch:
        L.append(f"\n📺 <b>{esc(ch['name'])}</b> — {ch['subs']:,} subs · {ch['views']:,} views · {ch['videos']} videos")
    L.append(f"📈 Clip views: <b>{tot['v']:,}</b> (+{max(tot['v'] - prev, 0):,} since last run) · "
             f"❤️ {tot['l']:,} · {tot['n']} Shorts posted")

    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    today = con.execute("SELECT COUNT(*) FROM clips WHERE posted_at > ?", (day_ago,)).fetchone()[0]
    L.append(f"🗓 Posted in last 24h: {today}")

    top = con.execute("SELECT title, video_id, views FROM clips WHERE video_id IS NOT NULL "
                      "ORDER BY views DESC LIMIT 3").fetchall()
    if top and top[0]["views"]:
        L.append("\n🏆 <b>Top Shorts</b>")
        for i, t in enumerate(top, 1):
            L.append(f"{i}. <a href=\"https://youtube.com/shorts/{t['video_id']}\">{esc(t['title'][:60])}</a> — {t['views']:,}")

    q = con.execute("SELECT COUNT(*) FROM clips WHERE video_id IS NULL AND fails < ?", (MAX_ATTEMPTS,)).fetchone()[0]
    per_day = int(cfg["upload"].get("per_run", 1)) * int(cfg["upload"].get("runs_per_day", 6))
    days = q / per_day if per_day else 0
    L.append(f"\n📦 Queue: {q} clips ready (~{days:.1f} days of posting)")
    if q < per_day:
        L.append("👉 Add new VOD links to config.yaml soon.")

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
        add_clips(con, cfg, camp, f"file://{path}", find_picks(cfg, path))
    for row in pending(con, args.n):
        out = OUT / f"clip_{row['id']}.mp4"
        if not out.exists():
            print(f"rendering {out.name} ({row['start']:.0f}-{row['end']:.0f}s) {row['title']}")
            render(cfg, row, out)
    print(f"done — check the {OUT} folder")


def cmd_telegram_test():
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        sys.exit("Set TELEGRAM_BOT_TOKEN first (see SETUP.md step 5).")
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
    p.add_argument("-n", type=int, default=3)
    args = p.parse_args()

    if args.command == "auth":
        from clipper import upload
        path = upload.login_interactive()
        print(f"Saved {path}.\nFor GitHub: copy the WHOLE content of token.json into the "
              "repo secret YT_TOKEN_JSON (SETUP.md step 4).")
        return
    if args.command == "telegram-test":
        return cmd_telegram_test()

    cfg, con = load_cfg(), db.connect(ROOT / "autoclipper.db")
    if args.command == "preview":
        return cmd_preview(con, cfg, args)

    report = {"posted": [], "planned": [], "warnings": [], "errors": []}
    steps = {"ci": [cmd_plan, cmd_post, cmd_stats], "plan": [cmd_plan],
             "post": [cmd_post], "stats": [cmd_stats]}[args.command]
    if args.command in ("ci", "plan") and not any(real_sources(c) for c in cfg["campaigns"]):
        report["warnings"].append("No VOD links in config.yaml yet — add your campaign's sources.")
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
