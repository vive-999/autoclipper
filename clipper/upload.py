"""Upload Shorts with the official YouTube Data API and read their statistics.

Login:
  * On your PC, `python run.py auth` opens a Google sign-in window once and saves token.json.
  * On GitHub Actions, the contents of token.json are stored in the YT_TOKEN_JSON secret.
"""
import os
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]
ROOT = Path(__file__).resolve().parent.parent
SECRET = ROOT / "client_secret.json"
TOKEN = ROOT / "token.json"


def login_interactive() -> Path:
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not SECRET.exists():
        raise SystemExit("client_secret.json missing — see SETUP.md step 3.")
    creds = InstalledAppFlow.from_client_secrets_file(str(SECRET), SCOPES).run_local_server(port=0)
    TOKEN.write_text(creds.to_json())
    return TOKEN


def service():
    env = os.environ.get("YT_TOKEN_JSON")
    if env:
        import json
        creds = Credentials.from_authorized_user_info(json.loads(env), SCOPES)
    elif TOKEN.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
    else:
        raise RuntimeError("No YouTube login. Run `python run.py auth` on your PC first.")
    if not creds.valid:
        if creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                raise RuntimeError(
                    "YouTube login expired/revoked. Run `python run.py auth` again and update "
                    f"the YT_TOKEN_JSON secret. ({e})")
        else:
            raise RuntimeError("YouTube token has no refresh token — run `python run.py auth` again.")
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload(yt, path: Path, title: str, description: str, tags: list[str], cfg: dict) -> str:
    body = {
        "snippet": {"title": title[:100], "description": description[:5000],
                    "tags": [t.lstrip("#") for t in tags][:15],
                    "categoryId": str(cfg.get("category_id", "20"))},
        "status": {"privacyStatus": cfg.get("privacy", "public"),
                   "selfDeclaredMadeForKids": bool(cfg.get("made_for_kids", False))},
    }
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(path), chunksize=-1, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    return resp["id"]


def channel(yt) -> dict:
    r = yt.channels().list(part="snippet,statistics", mine=True).execute()
    if not r.get("items"):
        return {}
    it = r["items"][0]
    s = it["statistics"]
    return {"name": it["snippet"]["title"], "subs": int(s.get("subscriberCount", 0)),
            "views": int(s.get("viewCount", 0)), "videos": int(s.get("videoCount", 0))}


def stats(yt, video_ids: list[str]) -> dict[str, dict]:
    out = {}
    for i in range(0, len(video_ids), 50):
        r = yt.videos().list(part="statistics,status", id=",".join(video_ids[i:i + 50])).execute()
        for item in r.get("items", []):
            s = item["statistics"]
            out[item["id"]] = {"views": int(s.get("viewCount", 0)),
                               "likes": int(s.get("likeCount", 0)),
                               "comments": int(s.get("commentCount", 0)),
                               "privacy": item["status"]["privacyStatus"]}
    return out
