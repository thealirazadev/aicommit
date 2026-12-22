"""Tests for fitting a staged diff into the request budget."""

from __future__ import annotations

import subprocess

from click.testing import CliRunner

from aicommit import git
from aicommit.cli import main
from aicommit.config import Config
from aicommit.diffbudget import FileDiff, fit_diff, is_low_signal, split_diff


def _section(path: str, added: list[str], removed: list[str] = ()) -> str:
    hunk = [f"-{line}" for line in removed] + [f"+{line}" for line in added]
    return (
        f"diff --git a/{path} b/{path}\n"
        "index 1111111..2222222 100644\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -1,{len(removed)} +1,{len(added)} @@\n" + "\n".join(hunk) + "\n"
    )


def test_split_diff_finds_each_file_and_counts_lines() -> None:
    diff = _section("src/app.py", ["a", "b"], ["c"]) + _section("README.md", ["d"])
    files = split_diff(diff)
    assert [f.path for f in files] == ["src/app.py", "README.md"]
    assert (files[0].added, files[0].removed) == (2, 1)
    assert (files[1].added, files[1].removed) == (1, 0)
    assert "".join(f.text for f in files) == diff


def test_split_diff_breaks_lines_at_newlines_only() -> None:
    # A form feed or U+2028 inside a line used to split it: the piece after it
    # counted as no line, and one that read "diff --git ..." started a new file.
    diff = _section("a.py", ["x\x0cdiff --git a/b b/b", "y\u2028z"])
    files = split_diff(diff)
    assert [f.path for f in files] == ["a.py"]
    assert (files[0].added, files[0].removed) == (2, 0)
    assert "".join(f.text for f in files) == diff


def test_split_diff_ignores_plus_minus_header_lines() -> None:
    files = split_diff(_section("a.py", ["x"]))
    assert (files[0].added, files[0].removed) == (1, 0)


def test_split_diff_paths_for_deleted_binary_and_renamed_files() -> None:
    deleted = (
        "diff --git a/old.py b/old.py\n"
        "deleted file mode 100644\n"
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-gone\n"
    )
    binary = (
        "diff --git a/img/logo.png b/img/logo.png\n"
        "new file mode 100644\n"
        "Binary files /dev/null and b/img/logo.png differ\n"
    )
    renamed = (
        "diff --git a/one two.txt b/three.txt\n"
        "similarity index 100%\n"
        "rename from one two.txt\n"
        "rename to three.txt\n"
    )
    paths = [f.path for f in split_diff(deleted + binary + renamed)]
    assert paths == ["old.py", "img/logo.png", "three.txt"]


def test_split_diff_unquotes_paths_and_falls_back_to_the_header() -> None:
    quoted = (
        'diff --git "a/sp ace\\tab.txt" "b/sp ace\\tab.txt"\n'
        '--- "a/sp ace\\tab.txt"\n'
        '+++ "b/sp ace\\tab.txt"\n'
        "@@ -0,0 +1 @@\n"
        "+x\n"
    )
    odd = "diff --git a/x b/yy\nold mode 100644\nnew mode 100755\n"
    paths = [f.path for f in split_diff(quoted + odd)]
    assert paths == ["sp ace\\tab.txt", "a/x b/yy"]


def test_small_diff_passes_through_unchanged() -> None:
    diff = _section("src/app.py", ["print('hi')"])
    payload = fit_diff(diff, max_bytes=10_000)
    assert payload.text == diff
    assert not payload.reduced


def test_text_without_file_headers_is_kept() -> None:
    payload = fit_diff("small diff", max_bytes=100)
    assert payload.text == "small diff"
    assert not payload.reduced


def test_lockfile_is_collapsed_next_to_real_changes() -> None:
    lock = _section("uv.lock", [f'name = "pkg{i}"' for i in range(50)])
    code = _section("src/app.py", ["def run():", "    return 1"])
    payload = fit_diff(lock + code, max_bytes=100_000)
    assert payload.collapsed == ("uv.lock",)
    assert not payload.over_budget
    assert 'name = "pkg0"' not in payload.text
    assert "uv.lock | +50 -0" in payload.text
    assert "+def run():" in payload.text


def test_lockfile_only_diff_keeps_its_contents() -> None:
    diff = _section("package-lock.json", ['"left-pad": "1.3.0"'])
    payload = fit_diff(diff, max_bytes=10_000)
    assert payload.text == diff
    assert payload.collapsed == ()


def test_low_signal_detection() -> None:
    def file(path: str, line: str = "x") -> FileDiff:
        return split_diff(_section(path, [line]))[0]

    assert is_low_signal(file("frontend/package-lock.json"))
    assert is_low_signal(file("go.sum"))
    assert is_low_signal(file("static/app.min.js"))
    assert is_low_signal(file("api/service_pb2.py"))
    assert is_low_signal(file("dist/bundle.js", "x" * 5000))
    assert not is_low_signal(file("src/lock.py"))
    assert not is_low_signal(file("docs/uv.lock.md"))


def test_large_file_sorted_first_no_longer_hides_later_files() -> None:
    # Before, the diff was cut once from the top, so everything after a big
    # file ("data/fixtures.json" sorts before "src/") never reached the model.
    big = _section("data/fixtures.json", [f'{{"id": {i}}},' for i in range(5000)])
    small = _section("src/handler.py", ["def handle(event):", "    return event"])
    payload = fit_diff(big + small, max_bytes=4_000)
    assert payload.over_budget
    assert payload.truncated == ("data/fixtures.json",)
    assert "+def handle(event):" in payload.text
    assert "more lines of this file not shown" in payload.text
    assert len(payload.text.encode()) <= 4_000 + 200
    # File order is preserved, and the big file keeps its header.
    assert payload.text.index("data/fixtures.json b/") < payload.text.index(
        "src/handler.py b/"
    )


def test_budget_is_shared_fairly_between_large_files() -> None:
    first = _section("a.py", [f"a{i}" for i in range(2000)])
    second = _section("b.py", [f"b{i}" for i in range(2000)])
    payload = fit_diff(first + second, max_bytes=6_000)
    assert payload.truncated == ("a.py", "b.py")
    shown_a = payload.text.count("\n+a")
    shown_b = payload.text.count("\n+b")
    assert shown_a > 100 and shown_b > 100
    assert abs(shown_a - shown_b) < 20


def test_cut_happens_on_line_boundaries_with_multibyte_text() -> None:
    diff = _section("i18n.txt", ["héllo wörld ✓" * 3 for _ in range(500)])
    payload = fit_diff(diff + _section("x.py", ["y"]), max_bytes=2_000)
    assert "�" not in payload.text
    for line in payload.text.splitlines():
        if line.startswith("+h"):
            assert line == "+" + "héllo wörld ✓" * 3


def test_files_without_room_for_a_header_are_omitted_and_listed() -> None:
    diff = "".join(_section(f"pkg/m{i}.py", ["x" * 50] * 20) for i in range(40))
    payload = fit_diff(diff, max_bytes=3_000)
    assert payload.omitted
    for path in payload.omitted:
        assert f"{path} | +20 -0  [omitted to fit the size limit]" in payload.text


def test_summary_is_capped_for_huge_file_counts() -> None:
    diff = "".join(_section(f"f{i}.txt", ["x"]) for i in range(300))
    payload = fit_diff(diff, max_bytes=1_000)
    assert "... and 100 more files" in payload.text


def test_warning_and_note_name_the_files() -> None:
    payload = fit_diff(
        _section("yarn.lock", ["x"]) + _section("a.py", ["y" * 50] * 200),
        max_bytes=2_000,
    )
    assert "a.py" in payload.warning()
    assert "yarn.lock" in payload.note()
    many = fit_diff(
        "".join(_section(f"{i}.lock", ["x"]) for i in range(2))
        + "".join(_section(f"go{i}/go.sum", ["x"]) for i in range(5))
        + _section("main.go", ["y"]),
        max_bytes=100_000,
    )
    assert "and 2 more" in many.note()


def _commit_all(repo) -> None:
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)


def test_cli_does_not_send_lockfile_contents(temp_git_repo, monkeypatch) -> None:
    _commit_all(temp_git_repo)
    (temp_git_repo / "package-lock.json").write_text('{"secret-ish": "noise"}\n')
    (temp_git_repo / "example.txt").write_text("hello world\n")
    subprocess.run(["git", "add", "-A"], cwd=temp_git_repo, check=True)
    seen: dict = {}

    def _draft(diff, config):
        seen["diff"] = diff
        return "fix: greet the world"

    monkeypatch.setattr("aicommit.cli.draft_message", _draft)
    result = CliRunner().invoke(main, ["--yes"])
    assert result.exit_code == 0, result.output
    assert '"secret-ish"' not in seen["diff"]
    assert "+hello world" in seen["diff"]
    assert "Note:" in result.output and "package-lock.json" in result.output
    assert "Warning:" not in result.output


def test_cli_quiet_hides_the_lockfile_note(temp_git_repo, monkeypatch) -> None:
    (temp_git_repo / "Cargo.lock").write_text("[[package]]\n")
    subprocess.run(["git", "add", "-A"], cwd=temp_git_repo, check=True)
    monkeypatch.setattr("aicommit.cli.draft_message", lambda diff, config: "chore: x")
    result = CliRunner().invoke(main, ["--yes", "--quiet"])
    assert result.exit_code == 0
    assert "Note:" not in result.output


def test_cli_warning_shows_bracketed_paths_verbatim(temp_git_repo, monkeypatch) -> None:
    (temp_git_repo / "[draft].md").write_text("word\n" * 500)
    subprocess.run(["git", "add", "-A"], cwd=temp_git_repo, check=True)
    monkeypatch.setattr(
        "aicommit.cli.load_config", lambda **kwargs: Config(max_diff_bytes=600)
    )
    monkeypatch.setattr("aicommit.cli.draft_message", lambda diff, config: "docs: x")
    result = CliRunner().invoke(main, ["--yes", "--no-color"])
    assert result.exit_code == 0
    assert "[draft].md" in result.output


def test_real_git_diff_round_trips(temp_git_repo) -> None:
    diff = git.read_staged_diff()
    files = split_diff(diff)
    assert [f.path for f in files] == ["example.txt"]
    assert files[0].added == 1


def test_repository_verdict_overrides_the_built_in_rules() -> None:
    def file(path: str) -> FileDiff:
        return split_diff(_section(path, ["x"]))[0]

    assert is_low_signal(file("src/schema_gen.py"), generated=True)
    assert not is_low_signal(file("static/vendor.min.js"), generated=False)
    assert not is_low_signal(file("src/schema_gen.py"), generated=None)


def test_fit_diff_asks_the_lookup_once_and_honours_it() -> None:
    codegen = _section("api/client.ts", ["export const generated = 1;"] * 20)
    kept = _section("static/widget.min.js", ["function w(){}"])
    code = _section("src/app.py", ["print('hi')"])
    asked: list[list[str]] = []

    def lookup(paths):
        asked.append(list(paths))
        return {"api/client.ts": True, "static/widget.min.js": False}

    payload = fit_diff(codegen + kept + code, max_bytes=100_000, generated=lookup)
    assert asked == [["api/client.ts", "static/widget.min.js", "src/app.py"]]
    assert payload.collapsed == ("api/client.ts",)
    assert "export const generated" not in payload.text
    assert "+function w(){}" in payload.text
    assert "+print('hi')" in payload.text


def _stage_files(repo, files: dict[str, str]) -> None:
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)


def test_generated_attributes_reads_the_staged_gitattributes(
    temp_git_repo, monkeypatch
) -> None:
    _stage_files(
        temp_git_repo,
        {
            ".gitattributes": (
                "gen/** linguist-generated\n"
                "*.min.js -linguist-generated\n"
                "a.txt linguist-generated=true\n"
                "b.txt linguist-generated=false\n"
            )
        },
    )
    paths = ["gen/api.py", "app.min.js", "a.txt", "b.txt", "src/app.py"]
    expected = {"gen/api.py": True, "app.min.js": False, "a.txt": True, "b.txt": False}
    assert git.generated_attributes(paths, temp_git_repo) == expected
    # Diff paths are relative to the root, so a run from a subdirectory must not
    # resolve them against the current directory.
    (temp_git_repo / "src").mkdir()
    monkeypatch.chdir(temp_git_repo / "src")
    assert git.generated_attributes(paths, temp_git_repo) == expected


def test_generated_attributes_without_paths_or_outside_a_repo(tmp_path) -> None:
    assert git.generated_attributes([]) == {}
    assert git.generated_attributes(["a.py"], tmp_path) == {}


def test_cli_collapses_files_marked_linguist_generated(
    temp_git_repo, monkeypatch
) -> None:
    _commit_all(temp_git_repo)
    _stage_files(
        temp_git_repo,
        {
            ".gitattributes": "src/gen/** linguist-generated\n",
            "src/gen/models.py": "class GeneratedModel:\n    pass\n",
            "src/app.py": "from gen.models import GeneratedModel\n",
        },
    )
    monkeypatch.chdir(temp_git_repo / "src")
    seen: dict = {}

    def _draft(diff, config):
        seen["diff"] = diff
        return "feat: use the generated model"

    monkeypatch.setattr("aicommit.cli.draft_message", _draft)
    result = CliRunner().invoke(main, ["--dry-run", "--no-color"])
    assert result.exit_code == 0, result.output
    assert "class GeneratedModel" not in seen["diff"]
    assert "+from gen.models import GeneratedModel" in seen["diff"]
    assert "src/gen/models.py" in result.output
