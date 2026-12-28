"""Command-line interface for drive-dataset-fetcher."""

from __future__ import annotations

import argparse
from typing import Optional

from .fetcher import fetch_dataset


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="drive-dataset-fetcher",
        description="Download, checksum-verify, and safely extract public datasets to local storage or Google Drive.",
    )
    parser.add_argument("source", help="Zenodo record/file URL, DOI, zenodo:ID, GitHub repo URL, or direct HTTP/HTTPS URL.")
    parser.add_argument("-o", "--output", default="./datasets", help="Local path, mounted Drive path, or Drive folder URL.")
    parser.add_argument("--drive-folder", help="Google Drive folder URL or Folder ID.")
    parser.add_argument("--filename", help="Zenodo filename filter or custom direct/GitHub ZIP filename.")
    parser.add_argument("--checksum", help="Direct URL checksum, such as md5:<hash> or sha256:<hash>.")
    parser.add_argument("--ref", help="Git branch, tag, or commit SHA.")
    parser.add_argument("--zip", dest="pack_zip", action="store_true", help="Pack a GitHub repository into one ZIP.")
    parser.add_argument("--extract", action="store_true", help="Safely extract a ZIP or TAR archive.")
    parser.add_argument("--delete-archive", action="store_true", help="Delete the archive after verified extraction.")
    parser.add_argument("--stage-dir", help="Custom local staging directory.")
    parser.add_argument("--keep-local", action="store_true", help="Keep staged copies after Drive API upload.")
    parser.add_argument("--token", help="Optional Zenodo token, or set ZENODO_TOKEN.")
    parser.add_argument("--dry-run", action="store_true", help="Resolve source metadata without downloading.")
    parser.add_argument("--force", action="store_true", help="Re-download, re-extract, or re-upload.")
    parser.add_argument("--max-retries", type=int, default=5, help="Maximum retries per file (default: 5).")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        result = fetch_dataset(
            source=args.source,
            output_dir=args.output,
            drive_folder=args.drive_folder,
            filename=args.filename,
            checksum=args.checksum,
            ref=args.ref,
            pack_zip=args.pack_zip,
            extract=args.extract,
            delete_archive=args.delete_archive,
            stage_dir=args.stage_dir,
            keep_local=args.keep_local,
            token=args.token,
            dry_run=args.dry_run,
            force=args.force,
            max_retries=args.max_retries,
        )
        return result.exit_code
    except Exception as exc:
        print(f"\nError: {exc}")
        return 1
