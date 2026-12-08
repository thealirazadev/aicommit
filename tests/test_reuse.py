"""Tests for keeping the message when `git commit` fails, and `--reuse`."""

from __future__ import annotations

import subprocess

from click.testing import CliRunner

from aicommit import git
from aicommit.cli import main


def _git(repo, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=True
    ).stdout


def _failing_hook(repo) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text('#!/bin/sh\necho "lint failed" >&2\nexit 1\n')
    hook.chmod(0o755)


def _remove_hook(repo) -> None:
    (repo / ".git" / "hooks" / "pre-commit").unlink()


def _no_drafting(monkeypatch) -> list[str]:
    calls: list[str] = []

    def _draft(diff, config, **_kwargs):
        calls.append(diff)
        return "chore: should not be drafted"

    monkeypatch.setattr("aicommit.cli.draft_message", _draft)
    return calls


def test_failed_commit_saves_the_message_under_the_git_dir(
    temp_git_repo, monkeypatch
) -> None:
    _failing_hook(temp_git_repo)
    monkeypatch.setattr(
        "aicommit.cli.draft_message",
        lambda diff, config: "feat(api): add pagination\n\nBody text.",
    )
    result = CliRunner().invoke(main, ["--yes"])
    assert result.exit_code == 7
    saved = temp_git_repo / ".git" / "AICOMMIT_MSG"
    assert saved.read_text() == "feat(api): add pagination\n\nBody text.\n"
    output = " ".join(result.output.split())
    assert "lint failed" in output
    assert str(saved) in output
    assert "aicommit --reuse" in output


def test_failed_commit_saves_the_edited_message_from_the_prompt(
    temp_git_repo, monkeypatch
) -> None:
    _failing_hook(temp_git_repo)
    monkeypatch.setattr(
        "aicommit.cli.draft_message", lambda diff, config: "fix: first draft"
    )
    monkeypatch.setattr("aicommit.cli.edit_message", lambda message: "fix: edited")
    result = CliRunner().invoke(main, [], input="e\na\n")
    assert result.exit_code == 7
    assert (temp_git_repo / ".git" / "AICOMMIT_MSG").read_text() == "fix: edited\n"


def test_reuse_commits_the_saved_message_without_drafting(
    temp_git_repo, monkeypatch
) -> None:
    _failing_hook(temp_git_repo)
    monkeypatch.setattr(
        "aicommit.cli.draft_message", lambda diff, config: "feat: keep this"
    )
    assert CliRunner().invoke(main, ["--yes"]).exit_code == 7
    _remove_hook(temp_git_repo)
    calls = _no_drafting(monkeypatch)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    result = CliRunner().invoke(main, ["--reuse", "--yes"])
    assert result.exit_code == 0, result.output
    assert calls == []
    assert _git(temp_git_repo, "log", "-1", "--format=%B").strip() == (
        "feat: keep this"
    )
    # Used up: a later --reuse does not commit the same message again.
    assert not (temp_git_repo / ".git" / "AICOMMIT_MSG").exists()


def test_reuse_shows_the_saved_message_at_the_prompt(
    temp_git_repo, monkeypatch
) -> None:
    git.save_message("fix: saved earlier")
    calls = _no_drafting(monkeypatch)
    result = CliRunner().invoke(main, ["--reuse"], input="a\n")
    assert result.exit_code == 0, result.output
    assert "fix: saved earlier" in result.output
    assert calls == []
    assert _git(temp_git_repo, "log", "-1", "--format=%s").strip() == (
        "fix: saved earlier"
    )


def test_reuse_with_dry_run_prints_the_saved_message(
    temp_git_repo, monkeypatch
) -> None:
    git.save_message("docs: saved earlier")
    _no_drafting(monkeypatch)
    result = CliRunner().invoke(main, ["--reuse", "--dry-run"])
    assert result.exit_code == 0
    assert result.output.strip() == "docs: saved earlier"
    # Nothing was committed, so the saved message stays for the real run.
    assert (temp_git_repo / ".git" / "AICOMMIT_MSG").exists()


def test_reuse_without_a_saved_message_exits_1(temp_git_repo, monkeypatch) -> None:
    calls = _no_drafting(monkeypatch)
    result = CliRunner().invoke(main, ["--reuse", "--yes"])
    assert result.exit_code == 1
    assert "No saved commit message" in " ".join(result.output.split())
    assert calls == []


def test_a_successful_commit_clears_an_old_saved_message(
    temp_git_repo, monkeypatch
) -> None:
    git.save_message("fix: stale")
    monkeypatch.setattr("aicommit.cli.draft_message", lambda diff, config: "fix: new")
    assert CliRunner().invoke(main, ["--yes"]).exit_code == 0
    assert not (temp_git_repo / ".git" / "AICOMMIT_MSG").exists()


def test_saved_message_path_from_a_subdirectory(temp_git_repo, monkeypatch) -> None:
    sub = temp_git_repo / "pkg"
    sub.mkdir()
    monkeypatch.chdir(sub)
    path = git.save_message("fix: from a subdirectory")
    assert path == temp_git_repo / ".git" / "AICOMMIT_MSG"
    assert git.load_saved_message() == "fix: from a subdirectory"


def test_save_message_outside_a_repository_returns_none(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert git.save_message("fix: x") is None
