"""High-level orchestrator for sources, staging, verification, extraction, and Drive."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from .archive import (
    archive_stem,
    is_archive,
    pack_directory_to_zip,
    safe_extract,
    sync_directory,
    verify_extracted_dir,
)
from .downloader import compute_checksum, download_file, file_is_valid, make_session
from .gdrive import (
    build_drive_service,
    extract_drive_folder_id,
    is_drive_url,
    is_mounted_drive_path,
    suspicious_folder_id_in_mount,
    upload_file_to_drive_folder,
    verify_drive_folder,
)
from .models import FetchResult
from .sources import (
    clone_github_repo,
    parse_github_source,
    parse_zenodo_source,
    resolve_direct_url,
    resolve_zenodo,
)


def _handle_extraction(
    active_file: Path,
    out_dir: Path,
    work_root: Path,
    *,
    use_staging: bool,
    force: bool,
) -> tuple[int, int]:
    target = out_dir / archive_stem(active_file.name)
    if use_staging:
        local_extract = work_root / f"__extract_{archive_stem(active_file.name)}"
        expected = safe_extract(active_file, local_extract, clean=True, force=True)
        print(f"  Verified {len(expected)} unique files in staging. Syncing to {target}")
        _, failed, missing = sync_directory(local_extract, target, expected, force=force)
        recursive_count, still_missing = verify_extracted_dir(target, expected)
    else:
        expected = safe_extract(active_file, target, clean=False, force=force)
        recursive_count, missing = verify_extracted_dir(target, expected)
        failed = []
        still_missing = missing
    print("\n  Extraction verification summary:")
    print(f"    Expected files (from archive): {len(expected)}")
    print(f"    Files recursively at target:   {recursive_count}")
    print(f"    Failed copies:                 {len(failed)}")
    print(f"    Still missing/size-mismatched: {len(still_missing)}")
    for rel, err in failed[:10]:
        print(f"      - {rel}: {err}")
    for rel in still_missing[:10]:
        print(f"      - {rel}")
    return len(failed), len(still_missing)


def fetch_dataset(
    source: str,
    output_dir: str | Path = "./datasets",
    *,
    drive_folder: Optional[str] = None,
    filename: Optional[str] = None,
    checksum: Optional[str] = None,
    ref: Optional[str] = None,
    pack_zip: bool = False,
    extract: bool = False,
    delete_archive: bool = False,
    stage_dir: Optional[str | Path] = None,
    keep_local: bool = False,
    token: Optional[str] = None,
    dry_run: bool = False,
    force: bool = False,
    max_retries: int = 5,
) -> FetchResult:
    """Download, verify, and optionally extract or upload a public dataset."""
    result = FetchResult()
    raw_output = str(output_dir)
    resolved_folder_id = extract_drive_folder_id(drive_folder) if drive_folder else None
    if drive_folder and not resolved_folder_id:
        raise ValueError(f"Could not parse a valid Google Drive folder ID from: {drive_folder!r}")
    if not resolved_folder_id and is_drive_url(raw_output):
        resolved_folder_id = extract_drive_folder_id(raw_output)
    if not resolved_folder_id:
        suspicious = suspicious_folder_id_in_mount(raw_output)
        if suspicious:
            raise ValueError(
                f"'{raw_output}' looks like a Google Drive folder ID placed inside MyDrive. "
                f"Use --drive-folder {suspicious} or a named shortcut in MyDrive."
            )

    on_mounted_drive = not resolved_folder_id and is_mounted_drive_path(raw_output)
    out_dir = Path(raw_output).expanduser()
    use_staging = bool(resolved_folder_id or stage_dir is not None or on_mounted_drive)
    temp_context = tempfile.TemporaryDirectory(prefix="ddf_stage_") if use_staging and stage_dir is None else None
    try:
        work_root = Path(stage_dir).expanduser() if stage_dir is not None else (
            Path(temp_context.name) if temp_context is not None else out_dir
        )

        github = parse_github_source(source)
        if github:
            owner, repo, url_ref = github
            active_ref = ref or url_ref
            should_zip = pack_zip or bool(resolved_folder_id) or on_mounted_drive
            print(f"GitHub Repository: {owner}/{repo}" + (f" (ref: {active_ref})" if active_ref else ""))
            print(f"Mode: {'clone + LFS -> ZIP' if should_zip else 'clone + LFS directory'}")
            print(f"Destination: {out_dir}" if not resolved_folder_id else f"Destination: Google Drive folder ID {resolved_folder_id}")
            if dry_run:
                return result
            work_root.mkdir(parents=True, exist_ok=True)
            clone_target = work_root / repo if should_zip or use_staging else out_dir / repo
            clone_github_repo(owner, repo, clone_target, ref=active_ref, force=force)
            if should_zip:
                zip_name = filename or f"{repo}.zip"
                if not zip_name.lower().endswith(".zip"):
                    zip_name += ".zip"
                local_zip = (work_root if use_staging else out_dir) / zip_name
                _, _, zip_md5 = pack_directory_to_zip(clone_target, local_zip, root_name=repo)
                if resolved_folder_id:
                    service = build_drive_service()
                    folder = verify_drive_folder(service, resolved_folder_id)
                    file_id, _ = upload_file_to_drive_folder(service, folder, local_zip, zip_md5, force=force)
                    result.drive_file_ids.append(file_id)
                    if keep_local and stage_dir is not None:
                        result.saved_paths.append(str(local_zip))
                else:
                    out_dir.mkdir(parents=True, exist_ok=True)
                    final_zip = out_dir / zip_name
                    if local_zip.resolve() != final_zip.resolve():
                        shutil.copyfile(local_zip, final_zip)
                        if not file_is_valid(final_zip, local_zip.stat().st_size, "md5", zip_md5):
                            raise RuntimeError(f"Post-copy verification failed for {final_zip}")
                    result.saved_paths.append(str(final_zip))
            else:
                result.saved_paths.append(str(clone_target))
            return result

        zenodo_id, url_file_filter = parse_zenodo_source(source)
        session = make_session(token or os.getenv("ZENODO_TOKEN")) if zenodo_id else make_session(None)
        if zenodo_id:
            meta, files = resolve_zenodo(zenodo_id, session)
            print(f"Zenodo Record {meta['record_id']} — {meta['title']}")
            if meta["doi"]:
                print(f"DOI: {meta['doi']}")
            active_filter = filename or url_file_filter
            if active_filter:
                exact = [item for item in files if item.name == active_filter]
                files = exact if exact else [item for item in files if active_filter in item.name]
        else:
            files = resolve_direct_url(source, session, checksum=checksum, filename=filename)
        if not files:
            raise RuntimeError("No matching files found for the given source/filter.")
        print(f"Files matched: {len(files)}")
        for item in files:
            size = f"{item.size / (1024 * 1024):.1f} MiB" if item.size is not None else "unknown size"
            digest = f"{item.checksum_algo}:{item.checksum_value}" if item.checksum_algo else "no checksum"
            print(f"  - {item.name} ({size}, {digest})")
        if resolved_folder_id:
            print(f"Destination: Google Drive folder ID {resolved_folder_id}")
        else:
            print(f"Destination: {out_dir}")
        if dry_run:
            return result

        work_root.mkdir(parents=True, exist_ok=True)
        drive_service = drive_folder_meta = None
        if resolved_folder_id:
            drive_service = build_drive_service()
            drive_folder_meta = verify_drive_folder(drive_service, resolved_folder_id)
            print(f"Target Drive folder: '{drive_folder_meta['name']}' (ID: {drive_folder_meta['id']})")
        else:
            out_dir.mkdir(parents=True, exist_ok=True)

        for item in files:
            if resolved_folder_id and drive_service and drive_folder_meta:
                staged_file = work_root / item.name
                download_file(item, staged_file, session, max_retries=max_retries)
                md5 = item.checksum_value if item.checksum_algo == "md5" and item.checksum_value else compute_checksum(staged_file, "md5")
                file_id, _ = upload_file_to_drive_folder(drive_service, drive_folder_meta, staged_file, md5, force=force)
                result.drive_file_ids.append(file_id)
                if extract and is_archive(item.name):
                    safe_extract(staged_file, work_root / archive_stem(item.name), force=force)
                elif not keep_local and stage_dir is not None:
                    staged_file.unlink(missing_ok=True)
                elif keep_local:
                    result.saved_paths.append(str(staged_file))
                continue

            final_archive = out_dir / item.name
            if not force and file_is_valid(final_archive, item.size, item.checksum_algo, item.checksum_value):
                print(f"  [skip] {item.name} already verified at destination.")
                active_file = final_archive
            else:
                staged_file = work_root / item.name
                download_file(item, staged_file, session, max_retries=max_retries)
                keep_archive_copy = not (extract and delete_archive and is_archive(item.name))
                if work_root.resolve() != out_dir.resolve() and keep_archive_copy:
                    shutil.copyfile(staged_file, final_archive)
                    if not file_is_valid(final_archive, item.size, item.checksum_algo, item.checksum_value):
                        raise RuntimeError(f"Post-copy verification failed for {final_archive}")
                active_file = staged_file if use_staging else final_archive
            result.saved_paths.append(str(final_archive))
            if extract and is_archive(item.name):
                failed, missing = _handle_extraction(active_file, out_dir, work_root, use_staging=use_staging, force=force)
                result.failed_count += failed
                result.missing_count += missing
                if delete_archive and final_archive.exists():
                    if failed == 0 and missing == 0:
                        final_archive.unlink()
                        print(f"  Removed verified archive: {final_archive.name}")
                    else:
                        print(f"  [safety] Keeping archive {final_archive.name} because verification reported missing or failed files.")
        if result.failed_count or result.missing_count:
            result.exit_code = 1
        if on_mounted_drive:
            print("\nDone. In Google Colab, run drive.flush_and_unmount() before closing.")
        return result
    finally:
        if temp_context is not None:
            temp_context.cleanup()
