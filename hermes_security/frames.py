"""Append-only encrypted streams for logs and transcripts (format of fork build 395a0c5af1).

Each record is its own AES-GCM frame: ``u32 BE length | nonce(12) | ciphertext+tag``, key
``frames:<purpose>``, AAD ``hermes-frames|1|<purpose>``. A crash-truncated last frame is ignored
on read; every earlier frame stays independently verifiable. Appends are single ``write`` calls on
an ``O_APPEND`` descriptor, so concurrent writers of one log never interleave inside a frame.
"""

from __future__ import annotations

import os
import secrets
import struct
from pathlib import Path
from typing import Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from hermes_security.detect import ENVELOPE_MAGIC
from hermes_security.errors import VaultIntegrityError

_LENGTH = struct.Struct(">I")
_NONCE_BYTES = 12
_TAG_BYTES = 16


def _aad(purpose: str) -> bytes:
    return f"hermes-frames|1|{purpose}".encode()


def encode_frame(vault, payload: bytes, *, purpose: str) -> bytes:
    nonce = secrets.token_bytes(_NONCE_BYTES)
    ciphertext = AESGCM(vault.derive_key("frames:" + purpose)).encrypt(nonce, payload, _aad(purpose))
    return _LENGTH.pack(len(nonce) + len(ciphertext)) + nonce + ciphertext


def append(path: Path | str, payload: bytes, *, vault, purpose: str) -> None:
    """Append one sealed record to the stream at *path* (created 0600)."""
    frame = encode_frame(vault, payload, purpose=purpose)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, frame)
    finally:
        os.close(fd)


def iter_records(blob: bytes, *, vault, purpose: str, where: str = "stream") -> Iterator[tuple[int, bytes]]:
    """``(offset after the record, record)`` for each whole record of *blob*; a truncated tail (a
    record still being written, or cut short by a crash) is not yielded, a failed tag raises."""
    if blob.startswith(ENVELOPE_MAGIC):
        raise VaultIntegrityError(f"{where} is a whole-file envelope, not a record stream")
    key = AESGCM(vault.derive_key("frames:" + purpose))
    offset, total = 0, len(blob)
    while offset + _LENGTH.size <= total:
        (size,) = _LENGTH.unpack_from(blob, offset)
        if size < _NONCE_BYTES + _TAG_BYTES:
            raise VaultIntegrityError(f"{where} has an invalid record length at offset {offset}")
        start, end = offset + _LENGTH.size, offset + _LENGTH.size + size
        if end > total:
            return  # the prefix stays verifiable
        try:
            yield end, key.decrypt(blob[start:start + _NONCE_BYTES], blob[start + _NONCE_BYTES:end], _aad(purpose))
        except InvalidTag as exc:
            raise VaultIntegrityError(f"{where} is damaged at offset {offset}") from exc
        offset = end


def decode_stream(blob: bytes, *, vault, purpose: str, where: str = "stream") -> Iterator[bytes]:
    """The records of a stream; a truncated tail is ignored, a failed tag raises."""
    return (record for _end, record in iter_records(blob, vault=vault, purpose=purpose, where=where))


def read_from(path: Path | str, offset: int, *, vault, purpose: str) -> tuple[bytes, int]:
    """The records of the stream at *path* from *offset* (a record boundary), joined, and the offset
    after the last whole one: a follower calls it again with that offset for what was added since."""
    with open(path, "rb") as stream:
        stream.seek(offset)
        blob = stream.read()
    records, end = [], 0
    for end, record in iter_records(blob, vault=vault, purpose=purpose, where=str(path)):
        records.append(record)
    return b"".join(records), offset + end


def read_frames(path: Path | str, *, vault, purpose: str) -> Iterator[bytes]:
    try:
        blob = Path(path).read_bytes()
    except FileNotFoundError:
        return iter(())
    return decode_stream(blob, vault=vault, purpose=purpose, where=str(path))


class FrameStream:
    """A text stream whose every ``write`` appends one sealed record (a log handler's stream)."""

    def __init__(self, path: Path | str, *, vault, purpose: str) -> None:
        self._fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self._vault, self._purpose = vault, purpose
        self.closed = False

    def write(self, text: str) -> int:
        if text:
            os.write(self._fd, encode_frame(self._vault, text.encode("utf-8"), purpose=self._purpose))
        return len(text)

    def flush(self) -> None:
        return None  # every record is written by its own write(2)

    def tell(self) -> int:
        return os.fstat(self._fd).st_size

    def fileno(self) -> int:
        return self._fd

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            os.close(self._fd)

    def __enter__(self) -> FrameStream:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


class DiscardStream:
    """Where a locked process's records go in an encrypted home: nowhere, never in the clear."""

    closed = False

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        return None

    def tell(self) -> int:
        return 0

    def close(self) -> None:
        self.closed = True

