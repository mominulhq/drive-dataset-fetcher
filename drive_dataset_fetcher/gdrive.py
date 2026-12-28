"""Google Drive path detection and optional Google Drive API v3 uploader."""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path
from typing import Optional

from tqdm import tqdm

from .models import UPLOAD_CHUNK_SIZE

DRIVE_FOLDER_URL_RE = re.compile(r"drive\.google\.com/drive/(?:u/\d+/)?folders/([a-zA-Z0-9_-]{10,})", re.IGNORECASE)
DRIVE_OPEN_URL_RE = re.compile(r"drive\.google\.com/open\?id=([a-zA-Z0-9_-]{10,})", re.IGNORECASE)
DRIVE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{20,64}$")
MOUNT_ID_WARN_RE = re.compile(r"^[a-zA-Z0-9_-]{25,50}$")


def extract_drive_folder_id(value: str) -> Optional[str]:
    for pattern in (DRIVE_FOLDER_URL_RE, DRIVE_OPEN_URL_RE):
        match = pattern.search(value.strip())
        if match:
            return match.group(1)
    if "/" not in value and "\\" not in value and DRIVE_ID_RE.match(value.strip()):
        return value.strip()
    return None


def is_drive_url(value: str) -> bool:
    return bool(DRIVE_FOLDER_URL_RE.search(value.strip()) or DRIVE_OPEN_URL_RE.search(value.strip()))


def is_mounted_drive_path(path: Path | str) -> bool:
    normalized = str(path).replace("\\", "/")
    return normalized == "/content/drive" or normalized.startswith("/content/drive/")


def suspicious_folder_id_in_mount(path: Path | str) -> Optional[str]:
    if not is_mounted_drive_path(path):
        return None
    leaf = Path(str(path)).name
    if MOUNT_ID_WARN_RE.match(leaf) and not Path(path).exists():
        return leaf
    return None


def _guess_mimetype(path: Path) -> str:
    if path.name.lower().endswith(".zip"):
        return "application/zip"
    if path.name.lower().endswith((".tar.gz", ".tgz")):
        return "application/gzip"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def build_drive_service():
    try:
        import google.auth
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError(
            'Google Drive API dependencies are not installed. Install with pip install "drive-dataset-fetcher[drive]"'
        ) from exc
    try:
        from google.colab import auth as colab_auth
        colab_auth.authenticate_user()
    except ImportError:
        pass
    creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/drive"])
    return build("drive", "v3", credentials=creds)


def verify_drive_folder(service, folder_id: str) -> dict:
    from googleapiclient.errors import HttpError
    try:
        folder = service.files().get(
            fileId=folder_id,
            fields="id,name,mimeType,capabilities(canAddChildren)",
            supportsAllDrives=True,
        ).execute()
    except HttpError as exc:
        raise RuntimeError(f"Cannot access Google Drive folder '{folder_id}'. Confirm it is shared with the authenticated account. Original error: {exc}") from exc
    if folder.get("mimeType") != "application/vnd.google-apps.folder":
        raise RuntimeError("Drive ID is not a folder.")
    if not folder.get("capabilities", {}).get("canAddChildren", False):
        raise PermissionError(f"No upload permission for Drive folder '{folder['name']}'.")
    return folder


def find_existing_drive_files(service, folder_id: str, filename: str) -> list[dict]:
    escaped = filename.replace("\\", "\\\\").replace("'", "\\'")
    response = service.files().list(
        q=f"'{folder_id}' in parents and name = '{escaped}' and trashed = false",
        fields="files(id,name,size,md5Checksum,capabilities(canEdit))",
        includeItemsFromAllDrives=True,
        supportsAllDrives=True,
        pageSize=10,
    ).execute()
    return response.get("files", [])


def upload_file_to_drive_folder(
    service,
    folder: dict,
    local_path: Path,
    expected_md5: str,
    *,
    force: bool = False,
) -> tuple[str, bool]:
    from googleapiclient.http import MediaFileUpload
    folder_id = folder["id"]
    filename = local_path.name
    expected_md5 = expected_md5.lower()
    existing = find_existing_drive_files(service, folder_id, filename)
    if not force:
        match = next((item for item in existing if (item.get("md5Checksum") or "").lower() == expected_md5), None)
        if match:
            print(f"  [skip] '{filename}' already verified in '{folder['name']}' (Drive ID: {match['id']})")
            return match["id"], True
    media = MediaFileUpload(str(local_path), mimetype=_guess_mimetype(local_path), chunksize=UPLOAD_CHUNK_SIZE, resumable=True)
    editable = next((item for item in existing if item.get("capabilities", {}).get("canEdit")), None)
    if editable:
        request = service.files().update(fileId=editable["id"], media_body=media, fields="id,name,size,md5Checksum", supportsAllDrives=True)
    else:
        request = service.files().create(body={"name": filename, "parents": [folder_id]}, media_body=media, fields="id,name,size,md5Checksum", supportsAllDrives=True)
    total_bytes = local_path.stat().st_size
    response = None
    previous = 0
    with tqdm(total=total_bytes, unit="B", unit_scale=True, unit_divisor=1024, desc=f"  Uploading {filename}") as bar:
        while response is None:
            status, response = request.next_chunk(num_retries=5)
            if status:
                progress = getattr(status, "resumable_progress", int(status.progress() * total_bytes))
                bar.update(max(0, progress - previous))
                previous = progress
        bar.update(max(0, total_bytes - previous))
    drive_id = response["id"]
    drive_md5 = (response.get("md5Checksum") or "").lower()
    print(f"  Upload complete — Drive file ID: {drive_id}")
    print(f"  Drive MD5: {drive_md5} (matches local MD5: {drive_md5 == expected_md5})")
    if drive_md5 and drive_md5 != expected_md5:
        raise RuntimeError(f"Drive MD5 mismatch after upload: got {drive_md5}, expected {expected_md5}")
    return drive_id, False
