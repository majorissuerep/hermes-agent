"""``cron/usage_audit.jsonl``: one line per job fire (tokens, outcome, error text).

The error text can quote what the job was asked or answered, so an encrypted home keeps each
line as a sealed record (``hermes_security.frames``) instead of plain JSON lines.
"""

from __future__ import annotations

import json
from pathlib import Path


def append_usage_audit(path: Path, record: dict) -> None:
    """Append *record* as one JSON line (raises ``VaultLockedError`` in a home this process cannot unlock)."""
    from hermes_security.io import open_record_stream

    line = json.dumps(record, ensure_ascii=False) + "\n"
    stream = open_record_stream(path, purpose="log")
    if stream is None:
        with open(path, "a", encoding="utf-8") as plain:
            plain.write(line)
        return
    with stream:
        stream.write(line)
