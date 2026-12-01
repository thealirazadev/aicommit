"""Detect a merge, cherry-pick or revert that is waiting for its commit.

While one of these is in progress, git has already written the commit message
it wants (`Merge branch 'x'`, the picked commit's message, `Revert "..."`) and
`git diff --cached` shows everything the operation brings in, not a change the
user wrote. A drafted Conventional Commit message would replace git's message
and describe the whole incoming branch as new work, so aicommit stops instead
and says how to finish the operation.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from aicommit.errors import OperationInProgressError

# Marker file under the git dir -> operation name, in the order git checks them.
_MARKERS = (
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry-pick"),
    ("REVERT_HEAD", "revert"),
)


def operation_in_progress() -> str | None:
    """Return "merge", "cherry-pick" or "revert" if one awaits its commit.

    Uses `git rev-parse --git-path`, so linked worktrees and a relocated
    `GIT_DIR` resolve to the right files. Returns None outside a repository.
    """
    args = ["git", "rev-parse"]
    for marker, _ in _MARKERS:
        args += ["--git-path", marker]
    # Bytes, decoded with fsdecode: the git dir may not be valid UTF-8.
    result = subprocess.run(args, capture_output=True)
    if result.returncode != 0:
        return None
    paths = [os.fsdecode(line) for line in result.stdout.splitlines()]
    for path, (_, operation) in zip(paths, _MARKERS, strict=False):
        if Path(path).is_file():
            return operation
    return None


def require_no_operation_in_progress() -> None:
    """Raise `OperationInProgressError` (exit 8) if a merge, cherry-pick or
    revert is waiting for its commit."""
    operation = operation_in_progress()
    if operation is not None:
        raise OperationInProgressError(operation)
