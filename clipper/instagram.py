"""Publish Reels with the official Instagram API (no Facebook Page needed).

Token: generated in your Meta developer app and stored in the GitHub secret named in config
(default IG_TOKEN). Two kinds work:
  * Unified login (apps made from Nov 2026): Use cases → Instagram → "API setup with Unified login"
    → Generate token. Never expires. Config: api_host graph.facebook.com + ig_user_id.
  * Old "Instagram login" tokens (graph.instagram.com, 60 days, refreshed weekly).
"""
import hashlib
import json
import os
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://graph.instagram.com"   # default; override with api_host in config


def _api(cfg: dict) -> str:
    return (cfg or {}).get("api_host", API).rstrip("/")


class IGError(RuntimeError):
    pass


def token(cfg: dict) -> str | None:
    return os.environ.get(cfg.get("token_secret", "IG_TOKEN")) or None


def token_fingerprint(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()[:12]   # safe to store; can't be reversed


def _req(method: str, url: str, params: dict | None = None, data: bytes | None = None,
         headers: dict | None = None, timeout: int = 120) -> dict:
    if params:
        enc = urllib.parse.urlencode(params)
        if method == "GET":
            url += ("&" if "?" in url else "?") + enc
        elif data is None:
            data = enc.encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try:
            msg = json.loads(body).get("error", {}).get("message", body)
        except Exception:
            msg = body
        msg = re.sub(r"(EA|IG)[A-Za-z0-9]{40,}", "***", str(msg))   # never print the token
        raise IGError(f"Instagram API {e.code}: {msg[:300]}") from None


def me(cfg: dict, tok: str) -> dict:
    v = cfg.get("api_version", "v25.0")
    if cfg.get("ig_user_id"):   # unified-login token: ask about the Instagram account directly
        r = _req("GET", f"{_api(cfg)}/{v}/{cfg['ig_user_id']}",
                 {"fields": "id,username,followers_count,media_count", "access_token": tok})
        r["user_id"] = str(cfg["ig_user_id"])
        return r
    return _req("GET", f"{_api(cfg)}/{v}/me", {"fields": "user_id,username,followers_count,media_count",
                                         "access_token": tok})


def publish_reel(cfg: dict, tok: str, ig_user_id: str, video: Path, caption: str,
                share_to_feed: bool = True, publish: bool = True, audio_name: str | None = None) -> dict:
    """Resumable upload of a local file, wait for processing, publish. Returns {id, permalink}."""
    v = cfg.get("api_version", "v25.0")
    c = _req("POST", f"{_api(cfg)}/{v}/{ig_user_id}/media",
             {"media_type": "REELS", "upload_type": "resumable", "caption": caption[:2200],
              "share_to_feed": "true" if share_to_feed else "false", "access_token": tok,
              **({"audio_name": audio_name[:60]} if audio_name else {})})
    cid = c["id"]
    uri = c.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{v}/{cid}"
    data = video.read_bytes()
    _req("POST", uri, data=data, timeout=600, headers={
        "Authorization": f"OAuth {tok}", "offset": "0", "file_size": str(len(data)),
        "Content-Type": "application/octet-stream"})
    for _ in range(60):                                   # up to ~5 min of processing
        st = _req("GET", f"{_api(cfg)}/{v}/{cid}", {"fields": "status_code,status", "access_token": tok})
        code = st.get("status_code")
        if code == "FINISHED":
            break
        if code in ("ERROR", "EXPIRED"):
            raise IGError(f"Instagram could not process the video: {st.get('status', code)}")
        time.sleep(5)
    else:
        raise IGError("Instagram took too long to process the video (will retry next run).")
    if not publish:
        return {"id": cid, "permalink": None}
    pub = _req("POST", f"{_api(cfg)}/{v}/{ig_user_id}/media_publish", {"creation_id": cid, "access_token": tok})
    mid = pub["id"]
    try:
        link = _req("GET", f"{_api(cfg)}/{v}/{mid}", {"fields": "permalink", "access_token": tok}).get("permalink")
    except IGError:
        link = None
    return {"id": mid, "permalink": link}


def media_stats(cfg: dict, tok: str, media_id: str) -> dict:
    v = cfg.get("api_version", "v25.0")
    out = {"views": 0, "likes": 0, "comments": 0}
    try:
        m = _req("GET", f"{_api(cfg)}/{v}/{media_id}", {"fields": "like_count,comments_count", "access_token": tok})
        out["likes"], out["comments"] = int(m.get("like_count", 0)), int(m.get("comments_count", 0))
        ins = _req("GET", f"{_api(cfg)}/{v}/{media_id}/insights", {"metric": "views", "access_token": tok})
        for d in ins.get("data", []):
            if d.get("name") == "views":
                vals = d.get("values") or [{}]
                out["views"] = int(vals[0].get("value", 0) or d.get("total_value", {}).get("value", 0))
    except (IGError, ValueError, KeyError):
        pass
    return out


def refresh(cfg: dict, tok: str) -> dict:
    """Extend a long-lived token (allowed once it is >24h old). Returns {access_token, expires_in}."""
    return _req("GET", f"{_api(cfg)}/refresh_access_token", {"grant_type": "ig_refresh_token", "access_token": tok})
