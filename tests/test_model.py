"""Tests for `draft_message`, with the Anthropic API fully mocked."""

import logging

import anthropic
import httpx
import pytest

from aicommit.config import Config
from aicommit.errors import ApiError, AuthError
from aicommit.model import clean_message, draft_message


def _response(status_code: int) -> httpx.Response:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return httpx.Response(status_code, request=request)


class _TextBlock:
    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _TextClient:
    """Fake client whose `messages.create` returns one text block."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.messages = self

    def create(self, **kwargs):
        return type("Response", (), {"content": [_TextBlock(self._text)]})()


class _RaisingClient:
    """Fake client whose `messages.create` raises a given exception."""

    def __init__(self, error: Exception) -> None:
        self._error = error
        self.messages = self

    def create(self, **kwargs):
        raise self._error


def test_draft_message_returns_text(fake_anthropic_client) -> None:
    config = Config(model="claude-opus-4-8")
    result = draft_message(
        "diff --git a/f b/f\n",
        config,
        client_factory=lambda: fake_anthropic_client,
    )
    assert result == "feat: add example feature"


def test_draft_message_sends_configured_model(fake_anthropic_client) -> None:
    config = Config(model="claude-sonnet-5")
    draft_message(
        "diff --git a/f b/f\n",
        config,
        client_factory=lambda: fake_anthropic_client,
    )
    assert fake_anthropic_client.calls[0]["model"] == "claude-sonnet-5"


def test_draft_message_includes_diff_in_request(fake_anthropic_client) -> None:
    config = Config()
    draft_message(
        "diff --git a/f b/f\n+print('hi')\n",
        config,
        client_factory=lambda: fake_anthropic_client,
    )
    sent = fake_anthropic_client.calls[0]["messages"][0]["content"]
    assert "print('hi')" in sent


def test_authentication_error_maps_to_auth_error() -> None:
    error = anthropic.AuthenticationError("bad key", response=_response(401), body=None)
    client = _RaisingClient(error)
    with pytest.raises(AuthError):
        draft_message("diff", Config(), client_factory=lambda: client)


def test_permission_denied_error_maps_to_auth_error() -> None:
    error = anthropic.PermissionDeniedError(
        "forbidden", response=_response(403), body=None
    )
    client = _RaisingClient(error)
    with pytest.raises(AuthError):
        draft_message("diff", Config(), client_factory=lambda: client)


def test_unknown_model_names_the_model() -> None:
    error = anthropic.NotFoundError("not found", response=_response(404), body=None)
    client = _RaisingClient(error)
    with pytest.raises(ApiError, match="no model named 'claude-typo'"):
        draft_message(
            "diff", Config(model="claude-typo"), client_factory=lambda: client
        )


def test_rate_limit_error_maps_to_api_error() -> None:
    error = anthropic.RateLimitError(
        "too many requests", response=_response(429), body=None
    )
    client = _RaisingClient(error)
    with pytest.raises(ApiError):
        draft_message("diff", Config(), client_factory=lambda: client)


def test_connection_error_maps_to_api_error() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.APIConnectionError(request=request)
    client = _RaisingClient(error)
    with pytest.raises(ApiError):
        draft_message("diff", Config(), client_factory=lambda: client)


def test_timeout_error_maps_to_api_error() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    error = anthropic.APITimeoutError(request=request)
    client = _RaisingClient(error)
    with pytest.raises(ApiError):
        draft_message("diff", Config(), client_factory=lambda: client)


def test_timeout_error_names_the_configured_limit() -> None:
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    client = _RaisingClient(anthropic.APITimeoutError(request=request))
    with pytest.raises(ApiError) as excinfo:
        draft_message("diff", Config(timeout=12.5), client_factory=lambda: client)
    assert "12.5 seconds" in excinfo.value.message
    assert excinfo.value.exit_code == 6


def test_draft_message_sets_a_request_timeout(fake_anthropic_client) -> None:
    draft_message(
        "diff", Config(timeout=30), client_factory=lambda: fake_anthropic_client
    )
    assert fake_anthropic_client.calls[0]["timeout"] == 30
    # Without a config value the timeout is still bounded, unlike the SDK default.
    draft_message("diff", Config(), client_factory=lambda: fake_anthropic_client)
    assert fake_anthropic_client.calls[1]["timeout"] == 60.0


class _UsageClient:
    """Fake client whose response carries usage and a stop reason."""

    def __init__(self, text: str, stop_reason: str) -> None:
        self._text = text
        self._stop_reason = stop_reason
        self.messages = self

    def create(self, **kwargs):
        usage = type("Usage", (), {"input_tokens": 1234, "output_tokens": 56})()
        return type(
            "Response",
            (),
            {
                "content": [_TextBlock(self._text)],
                "usage": usage,
                "stop_reason": self._stop_reason,
            },
        )()


def test_draft_message_logs_token_usage(caplog) -> None:
    client = _UsageClient("feat: add x", "end_turn")
    with caplog.at_level(logging.DEBUG, logger="aicommit"):
        draft_message("diff", Config(), client_factory=lambda: client)
    usage = [r.getMessage() for r in caplog.records if "event=usage" in r.getMessage()]
    assert usage == [
        "event=usage input_tokens=1234 output_tokens=56 stop_reason=end_turn"
    ]
    assert not any(r.levelno >= logging.WARNING for r in caplog.records)


def test_draft_message_warns_when_output_limit_is_hit(caplog) -> None:
    client = _UsageClient("feat: add x\n\nA body that was cut", "max_tokens")
    with caplog.at_level(logging.WARNING, logger="aicommit"):
        result = draft_message("diff", Config(), client_factory=lambda: client)
    assert result.startswith("feat: add x")
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "output limit" in warnings[0]


def test_server_status_error_maps_to_api_error() -> None:
    error = anthropic.APIStatusError("server error", response=_response(503), body=None)
    client = _RaisingClient(error)
    with pytest.raises(ApiError):
        draft_message("diff", Config(), client_factory=lambda: client)


def test_draft_message_sends_type_and_scope_constraints(fake_anthropic_client) -> None:
    config = Config(commit_type="fix", scope="api")
    draft_message(
        "diff --git a/f b/f\n",
        config,
        client_factory=lambda: fake_anthropic_client,
    )
    sent = fake_anthropic_client.calls[0]["messages"][0]["content"]
    assert '"fix"' in sent
    assert '"api"' in sent


def test_draft_message_enforces_requested_type_and_scope() -> None:
    client = _TextClient("feat(ui): add pagination.\nCursor based.")
    result = draft_message(
        "diff --git a/f b/f\n",
        Config(commit_type="fix", scope="api"),
        client_factory=lambda: client,
    )
    assert result == "fix(api): add pagination\n\nCursor based."


def test_missing_api_key_maps_to_auth_error(monkeypatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(AuthError):
        draft_message("diff", Config())


def test_rejected_request_reports_the_api_reason() -> None:
    # A 400 is what the API sends when the account is out of credit; it used to
    # escape as an unexpected error (exit 1) with no hint of the cause.
    body = {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": "Your credit balance is too low to access the API.\x1b[2J",
        },
    }
    error = anthropic.BadRequestError("bad request", response=_response(400), body=body)
    client = _RaisingClient(error)
    with pytest.raises(ApiError) as caught:
        draft_message("diff", Config(), client_factory=lambda: client)
    assert caught.value.exit_code == 6
    assert "(400)" in caught.value.message
    assert "credit balance is too low" in caught.value.message
    assert "\x1b" not in caught.value.message


def test_rejected_request_without_a_reason_still_maps_to_api_error() -> None:
    error = anthropic.APIStatusError("teapot", response=_response(418), body=None)
    client = _RaisingClient(error)
    with pytest.raises(ApiError) as caught:
        draft_message("diff", Config(), client_factory=lambda: client)
    assert "(418)" in caught.value.message


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("feat: add x", "feat: add x"),
        ("  \nfeat: add x\n\n", "feat: add x"),
        ("```\nfeat: add x\n```", "feat: add x"),
        (
            "```text\nfix(cli): handle y\n\nBody line.\n```\n",
            "fix(cli): handle y\n\nBody line.",
        ),
        ("```git-commit\ndocs: z\n```", "docs: z"),
        ("feat: keep `inline` code", "feat: keep `inline` code"),
        (
            "feat: add x\n\n```\nexample block\n```",
            "feat: add x\n\n```\nexample block\n```",
        ),
    ],
)
def test_clean_message(raw: str, expected: str) -> None:
    assert clean_message(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # ANSI escape sequences go whole, not just their ESC byte.
        ("\x1b[31mfeat: add x\x1b[0m", "feat: add x"),
        ("feat: add \x1b]8;;https://example.com\x07link\x1b]8;;\x07", "feat: add link"),
        # Other C0 and C1 controls and DEL are removed; tabs are kept.
        ("feat: add\x00 x\x07\x08\x7f\x85\x9b", "feat: add x"),
        ("feat: add x\n\n- item\tone", "feat: add x\n\n- item\tone"),
        # A carriage return could hide text in a terminal; it becomes a line break.
        ("feat: harmless\rfix: hidden", "feat: harmless\nfix: hidden"),
        ("feat: add x\r\n\r\nBody.\r\n", "feat: add x\n\nBody."),
        # Bidirectional overrides and isolates can make a log read differently.
        ("fix: check \u202euser\u202c access", "fix: check user access"),
        ("fix: \u2066a\u2069 b \u2067c\u2069 \u2068d\u2069", "fix: a b c d"),
        # Ordinary non-ASCII text is untouched.
        ("docs: café naïve résumé 日本語", "docs: café naïve résumé 日本語"),
    ],
)
def test_clean_message_strips_control_characters(raw: str, expected: str) -> None:
    assert clean_message(raw) == expected


def test_draft_message_strips_control_characters_from_model_output() -> None:
    client = _TextClient("\x1b[2Jfeat(api): add\x00 pagination\x1b[0m")
    result = draft_message(
        "diff --git a/f b/f\n", Config(), client_factory=lambda: client
    )
    assert result == "feat(api): add pagination"


def test_draft_message_of_only_control_characters_is_empty() -> None:
    client = _TextClient("\x1b[0m\x00\x07")
    with pytest.raises(ApiError):
        draft_message("diff --git a/f b/f\n", Config(), client_factory=lambda: client)


def test_draft_message_strips_code_fence_from_model_output() -> None:
    client = _TextClient("```\nfeat(api): add pagination\n```")
    result = draft_message(
        "diff --git a/f b/f\n", Config(), client_factory=lambda: client
    )
    assert result == "feat(api): add pagination"


def test_draft_message_empty_output_raises_api_error() -> None:
    client = _TextClient("```\n\n```")
    with pytest.raises(ApiError) as excinfo:
        draft_message("diff --git a/f b/f\n", Config(), client_factory=lambda: client)
    assert excinfo.value.exit_code == 6


def test_draft_message_sends_previous_drafts_and_guidance(
    fake_anthropic_client,
) -> None:
    draft_message(
        "diff --git a/f b/f\n",
        Config(),
        previous_drafts=("fix: first try",),
        guidance=("mention the cache",),
        client_factory=lambda: fake_anthropic_client,
    )
    sent = fake_anthropic_client.calls[0]["messages"][0]["content"]
    assert "fix: first try" in sent
    assert "mention the cache" in sent
