"""Tests for refusing to draft while a merge, cherry-pick or revert is pending."""

from __future__ import annotations

import subprocess

import pytest
from click.testing import CliRunner

from aicommit.cli import main
from aicommit.errors import OperationInProgressError
from aicommit.gitstate import operation_in_progress, require_no_operation_in_progress


def _git(repo, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=check
    )


@pytest.fixture
def conflicting_branches(temp_git_repo):
    """main and `feature` both change example.txt; return (repo, feature sha)."""
    repo = temp_git_repo
    _git(repo, "commit", "-qm", "init")
    _git(repo, "branch", "-M", "main")
    _git(repo, "checkout", "-qb", "feature")
    (repo / "example.txt").write_text("feature\n")
    (repo / "extra.txt").write_text("brought in by the branch\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "feature work")
    feature = _git(repo, "rev-parse", "HEAD").stdout.strip()
    _git(repo, "checkout", "-q", "main")
    (repo / "example.txt").write_text("main\n")
    _git(repo, "commit", "-qam", "main work")
    return repo, feature


def _resolve(repo) -> None:
    (repo / "example.txt").write_text("resolved\n")
    _git(repo, "add", "example.txt")


def test_nothing_in_progress(temp_git_repo) -> None:
    assert operation_in_progress() is None
    require_no_operation_in_progress()


def test_outside_a_repository(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert operation_in_progress() is None


def test_conflicted_merge_is_detected(conflicting_branches) -> None:
    repo, _ = conflicting_branches
    assert _git(repo, "merge", "feature", check=False).returncode != 0
    _resolve(repo)
    assert operation_in_progress() == "merge"
    with pytest.raises(OperationInProgressError) as caught:
        require_no_operation_in_progress()
    assert caught.value.exit_code == 8
    assert "git merge --continue" in caught.value.message
    assert "git merge --abort" in caught.value.message


def test_merge_without_commit_is_detected(conflicting_branches) -> None:
    repo, _ = conflicting_branches
    (repo / "example.txt").write_text("main\n")
    _git(repo, "merge", "-q", "--no-commit", "-s", "ours", "feature")
    assert operation_in_progress() == "merge"


def test_cherry_pick_is_detected(conflicting_branches) -> None:
    repo, feature = conflicting_branches
    assert _git(repo, "cherry-pick", feature, check=False).returncode != 0
    _resolve(repo)
    assert operation_in_progress() == "cherry-pick"


def test_revert_is_detected(conflicting_branches) -> None:
    repo, _ = conflicting_branches
    (repo / "example.txt").write_text("later\n")
    _git(repo, "commit", "-qam", "later work")
    main_work = _git(repo, "rev-parse", "HEAD~1").stdout.strip()
    assert _git(repo, "revert", "--no-edit", main_work, check=False).returncode != 0
    _resolve(repo)
    assert operation_in_progress() == "revert"


def test_linked_worktree_uses_its_own_state(conflicting_branches, monkeypatch) -> None:
    repo, _ = conflicting_branches
    worktree = repo.parent / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "side", str(worktree), "main")
    monkeypatch.chdir(worktree)
    assert _git(worktree, "merge", "feature", check=False).returncode != 0
    assert operation_in_progress() == "merge"
    monkeypatch.chdir(repo)
    assert operation_in_progress() is None


def test_cli_refuses_during_a_merge_and_commits_nothing(
    conflicting_branches, monkeypatch
) -> None:
    repo, _ = conflicting_branches
    _git(repo, "merge", "feature", check=False)
    _resolve(repo)
    head = _git(repo, "rev-parse", "HEAD").stdout.strip()
    calls: list[str] = []
    monkeypatch.setattr(
        "aicommit.cli.draft_message",
        lambda diff, config: calls.append(diff) or "feat: add extra",
    )
    result = CliRunner().invoke(main, ["--yes"])
    assert result.exit_code == 8
    assert "A merge is in progress" in " ".join(result.output.split())
    assert calls == []
    assert _git(repo, "rev-parse", "HEAD").stdout.strip() == head
    # git's own message is still there for `git merge --continue`.
    assert (repo / ".git" / "MERGE_MSG").read_text().startswith("Merge branch")
