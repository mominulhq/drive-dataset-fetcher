"""Safe archive extraction, verification, directory syncing, and smart ZIP packing."""

from __future__ import annotations

import os
import shutil
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Optional

from tqdm import tqdm

from .downloader import compute_checksum
from .models import ALREADY_COMPRESSED_SUFFIXES, ARCHIVE_SUFFIXES


def is_archive(filename: str) -> bool:
    return filename.lower().endswith(ARCHIVE_SUFFIXES)


def archive_stem(filename: str) -> str:
    lower = filename.lower()
    for suffix in ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            return filename[:-len(suffix)]
    return Path(filename).stem


def _ensure_within(base: Path, candidate: Path) -> None:
    base_resolved = base.resolve()
    candidate_resolved = candidate.resolve()
    if candidate_resolved != base_resolved and base_resolved not in candidate_resolved.parents:
        raise RuntimeError(f"Blocked unsafe archive path outside target dir: {candidate}")


def safe_extract(
    archive_path: Path,
    target_dir: Path,
    *,
    clean: bool = False,
    force: bool = False,
) -> dict[str, int]:
    """Extract a ZIP or TAR archive while blocking traversal and special links."""
    if clean and target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_resolved = target_dir.resolve()
    expected: dict[str, int] = {}
    lower = archive_path.name.lower()

    if lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as archive:
            corrupt = archive.testzip()
            if corrupt:
                raise RuntimeError(f"Corrupt zip member in {archive_path.name}: {corrupt}")
            all_infos = archive.infolist()
            file_infos = [member for member in all_infos if not member.is_dir()]
            print(f"  Zip entries (files + folders): {len(all_infos)}")
            print(f"  Zip actual file entries:       {len(file_infos)}")
            for member in tqdm(file_infos, desc=f"  Extracting {archive_path.name}"):
                relative = member.filename.replace("\\", "/")
                if relative.startswith("/") or ".." in Path(relative).parts:
                    raise RuntimeError(f"Blocked unsafe archive path outside target dir: {member.filename}")
                destination = target_dir / relative
                _ensure_within(target_dir, destination)
                mode = (member.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise RuntimeError(f"Blocked symbolic link in archive: {member.filename}")
                if not force and destination.is_file() and destination.stat().st_size == member.file_size:
                    written = destination
                else:
                    written = Path(archive.extract(member, target_dir))
                if written.is_file():
                    rel = written.resolve().relative_to(target_resolved).as_posix()
                    if rel in expected:
                        print(f"  [warning] Duplicate path inside archive: {rel}")
                    expected[rel] = member.file_size
    else:
        with tarfile.open(archive_path, "r:*") as archive:
            all_members = archive.getmembers()
            file_members = [member for member in all_members if member.isfile()]
            skipped_special = len([member for member in all_members if not member.isfile() and not member.isdir()])
            print(f"  Tar actual file entries: {len(file_members)}")
            if skipped_special:
                print(f"  [info] Skipped {skipped_special} non-regular tar entries (symlinks/special).")
            for member in tqdm(file_members, desc=f"  Extracting {archive_path.name}"):
                relative = member.name.replace("\\", "/")
                if relative.startswith("/") or ".." in Path(relative).parts:
                    raise RuntimeError(f"Blocked unsafe archive path outside target dir: {member.name}")
                destination = target_dir / relative
                _ensure_within(target_dir, destination)
                if not force and destination.is_file() and destination.stat().st_size == member.size:
                    written = destination
                else:
                    source = archive.extractfile(member)
                    if source is None:
                        raise RuntimeError(f"Could not read archive member: {member.name}")
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with source, destination.open("wb") as output:
                        shutil.copyfileobj(source, output)
                    written = destination
                if written.is_file():
                    rel = written.resolve().relative_to(target_resolved).as_posix()
                    if rel in expected:
                        print(f"  [warning] Duplicate path inside archive: {rel}")
                    expected[rel] = member.size
    lower_keys = [key.lower() for key in expected]
    if len(lower_keys) != len(set(lower_keys)):
        print("  [warning] Archive contains case-insensitive path collisions.")
    return expected


def verify_extracted_dir(target_dir: Path, expected_files: dict[str, int]) -> tuple[int, list[str]]:
    recursive_count = sum(len(files) for _, _, files in os.walk(target_dir))
    missing = [
        rel for rel, size in expected_files.items()
        if not (target_dir / rel).is_file() or (target_dir / rel).stat().st_size != size
    ]
    return recursive_count, missing


def sync_directory(
    src_dir: Path,
    dst_dir: Path,
    expected_files: dict[str, int],
    *,
    retries: int = 3,
    force: bool = False,
) -> tuple[int, list[tuple[str, str]], list[str]]:
    dst_dir.mkdir(parents=True, exist_ok=True)
    pending = [
        rel for rel, size in expected_files.items()
        if force or not (dst_dir / rel).is_file() or (dst_dir / rel).stat().st_size != size
    ]
    already_ok = len(expected_files) - len(pending)
    if already_ok:
        print(f"  Already verified at destination: {already_ok}")
    failed: list[tuple[str, str]] = []
    for rel in tqdm(pending, desc="  Syncing missing/incomplete files"):
        source = src_dir / rel
        destination = dst_dir / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        success = False
        error = ""
        for attempt in range(1, retries + 1):
            try:
                shutil.copyfile(source, destination)
                if destination.stat().st_size == expected_files[rel]:
                    success = True
                    break
                error = f"size mismatch ({destination.stat().st_size} != {expected_files[rel]})"
            except OSError as exc:
                error = str(exc)
            time.sleep(1.5 * attempt)
        if not success:
            failed.append((rel, error))
    count, missing = verify_extracted_dir(dst_dir, expected_files)
    return count, failed, missing


def pack_directory_to_zip(
    src_dir: Path,
    zip_path: Path,
    *,
    root_name: Optional[str] = None,
    exclude_dirs: Optional[set[str]] = None,
) -> tuple[int, int, str]:
    excluded = exclude_dirs or {".git"}
    prefix = root_name or src_dir.name
    files: list[Path] = []
    for root, dirs, names in os.walk(src_dir):
        dirs[:] = [directory for directory in sorted(dirs) if directory not in excluded]
        for name in sorted(names):
            path = Path(root) / name
            if path.is_file() and not path.is_symlink():
                files.append(path)
    if not files:
        raise RuntimeError(f"No regular files found to archive inside {src_dir}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = zip_path.parent / f"{zip_path.name}.part"
    part_path.unlink(missing_ok=True)
    raw_bytes = 0
    with zipfile.ZipFile(part_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for path in tqdm(files, desc=f"  Creating {zip_path.name}"):
            relative = path.relative_to(src_dir).as_posix()
            compression = zipfile.ZIP_STORED if path.name.lower().endswith(ALREADY_COMPRESSED_SUFFIXES) else zipfile.ZIP_DEFLATED
            archive.write(path, arcname=f"{prefix}/{relative}", compress_type=compression)
            raw_bytes += path.stat().st_size
    if part_path.stat().st_size == 0:
        part_path.unlink(missing_ok=True)
        raise RuntimeError("Created ZIP archive is empty.")
    os.replace(part_path, zip_path)
    md5_hex = compute_checksum(zip_path, "md5")
    print(f"  Files packed:       {len(files)}")
    print(f"  Uncompressed total: {raw_bytes / (1024**2):.2f} MiB")
    print(f"  ZIP size:           {zip_path.stat().st_size / (1024**2):.2f} MiB")
    print(f"  ZIP MD5:            {md5_hex}")
    return len(files), zip_path.stat().st_size, md5_hex
