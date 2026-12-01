"""Tests for Conventional Commit subject parsing and normalization."""

import pytest

from aicommit.conventional import (
    Subject,
    is_valid_scope,
    is_valid_type,
    normalize_message,
    parse_subject,
)


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("feat: add x", Subject("feat", None, False, "add x")),
        ("fix(api): handle y", Subject("fix", "api", False, "handle y")),
        ("refactor(core)!: drop z", Subject("refactor", "core", True, "drop z")),
        ("Feat:add x", Subject("feat", None, False, "add x")),
        ("chore(): tidy", Subject("chore", None, False, "tidy")),
        ("feat!: break it", Subject("feat", None, True, "break it")),
    ],
)
def test_parse_subject(line: str, expected: Subject) -> None:
    assert parse_subject(line) == expected


@pytest.mark.parametrize(
    "line", ["Add a feature", "feat:", "feat: ", "(api): x", "feat(a(b)): x", ""]
)
def test_parse_subject_rejects_non_conventional_lines(line: str) -> None:
    assert parse_subject(line) is None


@pytest.mark.parametrize(
    ("message", "commit_type", "scope", "expected"),
    [
        # The model ignored the requested type and scope.
        ("feat(ui): add button", "fix", "api", "fix(api): add button"),
        # Only one constraint: the other part is kept from the draft.
        ("feat(ui): add button", "fix", None, "fix(ui): add button"),
        ("feat(ui): add button", None, "api", "feat(api): add button"),
        ("feat: add button", None, "api", "feat(api): add button"),
        # A breaking-change marker survives the rewrite.
        ("feat(ui)!: drop v1 API", "refactor", "api", "refactor(api)!: drop v1 API"),
        # A free-text subject gets a header when a type is known.
        ("Add a button", "feat", "ui", "feat(ui): Add a button"),
        ("Add a button", "feat", None, "feat: Add a button"),
        # Without a type a free-text subject is left as written.
        ("Add a button", None, "ui", "Add a button"),
        # No constraints: a conforming subject is unchanged.
        ("fix(api): handle y", None, None, "fix(api): handle y"),
    ],
)
def test_normalize_message_enforces_type_and_scope(
    message: str, commit_type: str | None, scope: str | None, expected: str
) -> None:
    assert normalize_message(message, commit_type=commit_type, scope=scope) == expected


def test_normalize_message_keeps_body_and_enforces_header() -> None:
    message = "feat(ui): add button\n\nExplain why.\n\n- detail one\n- detail two"
    assert normalize_message(message, commit_type="fix") == (
        "fix(ui): add button\n\nExplain why.\n\n- detail one\n- detail two"
    )


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("fix: handle y.", "fix: handle y"),
        ("fix: handle y...", "fix: handle y..."),
        ("fix: handle y\nBody line.", "fix: handle y\n\nBody line."),
        ("fix: handle y\n\n\n\nBody line.", "fix: handle y\n\nBody line."),
        (
            "fix: handle y.\n\nBody ends with a period.",
            "fix: handle y\n\nBody ends with a period.",
        ),
    ],
)
def test_normalize_message_tidies_subject_and_body_separator(
    message: str, expected: str
) -> None:
    assert normalize_message(message) == expected


@pytest.mark.parametrize("value", ["feat", "fix", "build-deps", "ci2"])
def test_valid_types(value: str) -> None:
    assert is_valid_type(value)


@pytest.mark.parametrize("value", ["", "Feat", "feat(api)", "feat: x", "fe at", "-x"])
def test_invalid_types(value: str) -> None:
    assert not is_valid_type(value)


@pytest.mark.parametrize("value", ["api", "cli/config", "a", "web ui", "deps-dev"])
def test_valid_scopes(value: str) -> None:
    assert is_valid_scope(value)


@pytest.mark.parametrize(
    "value", ["", " api", "api ", "a(b", "a)b", "a:b", "api\nfeat: injected"]
)
def test_invalid_scopes(value: str) -> None:
    assert not is_valid_scope(value)
