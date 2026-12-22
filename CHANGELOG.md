# Changelog

## Unreleased

### Changed
- aicommit now also stops (exit 8) during a rebase or `git am`, not only during a merge,
  cherry-pick or revert, and says how to continue or abort. To commit new work at a rebase
  `edit` stop, as before, pass the new `--allow-in-progress` flag.

### Added
- When `git commit` fails (a hook rejects the commit, say), the message is saved to
  `.git/AICOMMIT_MSG` and the error names the file. `--reuse` uses it instead of drafting a new
  one. A successful commit removes the saved file.
- Optional config file for settings such as the model and the diff size limit.
- Oversized staged diffs are cut to a size limit before they are sent to the model.
- `--quiet` and `--verbose` flags with structured logging, and `NO_COLOR` and `--no-color`
  support.
- `--type` and `--scope` constraints for the drafted message.
- CI runs lint, the format check, and tests on every push, with a 90 percent coverage gate.
- Opaque tokens after `Bearer` (an `Authorization` header in a script or a curl line) are
  masked before the diff is sent, as JWTs already were.
- Unquoted secrets in YAML, INI, `.properties` and `.env` files (`password: s3cr3t...`,
  `spring.datasource.password=...`) are masked too; before, only quoted values and upper-case
  `.env` names were.
- Stripe test-mode keys, PyPI tokens, `.npmrc` registry credentials (`:_authToken=`, `_auth`,
  `_password`, including the older UUID tokens) and values assigned to `secret_key` names
  (Django's `SECRET_KEY`, say) are masked before the diff is sent; before, all of them were
  sent as staged.

### Fixed
- Unscoped `.npmrc` credentials (`_authToken=...`, `_auth=...` for the default registry) are
  masked in `.npmrc` files too; only the registry-scoped `//host/:_authToken=` form was.
- A secret on a staged line after a form feed, vertical tab, `\x85` or U+2028/U+2029 was sent
  unmasked: the diff was split into lines at those characters too, and the part after one,
  having no `+`/`-` prefix, was not scanned. Diffs are now split at newlines only, which also
  keeps the per-file line counts and size cut right.
- A quoted value in `.env` followed by a comment (`ANTHROPIC_API_KEY="sk-ant-..."  # mine`)
  kept its quotes, so the key sent to the API had a `"` at each end and was refused.
- Control characters in a drafted message (terminal escape sequences, NUL, bell, C1 controls,
  bidirectional overrides) are removed before the message is shown or committed, so model
  output cannot restyle the terminal or make `git log` read differently from what is stored.
  A lone carriage return becomes a line break. Tabs and line breaks are kept.
- A model id the API does not know is reported by name, with where to change it, instead of
  as an unexpected error.
- A request the API rejects with a 4xx other than an auth error (an account out of credit, an
  oversized request) is reported with the API's own reason and exit 6 instead of as an
  unexpected error. Error messages are printed verbatim, so brackets in them no longer crash
  the output.
- The README installed `aicommit` from PyPI, where that name is an unrelated project. It now
  installs from this repository.
- A `.env` file at the repository root is now actually loaded, as the README described (only
  `ANTHROPIC_API_KEY` and `AICOMMIT_MODEL`, never overriding the environment).
- A code fence wrapped around the model's output is removed instead of becoming the commit
  subject, and an empty draft is reported instead of committed.
- Brackets in a drafted message are shown verbatim in the preview and in `--dry-run` output.
- The staged diff is read without color or external diff tools, whatever the git config says.
- Run from a subdirectory with `diff.relative = true`, only that subdirectory's changes were
  drafted from (or "nothing staged" was reported) while the commit took every staged file. The
  diff now always covers the whole index, with `a/` and `b/` path prefixes even under
  `diff.mnemonicPrefix` or `diff.noprefix`. Needs git 2.28 or newer.
- Scanning the staged diff for secrets took minutes on a staged minified file (a 20 KB line
  took over 90 seconds, and the time grew with the square of the line length) because two
  patterns re-scanned the rest of the line from every position. It is now linear: a 200 KB
  minified line takes a fraction of a second.
- A project's `.aicommit.toml` at the repository root now applies when aicommit runs from a
  subdirectory; it was only found in the current directory.
- With stdin closed or redirected (a script, `< /dev/null`), the prompt now aborts with exit 130
  and says to use `--yes` or `--dry-run`, instead of "Unexpected error" with exit 1.
- When a hook makes `git commit` fail, its output is shown (the last 30 lines) instead of only
  the first line, which was often the hook's banner rather than the reason.
- A `git diff` that fails (a corrupt index, or a git older than 2.28) is reported with git's
  reason and exit 1, instead of as "No staged changes".
- A config file value of the wrong type is a friendly error instead of an unexpected crash.
- `timeout = inf` or `timeout = nan` in the config file is rejected as a config error.
- Python 3.10 is supported through the `tomli` backport.
- Choice letters in the accept, edit, regenerate, and quit prompt are no longer swallowed as
  rich markup.
- Upgraded black and certifi to resolve security advisories.
- `uv sync` followed by `uv run pytest` works in a fresh clone, as the README says: the dev
  tools are a dependency group instead of a published `dev` extra.

## 0.1.0

Drafts a Conventional Commit message from the staged diff with the Claude API, with accept,
edit, regenerate, and quit before anything is committed, plus `--dry-run` and `--yes` modes.
