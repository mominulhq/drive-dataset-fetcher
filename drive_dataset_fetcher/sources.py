"""Source parsers and resolvers for Zenodo, GitHub, and direct HTTP URLs."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional
from urllib.parse import quote, unquote, urlparse

import requests

from .downloader import parse_checksum
from .models import RemoteFile

ZENODO_FILE_URL_RE = re.compile(r"zenodo\.org/(?:records|record)/(\d+)/files/([^/?#]+)", re.IGNORECASE)
ZENODO_URL_RE = re.compile(r"zenodo\.org/(?:records|record)/(\d+)", re.IGNORECASE)
ZENODO_DOI_RE = re.compile(r"10\.5281/zenodo\.(\d+)", re.IGNORECASE)
ZENODO_PREFIX_RE = re.compile(r"^zenodo:(\d+)$", re.IGNORECASE)
GITHUB_PREFIX_RE = re.compile(r"^github:([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:#(.+))?$", re.IGNORECASE)
GITHUB_URL_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)"
    r"(?:\.git)?(?:/tree/([^?#]+))?/?$",
    re.IGNORECASE,
)
COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{7,40}$", re.IGNORECASE)


def safe_filename(name: str) -> str:
    cleaned = Path(name).name
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"Unsafe remote filename: {name!r}")
    return cleaned


def parse_zenodo_source(source: str) -> tuple[Optional[str], Optional[str]]:
    s = source.strip()
    file_match = ZENODO_FILE_URL_RE.search(s)
    if file_match:
        return file_match.group(1), unquote(file_match.group(2))
    for pattern in (ZENODO_PREFIX_RE, ZENODO_DOI_RE, ZENODO_URL_RE):
        match = pattern.search(s)
        if match:
            return match.group(1), None
    return None, None


def parse_github_source(source: str) -> Optional[tuple[str, str, Optional[str]]]:
    s = source.strip()
    if s.lower().startswith(("https://raw.githubusercontent.com/", "http://raw.githubusercontent.com/")):
        return None
    if "/releases/download/" in s.lower():
        return None
    for pattern in (GITHUB_PREFIX_RE, GITHUB_URL_RE):
        match = pattern.match(s)
        if match:
            owner, repo, ref = match.group(1), match.group(2), match.group(3)
            if repo.lower().endswith(".git"):
                repo = repo[:-4]
            return owner, repo, unquote(ref) if ref else None
    return None


def resolve_zenodo(record_id: str, session: requests.Session) -> tuple[dict, list[RemoteFile]]:
    api_url = f"https://zenodo.org/api/records/{record_id}"
    response = session.get(api_url, allow_redirects=True, timeout=(30, 60))
    response.raise_for_status()
    data = response.json()
    resolved_id = str(data.get("id", record_id))
    metadata = {
        "record_id": resolved_id,
        "doi": data.get("doi", ""),
        "title": data.get("metadata", {}).get("title", ""),
    }
    files: list[RemoteFile] = []
    for entry in data.get("files", []):
        name = safe_filename(entry["key"])
        links = entry.get("links") or {}
        download_url = links.get("content") or f"https://zenodo.org/records/{resolved_id}/files/{quote(entry['key'], safe='')}?download=1"
        algo, digest = parse_checksum(entry.get("checksum"))
        files.append(RemoteFile(name, download_url, entry.get("size"), algo, digest, "zenodo"))
    return metadata, files


def _filename_from_disposition(header_val: Optional[str]) -> Optional[str]:
    if not header_val:
        return None
    utf8_match = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", header_val, re.IGNORECASE)
    if utf8_match:
        return unquote(utf8_match.group(1).strip().strip('"'))
    plain_match = re.search(r'filename\s*=\s*"?([^";]+)"?', header_val, re.IGNORECASE)
    if plain_match:
        return plain_match.group(1).strip()
    return None


def resolve_direct_url(
    url: str,
    session: requests.Session,
    checksum: Optional[str] = None,
    filename: Optional[str] = None,
) -> list[RemoteFile]:
    size: Optional[int] = None
    disp_name: Optional[str] = None
    try:
        head = session.head(url, allow_redirects=True, timeout=(20, 30))
        if head.ok:
            length = head.headers.get("content-length")
            size = int(length) if length and length.isdigit() else None
            disp_name = _filename_from_disposition(head.headers.get("content-disposition"))
    except requests.RequestException:
        pass
    if not filename:
        filename = disp_name or unquote(Path(urlparse(url).path).name) or "dataset_download"
    name = safe_filename(filename)
    algo, digest = parse_checksum(checksum)
    return [RemoteFile(name, url, size, algo, digest, "direct")]


def find_lfs_pointers(repo_dir: Path) -> list[str]:
    pointers: list[str] = []
    for root, dirs, files in os.walk(repo_dir):
        dirs[:] = [directory for directory in dirs if directory != ".git"]
        for fname in files:
            path = Path(root) / fname
            try:
                if path.is_file() and not path.is_symlink() and path.stat().st_size < 1024:
                    with path.open("rb") as stream:
                        header = stream.read(64)
                    if header.startswith(b"version https://git-lfs.github.com/spec/v1"):
                        pointers.append(path.relative_to(repo_dir).as_posix())
            except OSError:
                continue
    return pointers


def _ensure_git_lfs() -> None:
    if shutil.which("git-lfs"):
        return
    if shutil.which("apt-get") and os.name == "posix":
        print("  Installing git-lfs via apt-get...")
        prefix = [] if (hasattr(os, "geteuid") and os.geteuid() == 0) else ["sudo"] if shutil.which("sudo") else []
        subprocess.run([*prefix, "apt-get", "update", "-qq"], check=True)
        subprocess.run([*prefix, "apt-get", "install", "-y", "-qq", "git-lfs"], check=True)
        return
    raise RuntimeError("Git LFS is required. Install git-lfs and re-run.")


def clone_github_repo(
    owner: str,
    repo: str,
    dest_dir: Path,
    *,
    ref: Optional[str] = None,
    force: bool = False,
) -> Path:
    if shutil.which("git") is None:
        raise RuntimeError("git is required to fetch GitHub repositories.")
    repo_url = f"https://github.com/{owner}/{repo}.git"
    if (dest_dir / ".git").is_dir() and not force:
        print(f"  [skip] Using existing clone at {dest_dir}")
    else:
        if dest_dir.exists():
            shutil.rmtree(dest_dir)
        dest_dir.parent.mkdir(parents=True, exist_ok=True)
        print(f"  Cloning {repo_url}" + (f" (ref: {ref})" if ref else "") + " ...")
        if ref and COMMIT_SHA_RE.match(ref):
            dest_dir.mkdir(parents=True, exist_ok=True)
            subprocess.run(["git", "init"], cwd=dest_dir, check=True)
            subprocess.run(["git", "remote", "add", "origin", repo_url], cwd=dest_dir, check=True)
            subprocess.run(["git", "fetch", "--depth", "1", "origin", ref], cwd=dest_dir, check=True)
            subprocess.run(["git", "checkout", "FETCH_HEAD"], cwd=dest_dir, check=True)
        elif ref:
            subprocess.run(["git", "clone", "--depth", "1", "--branch", ref, repo_url, str(dest_dir)], check=True)
        else:
            subprocess.run(["git", "clone", "--depth", "1", repo_url, str(dest_dir)], check=True)
    pointers = find_lfs_pointers(dest_dir)
    if pointers:
        print(f"  Detected {len(pointers)} Git LFS pointer file(s); pulling real objects...")
        _ensure_git_lfs()
        subprocess.run(["git", "lfs", "install"], cwd=dest_dir, check=True)
        subprocess.run(["git", "lfs", "pull"], cwd=dest_dir, check=True)
        remaining = find_lfs_pointers(dest_dir)
        if remaining:
            print(f"  [warning] {len(remaining)} file(s) still look like Git LFS pointers (first 5: {remaining[:5]}).")
        else:
            print("  All Git LFS files pulled successfully.")
    return dest_dir
