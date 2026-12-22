# Security policy

## Supported versions

Only the latest release (0.1.0, the version in `pyproject.toml`) on `main` receives security
fixes.

## Reporting a vulnerability

Please do not open a public issue. Use GitHub's private vulnerability reporting
(Security tab, "Report a vulnerability") or email thealirazadev@gmail.com with the
steps to reproduce. You should get a reply within 72 hours.

## How aicommit protects your key and your code

- The Anthropic API key is read only from the `ANTHROPIC_API_KEY` environment variable. The
  tool exits with a clear error when it is missing or invalid.
- The staged diff is sent to the Anthropic API to draft the message, so that content leaves
  your machine. Do not run it on changes you are not allowed to send to that service.
- Likely secrets in the diff are masked before every request: well-known token formats (AWS,
  GitHub, GitLab, Slack, Stripe live and test, Google, npm, PyPI, OpenAI and Anthropic keys,
  JWTs), `.npmrc` registry credentials, private key blocks, passwords in URLs, and quoted
  values assigned to names such as `password`, `api_key`, `secret_key` or `client_secret`. Added, removed and context lines are all scanned, and the
  model sees `[REDACTED:<kind>]` instead. The staged files are not changed, so aicommit also
  prints a `Warning:` naming the kind and `file:line` of each finding (never the value)
  before anything is committed. The whole staged diff is scanned, before any size limit
  cuts it. Detection is pattern based: treat it as a safety net, not a guarantee.
- With `--yes` there is no prompt to read that warning at, so a likely secret on an added
  line stops the run before the API is called: nothing is drafted or committed, the error
  names each finding, and aicommit exits with code 9. Pass `--allow-secrets` when the
  findings are known to be safe (test fixtures, for example). Secrets only on context or
  removed lines do not block, since the commit records nothing new for them.
- `--no-redact` sends the diff without masking, for diffs the masking gets in the way of.
  Findings are still reported, and still block `--yes`.
- Oversized diffs are cut to `max_diff_bytes` (100,000 bytes by default) before they are sent,
  which bounds how much of a change is transmitted in one request.
- Nothing is committed until you accept a draft, or pass `--yes` to accept the first one.
  `--dry-run` prints the draft and never creates a commit.
- Logging is structured and quiet by default; `--verbose` adds debug detail on stderr.
