"""Anthropic client wrapper: draft a commit message from a diff."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence

import anthropic

from aicommit.config import Config
from aicommit.conventional import normalize_message
from aicommit.errors import ApiError, AuthError
from aicommit.logging import LOGGER_NAME, log_event
from aicommit.prompt import SYSTEM_PROMPT, build_prompt

ClientFactory = Callable[[], anthropic.Anthropic]

_FENCE = "```"
MAX_OUTPUT_TOKENS = 1024


# ANSI escape sequences: CSI (`ESC [ ... final`), OSC (`ESC ] ... BEL` or
# `ESC ] ... ESC \`, used for hyperlinks and window titles), then any other
# two-byte escape. Removed whole, so no `[31m` is left behind.
_ANSI_ESCAPE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]" r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)" r"|\x1b[@-_]?"
)
# Bidirectional embeddings, overrides and isolates: they make text display in a
# different order from the one stored, so a log could read unlike what it says.
_BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def strip_control_characters(text: str) -> str:
    """Remove characters that would act on a terminal instead of being read.

    Escape sequences go whole, then every other C0 and C1 control and DEL is
    dropped, along with bidirectional overrides. Line breaks are kept (a lone
    carriage return becomes one, so it cannot hide the text before it) and so
    are tabs.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _ANSI_ESCAPE.sub("", text)
    return "".join(
        ch
        for ch in text
        if ch in "\n\t"
        or not (ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F or ch in _BIDI_CONTROLS)
    )


def clean_message(text: str) -> str:
    """Turn raw model output into commit message text.

    Removes control characters and escape sequences (see
    `strip_control_characters`), trims surrounding whitespace and removes a
    Markdown code fence wrapped around the whole message: an opening line of
    three backticks (optionally followed by a language tag) and a closing line of
    three backticks. Models add one now and then despite the prompt, and
    committed as is the fence line would become the commit subject.
    """
    lines = strip_control_characters(text).strip().splitlines()
    if (
        len(lines) >= 2
        and lines[0].strip().startswith(_FENCE)
        and lines[-1].strip() == _FENCE
    ):
        lines = lines[1:-1]
    return "\n".join(lines).strip()


_MAX_REASON = 300


def _api_reason(error: anthropic.APIStatusError) -> str:
    """The error message from the API's JSON body, on one bounded line.

    Control characters are replaced so the text cannot move the cursor or
    restyle the terminal when it is printed.
    """
    body = error.body
    reason = None
    if isinstance(body, dict):
        inner = body.get("error")
        if isinstance(inner, dict):
            reason = inner.get("message")
        reason = reason or body.get("message")
    if not isinstance(reason, str) or not reason.strip():
        return "no reason given."
    cleaned = "".join(ch if ch.isprintable() else " " for ch in reason)
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > _MAX_REASON:
        cleaned = cleaned[: _MAX_REASON - 3].rstrip() + "..."
    return cleaned


def _log_response(response: object) -> None:
    """Log token usage and warn when the draft was cut off by the output limit.

    The SDK's response carries `usage` and `stop_reason`; both are read
    defensively so a minimal stand-in response is still accepted.
    """
    logger = logging.getLogger(LOGGER_NAME)
    usage = getattr(response, "usage", None)
    stop_reason = getattr(response, "stop_reason", None)
    log_event(
        logger,
        "usage",
        input_tokens=getattr(usage, "input_tokens", None),
        output_tokens=getattr(usage, "output_tokens", None),
        stop_reason=stop_reason,
    )
    if stop_reason == "max_tokens":
        logger.warning(
            "Warning: The draft reached the %d token output limit and may be cut "
            "off. Review it before accepting.",
            MAX_OUTPUT_TOKENS,
        )


def draft_message(
    diff: str,
    config: Config,
    *,
    previous_drafts: Sequence[str] = (),
    guidance: Sequence[str] = (),
    client_factory: ClientFactory = anthropic.Anthropic,
) -> str:
    """Call the Claude API and return the drafted commit message text.

    `previous_drafts` and `guidance` are used when regenerating: the drafts
    the user turned down and the notes they typed to steer the next one.

    Maps SDK errors to the app's typed errors: auth failures -> `AuthError`
    (exit 5), network/rate-limit/server failures -> `ApiError` (exit 6).
    """
    if client_factory is anthropic.Anthropic and not os.environ.get(
        "ANTHROPIC_API_KEY"
    ):
        raise AuthError(detail="ANTHROPIC_API_KEY is not set")
    client = client_factory()
    try:
        response = client.messages.create(
            model=config.model,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=SYSTEM_PROMPT,
            # Per attempt; the SDK still retries 429 and 5xx with backoff.
            timeout=config.timeout,
            messages=[
                {
                    "role": "user",
                    "content": build_prompt(
                        diff,
                        commit_type=config.commit_type,
                        scope=config.scope,
                        previous_drafts=previous_drafts,
                        guidance=guidance,
                    ),
                }
            ],
        )
    except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as error:
        raise AuthError(detail=str(error)) from error
    except anthropic.NotFoundError as error:
        # Almost always a mistyped model id; name it and where it can be changed.
        raise ApiError(
            f"The Anthropic API has no model named {config.model!r}. Check --model, "
            "AICOMMIT_MODEL or `model` in the config file.",
            detail=str(error),
        ) from error
    except anthropic.RateLimitError as error:
        raise ApiError(
            "Rate limited by the Anthropic API. Wait a moment and retry.",
            detail=str(error),
        ) from error
    except anthropic.APITimeoutError as error:
        raise ApiError(
            f"The Anthropic API did not answer within {config.timeout:g} seconds. "
            "Retry, or raise `timeout` in the config file.",
            detail=str(error),
        ) from error
    except anthropic.APIConnectionError as error:
        raise ApiError(
            "Could not reach the Anthropic API. Check your connection and retry.",
            detail=str(error),
        ) from error
    except anthropic.APIStatusError as error:
        if error.status_code >= 500:
            raise ApiError(
                "Anthropic API error (server). Try again shortly.",
                detail=str(error),
            ) from error
        # Any other 4xx: an account out of credit (400), a request too large
        # (413), and so on. The API's own reason is the useful part.
        raise ApiError(
            f"The Anthropic API rejected the request ({error.status_code}): "
            f"{_api_reason(error)}",
            detail=str(error),
        ) from error
    _log_response(response)
    text = "".join(block.text for block in response.content if block.type == "text")
    message = clean_message(text)
    if not message:
        raise ApiError("The Anthropic API returned an empty message. Try again.")
    return normalize_message(
        message, commit_type=config.commit_type, scope=config.scope
    )
