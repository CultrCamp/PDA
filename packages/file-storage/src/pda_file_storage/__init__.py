"""Persistent file storage provider contract and SystemFileIO implementation (ADR-041)."""

from pda_file_storage.config import (
    DEFAULT_ROOT_DIR,
    FileStorageConfig,
    SystemFileIOConfig,
    default_file_storage_config,
)
from pda_file_storage.contract import FileObjectMeta, FileStorageProvider
from pda_file_storage.errors import FileStorageError, FileStorageErrorCode
from pda_file_storage.factory import build_file_storage_provider
from pda_file_storage.keys import MAX_KEY_LENGTH, MAX_SEGMENT_LENGTH, validate_key
from pda_file_storage.s3 import S3CompatibleProvider
from pda_file_storage.s3_config import S3CompatibleConfig
from pda_file_storage.system_io import SystemFileIOProvider

__all__ = [
    "DEFAULT_ROOT_DIR",
    "MAX_KEY_LENGTH",
    "MAX_SEGMENT_LENGTH",
    "FileObjectMeta",
    "FileStorageConfig",
    "FileStorageError",
    "FileStorageErrorCode",
    "FileStorageProvider",
    "S3CompatibleConfig",
    "S3CompatibleProvider",
    "SystemFileIOConfig",
    "SystemFileIOProvider",
    "build_file_storage_provider",
    "default_file_storage_config",
    "validate_key",
]
