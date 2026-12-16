from __future__ import annotations

import builtins
import errno
import os
import re
import stat
from pathlib import Path
from uuid import uuid4

import pytest
import structlog.testing

from infrastructure.logging import FORBIDDEN_LOG_KEYS
from infrastructure.storage import (
    _OPEN_READ_FLAGS,
    MAX_ATTACHMENT_BYTES,
    AttachmentMimeError,
    AttachmentNotFoundError,
    AttachmentPathError,
    AttachmentSizeError,
    AttachmentStorage,
    StorageError,
    detect_image_mime,
)

VALID_JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
VALID_PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
VALID_WEBP = b"RIFF\x10\x00\x00\x00WEBPVP8 \x04\x00\x00\x00"


@pytest.mark.parametrize(
    ("payload", "content_type", "expected_mime", "expected_ext"),
    [
        (VALID_JPEG, "image/jpeg", "image/jpeg", ".jpg"),
        (VALID_PNG, "image/png", "image/png", ".png"),
        (VALID_WEBP, "image/webp", "image/webp", ".webp"),
        (VALID_PNG, " IMAGE/PNG ", "image/png", ".png"),
    ],
)
def test_round_trip_save_exists_read_and_idempotent_delete(
    tmp_path: Path,
    payload: bytes,
    content_type: str,
    expected_mime: str,
    expected_ext: str,
) -> None:
    uploads = tmp_path / "uploads"
    storage = AttachmentStorage(uploads)
    assert storage.base_dir == uploads

    stored = storage.save(payload, content_type)

    assert re.fullmatch(rf"[0-9a-f]{{32}}{re.escape(expected_ext)}", stored.storage_key)
    assert stored.mime_type == expected_mime
    assert stored.size_bytes == len(payload)
    assert storage.exists(stored.storage_key) is True
    assert storage.read(stored.storage_key) == payload

    assert storage.delete(stored.storage_key) is True
    assert storage.exists(stored.storage_key) is False
    assert storage.delete(stored.storage_key) is False


def test_size_boundaries_and_max_bytes_validation(tmp_path: Path) -> None:
    storage = AttachmentStorage(tmp_path / "uploads")

    exact_max = VALID_PNG + b"\x00" * (MAX_ATTACHMENT_BYTES - len(VALID_PNG))
    stored = storage.save(exact_max, "image/png")
    assert stored.size_bytes == MAX_ATTACHMENT_BYTES
    assert len(storage.read(stored.storage_key)) == MAX_ATTACHMENT_BYTES

    with pytest.raises(AttachmentSizeError) as empty_exc:
        storage.save(b"", "image/png")
    assert empty_exc.value.code == "ATTACHMENT_SIZE_INVALID"

    oversized = VALID_PNG + b"\x00" * (MAX_ATTACHMENT_BYTES - len(VALID_PNG) + 1)
    with pytest.raises(AttachmentSizeError) as oversize_exc:
        storage.save(oversized, "image/png")
    assert oversize_exc.value.code == "ATTACHMENT_SIZE_INVALID"

    with pytest.raises(ValueError):
        AttachmentStorage(tmp_path, max_bytes=0)

    with pytest.raises(ValueError):
        AttachmentStorage(tmp_path, max_bytes=MAX_ATTACHMENT_BYTES + 1)


@pytest.mark.parametrize(
    ("payload", "content_type"),
    [
        (VALID_PNG, "image/jpeg"),
        (VALID_JPEG, "image/png"),
        (b"RIFF\x10\x00\x00\x00WAVEfmt ", "image/webp"),
        (b"GIF89a\x01\x00", "image/gif"),
        (b"<svg></svg>", "image/svg+xml"),
        (VALID_JPEG, "image/jpeg; charset=utf-8"),
        (b"plain text payload", "image/jpeg"),
        (b"\xff\xd8", "image/jpeg"),
    ],
)
def test_mime_and_magic_byte_rejections(
    tmp_path: Path,
    payload: bytes,
    content_type: str,
) -> None:
    storage = AttachmentStorage(tmp_path / "uploads")

    with pytest.raises(AttachmentMimeError) as exc_info:
        storage.save(payload, content_type)
    assert exc_info.value.code == "ATTACHMENT_MIME_INVALID"


def test_detect_image_mime_helpers() -> None:
    assert detect_image_mime(VALID_JPEG) == "image/jpeg"
    assert detect_image_mime(VALID_PNG) == "image/png"
    assert detect_image_mime(VALID_WEBP) == "image/webp"
    assert detect_image_mime(b"RIFF\x10\x00\x00\x00WAVEfmt ") is None
    assert detect_image_mime(b"") is None


@pytest.mark.parametrize(
    "bad_key",
    [
        "../secret.jpg",
        "..\\secret.jpg",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
        "\\\\server\\share\\file.jpg",
        "sub/file.jpg",
        "550e8400e29b41d4a716446655440000\x00.jpg",
        "not-a-uuid.jpg",
        "550e8400e29b41d4a716446655440000.exe",
        "",
        "..",
    ],
)
def test_path_traversal_and_invalid_keys_rejected(
    tmp_path: Path,
    bad_key: str,
) -> None:
    storage = AttachmentStorage(tmp_path / "uploads")

    with pytest.raises(AttachmentPathError) as read_exc:
        storage.read(bad_key)
    assert read_exc.value.code == "ATTACHMENT_PATH_INVALID"

    with pytest.raises(AttachmentPathError):
        storage.delete(bad_key)

    with pytest.raises(AttachmentPathError):
        storage.exists(bad_key)


def test_non_regular_file_rejected_on_read(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    key = f"{uuid4().hex}.jpg"
    (uploads / key).mkdir()
    storage = AttachmentStorage(uploads)

    with pytest.raises(AttachmentPathError) as exc_info:
        storage.read(key)
    assert exc_info.value.code == "ATTACHMENT_PATH_INVALID"


def test_real_symlink_escape_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    uploads = tmp_path / "uploads"
    uploads.mkdir()

    key = f"{uuid4().hex}.jpg"
    link_path = uploads / key
    try:
        link_path.symlink_to(outside)
    except OSError:
        pytest.skip("OS does not permit creating symlinks without elevated privileges")

    storage = AttachmentStorage(uploads)
    with pytest.raises(AttachmentPathError):
        storage.read(key)
    with pytest.raises(AttachmentPathError):
        storage.delete(key)
    assert outside.read_text(encoding="utf-8") == "secret"


def test_symlink_escape_rejected_deterministic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    key = f"{uuid4().hex}.jpg"
    target = (uploads / key).resolve()

    orig_is_symlink = Path.is_symlink

    def fake_is_symlink(self: Path) -> bool:
        if self == target:
            return True
        return orig_is_symlink(self)

    monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
    storage = AttachmentStorage(uploads)

    with pytest.raises(AttachmentPathError):
        storage.read(key)
    with pytest.raises(AttachmentPathError):
        storage.delete(key)
    with pytest.raises(AttachmentPathError):
        storage.exists(key)


def test_missing_valid_uuid_raises_not_found(tmp_path: Path) -> None:
    storage = AttachmentStorage(tmp_path / "uploads")
    missing_key = f"{uuid4().hex}.png"

    with pytest.raises(AttachmentNotFoundError) as exc_info:
        storage.read(missing_key)
    assert exc_info.value.code == "ATTACHMENT_NOT_FOUND"


def test_os_replace_failure_cleans_up_temp_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    storage = AttachmentStorage(uploads)

    def fail_replace(_src: object, _dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(StorageError) as exc_info:
        storage.save(VALID_PNG, "image/png")

    assert exc_info.value.code == "STORAGE_ERROR"
    assert list(uploads.iterdir()) == []


def test_structured_logs_omit_bytes_filenames_and_pii(tmp_path: Path) -> None:
    storage = AttachmentStorage(tmp_path / "uploads")

    with structlog.testing.capture_logs() as cap_logs:
        stored = storage.save(VALID_JPEG, "image/jpeg")
        assert storage.delete(stored.storage_key) is True
        with pytest.raises(AttachmentSizeError):
            storage.save(b"", "image/jpeg")

    events_by_name = {entry.get("event"): entry for entry in cap_logs}
    assert "attachment_saved" in events_by_name
    assert "attachment_deleted" in events_by_name
    assert "attachment_rejected" in events_by_name

    saved_event = events_by_name["attachment_saved"]
    assert saved_event["storage_key"] == stored.storage_key
    assert saved_event["size_bytes"] == len(VALID_JPEG)

    deleted_event = events_by_name["attachment_deleted"]
    assert deleted_event["storage_key"] == stored.storage_key

    rejected_event = events_by_name["attachment_rejected"]
    assert rejected_event["size_bytes"] == 0

    for entry in cap_logs:
        assert FORBIDDEN_LOG_KEYS.isdisjoint(entry.keys())
        rendered = repr(entry)
        assert "JFIF" not in rendered
        assert "PNG" not in rendered
        assert "RIFF" not in rendered


def test_delete_non_regular_directory_rejected(tmp_path: Path) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    key = f"{uuid4().hex}.jpg"
    dir_entry = uploads / key
    dir_entry.mkdir()
    storage = AttachmentStorage(uploads)

    with (
        structlog.testing.capture_logs() as cap_logs,
        pytest.raises(AttachmentPathError) as exc_info,
    ):
        storage.delete(key)

    assert exc_info.value.code == "ATTACHMENT_PATH_INVALID"
    assert dir_entry.is_dir()
    assert any(
        entry.get("event") == "attachment_path_rejected" and entry.get("reason") == "not_a_file"
        for entry in cap_logs
    )


def test_save_cleans_up_temp_file_on_runtime_error_during_replace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    storage = AttachmentStorage(uploads)

    def fail_replace(_src: object, _dst: object) -> None:
        raise RuntimeError("unexpected failure")

    monkeypatch.setattr(os, "replace", fail_replace)

    with pytest.raises(RuntimeError, match="unexpected failure"):
        storage.save(VALID_PNG, "image/png")

    assert list(uploads.iterdir()) == []


@pytest.mark.parametrize("operation", ["save", "read", "delete", "exists"])
def test_resolve_oserror_wrapped_as_storage_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    storage = AttachmentStorage(uploads)
    key = f"{uuid4().hex}.png"

    def fail_resolve(self: Path, strict: bool = False) -> Path:
        _ = (self, strict)
        raise OSError("filesystem unavailable")

    monkeypatch.setattr(Path, "resolve", fail_resolve)

    with (
        structlog.testing.capture_logs() as cap_logs,
        pytest.raises(StorageError) as exc_info,
    ):
        if operation == "save":
            storage.save(VALID_PNG, "image/png")
        elif operation == "read":
            storage.read(key)
        elif operation == "delete":
            storage.delete(key)
        else:
            storage.exists(key)

    assert exc_info.value.code == "STORAGE_ERROR"
    assert any(
        entry.get("event") == "attachment_storage_io_error"
        and entry.get("operation") == operation
        and isinstance(entry.get("storage_key"), str)
        for entry in cap_logs
    )


def test_junction_rejected_deterministic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    key = f"{uuid4().hex}.jpg"
    target = uploads.resolve() / key

    orig_is_junction = Path.is_junction

    def fake_is_junction(self: Path) -> bool:
        if self == target:
            return True
        return orig_is_junction(self)

    monkeypatch.setattr(Path, "is_junction", fake_is_junction)
    storage = AttachmentStorage(uploads)

    with pytest.raises(AttachmentPathError):
        storage.read(key)
    with pytest.raises(AttachmentPathError):
        storage.delete(key)
    with pytest.raises(AttachmentPathError):
        storage.exists(key)


def test_path_escape_branch_deterministic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    uploads_resolved = uploads.resolve()
    outside_resolved = (tmp_path / "escaped.jpg").resolve()
    key = f"{uuid4().hex}.jpg"
    candidate = uploads_resolved / key

    orig_resolve = Path.resolve

    def fake_resolve(self: Path, strict: bool = False) -> Path:
        if self == candidate:
            return outside_resolved
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", fake_resolve)
    storage = AttachmentStorage(uploads)

    with (
        structlog.testing.capture_logs() as cap_logs,
        pytest.raises(AttachmentPathError) as exc_info,
    ):
        storage.read(key)
    assert exc_info.value.code == "ATTACHMENT_PATH_INVALID"
    assert any(
        entry.get("event") == "attachment_path_rejected" and entry.get("reason") == "path_escape"
        for entry in cap_logs
    )

    with pytest.raises(AttachmentPathError):
        storage.delete(key)
    with pytest.raises(AttachmentPathError):
        storage.exists(key)


def test_read_rejects_oversized_and_growing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    storage = AttachmentStorage(uploads, max_bytes=100)
    key = f"{uuid4().hex}.png"
    target = uploads / key
    target.write_bytes(VALID_PNG + b"\x00" * (101 - len(VALID_PNG)))

    with (
        structlog.testing.capture_logs() as cap_logs_static,
        pytest.raises(AttachmentSizeError) as static_exc,
    ):
        storage.read(key)
    assert static_exc.value.code == "ATTACHMENT_SIZE_INVALID"
    assert any(
        entry.get("event") == "attachment_rejected"
        and entry.get("reason") == "size_exceeded"
        and entry.get("size_bytes") == 101
        for entry in cap_logs_static
    )

    fake_small_stat = os.stat_result((stat.S_IFREG | 0o600, 0, 0, 1, 0, 0, 50, 0, 0, 0))
    monkeypatch.setattr(os, "fstat", lambda _fd: fake_small_stat)

    with (
        structlog.testing.capture_logs() as cap_logs_growing,
        pytest.raises(AttachmentSizeError) as growing_exc,
    ):
        storage.read(key)
    assert growing_exc.value.code == "ATTACHMENT_SIZE_INVALID"
    assert any(
        entry.get("event") == "attachment_rejected"
        and entry.get("reason") == "size_exceeded"
        and entry.get("size_bytes") == 101
        for entry in cap_logs_growing
    )


def test_read_eloop_symlink_race_raises_path_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    key = f"{uuid4().hex}.jpg"
    storage = AttachmentStorage(uploads)

    def fail_open(_path: object, _flags: int) -> int:
        raise OSError(errno.ELOOP, "Too many levels of symbolic links")

    monkeypatch.setattr(os, "open", fail_open)

    with (
        structlog.testing.capture_logs() as cap_logs,
        pytest.raises(AttachmentPathError) as exc_info,
    ):
        storage.read(key)

    assert exc_info.value.code == "ATTACHMENT_PATH_INVALID"
    assert any(
        entry.get("event") == "attachment_path_rejected"
        and entry.get("reason") == "symlink_forbidden"
        for entry in cap_logs
    )


def test_open_read_flags_include_nonblock_when_available() -> None:
    assert (_OPEN_READ_FLAGS & os.O_RDONLY) == os.O_RDONLY
    if hasattr(os, "O_NONBLOCK"):
        nonblock_flag = int(getattr(os, "O_NONBLOCK", 0))
        assert nonblock_flag != 0
        assert (_OPEN_READ_FLAGS & nonblock_flag) == nonblock_flag


def test_read_closes_fd_exactly_once_on_open_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uploads = tmp_path / "uploads"
    storage = AttachmentStorage(uploads)
    stored = storage.save(VALID_PNG, "image/png")

    orig_close = os.close
    closed_fds: list[int] = []
    seen_closefd_flags: list[object] = []

    def spy_close(fd: int) -> None:
        closed_fds.append(fd)
        orig_close(fd)

    def fail_fd_open(
        file: int | str | os.PathLike[str],
        mode: str = "r",
        **kwargs: object,
    ) -> object:
        _ = mode
        if isinstance(file, int):
            seen_closefd_flags.append(kwargs.get("closefd"))
            raise OSError("failed to wrap fd")
        raise AssertionError(f"Unexpected non-fd open call: {file!r}")

    monkeypatch.setattr(os, "close", spy_close)
    monkeypatch.setattr(builtins, "open", fail_fd_open)

    with (
        structlog.testing.capture_logs() as cap_logs,
        pytest.raises(StorageError) as exc_info,
    ):
        storage.read(stored.storage_key)

    assert exc_info.value.code == "STORAGE_ERROR"
    assert seen_closefd_flags == [False]
    assert len(closed_fds) == 1
    assert any(
        entry.get("event") == "attachment_storage_io_error"
        and entry.get("operation") == "read"
        and entry.get("storage_key") == stored.storage_key
        for entry in cap_logs
    )
