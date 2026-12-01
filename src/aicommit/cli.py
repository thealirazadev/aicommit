"""Click command, flags, top-level orchestration and exit codes."""

from __future__ import annotations

import contextlib
import os
import time

import click
from rich.console import Console
from rich.text import Text

from aicommit import __version__, git
from aicommit.config import ENV_FILENAME, load_config, load_env_file
from aicommit.errors import AicommitError, SecretsStagedError
from aicommit.logging import configure_logging, log_event
from aicommit.message import edit_message, present_message, prompt_choice
from aicommit.model import draft_message
from aicommit.redact import describe_findings, redact_secrets

_console = Console(stderr=True)
_stdout = Console()


def _drafting_status(text: str, *, quiet: bool):
    """Return a spinner context manager, or a no-op one off a TTY / quiet.

    Also suppressed under `no_color`, since the spinner's cursor-control
    codes are themselves escape sequences and `no_color` promises none.
    """
    if quiet or _stdout.no_color or not _stdout.is_terminal:
        return contextlib.nullcontext()
    return _stdout.status(text)


def _draft_and_log(logger, diff: str, config, *, quiet: bool, event: str, text: str):
    """Draft a message under the spinner, logging timing and size."""
    started = time.perf_counter()
    with _drafting_status(text, quiet=quiet):
        message = draft_message(diff, config)
    duration_ms = round((time.perf_counter() - started) * 1000)
    log_event(
        logger,
        event,
        model=config.model,
        diff_bytes=len(diff.encode()),
        duration_ms=duration_ms,
    )
    return message


@click.command()
@click.option(
    "--model",
    "-m",
    "model",
    default=None,
    help="Override the model id for this run.",
)
@click.option(
    "--dry-run",
    "-n",
    "dry_run",
    is_flag=True,
    default=False,
    help="Print the drafted message and exit without committing.",
)
@click.option(
    "--yes",
    "-y",
    "yes_",
    is_flag=True,
    default=False,
    help="Accept the first draft and commit without prompting.",
)
@click.option(
    "--edit",
    "-e",
    "edit_",
    is_flag=True,
    default=False,
    help="Open the drafted message in $EDITOR before the accept step.",
)
@click.option(
    "--type",
    "-t",
    "commit_type",
    default=None,
    help="Force the Conventional Commit type (e.g. feat, fix).",
)
@click.option(
    "--scope",
    "-s",
    "scope",
    default=None,
    help="Force the commit scope; appears as type(scope): ...",
)
@click.option(
    "--quiet",
    "-q",
    "quiet",
    is_flag=True,
    default=False,
    help="Suppress non-essential output (spinner, hints).",
)
@click.option(
    "--verbose",
    "-v",
    "verbose",
    is_flag=True,
    default=False,
    help="Emit structured debug logs on stderr.",
)
@click.option(
    "--no-color",
    "no_color",
    is_flag=True,
    default=False,
    help="Disable ANSI color. Also disabled when NO_COLOR is set.",
)
@click.option(
    "--allow-secrets",
    "allow_secrets",
    is_flag=True,
    default=False,
    help="Let --yes commit even when added lines look like secrets.",
)
@click.option(
    "--no-redact",
    "no_redact",
    is_flag=True,
    default=False,
    help="Send the diff without masking likely secrets.",
)
@click.version_option(
    version=__version__, prog_name="aicommit", message="%(prog)s %(version)s"
)
def main(
    model: str | None,
    dry_run: bool,
    yes_: bool,
    edit_: bool,
    commit_type: str | None,
    scope: str | None,
    quiet: bool,
    verbose: bool,
    no_color: bool,
    allow_secrets: bool,
    no_redact: bool,
) -> None:
    """Draft a Conventional Commit message from the staged git diff."""
    if dry_run and yes_:
        raise click.UsageError("--dry-run and --yes cannot be used together.")
    resolved_no_color = no_color or bool(os.environ.get("NO_COLOR"))
    _console.no_color = resolved_no_color
    _stdout.no_color = resolved_no_color
    logger = configure_logging(quiet=quiet, verbose=verbose)

    def _exit(code: int) -> None:
        log_event(logger, "exit", exit_code=code)
        raise SystemExit(code)

    try:
        root = git.repo_root()
        if root is not None:
            load_env_file(root / ENV_FILENAME)
        config = load_config(model=model, commit_type=commit_type, scope=scope)
        diff = git.require_staged_diff()
        # Scan the whole staged diff, before any size budget cuts it, so a
        # secret past the cut is still found and still blocks --yes.
        redacted = redact_secrets(diff)
        if yes_ and redacted.added and not allow_secrets:
            log_event(logger, "secrets_blocked", count=len(redacted.added))
            raise SecretsStagedError(
                len(redacted.added), describe_findings(redacted.added)
            )
        if not no_redact:
            # Masked once here, so the first draft and every regeneration
            # send the same masked text.
            diff = redacted.text
        if redacted.findings:
            log_event(
                logger,
                "secrets_found",
                count=len(redacted.findings),
                masked=not no_redact,
            )
            _console.print(
                redacted.warning(masked=not no_redact), style="yellow", markup=False
            )
        diff, was_summarized = git.build_diff_payload(diff, config.max_diff_bytes)
        if was_summarized:
            _console.print(
                "Warning: Diff is large; sending a summary. "
                "Use a smaller staged change for detail.",
                style="yellow",
            )
        message = _draft_and_log(
            logger,
            diff,
            config,
            quiet=quiet,
            event="draft",
            text="Drafting commit message...",
        )
        if dry_run:
            # Text, not str: rich would read "[x]" in a message as a markup tag.
            _stdout.print(Text(message))
            _exit(0)
        if edit_:
            message = edit_message(message)
        if yes_:
            sha = git.create_commit(message)
            _stdout.print(f"Committed {sha}", style="green")
            _exit(0)
        present_message(_stdout, message)
        while True:
            choice = prompt_choice(_stdout)
            log_event(logger, "choice", value=choice)
            if choice == "q":
                _console.print("Aborted.", style="red")
                _exit(130)
            if choice == "e":
                message = edit_message(message)
                present_message(_stdout, message)
                continue
            if choice == "r":
                message = _draft_and_log(
                    logger,
                    diff,
                    config,
                    quiet=quiet,
                    event="regenerate",
                    text="Regenerating...",
                )
                present_message(_stdout, message)
                continue
            break
        sha = git.create_commit(message)
        _stdout.print(f"Committed {sha}", style="green")
    except AicommitError as error:
        _console.print(f"Error: {error.message}", style="red")
        _exit(error.exit_code)
    except KeyboardInterrupt:
        _console.print("Aborted.", style="red")
        _exit(130)
    except Exception:
        logger.debug("event=unexpected_error", exc_info=True)
        _console.print(
            "Error: Unexpected error. Re-run with --verbose for details.",
            style="red",
        )
        _exit(1)
    _exit(0)
