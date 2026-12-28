"""HTTP session setup, checksum verification, and atomic .part resumable downloads."""

from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from typing import Optional

import requests
from tqdm import tqdm

from .models import CHUNK_SIZE, USER_AGENT, RemoteFile


def parse_checksum(raw: Optional[str]) -> tuple[Optional[str], Optional[str]]:
    """Parse an algo:hex or bare MD5/SHA-256 checksum."""
    if not raw:
        return None, None
    cleaned = raw.strip()
    if ":" in cleaned:
        algo, val = cleaned.split(":", 1)
        algo = algo.strip().lower()
        val = val.strip().lower()
        if not algo or not val or not re.fullmatch(r"[0-9a-f]+", val):
            raise ValueError(f"Unrecognized checksum format: {raw!r}")
        if algo not in hashlib.algorithms_available:
            raise ValueError(f"Unsupported checksum algorithm: {algo!r}")
        return algo, val
    val = cleaned.lower()
    if len(val) == 32 and re.fullmatch(r"[0-9a-f]{32}", val):
        return "md5", val
    if len(val) == 64 and re.fullmatch(r"[0-9a-f]{64}", val):
        return "sha256", val
    raise ValueError(f"Unrecognized checksum format: {raw!r}")


def compute_checksum(path: Path, algo: str = "md5") -> str:
    """Compute a hexadecimal digest in streaming chunks."""
    h = hashlib.new(algo)
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_checksum(path: Path, algo: str, expected: str) -> tuple[bool, str]:
    """Return whether a file matches the expected digest and the actual digest."""
    actual = compute_checksum(path, algo)
    return actual == expected.lower(), actual


def make_session(token: Optional[str] = None) -> requests.Session:
    """Create a requests session with a user agent and optional bearer token."""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    if token:
        session.headers.update({"Authorization": f"Bearer {token}"})
    return session


def file_is_valid(
    path: Path,
    size: Optional[int] = None,
    checksum_algo: Optional[str] = None,
    checksum_value: Optional[str] = None,
) -> bool:
    """Return True if a file exists and satisfies supplied size/checksum checks."""
    if not path.is_file():
        return False
    if size is not None and path.stat().st_size != size:
        return False
    if checksum_algo and checksum_value:
        ok, _ = verify_checksum(path, checksum_algo, checksum_value)
        return ok
    return True


def download_file(
    item: RemoteFile,
    dest_path: Path,
    session: requests.Session,
    max_retries: int = 5,
) -> Path:
    """Download atomically via .part with resume, retry, size, and checksum checks."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    if file_is_valid(dest_path, item.size, item.checksum_algo, item.checksum_value):
        print(f"  [skip] {item.name} (already verified)")
        return dest_path

    part_path = dest_path.parent / f"{dest_path.name}.part"
    for attempt in range(1, max_retries + 1):
        existing = part_path.stat().st_size if part_path.exists() else 0
        if item.size is not None and existing > item.size:
            part_path.unlink(missing_ok=True)
            existing = 0

        if item.size is None or existing < item.size:
            headers = {"Range": f"bytes={existing}-"} if existing > 0 else {}
            try:
                with session.get(item.url, headers=headers, stream=True, timeout=(30, 120)) as response:
                    if response.status_code == 416:
                        if item.size is not None and existing != item.size:
                            part_path.unlink(missing_ok=True)
                            continue
                    else:
                        response.raise_for_status()
                        mode = "ab" if existing > 0 and response.status_code == 206 else "wb"
                        if mode == "wb":
                            existing = 0
                        length = response.headers.get("content-length")
                        total = item.size or ((int(length) + existing) if length and length.isdigit() else None)
                        with part_path.open(mode) as stream, tqdm(
                            desc=f"  {item.name} (attempt {attempt})",
                            initial=existing,
                            total=total,
                            unit="B",
                            unit_scale=True,
                            unit_divisor=1024,
                        ) as bar:
                            for chunk in response.iter_content(chunk_size=CHUNK_SIZE):
                                if chunk:
                                    stream.write(chunk)
                                    bar.update(len(chunk))
            except requests.RequestException as exc:
                print(f"  [retry {attempt}/{max_retries}] Network error: {exc}")
                if attempt == max_retries:
                    raise
                time.sleep(min(30, 3 * attempt))
                continue

        if not part_path.exists():
            continue
        final_size = part_path.stat().st_size
        if item.size is not None and final_size != item.size:
            print(f"  [retry {attempt}/{max_retries}] Incomplete download ({final_size}/{item.size} bytes)")
            time.sleep(min(20, 2 * attempt))
            continue
        if item.checksum_algo and item.checksum_value:
            ok, actual = verify_checksum(part_path, item.checksum_algo, item.checksum_value)
            if not ok:
                part_path.unlink(missing_ok=True)
                print(f"  [retry {attempt}/{max_retries}] {item.checksum_algo.upper()} mismatch (got {actual}, expected {item.checksum_value})")
                time.sleep(min(20, 2 * attempt))
                continue
        os.replace(part_path, dest_path)
        return dest_path
    raise RuntimeError(f"Failed to download and verify {item.name} after {max_retries} attempts.")
