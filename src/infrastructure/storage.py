from __future__ import annotations

import contextlib
import errno
import os
import re
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from domain.errors import DomainError, NotFoundError, ValidationError
from infrastructure.logging import get_logger

logger = get_logger(__name__)

_OPEN_READ_FLAGS: int = (
    os.O_RDONLY
    | int(getattr(os, "O_NOFOLLOW", 0))
    | int(getattr(os, "O_NONBLOCK", 0))
    | int(getattr(os, "O_BINARY", 0))
)

AllowedMimeType = Literal["image/jpeg", "image/png", "image/webp"]

MAX_ATTACHMENT_BYTES: int = 5_242_880

ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "image/jpeg",
        "image/png",
        "image/webp",
    }
)

_MIME_TO_EXT: dict[AllowedMimeType, str] = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

_STORAGE_KEY_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{32}\.(?:jpg|png|webp)$")


@dataclass(frozen=True, slots=True)
class StoredAttachment:
    storage_key: str
    mime_type: AllowedMimeType
    size_bytes: int


class StorageError(DomainError):
    default_code = "STORAGE_ERROR"


class AttachmentValidationError(ValidationError):
    default_code = "ATTACHMENT_VALIDATION_ERROR"


class AttachmentSizeError(AttachmentValidationError):
    default_code = "ATTACHMENT_SIZE_INVALID"


class AttachmentMimeError(AttachmentValidationError):
    default_code = "ATTACHMENT_MIME_INVALID"


class AttachmentPathError(AttachmentValidationError):
    default_code = "ATTACHMENT_PATH_INVALID"


class AttachmentNotFoundError(NotFoundError):
    default_code = "ATTACHMENT_NOT_FOUND"


def detect_image_mime(data: bytes) -> AllowedMimeType | None:
    if len(data) >= 4 and data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(data) >= 8 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


class AttachmentStorage:
    def __init__(self, base_dir: Path, *, max_bytes: int = MAX_ATTACHMENT_BYTES) -> None:
        if isinstance(max_bytes, bool) or not (1 <= max_bytes <= MAX_ATTACHMENT_BYTES):
            raise ValueError(
                f"max_bytes must be between 1 and {MAX_ATTACHMENT_BYTES}, got {max_bytes}."
            )
        self._base_dir = base_dir
        self._max_bytes = max_bytes

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def _resolve_safe_path(self, storage_key: str, *, operation: str) -> tuple[Path, Path]:
        if "\x00" in storage_key or _STORAGE_KEY_RE.fullmatch(storage_key) is None:
            logger.warning("attachment_path_rejected", reason="invalid_key")
            raise AttachmentPathError("Invalid attachment storage key.")

        try:
            base_resolved = self._base_dir.resolve()
            candidate = base_resolved / storage_key
            is_link = candidate.is_symlink() or candidate.is_junction()
        except OSError as exc:
            logger.error(
                "attachment_storage_io_error",
                operation=operation,
                storage_key=storage_key,
            )
            raise StorageError(f"Failed to {operation} attachment.") from exc

        if is_link:
            logger.warning("attachment_path_rejected", reason="symlink_forbidden")
            raise AttachmentPathError("Symlink attachments are forbidden.")

        try:
            resolved = candidate.resolve()
        except OSError as exc:
            logger.error(
                "attachment_storage_io_error",
                operation=operation,
                storage_key=storage_key,
            )
            raise StorageError(f"Failed to {operation} attachment.") from exc

        if not resolved.is_relative_to(base_resolved) or resolved.parent != base_resolved:
            logger.warning("attachment_path_rejected", reason="path_escape")
            raise AttachmentPathError("Resolved attachment path escapes storage root.")

        return base_resolved, resolved

    def save(self, data: bytes, content_type: str) -> StoredAttachment:
        size_bytes = len(data)
        if size_bytes == 0:
            logger.warning("attachment_rejected", reason="empty", size_bytes=0)
            raise AttachmentSizeError(
                "Attachment is empty.",
                details={"size_bytes": 0, "max_bytes": self._max_bytes},
            )
        if size_bytes > self._max_bytes:
            logger.warning("attachment_rejected", reason="too_large", size_bytes=size_bytes)
            raise AttachmentSizeError(
                "Attachment exceeds maximum size.",
                details={"size_bytes": size_bytes, "max_bytes": self._max_bytes},
            )

        declared = content_type.strip().lower()
        if declared not in ALLOWED_MIME_TYPES:
            logger.warning("attachment_rejected", reason="disallowed_mime")
            raise AttachmentMimeError("Unsupported attachment MIME type.")

        detected = detect_image_mime(data)
        if detected is None:
            logger.warning("attachment_rejected", reason="unrecognized_magic")
            raise AttachmentMimeError("Unrecognized image file signature.")

        if detected != declared:
            logger.warning("attachment_rejected", reason="mime_mismatch")
            raise AttachmentMimeError("Declared MIME type does not match image signature.")

        storage_key = f"{uuid4().hex}{_MIME_TO_EXT[detected]}"
        try:
            self._base_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.error("attachment_storage_io_error", operation="save", storage_key=storage_key)
            raise StorageError("Failed to persist attachment.") from exc

        base_resolved, target = self._resolve_safe_path(storage_key, operation="save")

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=base_resolved,
                prefix=".tmp_",
                suffix=".part",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                tmp_file.write(data)
                tmp_file.flush()
                os.fsync(tmp_file.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        except OSError as exc:
            logger.error("attachment_storage_io_error", operation="save", storage_key=storage_key)
            raise StorageError("Failed to persist attachment.") from exc
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

        logger.info(
            "attachment_saved",
            storage_key=storage_key,
            mime_type=detected,
            size_bytes=size_bytes,
        )
        return StoredAttachment(
            storage_key=storage_key,
            mime_type=detected,
            size_bytes=size_bytes,
        )

    def read(self, storage_key: str) -> bytes:
        _, target = self._resolve_safe_path(storage_key, operation="read")
        try:
            fd = os.open(target, _OPEN_READ_FLAGS)
        except FileNotFoundError as exc:
            raise AttachmentNotFoundError(
                "Attachment not found.",
                details={"storage_key": storage_key},
            ) from exc
        except IsADirectoryError as exc:
            logger.warning("attachment_path_rejected", reason="not_a_file")
            raise AttachmentPathError("Attachment path is not a regular file.") from exc
        except PermissionError as exc:
            is_dir = False
            with contextlib.suppress(OSError):
                is_dir = target.is_dir()
            if is_dir:
                logger.warning("attachment_path_rejected", reason="not_a_file")
                raise AttachmentPathError("Attachment path is not a regular file.") from exc
            logger.error("attachment_storage_io_error", operation="read", storage_key=storage_key)
            raise StorageError("Failed to read attachment.") from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                logger.warning("attachment_path_rejected", reason="symlink_forbidden")
                raise AttachmentPathError("Symlink attachments are forbidden.") from exc
            logger.error("attachment_storage_io_error", operation="read", storage_key=storage_key)
            raise StorageError("Failed to read attachment.") from exc

        try:
            try:
                st = os.fstat(fd)
            except OSError as exc:
                logger.error(
                    "attachment_storage_io_error",
                    operation="read",
                    storage_key=storage_key,
                )
                raise StorageError("Failed to read attachment.") from exc

            if not stat.S_ISREG(st.st_mode):
                logger.warning("attachment_path_rejected", reason="not_a_file")
                raise AttachmentPathError("Attachment path is not a regular file.")

            if st.st_size > self._max_bytes:
                logger.warning(
                    "attachment_rejected",
                    reason="size_exceeded",
                    size_bytes=st.st_size,
                )
                raise AttachmentSizeError(
                    "Stored attachment exceeds maximum size.",
                    details={"size_bytes": st.st_size, "max_bytes": self._max_bytes},
                )

            try:
                with open(fd, "rb", closefd=False) as handle:
                    data = handle.read(self._max_bytes + 1)
            except OSError as exc:
                logger.error(
                    "attachment_storage_io_error",
                    operation="read",
                    storage_key=storage_key,
                )
                raise StorageError("Failed to read attachment.") from exc
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)

        if len(data) > self._max_bytes:
            logger.warning(
                "attachment_rejected",
                reason="size_exceeded",
                size_bytes=len(data),
            )
            raise AttachmentSizeError(
                "Stored attachment exceeds maximum size.",
                details={"size_bytes": len(data), "max_bytes": self._max_bytes},
            )
        return data

    def delete(self, storage_key: str) -> bool:
        _, target = self._resolve_safe_path(storage_key, operation="delete")
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            return False
        except OSError as exc:
            logger.error("attachment_storage_io_error", operation="delete", storage_key=storage_key)
            raise StorageError("Failed to delete attachment.") from exc

        if stat.S_ISLNK(st.st_mode):
            logger.warning("attachment_path_rejected", reason="symlink_forbidden")
            raise AttachmentPathError("Symlink attachments are forbidden.")
        if not stat.S_ISREG(st.st_mode):
            logger.warning("attachment_path_rejected", reason="not_a_file")
            raise AttachmentPathError("Attachment path is not a regular file.")

        try:
            target.unlink()
        except FileNotFoundError:
            return False
        except IsADirectoryError as exc:
            logger.warning("attachment_path_rejected", reason="not_a_file")
            raise AttachmentPathError("Attachment path is not a regular file.") from exc
        except PermissionError as exc:
            is_dir = False
            with contextlib.suppress(OSError):
                is_dir = target.is_dir()
            if is_dir:
                logger.warning("attachment_path_rejected", reason="not_a_file")
                raise AttachmentPathError("Attachment path is not a regular file.") from exc
            logger.error("attachment_storage_io_error", operation="delete", storage_key=storage_key)
            raise StorageError("Failed to delete attachment.") from exc
        except OSError as exc:
            logger.error("attachment_storage_io_error", operation="delete", storage_key=storage_key)
            raise StorageError("Failed to delete attachment.") from exc

        logger.info("attachment_deleted", storage_key=storage_key)
        return True

    def exists(self, storage_key: str) -> bool:
        _, target = self._resolve_safe_path(storage_key, operation="exists")
        try:
            st = os.lstat(target)
        except FileNotFoundError:
            return False
        except OSError as exc:
            logger.error("attachment_storage_io_error", operation="exists", storage_key=storage_key)
            raise StorageError("Failed to check attachment existence.") from exc
        if stat.S_ISLNK(st.st_mode):
            logger.warning("attachment_path_rejected", reason="symlink_forbidden")
            raise AttachmentPathError("Symlink attachments are forbidden.")
        return stat.S_ISREG(st.st_mode)


__all__ = [
    "ALLOWED_MIME_TYPES",
    "MAX_ATTACHMENT_BYTES",
    "AllowedMimeType",
    "AttachmentMimeError",
    "AttachmentNotFoundError",
    "AttachmentPathError",
    "AttachmentSizeError",
    "AttachmentStorage",
    "AttachmentValidationError",
    "StorageError",
    "StoredAttachment",
    "detect_image_mime",
]
