"""Shared constants and dataclasses."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

USER_AGENT = "drive-dataset-fetcher/2.0 (+https://github.com/mominulhq/drive-dataset-fetcher)"
CHUNK_SIZE = 1024 * 1024
UPLOAD_CHUNK_SIZE = 16 * 1024 * 1024

ARCHIVE_SUFFIXES = (
    ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz", ".tar", ".zip",
)

ALREADY_COMPRESSED_SUFFIXES = (
    ".gz", ".zip", ".bz2", ".xz", ".7z", ".zst", ".png", ".jpg", ".jpeg", ".webp",
)


@dataclass
class RemoteFile:
    """Metadata describing a downloadable remote file."""

    name: str
    url: str
    size: Optional[int] = None
    checksum_algo: Optional[str] = None
    checksum_value: Optional[str] = None
    source_kind: str = "direct"


@dataclass
class FetchResult:
    """Structured summary returned by fetch_dataset()."""

    exit_code: int = 0
    saved_paths: list[str] = field(default_factory=list)
    drive_file_ids: list[str] = field(default_factory=list)
    failed_count: int = 0
    missing_count: int = 0

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and self.failed_count == 0 and self.missing_count == 0
