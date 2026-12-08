"""Click command, flags, top-level orchestration and exit codes."""

from __future__ import annotations

import contextlib
import os
import shlex
import time
from collections.abc import Sequence

import click
from rich.console import Console
from rich.text import Text

from aicommit import __version__, diffbudget, git
from aicommit.config import ENV_FILENAME, load_config, load_env_file
from aicommit.conventional import is_valid_scope, is_valid_type
from aicommit.errors import AicommitError, GitCommitError
from aicommit.gitstate import require_no_operation_in_progress
from aicommit.logging import configure_logging, log_event
from aicommit.message import (
    REGENERATE_TIP,
    edit_message,
    present_message,
    prompt_action,
)
from aicommit.model import draft_message
from aicommit.redact import redact_secrets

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


def _draft_and_log(
    logger,
    diff: str,
    config,
    *,
    quiet: bool,
    event: str,
    text: str,
    previous_drafts: Sequence[str] = (),
    guidance: Sequence[str] = (),
):
    """Draft a message under the spinner, logging timing and size.

    Only counts of earlier drafts and guidance notes are logged, never their text.
    """
    # A first draft is a plain request; only a regenerate carries history. The
    # lists are snapshotted because the caller keeps appending to them.
    history = {}
    if previous_drafts or guidance:
        history = {
            "previous_drafts": tuple(previous_drafts),
            "guidance": tuple(guidance),
        }
    started = time.perf_counter()
    with _drafting_status(text, quiet=quiet):
        message = draft_message(diff, config, **history)
    duration_ms = round((time.perf_counter() - started) * 1000)
    log_event(
        logger,
        event,
        model=config.model,
        diff_bytes=len(diff.encode()),
        duration_ms=duration_ms,
        previous_drafts=len(previous_drafts),
        guidance_notes=len(guidance),
    )
    return message


def _commit(message: str) -> str:
    """Create the commit; if git refuses, keep the message for `--reuse`.

    A failing hook (a linter, a test run) is the usual cause, and the user
    should not lose a message they reviewed or edited because of it. A
    successful commit removes any saved message, so a later `--reuse` cannot
    commit a stale one.
    """
    try:
        sha = git.create_commit(message)
    except GitCommitError as error:
        path = git.save_message(message)
        if path is not None:
            error.message += (
                f"\nYour message was saved to {path}. Fix the problem, then run "
                f"'aicommit --reuse' (or 'git commit -F {shlex.quote(str(path))}')."
            )
        raise
    git.clear_saved_message()
    return sha


def _check_type(_ctx, _param, value: str | None) -> str | None:
    if value is not None and not is_valid_type(value):
        raise click.BadParameter("must be a lower-case word such as feat or fix.")
    return value


def _check_scope(_ctx, _param, value: str | None) -> str | None:
    if value is not None and not is_valid_scope(value):
        raise click.BadParameter("must be one line without parentheses or colons.")
    return value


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
    callback=_check_type,
    help="Force the Conventional Commit type (e.g. feat, fix).",
)
@click.option(
    "--scope",
    "-s",
    "scope",
    default=None,
    callback=_check_scope,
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
@click.option(
    "--allow-in-progress",
    "allow_in_progress",
    is_flag=True,
    default=False,
    help="Run even while a rebase, am, merge, cherry-pick or revert is in progress.",
)
@click.option(
    "--reuse",
    "reuse",
    is_flag=True,
    default=False,
    help="Use the message saved when the last commit failed instead of drafting.",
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
    allow_in_progress: bool,
    reuse: bool,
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
        config = load_config(
            model=model, commit_type=commit_type, scope=scope, root=root
        )
        if not allow_in_progress:
            require_no_operation_in_progress()
        diff = git.require_staged_diff()
        # Scan the whole staged diff, before any size budget cuts it, so a
        # secret past the cut is still found and still blocks --yes.
        redacted = redact_secrets(diff)
        if yes_ and not allow_secrets:
            redacted.refuse_added()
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
        payload = diffbudget.fit_diff(
            diff,
            config.max_diff_bytes,
            generated=lambda paths: git.generated_attributes(paths, root),
        )
        diff = payload.text
        # markup=False: a path such as "docs/[draft].md" is not a rich style tag.
        if payload.over_budget:
            _console.print(payload.warning(), style="yellow", markup=False)
        if payload.collapsed and not quiet:
            _console.print(payload.note(), style="dim", markup=False)
        if reuse:
            message = git.load_saved_message()
            log_event(logger, "reuse")
        else:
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
            sha = _commit(message)
            _stdout.print(f"Committed {sha}", style="green")
            _exit(0)
        present_message(_stdout, message)
        if not quiet:
            _console.print(REGENERATE_TIP, style="dim")
        rejected: list[str] = []
        guidance: list[str] = []
        while True:
            choice, note = prompt_action(_stdout)
            log_event(logger, "choice", value=choice, note=note is not None)
            if choice == "q":
                _console.print("Aborted.", style="red")
                _exit(130)
            if choice == "e":
                message = edit_message(message)
                present_message(_stdout, message)
                continue
            if choice == "r":
                # Notes accumulate, so a later regenerate keeps earlier steering
                # without the user typing it again.
                rejected.append(message)
                if note:
                    guidance.append(note)
                message = _draft_and_log(
                    logger,
                    diff,
                    config,
                    quiet=quiet,
                    event="regenerate",
                    text="Regenerating...",
                    previous_drafts=rejected,
                    guidance=guidance,
                )
                present_message(_stdout, message)
                continue
            break
        sha = _commit(message)
        _stdout.print(f"Committed {sha}", style="green")
    except AicommitError as error:
        # markup=False: the text can hold the API's words or a typed model id.
        # soft_wrap: a long path in the message stays on one line to copy.
        _console.print(
            f"Error: {error.message}", style="red", markup=False, soft_wrap=True
        )
        _exit(error.exit_code)
    except KeyboardInterrupt:
        _console.print("Aborted.", style="red")
        _exit(130)
    except EOFError:
        # stdin closed or not a terminal (a script, a hook, `< /dev/null`):
        # there is no answer to the prompt, so nothing is committed.
        _console.print(
            "Aborted: no answer at the prompt (stdin closed). "
            "Use --yes or --dry-run when not running at a terminal.",
            style="red",
        )
        _exit(130)
    except Exception:
        logger.debug("event=unexpected_error", exc_info=True)
        _console.print(
            "Error: Unexpected error. Re-run with --verbose for details.",
            style="red",
        )
        _exit(1)
    _exit(0)
