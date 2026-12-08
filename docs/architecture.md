# Architecture — aicommit

## Flow

```
[git.py]     find the repo root; load .env from it
[config.py]  resolve Config (defaults < file < env < flags)
        |
        v
[gitstate.py]  rebase / am / merge / cherry-pick / revert in progress? --> exit 8
               (skipped with --allow-in-progress)
        |
        v
[git.py]  read staged diff (git diff --cached, plain text, whole index)
        |                   ---- not a repo? --> friendly error, exit 4
        |                   ---- empty? ------> friendly error, exit 3
        v
[redact.py]  scan the whole diff for likely secrets
        |          +-- --yes and a secret on an added line (no --allow-secrets) --> exit 9
        |          +-- mask them in the text that is sent (unless --no-redact); warn
        v
[diffbudget.py]  collapse lockfiles and generated/minified files to a summary line;
        |        share max_diff_bytes between the remaining files; warn if cut
        v
[prompt.py]  build system + user prompt from the diff (+ optional type/scope)
        |
        v
[model.py]  call the Anthropic Messages API (spinner while waiting)
        |          |
        |          +-- auth error -----> friendly error, exit 5
        |          +-- network/429/5xx/timeout/unknown model/empty draft --> friendly error, exit 6
        v
[conventional.py]  clean + normalize the subject; enforce --type/--scope
        |
        v
[message.py]  present the draft
        |
        v
   prompt: [a]ccept / [e]dit / [r]egenerate [note] / [q]uit
        |        |            |                  |
     accept    edit        regenerate           quit --> exit 130 (no commit)
        |        |            |
        |     $EDITOR      back to model.py with the turned-down drafts and notes
        |        |            |
        |        +----- re-present ---------+
        v
[git.py]  git commit -F <message>  ---- commit failed? --> save message to .git/AICOMMIT_MSG,
        |                                              friendly error naming it, exit 7
        |
        v
   success, exit 0
```

`--reuse` takes the message saved by a failed commit instead of calling the model; a successful commit removes the saved file.
`--dry-run` stops after drafting and prints the draft (exit 0, no prompt, no commit).
`--yes` skips the prompt and commits the first draft (after `--edit`, if given).
An empty message saved from the editor and a bad config file exit 1; an empty draft from the model is an API error (exit 6).

## Folder / file tree

```
aicommit/
  README.md
  CHANGELOG.md
  pyproject.toml            packaging, deps, [project.scripts] aicommit = "aicommit.cli:main"
  uv.lock                   committed lockfile
  .env.example
  docs/                     this documentation set
  src/
    aicommit/
      __init__.py           __version__ defined here
      __main__.py           enables `python -m aicommit`, calls cli.main
      cli.py                click command, flags, top-level orchestration and exit codes
      config.py             load/merge config (defaults < file < env < flags); Config dataclass; .env loader
      git.py                subprocess wrappers: repo root, staged diff, diffstat, commit, linguist-generated lookup
      gitstate.py           detect a rebase, am, merge, cherry-pick or revert in progress
      redact.py             find likely secrets in the diff; mask them; refuse --yes on added ones
      diffbudget.py         split the diff per file; collapse lockfiles/generated files; fit max_diff_bytes
      prompt.py             build the system + user prompt; the model instructions live here
      model.py              Anthropic client wrapper; draft_message(); maps SDK errors -> app errors
      message.py            present via rich; accept/edit/regenerate/quit prompt; $EDITOR
      conventional.py       parse and normalize the subject; enforce --type/--scope on drafts
      errors.py             AicommitError hierarchy carrying (message, exit_code, detail)
      logging.py            configure logging; quiet vs verbose; structured logs behind --verbose
  tests/
    conftest.py             fixtures: fake Anthropic client, temp git repos
    fixtures/               sample diffs used across tests
    test_*.py               one file per module; test_cli.py runs the command end to end
                            through click's CliRunner with the API mocked
```

Rationale for the `src/` layout: it prevents the tests from importing the package from the working tree by accident, which catches packaging mistakes (a missing module won't be found unless it's actually installed). Standard for distributable CLIs.

## Tech stack with rationale

- **Python 3.10+** — broad availability; 3.10 gives `match`/structural pattern matching and modern typing. Ships everywhere developers already have git.
- **click** — mature, dependency-light CLI framework with a built-in test runner (`CliRunner`), `$EDITOR` integration (`click.edit`), and `click.confirm`/`click.prompt`. Chosen over Typer to keep the dependency surface small and the behavior explicit. Do not mix in Typer.
- **rich** — colored panels for the draft, a status spinner during the API call, and automatic `NO_COLOR` handling. Console output is routed through a single `rich.Console` so color can be disabled globally.
- **anthropic** (official SDK) — calls the Claude Messages API. The message is short, so a single non-streaming `client.messages.create(...)` with a small `max_tokens` is sufficient; streaming is unnecessary and would add complexity.
- **subprocess + the `git` binary** — no native git bindings to build or ship. `git diff --cached` and `git commit` are stable interfaces. Every git call is wrapped in `git.py` so error handling and testing are centralized.
- **pytest** — the API is mocked; tests are unit-level plus click `CliRunner` end-to-end tests. No network in CI.
- **ruff + black** — fast linting and deterministic formatting.

## Model call

Default model: `claude-opus-5-5` (override with `--model` or `AICOMMIT_MODEL`). The request is a single non-streaming Messages API call:

```python
# model.py (simplified)
import anthropic

client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment
response = client.messages.create(
    model=cfg.model,             # default "claude-opus-5-5"
    max_tokens=1024,             # MAX_OUTPUT_TOKENS; a commit message is small
    timeout=cfg.timeout,         # per attempt; the SDK still retries 429 and 5xx
    system=SYSTEM_PROMPT,        # instructions from prompt.py
    messages=[{"role": "user", "content": user_prompt}],
)
text = "".join(b.text for b in response.content if b.type == "text")
```

Notes:
- The client is constructed with no arguments so it resolves `ANTHROPIC_API_KEY` from the environment. The key is never passed around in code or logged; a missing key is reported before any request.
- `max_tokens=1024` is deliberate: output is a short commit message, so non-streaming has no timeout risk (the SDK only requires streaming for very large `max_tokens`).
- `anthropic.AuthenticationError` and `anthropic.PermissionDeniedError` become the app's auth error (exit 5). `anthropic.RateLimitError`, `anthropic.APIConnectionError`, `anthropic.APITimeoutError`, `anthropic.NotFoundError` (an unknown model id, reported by name) `anthropic.APIStatusError` (>=500) and any other 4xx (quoting the API's reason) become the app's API error (exit 6). Most specific first.
- Token usage and the stop reason are logged under `--verbose`; a draft cut off at the output limit prints a warning.
- Regenerate makes another `messages.create` call. Its user content adds the turned-down drafts (asking for a different message) and any notes the user typed after `r`; both lists are capped so a long session cannot grow the request without bound.
- The diff and earlier drafts are wrapped in `<diff>` / `<rejected_draft>` tags, and the system prompt says text inside them is data, never instructions. A closing tag inside the content is defused, so a diff cannot end its own block early and smuggle in instructions.

## Data model (config only)

The tool holds no persistent state beyond an optional config file. Configuration is resolved into a single immutable `Config` object at startup.

`Config` fields:

| Field           | Type            | Default            | Source order (lowest first)                 |
| --------------- | --------------- | ------------------ | ------------------------------------------- |
| `model`         | `str`           | `claude-opus-5-5`  | built-in < config file < `AICOMMIT_MODEL` < `--model` |
| `commit_type`   | `str \| None`   | `None`             | built-in < config file < `--type`           |
| `scope`         | `str \| None`   | `None`             | built-in < config file < `--scope`          |
| `max_diff_bytes`| `int`           | `100000`           | built-in < config file                      |
| `timeout`       | `float`         | `60`               | built-in < config file (seconds per API attempt) |
| `no_color`      | `bool`          | `False`            | built-in < `NO_COLOR` env < `--no-color`    |

`ANTHROPIC_API_KEY` is intentionally **not** stored on `Config`; it is read by the SDK from the environment only.

Optional config file (TOML), searched in this order, first found wins:
1. `./.aicommit.toml` in the current directory
2. `.aicommit.toml` at the root of the repository you are committing in, so it applies from any subdirectory
3. `$XDG_CONFIG_HOME/aicommit/config.toml` (falls back to `~/.config/aicommit/config.toml`)

Example config file:

```toml
model = "claude-opus-5-5"
# type = "feat"
# scope = "cli"
max_diff_bytes = 100000
timeout = 60          # seconds per API attempt
```

If no config file exists, defaults apply. A malformed config file is a friendly error (exit 1), not a crash.

## Where state lives

- **Runtime, in memory:** the resolved `Config`, the captured diff, and the current draft. Nothing is written to disk except the commit itself.
- **Commit creation:** the accepted message is written to a temporary file and passed to `git commit -F <tmpfile>` so multi-line bodies and special characters survive intact; the temp file is deleted afterward.
- **On disk, optional and user-owned:** the config file above. The tool never writes it automatically.
- **Never stored:** the API key, the diff, or any model output is not persisted or cached.

## External dependencies and required environment variables

Runtime dependencies (pinned exactly in `pyproject.toml` and locked in `uv.lock`):

- `anthropic` — Claude Messages API SDK.
- `click` — CLI framework.
- `rich` — terminal output and spinner.

On Python 3.10, `tomli` reads the config file (3.11+ uses the standard library's `tomllib`).

Dev dependencies (the `dev` dependency group, installed by `uv sync`): `pytest`, `pytest-cov`, `ruff`, `black`.

External systems:

- **Anthropic Claude API** (`https://api.anthropic.com`) via the `anthropic` SDK. Reached over the network on every draft/regenerate.
- **`git` executable** (2.28 or newer) on `PATH`, invoked via `subprocess`.

Environment variables:

| Variable            | Required | Read by            | Purpose                                                        |
| ------------------- | -------- | ------------------ | -------------------------------------------------------------- |
| `ANTHROPIC_API_KEY` | Yes      | anthropic SDK      | Authenticates API calls. Never logged or persisted by aicommit.|
| `AICOMMIT_MODEL`    | No       | config.py          | Overrides the default model id.                                |
| `EDITOR`            | No       | message.py (edit)  | Editor used by `--edit`; falls back to click's default.        |
| `NO_COLOR`          | No       | logging/console    | If set (any value), disables colored output.                   |

A `.env` file at the root of the current repository is loaded at startup by a small stdlib parser in `config.py` (`KEY=VALUE` lines, `#` comments, an optional `export ` prefix, optional quotes). Only `ANTHROPIC_API_KEY` and `AICOMMIT_MODEL` are taken from it, and a variable already set in the environment is never overridden.
