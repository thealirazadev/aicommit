"""Find likely secrets in a staged diff and mask them before the diff is sent.

The whole diff goes to the Anthropic API, so a key staged by mistake, or one
sitting in the context lines around a change, would leave the machine with it.
Every content line (added, removed and context) is scanned with patterns for
well-known token formats, private key blocks, credentials in URLs and quoted
values assigned to names such as `password` or `api_key` (unquoted ones too, in
YAML, INI, `.properties` and `.env` files). Matches are replaced
with `[REDACTED:<kind>]`; the staged files themselves are never changed.

The patterns favour precision: a missed secret is still sent, but a false
positive only hides a harmless string from the model.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from aicommit.errors import SecretsStagedError

_FILE_HEADER = "diff --git "
_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# (kind, pattern). A pattern with a `secret` group masks only that group.
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("anthropic-api-key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    (
        "openai-api-key",
        re.compile(r"\bsk-(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{32,}"),
    ),
    ("aws-access-key-id", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}\b")),
    (
        "github-token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_\w{22,})"),
    ),
    ("gitlab-token", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}")),
    ("slack-token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    (
        "slack-webhook",
        re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]{20,}"),
    ),
    # Test-mode keys too: they still read and write the account's test data.
    ("stripe-secret-key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("google-api-key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}")),
    ("npm-token", re.compile(r"\bnpm_[A-Za-z0-9]{36}\b")),
    ("pypi-token", re.compile(r"\bpypi-[A-Za-z0-9_-]{50,}")),
    # `.npmrc` registry credentials: `//registry.example/:_authToken=...`, and the older
    # `_auth` and `_password` (base64) forms. Older npm tokens are bare UUIDs, which no
    # prefix pattern above recognizes.
    (
        "npm-registry-auth",
        re.compile(
            r"(?i):_(?:authToken|auth|password)\s*=\s*"
            r"(?P<secret>[^\s\"'`$#][^\s\"'`#]{7,})"
        ),
    ),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    # An opaque token after `Bearer`, as in an Authorization header or a curl
    # line. Requiring a digit keeps prose like "bearer authentication_scheme" out.
    (
        "bearer-token",
        re.compile(
            r"(?i)\bbearer\s+(?P<secret>(?=[A-Za-z._~+/=-]*[0-9])[A-Za-z0-9._~+/=-]{20,})"
        ),
    ),
    # The scheme is bounded: unbounded, every position of a long dotted run
    # (minified code) re-scanned the rest of the line, which is quadratic.
    (
        "url-credentials",
        re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]{0,31}://[^\s:/@]+:(?P<secret>[^\s@/]+)@"),
    ),
    (
        "aws-secret-access-key",
        re.compile(
            r"(?i)aws_?secret_?access_?key[\"']?\s*[:=]\s*[\"']?"
            r"(?P<secret>[A-Za-z0-9/+=]{40})\b"
        ),
    ),
    # `password = "..."`, `"apiKey": "..."`, `client_secret => '...'`: a quoted
    # literal of 8+ characters assigned to a name that ends in a secret-ish word.
    # The match starts at that word, not at the start of the name: only the
    # value is masked, and a leading `[\w.-]*` made every position of a long
    # identifier-like run (minified code) re-scan the rest of the line.
    (
        "assigned-secret",
        re.compile(
            r"(?i)(?:password|passwd|secret|secret_?key|token|api_?key|apikey|"
            r"access_?key|private_?key|auth_?key|credentials?)[\"']?\s*"
            r"(?::=|=>|[:=])\s*(?P<quote>[\"'`])(?P<secret>[^\"'`\s]{8,})(?P=quote)"
        ),
    ),
    # `.env` style: `DB_PASSWORD=hunter2hunter2` with no quotes.
    (
        "assigned-secret",
        re.compile(
            r"^\s*(?:export\s+)?[A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_KEY|"
            r"ACCESS_KEY|PRIVATE_KEY)[A-Z0-9_]*\s*=\s*(?P<secret>[^\s\"'`#$][^\s#]{7,})"
        ),
    ),
)

# `password: s3cr3t...` or `db.password=s3cr3t...` with no quotes, in config files only:
# YAML, INI and .properties values need none, while in code the same shape is usually an
# expression (`token = request.token`). The key must end with the secret word and the
# value must be the rest of the line.
_CONFIG_ASSIGNMENT = re.compile(
    r"(?i)^\s*[\w.-]*(?:password|passwd|secret|secret_?key|token|api_?key|apikey|access_?key|"
    r"private_?key|auth_?key)\s*[:=]\s*(?P<secret>[^\s\"'`#/.][^\s#]{7,})\s*$"
)
_CONFIG_SUFFIXES = (".yml", ".yaml", ".ini", ".cfg", ".conf", ".properties", ".env")
# The same `.npmrc` keys unscoped (`_authToken=...`, for the default registry), only in
# a file named .npmrc: in code, `_auth = AuthHandler(config)` is a plain assignment.
_NPMRC_ASSIGNMENT = re.compile(
    r"(?i)^\s*_(?:authToken|auth|password)\s*=\s*(?P<secret>[^\s\"'`$#][^\s\"'`#]{7,})"
)

_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")
_KEY_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----")

# Values that are obviously documentation, templates or references to elsewhere.
_PLACEHOLDER = re.compile(
    r"(?i)example|placeholder|changeme|dummy|redacted|your[_-]|xxxx|\*\*\*\*|"
    r"\.\.\.|<[^>]*>|\$\{|\{\{|%\(|process\.env|os\.environ|getenv"
)


@dataclass(frozen=True)
class Finding:
    """A likely secret: the file, its line in the staged version, and its kind.

    `line` is `None` for a removed line, which has no place in the new file.
    `added` is true only for a `+` line, the one kind of line a commit would
    newly write into history; context lines are already committed and removed
    lines go away. The secret itself is never stored.
    """

    path: str
    line: int | None
    kind: str
    added: bool = False

    def location(self) -> str:
        return f"{self.path}:{self.line}" if self.line is not None else self.path


@dataclass(frozen=True)
class RedactedDiff:
    """The diff with likely secrets masked, and where they were found."""

    text: str
    findings: tuple[Finding, ...] = ()

    @property
    def added(self) -> tuple[Finding, ...]:
        """Findings on added lines: what committing this diff would record."""
        return tuple(finding for finding in self.findings if finding.added)

    def refuse_added(self) -> None:
        """Raise `SecretsStagedError` if committing would record a finding."""
        if self.added:
            raise SecretsStagedError(len(self.added), describe_findings(self.added))

    def warning(self, limit: int = 3, *, masked: bool = True) -> str:
        """One line for the user; names kinds and locations, never values.

        `masked=False` words it for a run that sent the diff unmasked.
        """
        count = len(self.findings)
        noun = "secret" if count == 1 else "secrets"
        lead = (
            f"Masked {count} likely {noun} before sending the diff"
            if masked
            else f"Sent the diff with {count} likely {noun} unmasked"
        )
        return (
            f"Warning: {lead}: {describe_findings(self.findings, limit)}. The "
            "staged files are unchanged; unstage anything that should not be "
            "committed."
        )


def describe_findings(findings: tuple[Finding, ...], limit: int = 3) -> str:
    """`kind in path:line` for the first `limit` findings, then a count."""
    shown = ", ".join(
        f"{finding.kind} in {finding.location()}" for finding in findings[:limit]
    )
    more = len(findings) - limit
    if more > 0:
        shown += f" and {more} more"
    return shown


def _mask(kind: str) -> str:
    return f"[REDACTED:{kind}]"


def _replacer(kind: str, hits: list[str]) -> Callable[[re.Match[str]], str]:
    def replace(match: re.Match[str]) -> str:
        secret_group = "secret" if "secret" in match.re.groupindex else 0
        value = match.group(secret_group)
        if _PLACEHOLDER.search(value):
            return match.group(0)
        hits.append(kind)
        start, end = match.span(secret_group)
        offset = match.start()
        whole = match.group(0)
        return whole[: start - offset] + _mask(kind) + whole[end - offset :]

    return replace


def _is_config_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return name.endswith(_CONFIG_SUFFIXES) or name.startswith(".env")


def _is_npmrc(path: str) -> bool:
    return path.rsplit("/", 1)[-1].lower() == ".npmrc"


def _redact_content(
    content: str, config_file: bool = False, npmrc: bool = False
) -> tuple[str, list[str]]:
    """Mask every token in one line's content; return it and the kinds found."""
    hits: list[str] = []
    for kind, pattern in _TOKEN_PATTERNS:
        content = pattern.sub(_replacer(kind, hits), content)
    if config_file:
        content = _CONFIG_ASSIGNMENT.sub(_replacer("assigned-secret", hits), content)
    if npmrc:
        content = _NPMRC_ASSIGNMENT.sub(_replacer("npm-registry-auth", hits), content)
    return content, hits


def _path_from_header(line: str) -> str:
    """Best-effort path from `+++ b/path` / `--- a/path`."""
    path = line[4:].strip()
    if len(path) >= 2 and path[0] == path[-1] == '"':
        path = path[1:-1]
    return path[2:] if path[:2] in ("a/", "b/") else path


def diff_lines(text: str) -> list[str]:
    """The lines of a diff, split on newlines only, each keeping its line ending.

    `str.splitlines` also breaks at form feeds, vertical tabs, `\\x1c`-`\\x1e`,
    `\\x85` and U+2028/U+2029, which can all sit inside one line of a staged
    file. The piece after one has no `+`, `-` or space prefix, so it was taken
    for a non-content line and sent unscanned, secrets included.
    """
    lines = text.split("\n")
    split = [line + "\n" for line in lines[:-1]]
    if lines[-1]:
        split.append(lines[-1])
    return split


def redact_secrets(diff: str) -> RedactedDiff:
    """Return `diff` with likely secrets masked, and a finding for each one.

    Only content lines inside hunks are scanned and rewritten; file headers
    are left as they are. A private key block is masked from its BEGIN line to
    its END line, and counted once.
    """
    out: list[str] = []
    findings: list[Finding] = []
    path = ""
    in_hunk = False
    in_key = False
    new_line = 0
    for raw in diff_lines(diff):
        line = raw.rstrip("\r\n")
        ending = raw[len(line) :]
        if line.startswith(_FILE_HEADER):
            path, in_hunk, in_key = line[len(_FILE_HEADER) :], False, False
            out.append(raw)
            continue
        hunk = _HUNK_HEADER.match(line)
        if hunk:
            in_hunk, new_line = True, int(hunk.group(1))
            out.append(raw)
            continue
        if not in_hunk:
            if line.startswith(("+++ ", "--- ")):
                candidate = _path_from_header(line)
                if candidate != "/dev/null":
                    path = candidate
            out.append(raw)
            continue
        if line and line[0] not in "+- ":
            # "\ No newline at end of file" and anything else that is not content.
            out.append(raw)
            continue
        # A blank line inside a hunk is a context line whose space was stripped.
        prefix, content = (line[0], line[1:]) if line else (" ", "")
        number = None if prefix == "-" else new_line
        if prefix != "-":
            new_line += 1

        if in_key:
            if _KEY_END.search(content):
                in_key = False
            out.append(prefix + _mask("private-key") + ending)
            continue
        begin = _KEY_BEGIN.search(content)
        if begin:
            findings.append(Finding(path, number, "private-key", prefix == "+"))
            end = _KEY_END.search(content, begin.end())
            tail = content[end.end() :] if end else ""
            in_key = end is None
            content = content[: begin.start()] + _mask("private-key") + tail
        content, kinds = _redact_content(
            content, _is_config_file(path), _is_npmrc(path)
        )
        findings.extend(Finding(path, number, kind, prefix == "+") for kind in kinds)
        out.append(raw if content == line[1:] else prefix + content + ending)
    return RedactedDiff("".join(out), tuple(findings))
