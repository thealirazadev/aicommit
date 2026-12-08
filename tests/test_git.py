"""Tests for git subprocess wrappers: repo detection and diff reading."""

import subprocess

import pytest

from aicommit import git
from aicommit.errors import (
    GitCommitError,
    GitError,
    NoStagedChangesError,
    NotAGitRepoError,
)


def test_is_inside_git_repo_true(temp_git_repo) -> None:
    assert git.is_inside_git_repo() is True


def test_is_inside_git_repo_false(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert git.is_inside_git_repo() is False


def test_read_staged_diff_returns_diff_text(temp_git_repo) -> None:
    diff = git.read_staged_diff()
    assert "example.txt" in diff


def test_read_staged_diff_empty_when_nothing_staged(empty_git_repo) -> None:
    diff = git.read_staged_diff()
    assert diff.strip() == ""


def test_read_staged_diffstat_summarizes_changed_file(temp_git_repo) -> None:
    stat = git.read_staged_diffstat()
    assert "example.txt" in stat
    assert "1 file changed" in stat


def test_build_diff_payload_passes_through_small_diff() -> None:
    payload, was_summarized = git.build_diff_payload("small diff", max_diff_bytes=100)
    assert payload == "small diff"
    assert was_summarized is False


def test_read_staged_diff_does_not_inline_binary_content(temp_git_repo) -> None:
    binary_path = temp_git_repo / "image.bin"
    binary_path.write_bytes(bytes(range(256)))
    subprocess.run(["git", "add", "image.bin"], cwd=temp_git_repo, check=True)
    diff = git.read_staged_diff()
    assert "Binary files" in diff
    assert bytes(range(256)).decode("latin1") not in diff


def test_build_diff_payload_summarizes_oversized_diff(temp_git_repo) -> None:
    (temp_git_repo / "example.txt").write_text("x" * 60 + "\n" + "y\n" * 400)
    subprocess.run(["git", "add", "example.txt"], cwd=temp_git_repo, check=True)
    diff = git.read_staged_diff()
    payload, was_summarized = git.build_diff_payload(diff, max_diff_bytes=500)
    assert was_summarized is True
    assert "example.txt" in payload
    assert len(payload.encode()) < len(diff.encode())


def test_require_staged_diff_returns_diff_text(temp_git_repo) -> None:
    diff = git.require_staged_diff()
    assert "example.txt" in diff


def test_require_staged_diff_raises_when_nothing_staged(empty_git_repo) -> None:
    with pytest.raises(NoStagedChangesError):
        git.require_staged_diff()


def test_require_staged_diff_raises_outside_git_repo(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(NotAGitRepoError):
        git.require_staged_diff()


def test_create_commit_writes_exact_message(temp_git_repo) -> None:
    message = "feat: add example\n\nBody line one.\nBody line two.\n"
    git.create_commit(message)
    result = subprocess.run(
        ["git", "log", "-1", "--pretty=%B"],
        cwd=temp_git_repo,
        capture_output=True,
        text=True,
        check=True,
    )
    # git normalizes the trailing newline on commit; compare content, not that.
    assert result.stdout.rstrip("\n") == message.rstrip("\n")


def test_create_commit_returns_short_sha(temp_git_repo) -> None:
    sha = git.create_commit("feat: add example\n")
    assert sha
    result = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=temp_git_repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert sha == result.stdout.strip()


def test_create_commit_raises_on_failure(temp_git_repo) -> None:
    git.create_commit("feat: add example\n")
    with pytest.raises(GitCommitError):
        git.create_commit("feat: add example again\n")


def test_repo_root_inside_and_outside_a_repo(
    temp_git_repo, tmp_path, monkeypatch
) -> None:
    (temp_git_repo / "sub").mkdir()
    monkeypatch.chdir(temp_git_repo / "sub")
    assert git.repo_root() == temp_git_repo.resolve()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert git.repo_root() is None


def test_read_staged_diff_ignores_forced_color_config(temp_git_repo) -> None:
    subprocess.run(
        ["git", "config", "color.ui", "always"], cwd=temp_git_repo, check=True
    )
    diff = git.read_staged_diff()
    stat = git.read_staged_diffstat()
    assert "+hello" in diff
    assert "\x1b[" not in diff
    assert "\x1b[" not in stat


def test_read_staged_diff_does_not_run_external_diff(temp_git_repo) -> None:
    subprocess.run(
        ["git", "config", "diff.external", "echo EXTERNAL-DIFF"],
        cwd=temp_git_repo,
        check=True,
    )
    diff = git.read_staged_diff()
    assert "EXTERNAL-DIFF" not in diff
    assert "+hello" in diff


def test_create_commit_preserves_non_ascii_message(temp_git_repo) -> None:
    message = "feat: support caf\u00e9 names \u2713"
    git.create_commit(message)
    result = subprocess.run(
        ["git", "log", "-1", "--pretty=%B"],
        cwd=temp_git_repo,
        capture_output=True,
        check=True,
    )
    assert result.stdout.decode("utf-8").strip() == message


def test_read_staged_diff_tolerates_non_utf8_content(temp_git_repo) -> None:
    # A Latin-1 encoded file: 0xE9 on its own is not valid UTF-8.
    (temp_git_repo / "latin1.txt").write_bytes(b"caf\xe9\n")
    subprocess.run(["git", "add", "latin1.txt"], cwd=temp_git_repo, check=True)
    diff = git.read_staged_diff()
    assert "latin1.txt" in diff
    assert "+caf�" in diff
    payload, _ = git.build_diff_payload(diff, max_diff_bytes=10)
    assert payload


def test_read_staged_diff_shows_non_ascii_paths_literally(temp_git_repo) -> None:
    (temp_git_repo / "café.txt").write_text("x\n")
    subprocess.run(["git", "add", "café.txt"], cwd=temp_git_repo, check=True)
    diff = git.read_staged_diff()
    stat = git.read_staged_diffstat()
    assert "café.txt" in diff
    assert "café.txt" in stat
    assert "\\303\\251" not in diff


def test_staged_diff_ignores_diff_relative_from_a_subdirectory(
    temp_git_repo, monkeypatch
) -> None:
    # With `diff.relative = true`, `git diff --cached` run from a subdirectory
    # shows only that subdirectory, but `git commit` still commits everything.
    subprocess.run(
        ["git", "config", "diff.relative", "true"], cwd=temp_git_repo, check=True
    )
    (temp_git_repo / "sub").mkdir()
    monkeypatch.chdir(temp_git_repo / "sub")

    diff = git.require_staged_diff()
    assert "example.txt" in diff
    assert "example.txt" in git.read_staged_diffstat()


def test_staged_diff_uses_a_b_prefixes_whatever_the_config(temp_git_repo) -> None:
    # The diff budget and the generated-file lookup read paths from a/ and b/
    # headers; `diff.mnemonicPrefix` would print c/ and i/ for --cached and
    # `diff.noprefix` none at all.
    for key in ("diff.mnemonicPrefix", "diff.noprefix"):
        subprocess.run(["git", "config", key, "true"], cwd=temp_git_repo, check=True)
        diff = git.read_staged_diff()
        assert "diff --git a/example.txt b/example.txt" in diff
        assert "+++ b/example.txt" in diff
        subprocess.run(["git", "config", "--unset", key], cwd=temp_git_repo, check=True)


def test_a_failing_git_diff_is_reported_not_taken_as_nothing_staged(
    temp_git_repo,
) -> None:
    # A corrupt index (or a git too old for --no-relative) makes `git diff` fail with
    # no output; that must not read as "No staged changes".
    (temp_git_repo / ".git" / "index").write_bytes(b"garbage")

    with pytest.raises(GitError, match="index file"):
        git.require_staged_diff()


def test_commit_failure_shows_the_hook_output_not_just_its_first_line(
    temp_git_repo,
) -> None:
    hook = temp_git_repo / ".git" / "hooks" / "pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        'echo "lint: checking 1 file"\n'
        'echo "example.txt:1: trailing whitespace" >&2\n'
        "exit 1\n"
    )
    hook.chmod(0o755)

    with pytest.raises(GitCommitError) as raised:
        git.create_commit("fix: x\n")

    assert "lint: checking 1 file" in raised.value.message
    assert "example.txt:1: trailing whitespace" in raised.value.message


def test_long_git_output_keeps_its_last_lines() -> None:
    output = "\n".join(f"line {n}" for n in range(1, 101))

    message = GitCommitError(output).message

    assert "line 100" in message and "line 71" in message
    assert "line 70\n" not in message
    assert "70 earlier lines not shown" in message
