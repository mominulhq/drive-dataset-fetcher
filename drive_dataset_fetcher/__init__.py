"""drive-dataset-fetcher: reliable dataset transfers to local storage or Google Drive."""

from .fetcher import fetch_dataset
from .models import FetchResult, RemoteFile

__version__ = "2.0.0"
__all__ = ["__version__", "FetchResult", "RemoteFile", "fetch_dataset"]
