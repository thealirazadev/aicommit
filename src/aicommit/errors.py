"""Typed exception hierarchy carrying a user-facing message and exit code."""

from __future__ import annotations


class AicommitError(Exception):
    """Base error for all handled failures; caught once at the top level."""

    def __init__(self, message: str, exit_code: int, detail: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.exit_code = exit_code
        self.detail = detail


class NotAGitRepoError(AicommitError):
    """Raised when the current directory is not inside a git work tree."""

    def __init__(self) -> None:
        super().__init__(
            "Not a git repository. Run aicommit from inside a git repo.",
            exit_code=4,
        )


class NoStagedChangesError(AicommitError):
    """Raised when `git diff --cached` has no output."""

    def __init__(self) -> None:
        super().__init__(
            "No staged changes. Stage files with 'git add' first.",
            exit_code=3,
        )


class AuthError(AicommitError):
    """Raised when the Anthropic API key is missing or invalid."""

    def __init__(self, detail: str | None = None) -> None:
        super().__init__(
            "Anthropic API key missing or invalid. Set ANTHROPIC_API_KEY.",
            exit_code=5,
            detail=detail,
        )


class ApiError(AicommitError):
    """Raised for network, rate-limit, or server errors from the Anthropic API."""

    def __init__(self, message: str, detail: str | None = None) -> None:
        super().__init__(message, exit_code=6, detail=detail)


# A failing hook (a linter, a test run) can print a lot; its verdict is at the end.
MAX_GIT_OUTPUT_LINES = 30


class GitCommitError(AicommitError):
    """Raised when `git commit` exits non-zero.

    Carries git's output, which includes everything a failing hook printed:
    the first line alone is often a hook's banner rather than the reason.
    """

    def __init__(self, git_output: str) -> None:
        lines = git_output.strip().splitlines() or ["unknown error"]
        if len(lines) == 1:
            super().__init__(f"git commit failed: {lines[0]}", exit_code=7)
            return
        shown = lines[-MAX_GIT_OUTPUT_LINES:]
        hidden = len(lines) - len(shown)
        head = [f"[{hidden} earlier lines not shown]"] if hidden else []
        super().__init__("git commit failed:\n" + "\n".join(head + shown), exit_code=7)


class GitError(AicommitError):
    """Raised when a git command that reads the repository exits non-zero."""

    def __init__(self, command: str, git_stderr: str) -> None:
        lines = git_stderr.strip().splitlines()
        reason = lines[0] if lines else "unknown error"
        super().__init__(f"{command} failed: {reason}", exit_code=1)


class SecretsStagedError(AicommitError):
    """Raised when `--yes` would commit added lines that look like secrets."""

    def __init__(self, count: int, described: str) -> None:
        noun = "secret" if count == 1 else "secrets"
        super().__init__(
            f"Refusing to commit with --yes: {count} likely {noun} in added "
            f"lines: {described}. Unstage or remove them, or pass "
            "--allow-secrets if they are safe to commit.",
            exit_code=9,
        )


class EmptyMessageError(AicommitError):
    """Raised when an edited commit message is blank after editing."""

    def __init__(self) -> None:
        super().__init__(
            "Commit message is empty; nothing committed.",
            exit_code=1,
        )


class ConfigError(AicommitError):
    """Raised when an optional config file exists but fails to parse."""

    def __init__(self, path: str, detail: str | None = None) -> None:
        super().__init__(
            f"Invalid config file at {path}. Fix or remove it.",
            exit_code=1,
            detail=detail,
        )


class NoSavedMessageError(AicommitError):
    """Raised when `--reuse` finds no message saved by a failed commit."""

    def __init__(self) -> None:
        super().__init__(
            "No saved commit message to reuse. A message is saved only when "
            "'git commit' fails; run aicommit without --reuse to draft one.",
            exit_code=1,
        )


class OperationInProgressError(AicommitError):
    """Raised when a rebase, am, merge, cherry-pick or revert is in progress."""

    def __init__(self, operation: str) -> None:
        super().__init__(
            f"A {operation} is in progress. Finish it with "
            f"'git {operation} --continue' to keep git's message, "
            f"or cancel it with 'git {operation} --abort'. "
            "To commit new work anyway (at a rebase 'edit' stop, say), "
            "pass --allow-in-progress.",
            exit_code=8,
        )
