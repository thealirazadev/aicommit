"""Conventional Commit subject parsing, validation and normalization.

The prompt asks the model for a well-formed Conventional Commit, but a prompt is a
request, not a guarantee. Everything here is deterministic post-processing of the
drafted text, so a constraint the user gave with `--type` or `--scope` always holds
in the message that is committed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A commit type is a single lower-case word, optionally hyphenated (`feat`, `fix`,
# `build-deps`). Teams that use their own types can pass them with `--type`.
_TYPE_RE = re.compile(r"[a-z][a-z0-9-]*")
# A scope may not contain the characters that delimit it in the subject, nor a line
# break, which would split the subject in two.
_SCOPE_RE = re.compile(r"[^()\s:]([^()\r\n:]*[^()\s:])?")
_HEADER_RE = re.compile(
    r"^(?P<type>[A-Za-z][A-Za-z0-9-]*)"
    r"(?:\((?P<scope>[^()\r\n]*)\))?"
    r"(?P<breaking>!)?"
    r":[ \t]*(?P<summary>.*)$"
)


@dataclass(frozen=True)
class Subject:
    """The parts of a Conventional Commit subject line."""

    type: str
    scope: str | None
    breaking: bool
    summary: str

    def render(self) -> str:
        scope = f"({self.scope})" if self.scope else ""
        bang = "!" if self.breaking else ""
        return f"{self.type}{scope}{bang}: {self.summary}"


def is_valid_type(value: str) -> bool:
    """Return True if `value` can be used as a commit type."""
    return _TYPE_RE.fullmatch(value) is not None


def is_valid_scope(value: str) -> bool:
    """Return True if `value` can be used as a commit scope."""
    return _SCOPE_RE.fullmatch(value) is not None


def parse_subject(line: str) -> Subject | None:
    """Parse a `type(scope)!: summary` line, or return None if it is not one.

    The type is matched case-insensitively and returned in lower case; a line
    with an empty summary is not a valid subject.
    """
    match = _HEADER_RE.match(line.strip())
    if match is None or not match.group("summary").strip():
        return None
    scope = (match.group("scope") or "").strip()
    return Subject(
        type=match.group("type").lower(),
        scope=scope or None,
        breaking=match.group("breaking") is not None,
        summary=match.group("summary").strip(),
    )


def _split(message: str) -> tuple[str, list[str]]:
    """Return the subject line and the remaining lines of `message`."""
    lines = message.splitlines()
    return (lines[0] if lines else ""), lines[1:]


def normalize_message(
    message: str, *, commit_type: str | None = None, scope: str | None = None
) -> str:
    """Return `message` with a well-formed subject that honours the constraints.

    - With `commit_type` and/or `scope`, the subject header is rewritten so it
      uses exactly those values, keeping the model's summary and any `!`
      breaking-change marker. A subject that is not Conventional at all becomes
      the summary of a new header when a type is known.
    - A trailing period on the subject is removed.
    - The body is separated from the subject by exactly one blank line; without
      it, git would treat the first body line as part of the subject.
    """
    subject_line, rest = _split(message.strip())
    parsed = parse_subject(subject_line)
    if parsed is not None:
        parsed = Subject(
            type=commit_type or parsed.type,
            scope=scope or parsed.scope,
            breaking=parsed.breaking,
            summary=parsed.summary,
        )
    elif commit_type:
        parsed = Subject(
            type=commit_type, scope=scope, breaking=False, summary=subject_line.strip()
        )
    if parsed is not None:
        subject_line = parsed.render()
    subject_line = subject_line.rstrip()
    if subject_line.endswith(".") and not subject_line.endswith(".."):
        subject_line = subject_line[:-1].rstrip()

    while rest and not rest[0].strip():
        rest = rest[1:]
    if not rest:
        return subject_line
    return subject_line + "\n\n" + "\n".join(rest)
