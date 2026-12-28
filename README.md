# Drive Dataset Fetcher

Reliable public dataset transfers from **Zenodo, GitHub, and direct HTTP/HTTPS URLs**
to local storage or Google Drive.

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/mominulhq/drive-dataset-fetcher/blob/main/colab_quickstart.ipynb)
![Python >=3.9](https://img.shields.io/badge/python-%3E%3D3.9-blue)
![License MIT](https://img.shields.io/badge/license-MIT-green)
![Tests](https://github.com/mominulhq/drive-dataset-fetcher/actions/workflows/tests.yml/badge.svg?branch=main)

## Why this tool exists

- Resumes interrupted multi-GB downloads and verifies complete files.
- Prevents Colab Google Drive FUSE drops by staging archive extraction locally before syncing.
- Supports Shared-with-me and Shared Drive folders by URL or ID, without silently creating empty folders.
- Detects Git LFS pointers and pulls real objects automatically.

## Supported sources and destinations

| Source | Zenodo | GitHub | Direct URL |
|---|---|---|---|
| Record/file/DOI | Yes | - | - |
| Git LFS + smart ZIP | - | Yes | - |
| Filename/checksum | Yes | Optional ZIP name | Yes |

| Destination | Local | Mounted Drive | Shared folder via API |
|---|---|---|---|
| Path/ID | Directory | `/content/drive/MyDrive/...` | Folder URL or ID |
| Extraction | Direct or staged | Local staging + sync | Archive uploaded intact |

## Installation

```bash
pip install -e .
# or: pip install -r requirements.txt
```

Drive API support:

```bash
pip install -e ".[drive]"
# or: pip install -r requirements-drive.txt
```

## Quick start

Dry-run a Zenodo record:

```bash
python dataset_fetcher.py "https://zenodo.org/records/8055666" --dry-run
```

Download and extract locally:

```bash
python dataset_fetcher.py "https://zenodo.org/records/8055666" --filename zenodo_upload_v2.zip --extract --delete-archive -o ./datasets
```

Download one Zenodo file URL:

```bash
python dataset_fetcher.py "https://zenodo.org/records/8055666/files/zenodo_upload_v2.zip?download=1" -o ./datasets
```

Fetch a GitHub dataset repository and pull Git LFS objects:

```bash
python dataset_fetcher.py "https://github.com/DevelopmentalImagingMCRI/M-CRIB_atlas" --zip -o ./datasets
```

Download a direct URL with SHA-256 verification:

```bash
python dataset_fetcher.py "https://example.org/dataset.zip" --checksum "sha256:<64-character-digest>" -o ./datasets
```

Upload a file to a Shared Drive or Shared-with-me folder:

```bash
python dataset_fetcher.py "https://zenodo.org/records/8055666" --filename zenodo_upload_v2.zip --drive-folder "SHARED_FOLDER_URL_OR_ID"
```

Use the [Colab quickstart notebook](colab_quickstart.ipynb).

Python API:

```python
from drive_dataset_fetcher import fetch_dataset

result = fetch_dataset(
    "https://zenodo.org/records/8055666",
    output_dir="./datasets",
    filename="zenodo_upload_v2.zip",
)
print(result.saved_paths)
```

## Complete CLI reference

| Flag | Purpose |
|---|---|
| `source` | Zenodo URL/DOI/`zenodo:ID`, GitHub repo URL/`github:owner/repo`, or direct URL |
| `-o`, `--output` | Local or mounted Drive destination; may also be a Drive folder URL |
| `--drive-folder` | Shared folder URL or ID for Drive API v3 upload |
| `--filename` | Zenodo file filter or custom direct/GitHub ZIP filename |
| `--checksum` | Direct URL `md5:<hex>` or `sha256:<hex>` |
| `--ref` | Git branch, tag, or commit SHA |
| `--zip` | Pack a GitHub repository into one ZIP |
| `--extract` | Safely extract ZIP/TAR files |
| `--delete-archive` | Delete only after verified extraction |
| `--stage-dir` | Custom local staging directory |
| `--keep-local` | Retain a staged copy after shared-folder upload |
| `--token` | Zenodo token, or set `ZENODO_TOKEN` |
| `--dry-run` | Resolve and inspect without downloading |
| `--force` | Ignore valid destination caches |
| `--max-retries` | Network retries per file |

## How it works

**Resolve → Stage `.part` download → Verify → Extract/sync/copy → Clean up**

For mounted Colab Drive paths, downloads and extraction remain on local SSD or runtime disk, then missing or truncated files are retried in the destination. `.part` files are temporary atomic download state.

## Troubleshooting

**Why is a `.part` file visible in `/content/`?** It is temporary resumable download state. It is renamed atomically only after download and checksum/size verification succeed.

**Does a Shared-with-me folder use my storage?** Standard Shared-with-me folders count against the uploader's quota. Google Workspace Shared Drives use pooled Shared Drive quota.

**Why does Drive show fewer files than Zenodo?** Folders are not separate file entries, FUSE writes can buffer, and Zenodo archives may contain nested directories. Run `drive.flush_and_unmount()` for mounted Drive mode and rerun extraction to sync missing or truncated files.

**Why did `/content/drive/MyDrive/<id>` create an empty folder?** Use `--drive-folder <ID>` or add a named shortcut in My Drive and pass that path.

**Colab disk is full:** pass `--stage-dir`, free runtime storage, or use `--delete-archive` only after successful extraction.

**Git LFS pointers remain:** install Git LFS (`winget install GitHub.GitLFS`, `brew install git-lfs`, or `sudo apt-get install git-lfs`). Colab and Debian may install it automatically.

**Private Zenodo record:** set `ZENODO_TOKEN` without committing the token.

## Other platforms

- Hugging Face: use `huggingface_hub.snapshot_download()`.
- Kaggle: use the official Kaggle CLI and API credentials.

## Security

Checksums come only from resolver metadata or explicitly supplied trusted values. Archive extraction rejects absolute paths and `..` traversal and does not extract links or special files.

## License and author

MIT License. Copyright (c) Md Mominul Haque. Public author email: `md_24004641@utp.edu.my`.
