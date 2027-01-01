"""Build the active FileStorageProvider from install configuration (ADR-041)."""

from __future__ import annotations

from pda_file_storage.config import FileStorageConfig
from pda_file_storage.contract import FileStorageProvider
from pda_file_storage.system_io import SystemFileIOProvider


def build_file_storage_provider(config: FileStorageConfig) -> FileStorageProvider:
    """Create the configured provider without touching disk or network."""
    return SystemFileIOProvider(config.root_dir)
