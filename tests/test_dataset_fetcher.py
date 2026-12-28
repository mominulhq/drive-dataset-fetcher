from __future__ import annotations

import hashlib
import io
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest
import requests

from drive_dataset_fetcher.archive import (
    pack_directory_to_zip,
    safe_extract,
    sync_directory,
)
from drive_dataset_fetcher.downloader import download_file, parse_checksum
from drive_dataset_fetcher.fetcher import fetch_dataset
from drive_dataset_fetcher.gdrive import (
    extract_drive_folder_id,
    is_mounted_drive_path,
    suspicious_folder_id_in_mount,
)
from drive_dataset_fetcher.models import RemoteFile
from drive_dataset_fetcher import sources


def test_parse_zenodo_source():
    assert sources.parse_zenodo_source("https://zenodo.org/records/8055666") == ("8055666", None)
    assert sources.parse_zenodo_source("https://zenodo.org/record/8055666") == ("8055666", None)
    record, filename = sources.parse_zenodo_source(
        "https://zenodo.org/records/8055666/files/zenodo_upload_v2.zip?download=1"
    )
    assert record == "8055666"
    assert filename == "zenodo_upload_v2.zip"
    assert sources.parse_zenodo_source("10.5281/zenodo.8055666") == ("8055666", None)
    assert sources.parse_zenodo_source("zenodo:8055666") == ("8055666", None)
    assert sources.parse_zenodo_source("https://example.org/dataset.zip") == (None, None)


def test_parse_github_source():
    assert sources.parse_github_source("https://github.com/owner/repo") == ("owner", "repo", None)
    assert sources.parse_github_source("https://github.com/owner/repo.git") == ("owner", "repo", None)
    assert sources.parse_github_source("https://github.com/owner/repo/tree/main") == ("owner", "repo", "main")
    assert sources.parse_github_source("github:owner/repo#v1") == ("owner", "repo", "v1")
    assert sources.parse_github_source("https://raw.githubusercontent.com/owner/repo/main/a.bin") is None
    assert sources.parse_github_source("https://github.com/owner/repo/releases/download/v1/a.zip") is None


def test_parse_checksum():
    md5 = "a" * 32
    sha256 = "b" * 64
    assert parse_checksum(f"md5:{md5}") == ("md5", md5)
    assert parse_checksum(f"sha256:{sha256}") == ("sha256", sha256)
    assert parse_checksum(md5) == ("md5", md5)
    assert parse_checksum(sha256) == ("sha256", sha256)
    with pytest.raises(ValueError):
        parse_checksum("not-a-checksum")


def test_drive_helpers():
    url = "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert extract_drive_folder_id(url) == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert extract_drive_folder_id("https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrStUvWxYz") == "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    fake_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert extract_drive_folder_id(fake_id) == fake_id
    assert is_mounted_drive_path("/content/drive/MyDrive/Datasets")
    assert is_mounted_drive_path("C:/Users/test/drive/MyDrive") is False
    mount = "/content/drive/MyDrive/1AbCdEfGhIjKlMnOpQrStUvWxYz"
    assert suspicious_folder_id_in_mount(mount) == "1AbCdEfGhIjKlMnOpQrStUvWxYz"


def test_resolve_zenodo_prefers_content_link(monkeypatch):
    payload = {
        "id": 8055666,
        "doi": "10.5281/zenodo.8055666",
        "metadata": {"title": "Example"},
        "files": [{
            "key": "data.zip",
            "size": 123,
            "checksum": "md5:" + "a" * 32,
            "links": {
                "content": "https://zenodo.org/api/records/8055666/files/data.zip/content",
                "self": "https://zenodo.org/records/8055666/files/data.zip",
            },
        }],
    }
    class Response:
        def raise_for_status(self):
            return None
        def json(self):
            return payload
    class Session:
        def get(self, *args, **kwargs):
            return Response()
    _, files = sources.resolve_zenodo("8055666", Session())
    assert files[0].url.endswith("/data.zip/content")
    assert files[0].checksum_algo == "md5"


def test_safe_extract_zip_and_traversal(tmp_path):
    archive = tmp_path / "nested.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("nested/data.txt", b"hello")
        bundle.writestr("nested/same.txt", b"same")
    target = tmp_path / "out"
    expected = safe_extract(archive, target)
    assert expected["nested/data.txt"] == 5
    target.joinpath("nested/same.txt").write_bytes(b"same")
    assert len(safe_extract(archive, target, force=False)) == 2

    hostile = tmp_path / "hostile.zip"
    with zipfile.ZipFile(hostile, "w") as bundle:
        bundle.writestr("../evil.txt", b"bad")
    with pytest.raises(RuntimeError, match="unsafe archive path"):
        safe_extract(hostile, tmp_path / "hostile-out")
    assert not (tmp_path / "evil.txt").exists()


def test_safe_extract_tar_gz_and_traversal(tmp_path):
    archive = tmp_path / "nested.tar.gz"
    regular = tmp_path / "regular.txt"
    regular.write_bytes(b"regular")
    with tarfile.open(archive, "w:gz") as bundle:
        bundle.add(regular, arcname="nested/regular.txt")
    target = tmp_path / "tar-out"
    expected = safe_extract(archive, target)
    assert target.joinpath("nested/regular.txt").read_bytes() == b"regular"
    assert expected["nested/regular.txt"] == 7

    hostile = tmp_path / "hostile.tar.gz"
    with tarfile.open(hostile, "w:gz") as bundle:
        info = tarfile.TarInfo("../evil.txt")
        data = b"bad"
        info.size = len(data)
        bundle.addfile(info, io.BytesIO(data))
    with pytest.raises(RuntimeError, match="unsafe archive path"):
        safe_extract(hostile, tmp_path / "hostile-out")


def test_pack_directory_to_zip_excludes_git(tmp_path):
    source = tmp_path / "repo"
    (source / ".git").mkdir(parents=True)
    (source / ".git" / "config").write_text("ignored")
    (source / "sub").mkdir()
    (source / "sub" / "data.bin").write_bytes(b"\x00\x01")
    zip_path = tmp_path / "repo.zip"
    count, _, md5 = pack_directory_to_zip(source, zip_path, root_name="repo")
    assert count == 1
    assert hashlib.md5(zip_path.read_bytes()).hexdigest() == md5
    with zipfile.ZipFile(zip_path) as bundle:
        names = bundle.namelist()
        assert names == ["repo/sub/data.bin"]
        assert all("\\" not in name for name in names)


def test_find_lfs_pointers(tmp_path):
    pointer = tmp_path / "large.bin"
    pointer.write_text("version https://git-lfs.github.com/spec/v1\noid sha256:abc\nsize 123")
    regular = tmp_path / "regular.txt"
    regular.write_text("ordinary text")
    assert sources.find_lfs_pointers(tmp_path) == ["large.bin"]


def test_sync_directory_recovers_missing_and_truncated(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "destination"
    source.mkdir()
    destination.mkdir()
    (source / "missing.txt").write_bytes(b"missing")
    (source / "truncated.txt").write_bytes(b"complete")
    (destination / "truncated.txt").write_bytes(b"bad")
    expected = {"missing.txt": 7, "truncated.txt": 8}
    count, failed, missing = sync_directory(source, destination, expected)
    assert failed == []
    assert missing == []
    assert count == 2
    assert destination.joinpath("missing.txt").read_bytes() == b"missing"
    assert destination.joinpath("truncated.txt").read_bytes() == b"complete"


class MockResponse:
    def __init__(self, status_code=206, headers=None, chunks=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.chunks = chunks or []
    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))
    def iter_content(self, chunk_size):
        yield from self.chunks
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False


class MockSession:
    def __init__(self, response):
        self.response = response
        self.calls = []
    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def test_download_file_resumes_part_and_skips_valid(tmp_path):
    destination = tmp_path / "dataset.bin"
    part = tmp_path / "dataset.bin.part"
    part.write_bytes(b"first ")
    content = b"first second"
    item = RemoteFile(
        "dataset.bin",
        "https://example.org/dataset.bin",
        size=len(content),
        checksum_algo="md5",
        checksum_value=hashlib.md5(content).hexdigest(),
    )
    response = MockResponse(
        status_code=206,
        headers={"content-range": "bytes 6-12/12"},
        chunks=[b"second"],
    )
    session = MockSession(response)
    result = download_file(item, destination, session)
    assert result == destination
    assert destination.read_bytes() == content
    assert not part.exists()
    assert session.calls[0][1]["headers"] == {"Range": "bytes=6-"}

    calls_before = len(session.calls)
    assert download_file(item, destination, session) == destination
    assert len(session.calls) == calls_before


def test_delete_archive_safety_guard(monkeypatch, tmp_path):
    archive = tmp_path / "sample.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("sample.txt", b"data")
    monkeypatch.setattr(
        "drive_dataset_fetcher.fetcher.resolve_direct_url",
        lambda *args, **kwargs: [RemoteFile("sample.zip", "https://example.org/sample.zip", archive.stat().st_size)],
    )
    monkeypatch.setattr(
        "drive_dataset_fetcher.fetcher.make_session",
        lambda *args, **kwargs: object(),
    )
    def mock_download(item, staged, session, max_retries):
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(archive, staged)
        return staged
    monkeypatch.setattr(
        "drive_dataset_fetcher.fetcher.download_file",
        mock_download,
    )
    monkeypatch.setattr(
        "drive_dataset_fetcher.fetcher.sync_directory",
        lambda *args, **kwargs: (1, [], ["missing.txt"]),
    )
    result = fetch_dataset(
        "https://example.org/sample.zip",
        tmp_path / "output",
        stage_dir=tmp_path / "stage",
        force=True,
        extract=True,
        delete_archive=True,
    )
    assert result.exit_code == 1
