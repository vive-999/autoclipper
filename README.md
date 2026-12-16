# AutoClipper

Turns gameplay VODs from **streamers who allow clipping** (paid clipping campaigns) into YouTube Shorts and posts them automatically. **GitHub Actions** runs it 6 times a day, and **Telegram** gets a stats report after every run.

```
GitHub Actions (6×/day) ─► find hype moments in new VODs (audio only)
                        ─► download just that clip ─► 9:16 edit + captions + title + credit
                        ─► upload to YouTube ─► refresh views ─► 📲 Telegram report
                        ─► save progress (autoclipper.db) back to this repo
```

> ⚠️ Only add VODs from campaigns or streamers that allow clipping. Random channels and movie footage get copyright strikes.

---

## One-time setup (~30 min)

You need: a PC with Python 3.11+ (only for steps 2 and 3, to log in once), your new Gmail, and Telegram.

### 1. Google Cloud: allow uploads to your channel
1. Create the YouTube channel on the new Gmail (youtube.com → profile icon → Create a channel), then verify it at **youtube.com/verify**.
2. Go to **console.cloud.google.com** (signed in with the same Gmail) → **New project** "AutoClipper".
3. **APIs & Services → Library** → **YouTube Data API v3** → **Enable**.
4. **OAuth consent screen** (may be called "Google Auth Platform"): External → app name "AutoClipper" → your Gmail as support/developer email → Save. Under **Audience → Test users**, add your Gmail.
5. ⭐ Still on the Audience page, click **Publish app** → Confirm. *Without this, Google logs the bot out every 7 days.* You don't need to submit it for verification.
6. **Credentials → Create credentials → OAuth client ID → Desktop app** → Create → **Download JSON**. Rename the file to `client_secret.json`.

### 2. Log in to YouTube once on your PC (once per channel)
```bash
git clone https://github.com/vive-999/autoclipper
cd autoclipper
pip install -r requirements.txt
# put client_secret.json in this folder, then:
python run.py auth --channel viralhardin    # creates token.json
python run.py auth --channel english        # creates token_english.json
```
A browser opens. Sign in with the Gmail → **choose the right channel** when Google asks which account/channel to use → "Google hasn't verified this app" → **Advanced → Go to AutoClipper** → **Continue**.

Channels are defined at the top of `config.yaml` (`channels:`). Each campaign says which channel it posts to.

> `client_secret.json` and `token.json` are your keys. They're git-ignored. **Never commit them or send them to anyone.**

### 3. Telegram bot
1. In Telegram, open **@BotFather** → `/newbot` → pick a name → copy the **bot token**.
2. Open your new bot and press **START**, or send "hi".
3. On your PC:
   ```bash
   # Windows PowerShell:  $env:TELEGRAM_BOT_TOKEN="123:ABC..."
   # Mac/Linux:           export TELEGRAM_BOT_TOKEN="123:ABC..."
   python run.py telegram-test
   ```
   It prints your **chat id** and sends a test message to your Telegram.

### 4. Add the 3 secrets on GitHub
Repo → **Settings → Secrets and variables → Actions → New repository secret**:

| Name | Value |
|---|---|
| `YT_TOKEN_JSON` | the **entire contents** of `token.json` (Viral Har Din) |
| `YT_TOKEN_EN_JSON` | the **entire contents** of `token_english.json` (English campaign channel) |
| `TELEGRAM_BOT_TOKEN` | the token from BotFather |
| `TELEGRAM_CHAT_ID` | the chat id from step 3 |

### 5. Add your campaign
1. Join a gaming clipping campaign (Content Rewards, Whop, or a streamer's Discord program) and verify your YouTube channel there.
2. On GitHub, open **`config.yaml` → ✏️ Edit**. Set `streamer`, paste the campaign's VOD links under `sources`, add any required hashtags, and write a few title templates → **Commit**.

### 6. Start it
Go to **Actions** tab → enable workflows if asked → **AutoClipper → Run workflow**. A report should reach Telegram within about 10 minutes. After that it runs by itself 6 times a day (about 09:37, 12:37, 15:37, 18:37, 20:37 and 22:37 IST).

---

## Paste a link → clip → schedule on YouTube (recommended for YouTube streams)

YouTube blocks downloads on GitHub's servers, so for YouTube streams your PC does the clipping once and
**YouTube itself publishes the Shorts on schedule** (PC can be off afterwards). GitHub keeps sending Telegram stats.

```powershell
cd $HOME\autoclipper
.\run_local.ps1 schedule "https://www.youtube.com/watch?v=VIDEO_ID"
```

| Option | What it does | Example |
|---|---|---|
| `--per-day N` | Shorts published per day (default 10, from `config.yaml → schedule`) | `--per-day 6` |
| `--every N` | one Short every N minutes instead (still inside the daily window) | `--every 30` |
| `--spread H` | spread the clips over H hours at random times (±20 min, change with `--jitter`) | `--spread 24` |
| `--clips N` | max clips taken from this stream | `--clips 50` |
| `--start HH:MM` / `--end HH:MM` | daily publishing window, IST (default 09:00–23:00) | `--start 10:00 --end 22:30` |
| `--from T` / `--to T` | only clip part of the stream | `--from 5:00 --to 4:30:00` |
| `--streamer "Name"` | another streamer who allowed clipping (uses generic Hindi titles) | `--streamer "Mythpat"` |
| `--campaign NAME` | use a specific campaign's titles/hashtags from config | `--campaign carryminati` |
| `--limit N` | upload only N now | `--limit 10` |

Every link's **description, tags and comments** are read automatically: comment timestamps (e.g. `2:15:30 😂`)
become highlight hints, and hashtags/tags + the game name in titles come from the video.
Links from CarryisLive use the CarryMinati titles; any other channel gets generic Hinglish titles credited to that channel.

New links are scheduled **after** whatever is already scheduled, so you can paste the next stream any time.
If YouTube's daily upload limit stops it halfway, run `.\run_local.ps1 schedule` (no link) the next day to upload the rest.

## Instagram Reels (posted automatically with every Short)

Every clip scheduled for YouTube is also saved to a folder **"AutoClipper (do not delete)"** in your Google Drive.
GitHub checks every 30 minutes and posts it as an **Instagram Reel** when its YouTube publish time arrives, then deletes it from Drive.
AutoClipper can only see files it created (Drive permission `drive.file`), nothing else in your Drive.

**One-time setup**
1. Instagram → Settings → *Account type and tools* → **Switch to professional account → Creator**.
2. Google Cloud Console (same project) → APIs & Services → Library → **Google Drive API → Enable**.
3. Separate Google Drive login (Google doesn't allow YouTube + Drive in one login), then save it as the
   **`GDRIVE_TOKEN_JSON`** GitHub secret:
   ```powershell
   python run.py auth --drive
   Get-Content token_drive.json -Raw | Set-Clipboard
   ```
4. developers.facebook.com → **My Apps → Create App** → use case *Manage messaging & content on Instagram* →
   **Instagram → API setup with Instagram login → Add account** (if asked, accept the tester invite in the Instagram app:
   Settings → Apps and websites → Tester invites) → **Generate token** → copy it.
5. GitHub secret **`IG_TOKEN`** = that token.
6. Actions → AutoClipper → Run workflow → `instagram` to test.

The token lasts 60 days. AutoClipper refreshes it weekly and Telegram warns you around day 50 to generate a new one.
Instagram allows up to 100 API posts per 24 hours, so 10 a day is fine.
Turn Instagram off: `config.yaml → channels → viralhardin → instagram → enabled: false`.

## AI pet stories (`story` command)
See `stories/README.md`. Generate the 5 scene clips per story in Kling AI / Dreamina, save them as `1.mp4`…`5.mp4`
in the story folder, then:
```powershell
.\run_local.ps1 story stories\01-billu-ka-interview --preview   # build into output\, no upload
.\run_local.ps1 story --every 30                                 # schedule every ready story, 30 min apart
```

## Run on your PC (Windows)

Useful when YouTube blocks downloads on GitHub, or when you want to check clips before posting.

**One-time setup**
```powershell
winget install Gyan.FFmpeg          # then close and reopen PowerShell
cd $HOME\autoclipper
git pull
pip install -r requirements.txt
# optional: Telegram reports from your PC too (run once, then reopen PowerShell)
setx TELEGRAM_BOT_TOKEN "your-bot-token"
setx TELEGRAM_CHAT_ID "your-chat-id"
```
If PowerShell refuses to run scripts: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` (answer Y).

**Every time**
```powershell
cd $HOME\autoclipper
.\run_local.ps1 preview    # renders the next 3 Shorts into .\output\ — watch them, nothing is posted
.\run_local.ps1            # posts the next Short per channel + Telegram report
```
The script pulls progress from GitHub first and pushes it back after, so your PC and the GitHub schedule never post the same clip twice. The first run downloads the Whisper caption model (~500 MB) and the stream audio, so it takes longer.

## Daily use (5 min)
- **Keep the queue full:** Telegram tells you how many days of clips are left. Add new VOD links to `config.yaml` when it gets low.
- **Submit to the campaign within 30 minutes:** for campaign clips, Telegram shows ⏱ and the link. Paste it into Content Rewards from your phone. Views only pay once a clip is submitted.
- **Change posting frequency:** edit the `cron` lines in `.github/workflows/autoclipper.yml` (4 lines = 4 runs a day) and set `runs_per_day` in `config.yaml` to match.
- **Check quality first (optional):** `python run.py preview -n 5` on your PC renders the next 5 Shorts into `output/` without uploading.

## Telegram report example
```
🎬 AutoClipper · 29 Nov 18:37 IST
✅ Posted: This is why X is the GOAT #shorts
📺 Hype Clips Daily — 42 subs · 1,520 views · 12 videos
📈 Clip views: 1,520 (+310 since last run) · ❤️ 88 · 12 Shorts posted
🏆 Top Shorts  1. …  2. …  3. …
📦 Queue: 9 clips ready (~1.5 days of posting)
```

## Troubleshooting
| Telegram says | Fix |
|---|---|
| *Short(s) are stuck on PRIVATE* | Google locks uploads from unaudited API projects. Submit the free **"YouTube API Services – Audit and Quota Extension Form"**: "personal tool uploading my own edited Shorts to my own channel". Until it's approved, publish them manually in YouTube Studio → Content. |
| *Could not read VOD … Sign in to confirm you're not a bot* | YouTube often blocks downloads from GitHub's servers. Use the campaign's **Twitch/Kick/Google Drive** links instead, or run `python run.py ci` on your own PC. |
| *YouTube login expired/revoked* | Run `python run.py auth` again on your PC and paste the new `token.json` into the `YT_TOKEN_JSON` secret. Check that the app is **Published** (step 1.5). |
| *daily upload limit reached* | YouTube caps uploads per day. Lower the number of runs. |
| *No clips left to post* | Add new VOD links to `config.yaml`. |

## Files
| File | Purpose |
|---|---|
| `config.yaml` | campaigns, clip length, captions, upload settings |
| `run.py` | commands: `ci`, `plan`, `post`, `stats`, `preview`, `auth`, `telegram-test` |
| `clipper/highlights.py` | finds hype moments (loudness spikes + fast action) |
| `clipper/edit.py`, `captions.py` | vertical edit, Whisper captions, title and credit |
| `clipper/fetch.py` | downloads audio for analysis and only the needed clip sections |
| `clipper/upload.py` | YouTube upload and statistics |
| `clipper/telegram.py` | Telegram reports |
| `autoclipper.db` | progress log, committed by the bot after every run |

### Post one video to Instagram from your PC
```
python post_reel.py "https://youtube.com/shorts/XXXX"            # posts now as a Reel
python post_reel.py "D:\clips\video.mp4" --caption "My caption"  # local file, own caption
python post_reel.py "<url>" --dry-run                            # test without publishing
```
Uses the token in `intstoken.txt` (first line, gitignored) or `$env:IG_TOKEN`.

### YouTube only / Instagram only
```
.\run_local.ps1 schedule <link> --only youtube     # Shorts on YouTube, no Instagram copy
.\run_local.ps1 schedule <link> --only instagram   # Reels on Instagram only, nothing on YouTube
```
Without `--only`, every clip goes to both (Instagram at the same time as YouTube).
Instagram-only clips are still posted by GitHub at their scheduled time.

### Songs on Instagram Reels
The song is mixed into the Instagram copy only (YouTube keeps the original sound).
```
.\run_local.ps1 schedule <link> --music "https://www.youtube.com/watch?v=SONG_ID"
.\run_local.ps1 schedule <link> --music music --music-volume 0.3   # random song from .\music\
python post_reel.py <url> --music "https://www.youtube.com/watch?v=SONG_ID" --music-start 0:45
```
- `--music` takes a YouTube link (downloaded once into `music\`), an mp3/m4a file, or a folder (random song each clip). `none` turns it off.
- `--music-volume` song loudness (default 0.25), `--original-volume` clip's own sound (default 1.0), `--music-start` where the song starts (default random).
- Always-on song: in `config.yaml` → `channels → viralhardin → instagram` add `music: "music"` (or `music: {song: "music", volume: 0.25}`).
- Instagram's API can't use songs from Instagram's own music library, so the song is baked into the video. Use no-copyright music (YouTube Audio Library, NCS, Pixabay). Copyrighted film or pop songs can get the Reel muted or blocked.

### More reach (Dec 2026)
- **Trending tags:** once a day AutoClipper reads YouTube's *Trending in India* gaming chart and adds the trending
  hashtags that match each clip's game (plus general gaming tags) to Instagram captions and YouTube descriptions/tags.
  Turn off: `instagram: trending_tags: false`.
- **Comment prompts:** every caption gets a Hinglish question/CTA ("Tag karo us dost ko…"). Your own list:
  `instagram: engagement: [...]` in config.yaml.
- **Better hooks:** spec lists, links and product codes from video descriptions (e.g. "CPU: Intel i9 14900K")
  are no longer used as on-screen hooks; the Hinglish templates are used instead.
- **No more lost Reels:** late Reels are posted up to 48h after their time (`max_late_hours`).
- **Catch up missed Reels:** `python run.py ig-catchup` (on your PC) re-renders every clip that never reached
  Instagram and queues it, one every ~90 min between 09:00-23:00 IST. Options: `--every 60`, `--limit 10`,
  `--music "<song link>"`.
