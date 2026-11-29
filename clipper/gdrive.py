"""Park rendered Shorts in Google Drive until Instagram's publish time.
Uses the drive.file scope: AutoClipper can only see files it created itself."""
from pathlib import Path

from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

FOLDER = "AutoClipper (do not delete)"


def _folder(drive) -> str:
    q = f"name = '{FOLDER}' and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    found = drive.files().list(q=q, fields="files(id)", spaces="drive").execute().get("files", [])
    if found:
        return found[0]["id"]
    meta = {"name": FOLDER, "mimeType": "application/vnd.google-apps.folder"}
    return drive.files().create(body=meta, fields="id").execute()["id"]


def put(drive, path: Path, name: str) -> str:
    meta = {"name": name, "parents": [_folder(drive)]}
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=-1, resumable=True)
    return drive.files().create(body=meta, media_body=media, fields="id").execute()["id"]


def get(drive, file_id: str, dest: Path) -> Path:
    req = drive.files().get_media(fileId=file_id)
    with open(dest, "wb") as f:
        dl = MediaIoBaseDownload(f, req, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _, done = dl.next_chunk()
    return dest


def delete(drive, file_id: str):
    try:
        drive.files().delete(fileId=file_id).execute()
    except Exception:
        pass
