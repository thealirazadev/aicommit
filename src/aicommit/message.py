"""Present the drafted message via rich and prompt for the next action."""

from __future__ import annotations

from typing import IO

import click
from rich.console import Console
from rich.panel import Panel
from rich.text import Text

from aicommit.errors import EmptyMessageError

_WORDS = {"a": "accept", "e": "edit", "r": "regenerate", "q": "quit"}
PROMPT = r"\[a]ccept  \[e]dit  \[r]egenerate  \[q]uit > "


def present_message(console: Console, message: str) -> None:
    """Render the drafted message in a bordered panel.

    The message is wrapped in `Text` so rich shows it verbatim; as a plain string,
    brackets such as "[x]" would be parsed as markup and dropped from the preview.
    """
    console.print(Panel(Text(message), title="Proposed commit message"))


def edit_message(message: str) -> str:
    """Open the current draft in `$EDITOR`; return the edited, stripped text.

    Falls back to the original message if the editor reports no change
    (`click.edit` returns `None` in that case). Raises `EmptyMessageError`
    if the user explicitly saved a blank message.
    """
    edited = click.edit(message)
    if edited is None:
        return message
    edited = edited.strip()
    if not edited:
        raise EmptyMessageError()
    return edited


REGENERATE_TIP = (
    "Tip: type r followed by a note to steer the next draft, "
    "e.g. r mention the cache fix"
)


def parse_action(raw: str) -> tuple[str, str | None] | None:
    """Parse one answer to the choice prompt into `(letter, note)`.

    Letters and full words are accepted case-insensitively and blank input means
    accept. Regenerate may be followed by a free-text note (`r shorter`,
    `regenerate mention the cache`) that steers the next draft; the note keeps
    its original case. Returns None for anything else.
    """
    text = raw.strip()
    if not text:
        return "a", None
    head, _, rest = text.partition(" ")
    head = head.lower()
    letter = head if head in _WORDS else None
    for key, word in _WORDS.items():
        if head == word:
            letter = key
    if letter is None:
        return None
    note = rest.strip() or None
    if note is not None and letter != "r":
        return None
    return letter, note


def prompt_action(
    console: Console, *, stream: IO[str] | None = None
) -> tuple[str, str | None]:
    """Prompt for accept/edit/regenerate/quit and return `(letter, note)`.

    `note` is the text typed after `r`/`regenerate`, or None. Invalid input
    re-prompts instead of raising.
    """
    while True:
        # Escaped: rich would read "[a]" as a style tag and drop the letter.
        action = parse_action(console.input(PROMPT, stream=stream))
        if action is not None:
            return action
        console.print(
            "Please enter a, e, r (optionally followed by a note), or q.",
            style="yellow",
        )


def prompt_choice(console: Console, *, stream: IO[str] | None = None) -> str:
    """Prompt for accept/edit/regenerate/quit and return just the letter."""
    return prompt_action(console, stream=stream)[0]
