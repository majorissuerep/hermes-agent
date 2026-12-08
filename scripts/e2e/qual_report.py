"""The qualification report: for every origin and platform, which of session, memory, skill and
credential were found, and whether the candidate may be released.

A platform that was not tried reads "not verified" in every cell, never passing. The candidate is
releasable only when every supported origin was tried and every row and check on every platform the
run claims (the ones it tried) passed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

FINDINGS = ("session", "memory", "skill", "credential")
SUPPORTED_ORIGINS = ("latest-release", "merged-release", "old-fork")
NOT_VERIFIED = "not verified"
_MARK = {True: "found", False: "MISSING", None: NOT_VERIFIED}


@dataclass
class Origin:
    """A supported origin, its home's known contents (``KnownContents.to_json()``), or why it has none."""

    name: str
    label: str
    known: dict = field(default_factory=dict)
    error: str | None = None


@dataclass
class Report:
    candidate: dict
    origins: list[Origin]
    platforms: dict[str, dict[str, object]] = field(default_factory=dict)
    rows: list[dict] = field(default_factory=list)
    checks: list[dict] = field(default_factory=list)

    def add_row(self, origin: Origin, platform: str, found: dict | None, error: str | None = None) -> None:
        """One origin on one platform. *found* is ``None`` when the platform was not tried."""
        if found is None and error is None:
            self.rows.append({"origin": origin.name, "origin_label": origin.label, "platform": platform,
                              "status": NOT_VERIFIED, **dict.fromkeys(FINDINGS, NOT_VERIFIED)})
            return
        found = found or {}
        cells = {name: bool(found.get(name)) for name in FINDINGS}
        known = origin.known
        missing = {name: known.get(name, name) for name, ok in cells.items() if not ok}
        self.rows.append({"origin": origin.name, "origin_label": origin.label, "platform": platform,
                          "status": "passed" if not missing and not error else "failed", **cells,
                          "missing": missing, "error": error, "detail": found.get("detail")})

    def add_check(self, check: str, platform: str, result: dict | None, *, reason: str = "") -> None:
        """A check beside the origin rows (fresh install, return to the default package, old-fork update).
        *result* ``None`` means it did not run: it reads "not run" and is never counted as passing."""
        if result is None:
            self.checks.append({"check": check, "platform": platform, "status": "not run", "reason": reason})
            return
        passed = all(bool(result.get(key)) for key in result if key not in ("detail", "version"))
        self.checks.append({"check": check, "platform": platform, "status": "passed" if passed else "failed",
                            "result": result})

    def claimed(self) -> list[str]:
        return [name for name, platform in self.platforms.items() if platform["status"] != NOT_VERIFIED]

    def held_back_by(self) -> list[str]:
        reasons = [f"origin {o.name} was not qualified" for o in self.origins_missing()]
        reasons += [f"origin {o.label}: its home could not be made: {o.error}" for o in self.origins if o.error]
        if not self.claimed():
            reasons.append("no platform was qualified")
        for name in self.claimed():
            if self.platforms[name].get("error"):
                reasons.append(f"{name}: {self.platforms[name]['error']}")
        for row in self.rows:
            if row["status"] == "failed":
                lost = ", ".join(f'{kind} "{value}"' for kind, value in row["missing"].items())
                reasons.append(f"{row['platform']} · {row['origin_label']}: not found: {lost}"
                               + (f" ({row['error']})" if row.get("error") else ""))
        reasons += [f"{c['platform']} · {c['check']} failed" for c in self.checks if c["status"] == "failed"]
        return reasons

    def origins_missing(self) -> list[Origin]:
        tried = {o.name for o in self.origins}
        return [Origin(name, name) for name in SUPPORTED_ORIGINS if name not in tried]

    def to_json(self) -> dict:
        held = self.held_back_by()
        not_verified = [name for name, p in self.platforms.items() if p["status"] == NOT_VERIFIED]
        not_verified += [f"{c['platform']} · {c['check']}" for c in self.checks if c["status"] == "not run"]
        return {"schema": 1, "candidate": self.candidate, "releasable": not held, "held_back_by": held,
                "claimed_platforms": self.claimed(), "not_verified": not_verified,
                "origins": [{"name": o.name, "label": o.label, "known": o.known, "error": o.error} for o in self.origins],
                "platforms": self.platforms, "rows": self.rows, "checks": self.checks}

    def write(self, directory: Path) -> tuple[Path, Path]:
        directory.mkdir(parents=True, exist_ok=True)
        data = self.to_json()
        json_path, md_path = directory / "qualification.json", directory / "qualification.md"
        json_path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        md_path.write_text(markdown(data), encoding="utf-8")
        return json_path, md_path


def _cell(value: object) -> str:
    return _MARK.get(value, str(value)) if isinstance(value, bool) or value is None else str(value)


def markdown(data: dict) -> str:
    candidate = data["candidate"]
    verdict = "**releasable**" if data["releasable"] else "**held back**"
    lines = [f"# Release qualification of {candidate.get('release_tag', '')} ({candidate['commit'][:12]})", "",
             f"Verdict: {verdict}", ""]
    if data["held_back_by"]:
        lines += ["Held back by:", "", *[f"- {reason}" for reason in data["held_back_by"]], ""]
    lines += ["## Homes from every origin", "", "| Platform | Origin | Session | Memory | Skill | Credential | Result |",
              "| --- | --- | --- | --- | --- | --- | --- |"]
    for row in data["rows"]:
        cells = " | ".join(_cell(row[name]) for name in FINDINGS)
        lines.append(f"| {row['platform']} | {row['origin_label']} | {cells} | {row['status']} |")
    lines += ["", "## Other checks", "", "| Platform | Check | Result |", "| --- | --- | --- |"]
    for check in data["checks"]:
        note = f" ({check['reason']})" if check.get("reason") else ""
        lines.append(f"| {check['platform']} | {check['check']} | {check['status']}{note} |")
    lines += ["", "## Platforms", "", "| Platform | Status | Machine |", "| --- | --- | --- |"]
    for name, platform in data["platforms"].items():
        machine = platform.get("machine") or {}
        what = f"{machine.get('os', '')} `{machine.get('image', '')}`" if machine else platform.get("reason", "")
        lines.append(f"| {name} | {platform['status']} | {what} |")
    return "\n".join(lines) + "\n"
