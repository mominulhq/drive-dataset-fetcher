#!/usr/bin/env python3
"""Convenience CLI entry point for running directly without installing the package."""

import sys

from drive_dataset_fetcher.cli import main


if __name__ == "__main__":
    sys.exit(main())
