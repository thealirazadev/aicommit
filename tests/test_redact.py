"""Tests for masking likely secrets in a staged diff before it is sent.

Token-shaped strings are assembled at runtime so this file never contains
anything a secret scanner would flag.
"""

from __future__ import annotations

import subprocess
import time

import pytest
from click.testing import CliRunner

from aicommit.cli import main
from aicommit.config import Config
from aicommit.redact import Finding, redact_secrets

AWS_KEY_ID = "AKIA" + "Q7ZXR4PLM2NB8VWT"
AWS_SECRET = "wJalrXUtnFEMIK7MDENGbPxRfiCY" + "9Kq2LmNoPq4R"
GITHUB_PAT = "ghp" + "_" + "R4nd0mL00k1ngT0k3nV4lu3Abcdefghijklm"
ANTHROPIC_KEY = "sk-" + "ant-api03-" + "Zx9" * 10
OPENAI_KEY = "sk-" + "proj-" + "Ab1" * 14
STRIPE_KEY = "sk_" + "live_" + "51HqLtq2" * 3
SLACK_TOKEN = "xox" + "b-1234567890-abcdefghijkl"
GOOGLE_KEY = "AIza" + "SyD" + "k7Q2" * 8
OPAQUE_TOKEN = "q8Zr" + "T2vLx9" * 5
STRIPE_TEST_KEY = "sk_" + "test_" + "51HqLtq2" * 3
PYPI_TOKEN = "pypi-" + "AgEIcHlwaS5vcmc" + "Qk7zR2" * 8
NPM_UUID_TOKEN = "4f6b1c2e-8a3d-" + "4e9f-b1c2-3d4e5f6a7b8c"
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
        (
            f"+curl -H 'Authorization: Bearer {OPAQUE_TOKEN}' https://api.test",
            "bearer-token",
            OPAQUE_TOKEN,
        ),
        ('+  "password": "hunter2hunter2",', "assigned-secret", "hunter2hunter2"),
        ("+DB_PASSWORD=s3cr3t-Pa55word", "assigned-secret", "s3cr3t-Pa55word"),
        ("+export API_TOKEN=abcdef123456", "assigned-secret", "abcdef123456"),
        (f"+s = Stripe('{STRIPE_TEST_KEY}')", "stripe-secret-key", STRIPE_TEST_KEY),
        (f"+password = {PYPI_TOKEN}", "pypi-token", PYPI_TOKEN),
        (
            f"+//registry.npmjs.org/:_authToken={NPM_UUID_TOKEN}",
            "npm-registry-auth",
            NPM_UUID_TOKEN,
        ),
        ("+SECRET_KEY = 'q8x!k2m9qz@w3e4r5'", "assigned-secret", "q8x!k2m9qz@w3e4r5"),
        ('+aws_secret_key = "Zq8vB2nM4kL6pR0t"', "assigned-secret", "Zq8vB2nM4kL6pR0t"),
    ],
)
def test_known_secret_formats_are_masked(line: str, kind: str, secret) -> None:
    result = redact_secrets(_diff("config.py", [line]))
    assert [f.kind for f in result.findings] == [kind]
    assert f"[REDACTED:{kind}]" in result.text
    assert ANTHROPIC_KEY not in result.text
    if secret:
        assert secret not in result.text


@pytest.mark.parametrize(
    "line",
    [
        "+" + "a" * 20_000,  # one long identifier-like run
        "+" + "x.y-" * 5_000,  # minified code
        "+" + "AB" * 10_000 + 'secret = "hunter2hunter2"',
    ],
    ids=["identifier", "minified", "secret-at-the-end"],
)
def test_long_minified_lines_are_scanned_in_linear_time(line: str) -> None:
    # A minified bundle has lines of hundreds of kilobytes; a pattern that backtracks
    # over the whole line from every position took minutes on 20 KB.
    started = time.perf_counter()
    result = redact_secrets(_diff("bundle.js", [line]))
    assert time.perf_counter() - started < 2
    assert "hunter2hunter2" not in result.text


def test_secret_names_with_prefixes_are_still_found() -> None:
    lines = [
        '+db.admin_password = "hunter2hunter2"',
        "+config.client-secret: 'abcdefgh12345678'",
        '+MY_APP_API_KEY := "k3yk3yk3yk3y"',
    ]
    result = redact_secrets(_diff("settings.py", lines))
    assert [f.kind for f in result.findings] == ["assigned-secret"] * 3
    assert '+db.admin_password = "[REDACTED:assigned-secret]"' in result.text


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
        "+# Requests carry a bearer authentication_header_value from the session.",
        '+headers["Authorization"] = f"Bearer {token}"',
        "+curl -H 'Authorization: Bearer YOUR_TOKEN_12345678901234' https://api.test",
        "+//registry.npmjs.org/:_authToken=${NPM_TOKEN}",
        '+secret_key_path = "/etc/app/secret.key"',
    ],
)
def test_placeholders_and_ordinary_code_are_left_alone(line: str) -> None:
    diff = _diff("app.py", [line])
    result = redact_secrets(diff)
    assert result.findings == ()
    assert result.text == diff


@pytest.mark.parametrize(
    "separator", ["\x0c", "\x0b", "\x1c", "\x85", "\u2028", "\u2029"]
)
def test_a_secret_after_a_form_feed_or_line_separator_is_masked(separator: str) -> None:
    # str.splitlines broke the line there, and the piece after it, having no +/- prefix,
    # was passed through unscanned.
    diff = _diff("app.py", [f'+x = 1{separator}password = "hunter2hunter2"', "+y = 2"])
    result = redact_secrets(diff)
    assert "hunter2hunter2" not in result.text
    assert [(f.kind, f.line, f.added) for f in result.findings] == [
        ("assigned-secret", 1, True)
    ]
    assert result.text.count("\n") == diff.count("\n")


def test_private_key_block_is_masked_from_begin_to_end() -> None:
    begin = "-----BEGIN " + "RSA PRIVATE KEY-----"
    end = "-----END " + "RSA PRIVATE KEY-----"
    diff = _diff(
        "deploy/id_rsa",
        [f"+{begin}", "+MIIEowIBAAKCAQEAx4body", "+moreKeyMaterial==", f"+{end}"],
    ) + _diff("README.md", ["+Deploy notes"])
    result = redact_secrets(diff)
    assert result.findings == (Finding("deploy/id_rsa", 1, "private-key", True),)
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
        Finding("app.env", 13, "slack-token", added=True),
    )
    assert result.added == (Finding("app.env", 13, "slack-token", added=True),)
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


def _stage(repo, name: str, content: str) -> None:
    (repo / name).write_text(content)
    subprocess.run(["git", "add", name], cwd=repo, check=True)


def _commit_all(repo) -> None:
    subprocess.run(["git", "commit", "-q", "-m", "chore: base"], cwd=repo, check=True)


def _record_drafts(monkeypatch) -> list[str]:
    sent: list[str] = []

    def fake_draft(diff, config, **_kwargs):
        sent.append(diff)
        return "chore: x"

    monkeypatch.setattr("aicommit.cli.draft_message", fake_draft)
    return sent


def _head_count(repo) -> int:
    result = subprocess.run(
        ["git", "rev-list", "--count", "--all"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    return int(result.stdout.strip() or 0)


def test_cli_never_sends_the_secret_to_any_draft(temp_git_repo, monkeypatch) -> None:
    _stage(temp_git_repo, "settings.py", f'AWS_ACCESS_KEY_ID = "{AWS_KEY_ID}"\n')
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--no-color"], input="r\na\n")
    assert result.exit_code == 0, result.output
    assert len(sent) == 2
    for diff in sent:
        assert AWS_KEY_ID not in diff
        assert "[REDACTED:aws-access-key-id]" in diff


def test_cli_interactive_warns_and_still_commits(temp_git_repo, monkeypatch) -> None:
    _stage(temp_git_repo, ".env", f"GITHUB_TOKEN={GITHUB_PAT}\n")
    _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--no-color"], input="a\n")
    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "Warning: Masked 1 likely secret" in output
    assert "github-token in .env:1" in output
    assert GITHUB_PAT not in result.output
    assert "Committed" in result.output


def test_cli_yes_refuses_an_added_secret_before_drafting(
    temp_git_repo, monkeypatch
) -> None:
    _stage(temp_git_repo, ".env", f"GITHUB_TOKEN={GITHUB_PAT}\n")
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--yes", "--no-color"])
    assert result.exit_code == 9, result.output
    output = " ".join(result.output.split())
    assert "Error: Refusing to commit with --yes: 1 likely secret" in output
    assert "github-token in .env:1" in output
    assert "--allow-secrets" in output
    assert GITHUB_PAT not in result.output
    assert sent == []
    assert _head_count(temp_git_repo) == 0


def test_cli_yes_with_allow_secrets_commits(temp_git_repo, monkeypatch) -> None:
    _stage(temp_git_repo, ".env", f"GITHUB_TOKEN={GITHUB_PAT}\n")
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--yes", "--allow-secrets", "--no-color"])
    assert result.exit_code == 0, result.output
    assert "Warning: Masked 1 likely secret" in " ".join(result.output.split())
    assert "Committed" in result.output
    assert GITHUB_PAT not in sent[0]


def test_cli_yes_is_not_blocked_by_secrets_outside_added_lines(
    temp_git_repo, monkeypatch
) -> None:
    # The token is already committed; this change only edits a line next to it
    # and removes another, so committing records no new secret.
    _stage(temp_git_repo, "app.env", f"TOKEN={GITHUB_PAT}\nOLD={SLACK_TOKEN}\nA=1\n")
    _commit_all(temp_git_repo)
    _stage(temp_git_repo, "app.env", f"TOKEN={GITHUB_PAT}\nA=2\n")
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--yes", "--no-color"])
    assert result.exit_code == 0, result.output
    assert "Warning: Masked 2 likely secrets" in " ".join(result.output.split())
    assert "Committed" in result.output
    assert GITHUB_PAT not in sent[0] and SLACK_TOKEN not in sent[0]


def test_cli_yes_blocks_a_secret_past_the_size_budget(
    temp_git_repo, monkeypatch
) -> None:
    _stage(temp_git_repo, "big.txt", "filler line\n" * 5000)
    _stage(temp_git_repo, "zz.env", f"GITHUB_TOKEN={GITHUB_PAT}\n")
    monkeypatch.setattr(
        "aicommit.cli.load_config", lambda **kwargs: Config(max_diff_bytes=2000)
    )
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--yes", "--no-color"])
    assert result.exit_code == 9, result.output
    assert "github-token in zz.env:1" in " ".join(result.output.split())
    assert sent == []


def test_cli_no_redact_sends_the_diff_as_staged(temp_git_repo, monkeypatch) -> None:
    _stage(temp_git_repo, ".env", f"GITHUB_TOKEN={GITHUB_PAT}\n")
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--dry-run", "--no-redact", "--no-color"])
    assert result.exit_code == 0, result.output
    assert GITHUB_PAT in sent[0]
    output = " ".join(result.output.split())
    assert "Warning: Sent the diff with 1 likely secret unmasked" in output
    assert GITHUB_PAT not in result.output


def test_cli_no_redact_still_blocks_yes(temp_git_repo, monkeypatch) -> None:
    _stage(temp_git_repo, ".env", f"GITHUB_TOKEN={GITHUB_PAT}\n")
    sent = _record_drafts(monkeypatch)
    result = CliRunner().invoke(main, ["--yes", "--no-redact", "--no-color"])
    assert result.exit_code == 9, result.output
    assert sent == []


def test_cli_is_silent_without_secrets(temp_git_repo, monkeypatch) -> None:
    monkeypatch.setattr("aicommit.cli.draft_message", lambda diff, config: "chore: x")
    result = CliRunner().invoke(main, ["--dry-run"])
    assert result.exit_code == 0
    assert "Masked" not in result.output


@pytest.mark.parametrize(
    ("path", "line"),
    [
        (
            "src/main/resources/application.properties",
            "+spring.datasource.password=Sup3rS3cret9",
        ),
        ("config/app.yml", "+  password: Sup3rS3cret9"),
        ("setup.cfg", "+db_password = Sup3rS3cret9"),
        (".env.local", "+api_token=Sup3rS3cret9"),
        ("config/app.yml", "+  secret_key: Sup3rS3cret9"),
    ],
)
def test_unquoted_secrets_in_config_files_are_masked(path: str, line: str) -> None:
    result = redact_secrets(_diff(path, [line]))
    assert [f.kind for f in result.findings] == ["assigned-secret"]
    assert "Sup3rS3cret9" not in result.text


@pytest.mark.parametrize(
    "line",
    [f"+_authToken={NPM_UUID_TOKEN}", "+_auth = dXNlcjpwYXNzd29yZDEyMw=="],
)
def test_unscoped_npmrc_credentials_are_masked_in_npmrc_only(line: str) -> None:
    secret = line.split("=", 1)[1].strip()
    masked = redact_secrets(_diff("web/.npmrc", [line]))
    assert [f.kind for f in masked.findings] == ["npm-registry-auth"]
    assert secret not in masked.text
    code = _diff("app.py", ["+_auth = AuthHandler(config)"])
    assert redact_secrets(code).text == code


@pytest.mark.parametrize(
    ("path", "line"),
    [
        ("app.py", "+password = Sup3rS3cret9"),
        ("app.py", "+token = request.headers_token"),
        ("config.yml", "+password: ${DB_PASSWORD}"),
        ("config.yml", "+token_url: https://auth.test/token"),
        ("config.yml", "+password: /run/secrets/db_pass"),
        ("config.yml", "+access_token: two words"),
    ],
)
def test_unquoted_values_outside_config_files_or_not_secret_are_left(
    path: str, line: str
) -> None:
    diff = _diff(path, [line])
    result = redact_secrets(diff)
    assert result.findings == ()
    assert result.text == diff
