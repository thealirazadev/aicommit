"""Tests for masking likely secrets in a staged diff before it is sent.

Token-shaped strings are assembled at runtime so this file never contains
anything a secret scanner would flag.
"""

from __future__ import annotations

import subprocess

import pytest
from click.testing import CliRunner

from aicommit.cli import main
from aicommit.config import Config
from aicommit.model import draft_message
from aicommit.redact import Finding, redact_secrets

AWS_KEY_ID = "AKIA" + "Q7ZXR4PLM2NB8VWT"
AWS_SECRET = "wJalrXUtnFEMIK7MDENGbPxRfiCY" + "9Kq2LmNoPq4R"
GITHUB_PAT = "ghp" + "_" + "R4nd0mL00k1ngT0k3nV4lu3Abcdefghijklm"
ANTHROPIC_KEY = "sk-" + "ant-api03-" + "Zx9" * 10
OPENAI_KEY = "sk-" + "proj-" + "Ab1" * 14
STRIPE_KEY = "sk_" + "live_" + "51HqLtq2" * 3
SLACK_TOKEN = "xox" + "b-1234567890-abcdefghijkl"
GOOGLE_KEY = "AIza" + "SyD" + "k7Q2" * 8
JWT = "eyJ" + "hbGciOiJIUzI1NiJ9" + ".eyJ" + "zdWIiOiIxMjM0In0" + ".c2lnbmF0dXJlX2hlcmU"


def _diff(path: str, lines: list[str], start: int = 1) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        f"@@ -{start},0 +{start},{len(lines)} @@\n" + "\n".join(lines) + "\n"
    )


@pytest.mark.parametrize(
    ("line", "kind", "secret"),
    [
        (f'+AWS_ACCESS_KEY_ID = "{AWS_KEY_ID}"', "aws-access-key-id", AWS_KEY_ID),
        (f"+aws_secret_access_key={AWS_SECRET}", "aws-secret-access-key", AWS_SECRET),
        (f"+token: {GITHUB_PAT}", "github-token", GITHUB_PAT),
        (f"+client = Anthropic(api_key='{ANTHROPIC_KEY}')", "anthropic-api-key", None),
        (f"+OPENAI_API_KEY={OPENAI_KEY}", "openai-api-key", OPENAI_KEY),
        (f'+stripe.api_key = "{STRIPE_KEY}"', "stripe-secret-key", STRIPE_KEY),
        (f"+SLACK={SLACK_TOKEN}", "slack-token", SLACK_TOKEN),
        (f"+  maps_key: {GOOGLE_KEY}", "google-api-key", GOOGLE_KEY),
        (f"+Authorization: Bearer {JWT}", "jwt", JWT),
        ('+  "password": "hunter2hunter2",', "assigned-secret", "hunter2hunter2"),
        ("+DB_PASSWORD=s3cr3t-Pa55word", "assigned-secret", "s3cr3t-Pa55word"),
        ("+export API_TOKEN=abcdef123456", "assigned-secret", "abcdef123456"),
    ],
)
def test_known_secret_formats_are_masked(line: str, kind: str, secret) -> None:
    result = redact_secrets(_diff("config.py", [line]))
    assert [f.kind for f in result.findings] == [kind]
    assert f"[REDACTED:{kind}]" in result.text
    assert ANTHROPIC_KEY not in result.text
    if secret:
        assert secret not in result.text


def test_only_the_secret_part_of_an_assignment_is_masked() -> None:
    result = redact_secrets(_diff("settings.py", ['+DB_PASSWORD = "hunter2hunter2"']))
    assert '+DB_PASSWORD = "[REDACTED:assigned-secret]"' in result.text


def test_url_credentials_keep_the_user_and_host() -> None:
    line = "+DATABASE_URL=postgres://app:Sup3rS3cret@db.internal:5432/app"
    result = redact_secrets(_diff(".env", [line]))
    assert "postgres://app:[REDACTED:url-credentials]@db.internal" in result.text
    assert "Sup3rS3cret" not in result.text


@pytest.mark.parametrize(
    "line",
    [
        '+password = "changeme-example"',
        '+api_key = "${API_KEY}"',
        '+token = os.environ["TOKEN"]',
        "+ANTHROPIC_API_KEY=sk-ant-...",
        '+password = "<your password>"',
        "+AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE",
        "+postgres://user:${DB_PASS}@localhost/db",
        '+tokenizer = "bert-base-uncased"',
        '+max_tokens = "1024"',
        "+password = short",
        "+def rotate_secret(secret_id: str) -> None:",
    ],
)
def test_placeholders_and_ordinary_code_are_left_alone(line: str) -> None:
    diff = _diff("app.py", [line])
    result = redact_secrets(diff)
    assert result.findings == ()
    assert result.text == diff


def test_private_key_block_is_masked_from_begin_to_end() -> None:
    begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end = "-----END " + "RSA PRIVATE KEY-----"
    diff = _diff(
        "deploy/id_rsa",
        [f"+{begin}", "+MIIEowIBAAKCAQEAx4body", "+moreKeyMaterial==", f"+{end}"],
    ) + _diff("README.md", ["+Deploy notes"])
    result = redact_secrets(diff)
    assert result.findings == (Finding("deploy/id_rsa", 1, "private-key"),)
    assert "MIIEow" not in result.text and "moreKeyMaterial" not in result.text
    assert result.text.count("[REDACTED:private-key]") == 4
    assert "+Deploy notes" in result.text


def test_private_key_on_one_line_keeps_the_rest_of_the_line() -> None:
    key = "-----BEGIN " + "PRIVATE KEY-----\\nMIIEvQ\\n-----END " + "PRIVATE KEY-----"
    result = redact_secrets(_diff("cfg.json", [f'+  "key": "{key}",']))
    assert '+  "key": "[REDACTED:private-key]",' in result.text
    assert len(result.findings) == 1


def test_context_and_removed_lines_are_scanned_with_locations() -> None:
    diff = (
        "diff --git a/app.env b/app.env\n"
        "--- a/app.env\n"
        "+++ b/app.env\n"
        "@@ -10,3 +10,3 @@\n"
        f" GITHUB_TOKEN={GITHUB_PAT}\n"
        f"-OLD={AWS_KEY_ID}\n"
        "+NEW=value\n"
        "\n"
        f"+SLACK={SLACK_TOKEN}\n"
        "\\ No newline at end of file\n"
    )
    result = redact_secrets(diff)
    assert result.findings == (
        Finding("app.env", 10, "github-token"),
        Finding("app.env", None, "aws-access-key-id"),
        Finding("app.env", 13, "slack-token"),
    )
    assert GITHUB_PAT not in result.text and AWS_KEY_ID not in result.text
    assert "\\ No newline at end of file\n" in result.text


def test_deleted_file_is_reported_under_its_old_path() -> None:
    diff = (
        "diff --git a/old.env b/old.env\n"
        "deleted file mode 100644\n"
        "--- a/old.env\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        f"-KEY={STRIPE_KEY}\n"
    )
    assert redact_secrets(diff).findings == (
        Finding("old.env", None, "stripe-secret-key"),
    )


def test_quoted_paths_are_unquoted_in_findings() -> None:
    diff = (
        'diff --git "a/my dir/\\t.env" "b/my dir/\\t.env"\n'
        '--- "a/my dir/\\t.env"\n'
        '+++ "b/my dir/\\t.env"\n'
        "@@ -0,0 +1 @@\n"
        f"+KEY={SLACK_TOKEN}\n"
    )
    finding = redact_secrets(diff).findings[0]
    assert finding.path == "my dir/\\t.env"


def test_headers_are_never_rewritten() -> None:
    diff = _diff("password_token_secret.txt", ["+nothing here"])
    assert redact_secrets(diff).text == diff


def test_warning_names_kinds_and_places_but_not_values() -> None:
    lines = [f"+K{i}={GITHUB_PAT}" for i in range(5)]
    result = redact_secrets(_diff("keys.env", lines, start=7))
    warning = result.warning()
    assert warning.startswith("Warning: Masked 5 likely secrets")
    assert "github-token in keys.env:7" in warning
    assert "and 2 more" in warning
    assert GITHUB_PAT not in warning
    single = redact_secrets(_diff("a.env", [f"+K={GITHUB_PAT}"])).warning()
    assert "1 likely secret " in single


def test_draft_message_never_sends_the_secret(fake_anthropic_client) -> None:
    diff = _diff("settings.py", [f'+AWS_ACCESS_KEY_ID = "{AWS_KEY_ID}"'])
    draft_message(diff, Config(), client_factory=lambda: fake_anthropic_client)
    sent = str(fake_anthropic_client.calls[0]["messages"])
    assert AWS_KEY_ID not in sent
    assert "[REDACTED:aws-access-key-id]" in sent


def test_cli_warns_and_still_commits(temp_git_repo, monkeypatch) -> None:
    (temp_git_repo / ".env").write_text(f"GITHUB_TOKEN={GITHUB_PAT}\n")
    subprocess.run(["git", "add", ".env"], cwd=temp_git_repo, check=True)
    monkeypatch.setattr("aicommit.cli.draft_message", lambda diff, config: "chore: x")
    result = CliRunner().invoke(main, ["--yes", "--no-color"])
    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "Warning: Masked 1 likely secret" in output
    assert "github-token in .env:1" in output
    assert GITHUB_PAT not in result.output
    assert "Committed" in result.output


def test_cli_is_silent_without_secrets(temp_git_repo, monkeypatch) -> None:
    monkeypatch.setattr("aicommit.cli.draft_message", lambda diff, config: "chore: x")
    result = CliRunner().invoke(main, ["--dry-run"])
    assert result.exit_code == 0
    assert "Masked" not in result.output
