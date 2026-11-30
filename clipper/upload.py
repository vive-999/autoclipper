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

DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.file"   # only files AutoClipper itself creates
SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]
# Google does not allow YouTube and Drive scopes in one login, so Drive has its own token:
DRIVE = {"token_secret": "GDRIVE_TOKEN_JSON", "token_file": "token_drive.json"}
ROOT = Path(__file__).resolve().parent.parent
SECRET = ROOT / "client_secret.json"


def login_drive() -> Path:
    """Separate Google login with only the drive.file scope (files AutoClipper creates)."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not SECRET.exists():
        raise SystemExit("client_secret.json missing — see README step 1.")
    flow = InstalledAppFlow.from_client_secrets_file(str(SECRET), [DRIVE_SCOPE])
    creds = flow.run_local_server(port=0, prompt="select_account consent")
    path = ROOT / DRIVE["token_file"]
    path.write_text(creds.to_json())
    return path


def login_interactive(ch: dict) -> Path:
    """ch = channel config, e.g. {"token_secret": "YT_TOKEN_JSON", "token_file": "token.json"}"""
    from google_auth_oauthlib.flow import InstalledAppFlow
    if not SECRET.exists():
        raise SystemExit("client_secret.json missing — see README step 1.")
    flow = InstalledAppFlow.from_client_secrets_file(str(SECRET), SCOPES)
    # prompt=select_account lets you pick which channel (brand account) to log in as
    creds = flow.run_local_server(port=0, prompt="select_account consent")
    path = ROOT / ch.get("token_file", "token.json")
    path.write_text(creds.to_json())
    return path


def credentials(ch: dict | None = None) -> Credentials:
    ch = ch or {"token_secret": "YT_TOKEN_JSON", "token_file": "token.json"}
    env = os.environ.get(ch.get("token_secret", "YT_TOKEN_JSON"))
    path = ROOT / ch.get("token_file", "token.json")
    import json
    if env:
        info = json.loads(env)
    elif path.exists():
        info = json.loads(path.read_text())
    else:
        raise RuntimeError(f"No YouTube login for this channel (secret {ch.get('token_secret')} is empty).")
    creds = Credentials.from_authorized_user_info(info)   # keep the scopes the token was granted
    if not creds.valid:
        if creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                raise RuntimeError(
                    "YouTube login expired/revoked. Run `python run.py auth` again and update "
                    f"the {ch.get('token_secret')} secret. ({e})")
        else:
            raise RuntimeError("YouTube token has no refresh token — run `python run.py auth` again.")
    return creds


def has_drive(ch: dict | None = None) -> bool:
    try:
        return DRIVE_SCOPE in (credentials(DRIVE).scopes or [])
    except Exception:
        return False


def service(ch: dict | None = None):
    return build("youtube", "v3", credentials=credentials(ch), cache_discovery=False)


def drive_service(ch: dict | None = None):
    """Drive uses its own login (token_drive.json / GDRIVE_TOKEN_JSON), whatever the channel."""
    try:
        creds = credentials(DRIVE)
    except RuntimeError:
        raise RuntimeError("No Google Drive login yet — run `python run.py auth --drive` on your PC "
                           "and save token_drive.json as the GDRIVE_TOKEN_JSON GitHub secret.")
    if DRIVE_SCOPE not in (creds.scopes or []):
        raise RuntimeError("Drive login is missing the drive.file permission — run `python run.py auth --drive` again.")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def upload(yt, path: Path, title: str, description: str, tags: list[str], cfg: dict,
           publish_at: str | None = None, synthetic: bool = False, category: str | None = None) -> str:
    """Upload a video. With publish_at (UTC ISO 'YYYY-MM-DDTHH:MM:SSZ') it is uploaded as private
    and YouTube publishes it automatically at that time."""
    body = {
        "snippet": {"title": title[:100], "description": description[:5000],
                    "tags": [t.lstrip("#") for t in tags][:15],
                    "categoryId": str(category or cfg.get("category_id", "20"))},
        "status": {"privacyStatus": cfg.get("privacy", "public"),
                   "selfDeclaredMadeForKids": bool(cfg.get("made_for_kids", False))},
    }
    if publish_at:
        body["status"].update(privacyStatus="private", publishAt=publish_at)
    if synthetic:   # YouTube's "altered or synthetic content" disclosure for realistic AI video
        body["status"]["containsSyntheticMedia"] = True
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
