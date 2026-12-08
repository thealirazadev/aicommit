"""Detect a rebase, am, merge, cherry-pick or revert that is in progress.

While one of these is in progress, git has already written the commit message
it wants (`Merge branch 'x'`, the picked or replayed commit's message,
`Revert "..."`) and `git diff --cached` shows everything the operation brings
in, not a change the user wrote. A drafted Conventional Commit message would
replace git's message and describe the whole incoming change as new work, so
aicommit stops instead and says how to finish the operation.

A rebase stopped at an `edit` step is a case where committing new work is
intended (splitting a commit, say); `--allow-in-progress` skips this check.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from aicommit.errors import OperationInProgressError

# Paths under the git dir, asked for in one `git rev-parse` call.
# `rebase-merge/` is a rebase with the merge backend (the default, and every
# interactive rebase). `rebase-apply/` is shared by `git am` and a rebase with
# the apply backend; git marks the am case with a `rebase-apply/applying` file.
_PATHS = (
    "rebase-merge",
    "rebase-apply",
    "rebase-apply/applying",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
)


def operation_in_progress() -> str | None:
    """Return "rebase", "am", "merge", "cherry-pick" or "revert" if one is
    in progress, else None.

    A rebase or am is reported first: a conflicted step inside one may also
    leave a merge or cherry-pick marker, and the rebase or am is what the user
    has to continue or abort. Uses `git rev-parse --git-path`, so linked
    worktrees and a relocated `GIT_DIR` resolve to the right files. Returns
    None outside a repository.
    """
    args = ["git", "rev-parse"]
    for name in _PATHS:
        args += ["--git-path", name]
    # Bytes, decoded with fsdecode: the git dir may not be valid UTF-8.
    result = subprocess.run(args, capture_output=True)
    if result.returncode != 0:
        return None
    lines = [os.fsdecode(line) for line in result.stdout.splitlines()]
    if len(lines) != len(_PATHS):
        return None
    found = dict(zip(_PATHS, (Path(line) for line in lines), strict=True))
    if found["rebase-merge"].is_dir():
        return "rebase"
    if found["rebase-apply"].is_dir():
        return "am" if found["rebase-apply/applying"].exists() else "rebase"
    for marker, operation in (
        ("MERGE_HEAD", "merge"),
        ("CHERRY_PICK_HEAD", "cherry-pick"),
        ("REVERT_HEAD", "revert"),
    ):
        if found[marker].is_file():
            return operation
    return None


def require_no_operation_in_progress() -> None:
    """Raise `OperationInProgressError` (exit 8) if a rebase, am, merge,
    cherry-pick or revert is in progress."""
    operation = operation_in_progress()
    if operation is not None:
        raise OperationInProgressError(operation)
