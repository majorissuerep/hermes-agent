"""Reading and atomically replacing a profile's ``.env`` lines; sealed in an encrypted home.

The line-level editors in ``hermes_cli.config`` (``save_env_value``, ``remove_env_value``,
``sanitize_env_file``) read and write through here, so an encrypted home's ``.env`` is decrypted
in memory and replaced by a new envelope (``hermes_security.io``) and never lands in the clear.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Optional

from hermes_security.io import open_text, sealer
from utils import atomic_replace, mkstemp_beside


def read_env_text_lines(env_path: Path) -> list[str]:
    """The file's lines as a text read gives them: explicit UTF-8 (not Windows' cp1252), a BOM
    (Notepad's) tolerated, undecodable bytes replaced, universal newlines."""
    with open_text(env_path, encoding="utf-8-sig", errors="replace", opener=open) as f:
        return f.readlines()


def read_env_lines(env_path: Path) -> list:
    """Read ``.env`` lines, normalized (see ``hermes_cli.config._sanitize_env_lines``)."""
    from hermes_cli.config import _sanitize_env_lines

    return _sanitize_env_lines(read_env_text_lines(env_path))


def write_env_lines(env_path: Path, lines: list, *, preserve_mode: bool, newline: Optional[str] = None) -> None:
    """Atomically replace ``.env`` (tmp + fsync + rename); ``newline=""`` keeps the lines' own endings. ``preserve_mode``
    keeps the file's mode (0640 for Docker mounts) over ``_secure_file``'s 0600; a new file is always secured."""
    from hermes_cli.config import _secure_file

    original_mode = None
    try:
        original_mode = stat.S_IMODE(env_path.stat().st_mode) if preserve_mode else None
    except OSError:
        pass
    seal = sealer(env_path)
    fd, tmp_path = mkstemp_beside(env_path, suffix=".tmp", prefix=".env_")
    try:
        if seal is None:
            with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
                f.writelines(lines)
                f.flush()
                os.fsync(f.fileno())
        else:
            with os.fdopen(fd, "wb") as f:
                f.write(seal("".join(lines).encode("utf-8")))
                f.flush()
                os.fsync(f.fileno())
        atomic_replace(tmp_path, env_path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise
    if original_mode is not None:
        try:
            os.chmod(env_path, original_mode)
        except OSError:
            pass
    else:
        _secure_file(env_path)
