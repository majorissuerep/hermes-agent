"""Hand an unlocked home's key to a Hermes child process: never through argv, environment or disk.

The parent writes the 32-byte master key into a fresh pipe, closes the write end and passes only
the read end to the child (``pass_fds``); the child's environment names the descriptor number and
nothing else. The child reads the key once at its startup gate, closes the descriptor, drops the
variable and proves the key against the home's verifier before using it. The key exists only in
the two processes and, until that first read, in a kernel pipe buffer.
"""

from __future__ import annotations

import os
import select
import stat
import time
from pathlib import Path

from hermes_security.errors import VaultError

KEY_FD_ENV = "HERMES_VAULT_KEY_FD"
_KEY_BYTES = 32
_READ_DEADLINE_S = 5.0


def prepare_child_key(home: Path | str) -> tuple[int, dict[str, str]] | None:
    """``(read_fd, env additions)`` carrying the unlocked key of *home*'s encrypted home, or None
    when *home* is plain. The caller passes ``read_fd`` in ``pass_fds`` and closes it after the
    spawn, whether the spawn succeeded or not."""
    from hermes_security.detect import vault_home
    from hermes_security.vault import require_unlocked

    if vault_home(home) is None:
        return None
    return pipe_key(require_unlocked(home).master_key)


def pipe_key(key: bytes) -> tuple[int, dict[str, str]]:
    """``(read_fd, env additions)`` carrying *key* to one child; the caller closes ``read_fd`` after
    the spawn. Crypto-free: an update's stdlib stage forwards a key it cannot use this way."""
    if len(key) != _KEY_BYTES:
        raise VaultError("A handed-over key must be a 32-byte key")
    read_fd, write_fd = os.pipe()
    try:
        os.write(write_fd, key)  # 32 bytes into an empty pipe never blocks
    finally:
        os.close(write_fd)
    os.set_inheritable(read_fd, True)
    return read_fd, {KEY_FD_ENV: str(read_fd)}


def _read_key(fd: int) -> bytes:
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        raise VaultError("The handed-over key must arrive through a pipe")
    chunks, size = [], 0
    deadline = time.monotonic() + _READ_DEADLINE_S
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise VaultError("The handed-over key did not arrive in time")
        chunk = os.read(fd, 64)
        if not chunk:
            break
        size += len(chunk)
        if size > _KEY_BYTES:
            raise VaultError("The handed-over key is longer than a key")
        chunks.append(chunk)
    return b"".join(chunks)


def take_inherited_key() -> bytes | None:
    """The key a parent handed to this process, or None. Consumes it: the variable and the
    descriptor are gone afterwards, so no later child of this process can inherit them."""
    raw_fd = os.environ.pop(KEY_FD_ENV, "")
    if not raw_fd:
        return None
    if not raw_fd.isdigit() or int(raw_fd) < 3:
        raise VaultError("The handed-over key descriptor is invalid")
    fd = int(raw_fd)
    try:
        return _read_key(fd)
    finally:
        os.close(fd)
