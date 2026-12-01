"""Tests for presenting the draft and parsing the accept/edit/regenerate/quit choice."""

import io

import pytest
from rich.console import Console

from aicommit.errors import EmptyMessageError
from aicommit.message import (
    edit_message,
    parse_action,
    present_message,
    prompt_action,
    prompt_choice,
)


def _console() -> tuple[Console, io.StringIO]:
    buffer = io.StringIO()
    console = Console(file=buffer, force_terminal=False, width=80)
    return console, buffer


def test_present_message_shows_text() -> None:
    console, buffer = _console()
    present_message(console, "feat: add example\n\nBody text.")
    output = buffer.getvalue()
    assert "Proposed commit message" in output
    assert "feat: add example" in output
    assert "Body text." in output


def test_present_message_shows_brackets_verbatim() -> None:
    console, buffer = _console()
    present_message(console, "fix(parser): accept [x] and [bold] markers")
    assert "accept [x] and [bold] markers" in buffer.getvalue()


def test_prompt_choice_blank_defaults_to_accept() -> None:
    console, _ = _console()
    choice = prompt_choice(console, stream=io.StringIO("\n"))
    assert choice == "a"


def test_prompt_choice_accepts_letter_and_word() -> None:
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("a\n")) == "a"
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("accept\n")) == "a"


def test_prompt_choice_quit_letter_and_word() -> None:
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("q\n")) == "q"
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("quit\n")) == "q"


def test_prompt_choice_case_insensitive() -> None:
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("QUIT\n")) == "q"


def test_prompt_choice_reprompts_on_invalid() -> None:
    console, buffer = _console()
    choice = prompt_choice(console, stream=io.StringIO("nope\na\n"))
    assert choice == "a"
    assert "Please enter" in buffer.getvalue()


def test_prompt_choice_edit_letter_and_word() -> None:
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("e\n")) == "e"
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("edit\n")) == "e"


def test_prompt_choice_regenerate_letter_and_word() -> None:
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("r\n")) == "r"
    console, _ = _console()
    assert prompt_choice(console, stream=io.StringIO("regenerate\n")) == "r"


def test_edit_message_returns_edited_text(monkeypatch) -> None:
    monkeypatch.setattr("aicommit.message.click.edit", lambda text: "fix: edited\n")
    assert edit_message("feat: original") == "fix: edited"


def test_edit_message_falls_back_when_editor_reports_no_change(monkeypatch) -> None:
    monkeypatch.setattr("aicommit.message.click.edit", lambda text: None)
    assert edit_message("feat: original") == "feat: original"


def test_edit_message_raises_on_blank_save(monkeypatch) -> None:
    monkeypatch.setattr("aicommit.message.click.edit", lambda text: "   \n")
    with pytest.raises(EmptyMessageError):
        edit_message("feat: original")


def test_prompt_shows_every_choice_letter() -> None:
    output = io.StringIO()
    console = Console(file=output, force_terminal=False, width=80)
    prompt_choice(console, stream=io.StringIO("a\n"))
    assert "[a]ccept  [e]dit  [r]egenerate  [q]uit >" in output.getvalue()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("", ("a", None)),
        ("  A ", ("a", None)),
        ("r", ("r", None)),
        ("r shorter please", ("r", "shorter please")),
        ("R   Mention the Cache  ", ("r", "Mention the Cache")),
        ("regenerate focus on the API", ("r", "focus on the API")),
        ("quit", ("q", None)),
    ],
)
def test_parse_action(raw: str, expected: tuple) -> None:
    assert parse_action(raw) == expected


@pytest.mark.parametrize("raw", ["nope", "a now", "e something", "q bye", "rr"])
def test_parse_action_rejects_other_input(raw: str) -> None:
    assert parse_action(raw) is None


def test_prompt_action_returns_note_and_reprompts() -> None:
    console, buffer = _console()
    action = prompt_action(console, stream=io.StringIO("a please\nr be brief\n"))
    assert action == ("r", "be brief")
    assert "Please enter" in buffer.getvalue()
