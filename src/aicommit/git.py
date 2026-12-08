"""Subprocess wrappers around the git executable."""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from aicommit.diffbudget import fit_diff
from aicommit.errors import (
    GitCommitError,
    GitError,
    NoSavedMessageError,
    NoStagedChangesError,
    NotAGitRepoError,
)


def _run_git(
    args: list[str], *, errors: str = "replace"
) -> subprocess.CompletedProcess[str]:
    """Run a git subcommand with an explicit argument list and capture output.

    Output is decoded as UTF-8 whatever the locale says. Git prints file contents
    byte for byte, so a staged file in another encoding (a Latin-1 source file, say)
    is not valid UTF-8; by default such bytes become U+FFFD instead of raising
    `UnicodeDecodeError` halfway through a run.
    """
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        encoding="utf-8",
        errors=errors,
    )


def is_inside_git_repo() -> bool:
    """Return True if the current directory is inside a git working tree."""
    result = _run_git(["rev-parse", "--is-inside-work-tree"])
    return result.returncode == 0 and result.stdout.strip() == "true"


def repo_root() -> Path | None:
    """Return the top-level directory of the current work tree, or None."""
    # surrogateescape round-trips a path that is not valid UTF-8 back to its bytes.
    result = _run_git(["rev-parse", "--show-toplevel"], errors="surrogateescape")
    top = result.stdout.strip()
    if result.returncode != 0 or not top:
        return None
    return Path(top)


# Plain diff text regardless of the user's git config: `color.ui = always` would put
# ANSI codes in the prompt, and `diff.external` would run another program instead.
# `diff.relative = true` would show only the current subdirectory (or nothing at all)
# while `git commit` still commits every staged file, and `diff.mnemonicPrefix` or
# `diff.noprefix` would change the a/ and b/ path prefixes the diff budget reads.
_PLAIN_DIFF_FLAGS = [
    "--no-color",
    "--no-ext-diff",
    "--no-relative",
    "--src-prefix=a/",
    "--dst-prefix=b/",
]
# With the default `core.quotePath`, a path such as `café.txt` is printed as
# `"caf\303\251.txt"`, and the model would see (and repeat) the octal escapes.
_LITERAL_PATHS = ["-c", "core.quotePath=false"]


def _read_diff(*extra: str) -> str:
    """Run `git diff --cached`; a failure raises `GitError` with git's reason.

    A failed run prints nothing on stdout, which would otherwise read as an
    empty index ("No staged changes") when the index is corrupt or the git is
    too old for one of `_PLAIN_DIFF_FLAGS`.
    """
    result = _run_git([*_LITERAL_PATHS, "diff", "--cached", *extra, *_PLAIN_DIFF_FLAGS])
    if result.returncode != 0:
        raise GitError("git diff", result.stderr)
    return result.stdout


def read_staged_diff() -> str:
    """Return the staged diff produced by `git diff --cached`."""
    return _read_diff()


def read_staged_diffstat() -> str:
    """Return the diffstat summary produced by `git diff --cached --stat`."""
    return _read_diff("--stat")


def build_diff_payload(diff: str, max_diff_bytes: int) -> tuple[str, bool]:
    """Return the text to send to the model, and whether it was reduced.

    A thin wrapper over `diffbudget.fit_diff`, which collapses lockfiles and
    generated files and shares `max_diff_bytes` fairly between the other files.
    Use `fit_diff` directly to learn which files were left out.
    """
    payload = fit_diff(diff, max_diff_bytes)
    return payload.text, payload.reduced


def require_staged_diff() -> str:
    """Return the staged diff, raising if not in a repo or nothing is staged."""
    if not is_inside_git_repo():
        raise NotAGitRepoError()
    diff = read_staged_diff()
    if not diff.strip():
        raise NoStagedChangesError()
    return diff


def create_commit(message: str) -> str:
    """Create a commit via `git commit -F <tmpfile>`; return the short SHA."""
    fd, tmp_path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
            tmp_file.write(message)
        result = _run_git(["commit", "-F", tmp_path])
        if result.returncode != 0:
            # Git sends a hook's output to stderr; its own "nothing to commit" goes
            # to stdout.
            raise GitCommitError(result.stderr.strip() or result.stdout)
    finally:
        os.unlink(tmp_path)
    return _run_git(["rev-parse", "--short", "HEAD"]).stdout.strip()


# Under the git dir, so it is never staged or committed, and each linked
# worktree keeps its own.
SAVED_MESSAGE_NAME = "AICOMMIT_MSG"


def saved_message_path() -> Path | None:
    """Return the absolute path of the saved message file, or None outside a repo.

    Uses `git rev-parse --git-path`, so a linked worktree or a relocated
    `GIT_DIR` gets its own file.
    """
    result = _run_git(
        ["rev-parse", "--git-path", SAVED_MESSAGE_NAME], errors="surrogateescape"
    )
    path = result.stdout.strip()
    if result.returncode != 0 or not path:
        return None
    return (Path.cwd() / path).resolve()


def save_message(message: str) -> Path | None:
    """Write `message` to the saved message file; return its path.

    Returns None when there is nowhere to write it (outside a repository, or
    the git dir is not writable): saving is a convenience and must never hide
    the error that made it necessary.
    """
    path = saved_message_path()
    if path is None:
        return None
    try:
        path.write_text(message.rstrip("\n") + "\n", encoding="utf-8")
    except OSError:
        return None
    return path


def load_saved_message() -> str:
    """Return the saved message; raise `NoSavedMessageError` if there is none."""
    path = saved_message_path()
    try:
        text = path.read_text(encoding="utf-8") if path is not None else ""
    except (OSError, UnicodeDecodeError):
        text = ""
    if not text.strip():
        raise NoSavedMessageError()
    return text.strip()


def clear_saved_message() -> None:
    """Remove the saved message file, if there is one."""
    path = saved_message_path()
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


# `git check-attr` values that mark a path as generated, or as explicitly not.
_ATTR_TRUE = ("set", "true")
_ATTR_FALSE = ("unset", "false")


def generated_attributes(
    paths: Sequence[str], root: Path | None = None
) -> dict[str, bool]:
    """Return each path's `linguist-generated` attribute, where one is set.

    `linguist-generated` (or `=true`) maps to True and `-linguist-generated`
    (or `=false`) to False; paths that leave it unspecified are left out.
    Attributes come from the index (`--cached`), so a `.gitattributes` change
    staged with this commit already counts. Paths are relative to the
    repository root, as in diff headers, so git runs from `root`. A git failure
    returns an empty mapping: the built-in rules then decide on their own.
    """
    if not paths:
        return {}
    result = subprocess.run(
        ["git", "check-attr", "--cached", "-z", "--stdin", "linguist-generated"],
        input="".join(f"{path}\0" for path in paths),
        capture_output=True,
        encoding="utf-8",
        errors="surrogateescape",
        cwd=root,
    )
    if result.returncode != 0:
        return {}
    # -z output is `path NUL attribute NUL value NUL` per path; the final NUL
    # leaves one empty field over, which the shorter value slice drops.
    fields = result.stdout.split("\0")
    marked: dict[str, bool] = {}
    for path, value in zip(fields[0::3], fields[2::3], strict=False):
        if value.lower() in _ATTR_TRUE:
            marked[path] = True
        elif value.lower() in _ATTR_FALSE:
            marked[path] = False
    return marked
