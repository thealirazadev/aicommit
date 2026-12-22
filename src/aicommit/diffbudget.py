"""Fit a staged diff into the request budget without losing the files that matter.

A diff is split into one section per file. Lockfiles and generated or minified
files (including any the repository marks `linguist-generated` in
`.gitattributes`) are reduced to a one-line note whenever the diff also touches
other files:
their hunks are long, say little about intent, and would otherwise crowd the real
change out of the budget. If what is left is still over `max_bytes`, every file
gets a fair share of the budget (small files whole, large files cut at a line
boundary) instead of the diff being cut once from the top, which dropped every
file that sorted after a large one.
"""

from __future__ import annotations

import fnmatch
import posixpath
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from aicommit.redact import diff_lines

_FILE_HEADER = "diff --git "

# Matched against the file's base name. Lockfiles are rewritten by tools, so their
# hunks describe resolver output rather than what the author meant to change.
LOW_SIGNAL_PATTERNS = (
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lock",
    "bun.lockb",
    "deno.lock",
    "composer.lock",
    "Gemfile.lock",
    "Cargo.lock",
    "poetry.lock",
    "uv.lock",
    "Pipfile.lock",
    "pdm.lock",
    "go.sum",
    "mix.lock",
    "pubspec.lock",
    "Podfile.lock",
    "Package.resolved",
    "packages.lock.json",
    "flake.lock",
    "gradle.lockfile",
    "*.min.js",
    "*.min.css",
    "*.map",
    "*_pb2.py",
    "*_pb2_grpc.py",
    "*.pb.go",
)

# Given the staged paths, return `path -> True` for files the repository marks as
# generated and `path -> False` for files it marks as not generated; a path that is
# absent is judged by the built-in rules. See `git.generated_attributes`.
GeneratedLookup = Callable[[Sequence[str]], Mapping[str, bool]]

# A line this long in a diff is almost always minified or machine-written output.
_MINIFIED_LINE_BYTES = 1000
# The summary lists at most this many files, so it cannot outgrow the budget itself.
_MAX_SUMMARY_FILES = 200


@dataclass(frozen=True)
class FileDiff:
    """One file's section of a unified diff, starting at its `diff --git` line."""

    path: str
    text: str
    added: int
    removed: int

    @property
    def header(self) -> str:
        """The lines before the first hunk: `diff --git`, mode, index, ---/+++."""
        head, marker, _ = self.text.partition("\n@@")
        return head + "\n" if marker else self.text


@dataclass(frozen=True)
class DiffPayload:
    """The text to send to the model and what was left out of it."""

    text: str
    collapsed: tuple[str, ...] = ()
    truncated: tuple[str, ...] = ()
    omitted: tuple[str, ...] = ()

    @property
    def over_budget(self) -> bool:
        """True if file contents were cut or dropped to fit the byte budget."""
        return bool(self.truncated or self.omitted)

    @property
    def reduced(self) -> bool:
        """True if the payload differs from the full staged diff."""
        return bool(self.collapsed) or self.over_budget

    def warning(self) -> str:
        """One line naming the files cut or dropped to fit the budget."""
        return (
            "Warning: Diff is large; sending a summary. Cut to fit: "
            f"{_names(self.truncated + self.omitted)}. "
            "Stage a smaller change for a more detailed message."
        )

    def note(self) -> str:
        """One line naming the lockfiles and generated files left out."""
        return (
            "Note: Not sending the contents of lockfiles or generated files: "
            f"{_names(self.collapsed)}."
        )


def _names(paths: tuple[str, ...], limit: int = 3) -> str:
    shown = ", ".join(paths[:limit])
    return f"{shown} and {len(paths) - limit} more" if len(paths) > limit else shown


def _unquote(path: str) -> str:
    if len(path) >= 2 and path[0] == path[-1] == '"':
        return path[1:-1]
    return path


def _path_from_section(lines: list[str]) -> str:
    """Return the post-image path of a file section (pre-image if deleted)."""
    old = new = None
    for line in lines[1:]:
        if line.startswith("@@"):
            break
        if line.startswith("+++ "):
            new = _unquote(line[4:])
        elif line.startswith("--- "):
            old = _unquote(line[4:])
        elif line.startswith("rename to "):
            new = "b/" + line[len("rename to ") :]
    for candidate in (new, old):
        if candidate and candidate != "/dev/null":
            return candidate[2:] if candidate[:2] in ("a/", "b/") else candidate
    # Binary, mode-only or pure-rename sections have no ---/+++ lines. The header is
    # `diff --git a/P b/P`; when both sides are the same path it splits in half.
    rest = lines[0][len(_FILE_HEADER) :]
    half = (len(rest) - 1) // 2
    left, right = rest[:half], rest[half + 1 :]
    if len(rest) % 2 == 1 and left[2:] == right[2:]:
        return _unquote(left)[2:]
    return rest


def split_diff(diff: str) -> list[FileDiff]:
    """Split a unified diff into per-file sections, in their original order.

    Text before the first `diff --git` line (there is none in `git diff` output)
    is kept as a section of its own so nothing is silently lost.
    """
    sections: list[list[str]] = []
    for line in diff_lines(diff):
        if line.startswith(_FILE_HEADER) or not sections:
            sections.append([])
        sections[-1].append(line)
    files = []
    for section in sections:
        bare = [line.rstrip("\r\n") for line in section]
        in_hunk = False
        added = removed = 0
        for line in bare:
            if line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line.startswith("+"):
                added += 1
            elif in_hunk and line.startswith("-"):
                removed += 1
        if bare[0].startswith(_FILE_HEADER):
            path = _path_from_section(bare)
        else:
            path = "(preamble)"
        files.append(FileDiff(path, "".join(section), added, removed))
    return files


def is_low_signal(file: FileDiff, generated: bool | None = None) -> bool:
    """True for lockfiles and generated or minified files.

    `generated` is the repository's own verdict (`linguist-generated` in
    `.gitattributes`); when given it wins over the name and line-length rules,
    so a project can collapse its own codegen output, or keep a file that only
    looks generated.
    """
    if generated is not None:
        return generated
    name = posixpath.basename(file.path)
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in LOW_SIGNAL_PATTERNS):
        return True
    return any(
        len(line.encode()) > _MINIFIED_LINE_BYTES for line in file.text.split("\n")
    )


def _collapsed_section(file: FileDiff) -> str:
    return (
        f"{file.header.splitlines()[0]}\n"
        f"[lockfile or generated file: {file.added} lines added, "
        f"{file.removed} removed; contents omitted]\n"
    )


def _cut_section(file: FileDiff, cap: int) -> str:
    """Return the file's section cut at a line boundary to at most `cap` bytes."""
    kept: list[str] = []
    used = 0
    lines = diff_lines(file.text)
    for line in lines:
        size = len(line.encode())
        if used + size > cap:
            break
        kept.append(line)
        used += size
    dropped = len(lines) - len(kept)
    return "".join(kept) + f"[... {dropped} more lines of this file not shown]\n"


def _fair_caps(sizes: dict[int, int], budget: int) -> dict[int, int]:
    """Split `budget` so small sections fit whole and large ones share the rest."""
    caps: dict[int, int] = {}
    remaining = budget
    pending = sorted(sizes, key=lambda index: sizes[index])
    while pending:
        share = remaining // len(pending)
        index = pending.pop(0)
        caps[index] = min(sizes[index], share)
        remaining -= caps[index]
    return caps


def _summary(files: list[FileDiff], notes: dict[int, str]) -> str:
    lines = [f"Staged changes ({len(files)} files; some contents are not shown):"]
    for index, file in enumerate(files[:_MAX_SUMMARY_FILES]):
        note = f"  [{notes[index]}]" if index in notes else ""
        lines.append(f"  {file.path} | +{file.added} -{file.removed}{note}")
    if len(files) > _MAX_SUMMARY_FILES:
        lines.append(f"  ... and {len(files) - _MAX_SUMMARY_FILES} more files")
    return "\n".join(lines) + "\n\n"


def fit_diff(
    diff: str, max_bytes: int, *, generated: GeneratedLookup | None = None
) -> DiffPayload:
    """Return the payload for `diff` under a budget of roughly `max_bytes`.

    A diff with nothing to collapse that already fits is returned unchanged.
    Otherwise the payload starts with a per-file summary (path, added and removed
    line counts, and what was left out), followed by the file sections in their
    original order. Each kept file keeps its header lines, so the model always
    sees which file a hunk belongs to.

    `generated`, when given, is asked once for the repository's verdict on every
    staged path (see `GeneratedLookup`).
    """
    files = split_diff(diff)
    marked = generated([file.path for file in files]) if generated else {}
    low_signal = {
        i for i, file in enumerate(files) if is_low_signal(file, marked.get(file.path))
    }
    if len(low_signal) == len(files):
        # Only lockfiles or generated files are staged (a dependency bump, say):
        # their contents are the whole change, so treat them like any other file.
        low_signal = set()
    if not low_signal and len(diff.encode()) <= max_bytes:
        return DiffPayload(diff)

    sections = {
        i: _collapsed_section(file) if i in low_signal else file.text
        for i, file in enumerate(files)
    }
    notes = {i: "lockfile or generated, contents omitted" for i in low_signal}
    if sum(len(text.encode()) for text in sections.values()) <= max_bytes:
        body = "".join(sections[i] for i in range(len(files)))
        collapsed = tuple(files[i].path for i in sorted(low_signal))
        return DiffPayload(_summary(files, notes) + body, collapsed=collapsed)

    # Over budget: the summary is paid for first, then the file sections share
    # what is left. Collapsed notes are tiny and always kept.
    summary_estimate = _summary(files, {i: "truncated to fit" for i in sections})
    fixed = sum(len(sections[i].encode()) for i in low_signal)
    budget = max(0, max_bytes - len(summary_estimate.encode()) - fixed)
    sizes = {i: len(sections[i].encode()) for i in sections if i not in low_signal}
    caps = _fair_caps(sizes, budget)
    truncated: list[int] = []
    omitted: list[int] = []
    for i, cap in caps.items():
        if cap >= sizes[i]:
            continue
        if cap < len(files[i].header.encode()):
            sections[i] = ""
            omitted.append(i)
            notes[i] = "omitted to fit the size limit"
        else:
            sections[i] = _cut_section(files[i], cap)
            truncated.append(i)
            notes[i] = "truncated to fit the size limit"
    body = "".join(sections[i] for i in range(len(files)))
    return DiffPayload(
        _summary(files, notes) + body,
        collapsed=tuple(files[i].path for i in sorted(low_signal)),
        truncated=tuple(files[i].path for i in sorted(truncated)),
        omitted=tuple(files[i].path for i in sorted(omitted)),
    )
