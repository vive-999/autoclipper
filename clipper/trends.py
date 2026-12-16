"""Trending hashtags from YouTube's own "Trending in India" charts (official Data API, ~1 quota unit).

Once a day we read the most-popular gaming (and entertainment) videos in India, count the
hashtags/tags they use, and keep the top ones. Captions then get the trending tags that match
the clip's game first, plus a few general trending gaming tags.
"""
import json
import re
from collections import Counter
from datetime import datetime, timezone

from . import db

HASHTAG = re.compile(r"#([A-Za-z][A-Za-z0-9_]{2,29})")
SKIP = {"shorts", "short", "youtube", "youtubeshorts", "ytshorts", "video", "viral", "trending", "new",
        "subscribe", "live", "livestream", "stream", "india", "indian", "hindi", "2024", "2025", "2026",
        "reels", "fyp", "foryou", "explore", "like", "share", "comment", "follow"}
GENERIC = ["gaming", "gamer", "gamingindia", "indiangamer", "gamingcommunity", "funnygaming"]


def _fetch(yt, region: str, categories: list[str]) -> Counter:
    c = Counter()
    for cat in categories:
        try:
            r = yt.videos().list(part="snippet", chart="mostPopular", regionCode=region,
                                 videoCategoryId=cat, maxResults=50).execute()
        except Exception:
            continue
        for rank, item in enumerate(r.get("items", [])):
            sn = item["snippet"]
            weight = 2.0 - rank / 50            # higher-ranked videos count more
            found = set(HASHTAG.findall(sn.get("title", "") + " " + sn.get("description", "")))
            found |= {re.sub(r"[^A-Za-z0-9]", "", t) for t in sn.get("tags", [])[:20]}
            for t in found:
                t = t.lower()
                if 3 <= len(t) <= 25 and t not in SKIP and not t.isdigit():
                    c[t] += weight
    return c


def get(con, yt, region: str = "IN", categories=("20", "24"), max_age_hours: float = 20) -> list[str]:
    """Ranked trending tags (no '#'), cached in the database for ~a day."""
    raw = db.get_meta(con, f"trends_{region}")
    if raw:
        try:
            cached = json.loads(raw)
            age = datetime.now(timezone.utc).timestamp() - cached["at"]
            if age < max_age_hours * 3600 and cached["tags"]:
                return cached["tags"]
        except (ValueError, KeyError):
            pass
    if yt is None:
        return json.loads(raw)["tags"] if raw else []
    counts = _fetch(yt, region, list(categories))
    tags = [t for t, _ in counts.most_common(80)]
    if tags:
        db.set_meta(con, f"trends_{region}", json.dumps({"at": datetime.now(timezone.utc).timestamp(),
                                                          "tags": tags}))
    return tags or (json.loads(raw)["tags"] if raw else [])


def pick(trending: list[str], context: str, have: list[str], n: int = 5) -> list[str]:
    """Up to n '#tags': trending tags related to the clip (its game / words) first, then general ones.
    `context` = hook + title + existing tags of the clip; `have` = tags it already has."""
    ctx = set(re.findall(r"[a-z0-9]{3,}", context.lower()))
    have_l = {h.lower().lstrip("#") for h in have}
    related = [t for t in trending if t not in have_l and (t in ctx or any(w in t for w in ctx if len(w) >= 4))]
    # general = trending tags about gaming as a whole — never another game's name (that reads as tag spam)
    general = [t for t in trending[:40] if t not in have_l and t not in related
               and re.fullmatch(r"(indian)?(mobile)?gam(e|es|ing|er|ers)(india|community|life|clips|videos|moments)?", t)]
    out = (related + general)[:n]
    if len(out) < n:
        out += [g for g in GENERIC if g not in have_l and g not in out][:n - len(out)]
    return ["#" + t for t in out]
