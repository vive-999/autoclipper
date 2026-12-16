"""Read a source video's metadata through the official YouTube Data API (works even where downloads
are blocked) and turn it into better tags, hashtags and highlight hints.

  * description + uploader tags  -> hashtags / tags for our Shorts
  * comments with timestamps     -> "viewers say this moment is funny" hints for highlight detection
  * frequent words in comments   -> extra tags (what viewers call the moment / the game)
"""
import re
from collections import Counter

TS = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?![\d:])")
HASHTAG = re.compile(r"#([\wऀ-ॿ]{2,30})")
STOP = set("""the a an and or of to in on for is it this that was are be with at by from as i you he she we they me my
your his her our their not no yes so but if then just very too im its it's dont don't can will what when who how why
all one two bhai bro ye yeh hai hain ka ki ke ko se me mein par aur bhi tha thi the toh to kya nahi na hi ho gaya
gayi kar kr raha rahi wala wali sab ek jo koi kuch kab ab abhi phir video live stream comment comments like
subscribe please plz pls thanks thank love lol lmao xd haha hahaha op part full scene moment moments best funny bhaiya yaar""".split())


def video_id(url: str) -> str | None:
    m = re.search(r"(?:v=|youtu\.be/|/shorts/|/live/|/embed/)([\w-]{11})", url)
    return m.group(1) if m else None


def fetch(yt, vid: str, max_comments: int = 200) -> dict:
    r = yt.videos().list(part="snippet,contentDetails", id=vid).execute()
    if not r.get("items"):
        return {}
    sn = r["items"][0]["snippet"]
    out = {"id": vid, "title": sn.get("title", ""), "channel": sn.get("channelTitle", ""),
           "channel_id": sn.get("channelId", ""), "description": sn.get("description", ""),
           "tags": sn.get("tags", []) or [], "comments": []}
    token = None
    try:
        while len(out["comments"]) < max_comments:
            c = yt.commentThreads().list(part="snippet", videoId=vid, maxResults=100, order="relevance",
                                         textFormat="plainText", pageToken=token).execute()
            for it in c.get("items", []):
                top = it["snippet"]["topLevelComment"]["snippet"]
                out["comments"].append({"text": top.get("textDisplay", ""), "likes": int(top.get("likeCount", 0))})
            token = c.get("nextPageToken")
            if not token:
                break
    except Exception:
        pass   # comments disabled / not available -> just use the description
    return out


def _secs(h, m, s) -> int:
    return int(h or 0) * 3600 + int(m) * 60 + int(s)


def timestamp_marks(meta: dict, top: int = 25) -> list[int]:
    """Seconds that commenters point at, most-liked first. Chapters in the description count too."""
    votes = Counter()
    for c in meta.get("comments", []):
        for h, m, s in TS.findall(c["text"]):
            votes[_secs(h, m, s)] += 1 + min(c["likes"], 500) / 25
    for h, m, s in TS.findall(meta.get("description", "")):
        votes[_secs(h, m, s)] += 0.5
    # merge marks within 20s of each other
    merged = []
    for t, v in sorted(votes.items()):
        if merged and t - merged[-1][0] <= 20:
            merged[-1] = (merged[-1][0], merged[-1][1] + v)
        else:
            merged.append((t, v))
    return [t for t, _ in sorted(merged, key=lambda x: -x[1])[:top]]


def _norm_tag(t: str) -> str:
    t = re.sub(r"[^\wऀ-ॿ]", "", t.lower())
    return t


def tags(meta: dict, base: list[str], limit: int = 15) -> list[str]:
    """Merge campaign hashtags with the source video's own hashtags/tags and popular comment words."""
    out, seen = [], set()

    def add(t):
        n = _norm_tag(t)
        if n and len(n) >= 3 and n not in seen and not n.isdigit():
            seen.add(n)
            out.append("#" + n)

    for t in base:
        add(t)
    for t in HASHTAG.findall(meta.get("description", "")):
        add(t)
    for t in meta.get("tags", [])[:15]:
        add(t.replace(" ", ""))
    words = Counter()
    for c in meta.get("comments", []):
        for w in re.findall(r"[a-zA-Zऀ-ॿ]{4,20}", c["text"].lower()):
            if w not in STOP:
                words[w] += 1 + min(c["likes"], 200) / 50
    for w, n in words.most_common(10):
        if n >= 3:
            add(w)
    return out[:limit]


def topic(meta: dict) -> str:
    """Short topic from the source title, e.g. 'CARRYMINATI PLAYS GTA VI' -> 'GTA VI'."""
    t = re.sub(r"\[.*?\]|\(.*?\)|#\S+|\|.*$", "", meta.get("title", "")).strip()
    m = re.search(r"\bplays?\s+(.+)$", t, re.I)
    t = (m.group(1) if m else t).strip()
    t = re.split(r"\s[-–—]\s|:|,|\s/\s", t)[0]                     # 'Asphalt 9: Legends - Gameplay' -> 'Asphalt 9'
    t = " ".join(w for w in t.split() if w.lower() not in JUNK_WORDS)
    return t.strip()[:30] or "stream"


BAD = set("""bc mc bsdk bkl chutiya chutiye madarchod behenchod bhosdi bhosdike gandu randi lund lauda loda harami
kamina saala sala kutta kutte fuck fucking shit bitch asshole dick porn sex nude
robux giveaway subscribe subscribed channel link promo free telegram whatsapp""".split())


JUNK_WORDS = set("""gameplay android ios pc uhd hd fhd 4k 8k 1080p 1440p 2160p fps 60fps 120fps edition processor
motherboard mobo ram ssd hdd nvme gpu cpu monitor graphics specs spec settings setup download apk mod version
chapter episode part ep gb tb mhz ghz hz rgb intel amd nvidia rtx gtx ryzen asus rog msi gigabyte aorus corsair
logitech razer keyboard mouse headset mic webcam playlist timestamps chapters credits music song prod official
trailer review walkthrough tutorial guide""".split())


def is_junk(text: str) -> bool:
    """Spec lists, links, product codes and gameplay labels — e.g. 'CPU: Intel Core i9 14900K',
    'Com/app/1815780/Asphalt_9', 'Asphalt 9 (2023) - Gameplay (PC UHD) [4K60FPS]'."""
    t = text.strip()
    if re.match(r"^\W*[A-Za-z][A-Za-z .]{0,14}:\s", t):            # 'CPU: ...', 'Monitor: ...'
        return True
    if re.search(r"[®™►▶•|\[\]{}<>=_]|\w/\w|\.(com|gg|tv|in|ly)\b", t, re.I):
        return True
    words = re.findall(r"[A-Za-z0-9]+", t.lower())
    if sum(bool(re.search(r"\d", w)) for w in words) >= 2:            # model numbers, years, sizes
        return True
    if any(re.fullmatch(r"(?=.*\d)(?=.*[a-z])[a-z0-9]{4,}", w) for w in words):   # PG32UCDM, 9800x3d
        return True
    return sum(w in JUNK_WORDS for w in words) >= 1


def clean_hook(text: str) -> str | None:
    """Turn a viewer comment into a short on-screen headline, or None if unsuitable."""
    if is_junk(TS.sub("", text)):
        return None
    t = TS.sub("", text)                                        # drop timestamps
    t = re.sub(r"https?://\S+|www\.\S+|@\S+|#\S+", "", t)      # links, mentions, hashtags
    t = re.sub(r"\s+", " ", t).strip(" -:|.,")
    words = re.findall(r"[a-zA-Z\u0900-\u097F]+", t.lower())
    if not (2 <= len(words) <= 9) or not (8 <= len(t) <= 55):
        return None
    if any(w in BAD for w in words) or sum(c.isupper() for c in t) > len(t) * 0.7 and len(t) > 15:
        return None
    return t[0].upper() + t[1:]


def comment_hooks(meta: dict) -> list[tuple[int, str, int]]:
    """[(seconds, headline, likes)] from comments that point at a moment."""
    out = []
    for c in meta.get("comments", []):
        found = TS.findall(c["text"])
        if not found:
            continue
        h = clean_hook(c["text"])
        if h:
            out.append((_secs(*found[0]), h, c["likes"]))
    return sorted(out, key=lambda x: -x[2])


def headline_pool(meta: dict, limit: int = 40) -> list[str]:
    """Headlines from popular comments (most-liked first), then from description lines."""
    out, seen = [], set()
    for c in sorted(meta.get("comments", []), key=lambda c: -c["likes"]):
        h = clean_hook(c["text"])
        if h and h.lower() not in seen:
            seen.add(h.lower())
            out.append(h)
    for line in re.split(r"[\n.!?|]+", meta.get("description", "")):
        h = clean_hook(line)
        if h and h.lower() not in seen and not re.search(r"(?i)follow|instagram|twitter|discord|business|member|join|superchat|giveaway", line):
            seen.add(h.lower())
            out.append(h)
    return out[:limit]
