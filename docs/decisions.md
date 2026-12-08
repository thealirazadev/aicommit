# Design decisions

This page records the main engineering choices in aicommit and the reasons behind them,
including the bugs and edge cases that shaped the current code.

## 1. One command, built on click

aicommit is a single `aicommit` command with flags and no subcommands. It is built on
`click` rather than Typer or argparse: click gives `click.edit` for `$EDITOR` support,
`UsageError` for flag conflicts, and `CliRunner` for end-to-end tests, with a small
dependency surface. `--dry-run` and `--yes` together is rejected as a usage error (exit 2)
because one promises never to commit and the other commits immediately.

## 2. All git access goes through subprocess wrappers in `git.py`

The tool shells out to the `git` binary instead of using libgit2 bindings, so there is
nothing native to build or ship. Every call goes through `_run_git`, which passes an explicit
argument list to `subprocess.run` and never uses `shell=True`, so file names and messages are
never interpreted by a shell. Keeping every git call in one module also keeps the error
handling in one place and lets the tests run against real throwaway repositories.

Git output is always decoded as UTF-8, not with the locale's encoding, and bytes that are
not valid UTF-8 become U+FFFD instead of raising. Git prints file contents byte for byte, so
staging a single Latin-1 file used to crash the run with `UnicodeDecodeError` before
anything was drafted. Diffs are also read with `core.quotePath=false`, so a path such as
`café.txt` reaches the model as written rather than as `"caf\303\251.txt"`.

## 3. Commits are created with `git commit -F <tmpfile>`

The accepted message is written to a temporary file and passed with `-F` instead of `-m`.
This preserves multi-line bodies, blank lines and special characters exactly, so
`git log -1 --pretty=%B` matches what the user accepted. The temp file is removed in a
`finally` block even when the commit fails, and a failed commit raises `GitCommitError`
(exit 7) with git's stderr, falling back to stdout when stderr is empty. Git sends a hook's
output to stderr, and a failing hook's reason is usually at the end (its first line is often a
banner), so the error keeps the last 30 lines rather than the first one.

## 4. Typed errors with fixed exit codes, caught once

Inner modules raise subclasses of `AicommitError`, each carrying a one-line user message, an
exit code and optional detail. `cli.py` catches them in a single place, prints `Error: ...`
to stderr and exits with the error's code. The codes are stable so the tool is scriptable:
3 nothing staged, 4 not a repository, 5 API key missing or invalid, 6 network, rate limit,
server error or a request the API rejected, 7 git commit failed, 8 a rebase, am, merge,
cherry-pick or revert in progress, 9 `--yes` refused because added lines look like secrets, 1 an
empty edited message, a malformed config file, a `git diff` that failed (a corrupt index, say)
or any unexpected error, and 130 for quit or
Ctrl-C. Unexpected exceptions are logged with their
traceback at debug level only, so a raw traceback never reaches the user by default.

## 5. The API key is checked before the SDK client is built

When `ANTHROPIC_API_KEY` is completely unset, the Anthropic SDK raises a plain `TypeError`
rather than `AuthenticationError`. That fell through to the generic "Unexpected error" path
and exited 1 instead of 5. `draft_message` now checks the variable up front and raises
`AuthError`, but only when the real `anthropic.Anthropic` factory is in use, so tests that
inject a fake client do not need a key in the environment. The key is never stored on
`Config` or logged; the SDK reads it from the environment itself.

## 6. One non-streaming model call per draft, with explicit error mapping

Each draft or regenerate is one `messages.create` call with `max_tokens=1024`. A commit
message is short, so streaming would add complexity without any timeout benefit. The tool
adds no retry loop of its own because the SDK already retries rate limits and server errors.
Each attempt is bounded by `timeout` (60 seconds by default, configurable in the config
file) because the SDK's own default is ten minutes, which left the spinner running long
after anyone would expect an answer; a timeout names the limit in its error. Token usage
and the stop reason are logged under `--verbose`, and a draft that stops at the output
limit prints a `Warning:` so a cut-off message is not accepted unnoticed.
SDK exceptions are mapped most specific first: authentication and permission errors become
`AuthError` (exit 5); a 404 becomes an `ApiError` that names the configured model, since a
mistyped model id is by far its likeliest cause; rate limits, connection errors and timeouts
become `ApiError` (exit 6); 5xx errors become `ApiError` with a try-again message. Any other
4xx (an account out of credit is a 400, an oversized request a 413) also becomes `ApiError`,
but its message says the API rejected the request and quotes the API's own reason on one
bounded line with control characters removed. These used to be re-raised and reached the user
as "Unexpected error" (exit 1), which hid a cause the user can fix.

## 7. Configuration is resolved once into a frozen dataclass

`load_config` merges built-in defaults, an optional TOML file, the environment and CLI flags
into an immutable `Config` at startup, and that object is passed down explicitly instead of
reading the environment throughout the code. For the model the precedence is `--model`, then
`AICOMMIT_MODEL`, then the config file, then the default `claude-opus-5-5`. Type and scope
come from flags or the file; `max_diff_bytes` comes only from the file. The file is
`./.aicommit.toml` if present, then `.aicommit.toml` at the repository root (so a project's file
applies from a subdirectory, as `.env` does), otherwise `$XDG_CONFIG_HOME/aicommit/config.toml`
(falling back to `~/.config`). A file that exists but fails to parse is a `ConfigError` (exit 1) naming the
path, not a crash. TOML is read with `tomllib` on 3.11+ and the `tomli` backport on 3.10,
declared as a conditional dependency.

## 8. The diff is fitted to a budget file by file, never cut once from the top

Only the staged diff, or a reduced form of it, plus any type and scope hints leave the
machine. `diffbudget.fit_diff` splits the diff into one section per file and works in two
steps:

- Lockfiles (`uv.lock`, `package-lock.json`, `go.sum`, ...) and generated or minified files
  (`*.min.js`, `*_pb2.py`, any line over 1,000 bytes) are reduced to a one-line note with
  their added and removed line counts whenever other files are staged too. Their hunks are
  resolver or build output, cost the most tokens and say the least about intent. When they
  are the only files staged (a dependency bump), they are sent like any other file.
  A repository's own `.gitattributes` wins over these name and line-length rules:
  `linguist-generated` (or `=true`) marks a file as generated, so codegen output such as
  `src/gen/**` is collapsed too, and `-linguist-generated` (or `=false`) keeps a file that
  only looks generated. The attribute is read with one `git check-attr --cached` call from
  the repository root, so a `.gitattributes` change staged in the same commit already
  counts.
- If what is left is still over `max_diff_bytes` (100,000 by default), every file gets a fair
  share of the budget: small files are kept whole and the large ones split what remains,
  each cut at a line boundary with a `[... N more lines of this file not shown]` marker.

Whenever anything is left out, the payload starts with a per-file summary (path, `+added
-removed`, and what was omitted), so the model still knows every file that changed. The
previous approach cut the whole diff to `max_diff_bytes` bytes, so one large file that
sorted first (a lockfile, a fixture) pushed every later file, often the actual code change,
out of the request. The user sees a `Warning:` line naming the files cut to fit, and a dim
`Note:` (hidden by `--quiet`) naming the lockfiles and generated files left out. Binary
files need no special handling: `git diff --cached` emits only a `Binary files ... differ`
marker, which a test checks.

## 9. Two consoles, and no escape codes when color is off

The draft, prompts and success line go to a stdout `rich.Console`; errors, warnings and
"Aborted." go to a stderr console, so `--dry-run` output can be piped cleanly. `--no-color` or
any `NO_COLOR` value disables color on both consoles. The spinner is shown only on a TTY,
outside `--quiet`, and also not under no-color, because its cursor-control sequences are
themselves ANSI escapes. Every colored signal also carries a word (`Committed`, `Warning:`,
`Error:`), so nothing depends on color alone.

## 10. The choice prompt escapes rich markup

The prompt `[a]ccept [e]dit [r]egenerate [q]uit` first rendered as `ccept dit egenerate uit`,
because rich parsed `[a]`, `[e]`, `[r]` and `[q]` as style tags and dropped them. The
brackets are now escaped, and a test asserts every choice letter is visible. Input is
case-insensitive, accepts letters or full words, treats blank input as accept and re-prompts
on anything else.

## 11. Editing keeps the draft when the editor reports no change

`click.edit` returns `None` when the user closes the editor without saving a change; in that
case the original draft is kept. A message that is blank after stripping raises
`EmptyMessageError` (exit 1) and nothing is committed, so an accidental empty save never
creates an empty commit. `--edit` opens the editor once right after the first draft, and
combined with `--yes` it commits the edited text without prompting.

## 12. Structured logs behind `--verbose`, never containing secrets

Logging uses the standard library on stderr. The default level is WARNING, `--quiet` sets
ERROR, and `--verbose` sets DEBUG and wins if both are given, since more information is the
safer resolution than an error. Debug records are `event=... key=value` lines with the model
id, diff size in bytes, request duration, the chosen action and the exit code. The key, the
diff contents and the model output are never passed as fields, and a test checks that the API
key does not appear in verbose output.

## 13. `.env` is read from the repository root, for two keys only

The README has always offered a `.env` file as an alternative to exporting the key, so the
CLI loads `<repo root>/.env` before resolving configuration. It uses a small stdlib parser
instead of adding `python-dotenv`. Because the file belongs to whatever repository you are
committing in, possibly one you just cloned, only `ANTHROPIC_API_KEY` and `AICOMMIT_MODEL`
are taken from it: a repository's `.env` must not be able to set `ANTHROPIC_BASE_URL` and
send your real key to another host. A variable already set in the environment always wins.

## 14. Model output is cleaned before it is shown or committed

The prompt asks for the bare message, but a model sometimes wraps it in a Markdown code
fence anyway, and committed as is the fence line becomes the subject. `clean_message` trims
whitespace and removes a fence that wraps the whole message; a fence inside the body is kept.
It first removes control characters: ANSI escape sequences whole, every other C0/C1 control
and DEL, and bidirectional overrides and isolates. Model output is untrusted text (the diff
it reads can carry instructions), and these characters would restyle the terminal in the
preview or make `git log` show text in a different order from what is stored. A lone carriage
return becomes a line break rather than being dropped, so text before it stays visible.
An empty result is an `ApiError` (exit 6) rather than an empty commit. The draft is printed as
`rich.text.Text`, never as a markup string, so brackets such as `[x]` in a message show in the
preview and in `--dry-run` output exactly as they will be committed. The diff itself is read
with `--no-color --no-ext-diff`, so a `color.ui = always` or `diff.external` setting in the
user's git config cannot put escape codes or another tool's output into the prompt.

## 15. No draft while a rebase, am, merge, cherry-pick or revert is in progress

When one of these stops for conflicts (or runs with `--no-commit`), git has already written
the message it wants in `MERGE_MSG` (`Merge branch 'x'`, the picked commit's message,
`Revert "..."`), and `git diff --cached` holds everything the operation brings in rather
than a change the user wrote. Drafting from that diff replaced git's message with a
Conventional subject that described the whole incoming branch as new work, on a commit that
still had two parents. `gitstate.require_no_operation_in_progress` checks for
`MERGE_HEAD`, `CHERRY_PICK_HEAD` and `REVERT_HEAD` through `git rev-parse --git-path`, so
linked worktrees resolve to their own state, and stops with exit code 8 and the
`git <operation> --continue` / `--abort` command to run instead. Nothing is sent to the API.

A rebase and `git am` are stopped the same way (`rebase-merge/` or `rebase-apply/` under the
git dir; `rebase-apply/applying` marks am). At a conflicted step, the staged diff is the
replayed commit plus the resolution, and `git rebase --continue` or `git am --continue`
keeps the original message; a fresh commit there would split history in an unintended way.
A rebase was not blocked at first, because committing at an `edit` stop is how a commit is
split. That case still works: `--allow-in-progress` skips the check for one run. Blocking by
default with an explicit override was chosen over guessing from the rebase's state, since
a wrong guess silently replaces a message the user meant to keep.

## 16. A message is saved when the commit fails

A failing pre-commit or commit-msg hook (a linter, a test run) makes `git commit` exit
non-zero after the user has reviewed, and maybe edited, the message. Before, that message was
gone, and the next run drafted a new one from the model. Now `cli._commit` writes it to
`AICOMMIT_MSG` under the git dir (found with `git rev-parse --git-path`, so it is never staged
and each worktree has its own) and adds the path to the exit 7 error, with
`aicommit --reuse` and `git commit -F <path>` as the two ways back. A file rather than only
printing the message: a long body is easy to lose in hook output, and `git commit -F` takes a
file directly. Saving is best effort: if it cannot be written, the commit error is shown as
before. A successful commit removes the file, so `--reuse` cannot commit an old message after
the user has moved on.
