# Changelog

All notable changes to bean-mcp. Versions follow semantic versioning; tool
names, argument names and output schemas are public API.

## 0.5.0a1 (2026-12-20)

- One setting turns writing on: `--write-file` (`BEAN_MCP_WRITE_FILE`), or "File
  for new entries" in the plugin. `--write`, `BEAN_MCP_WRITE` and the plugin
  option "Allow adding entries" are gone. **If you had writing off but a write
  file set, remove the file from the settings: it now turns writing on.**
- Entry types in results are in small letters, as in BQL and in new entries:
  `type` of `beancount_get_entry`, `entry_counts` of `beancount_describe_ledger`,
  and whole entries in `beancount_query` rows.
- `beancount_report_period`: each of `periods` has `start_date` and `end_date`.
  Before, they were `start` and `end`.
- Results no longer have `truncated`: there are more rows when `next_cursor` is
  set.
- An option name on the command line must be complete: `--che` is no longer
  `--check`.

## 0.4.0a1 (2026-12-20)

- Three arguments have new names, and the old names are refused:
  - `beancount_list_accounts`: `prefix` is now `account`, as in the other tools.
  - `beancount_get_prices`: `quote` is now `quote_currency`.
  - `beancount_describe_ledger`: `include_bql` (true or false) replaces `section`.
- The error for an unknown account names a call that works. Before, it could name
  the call that had just failed.

## 0.3.0a1 (2026-12-20)

- With `--http` and `--token-file`, the server runs by itself and clients connect
  over HTTP with a token. This mode is read-only. `--new-token` makes a token.
  `docs/remote.md` has examples for SSH, Caddy, Tailscale, systemd and Docker
  compose.
- The server no longer offers notices about changed tools and resources: it never
  sent one.
- Many `beancount_query` calls at once no longer hang. Before, a query could
  wait for nothing until its time limit and then fail with "The query ran longer
  than 30 s".
- A query process ends at its time limit also if the server was killed.
- The server no longer logs the error text of a failed call to stderr. That text
  can contain account names.

## 0.2.0a1 (2026-12-19)

- With `--write` and `--write-file`, two tools add entries to one file of the
  ledger: `beancount_preview_entries` and `beancount_add_entries`. They are off
  by default. The Claude Code plugin has two options for this.
- A tool call with an unknown argument is refused, and the error names the
  unknown and the allowed arguments; each input schema sets
  `additionalProperties: false`. Before, a misspelled argument was ignored.
- With `--no-bql`, the server instructions no longer name `beancount_query`
  or BQL, `beancount_describe_ledger` takes no `section`, and the BQL guide
  is not a resource.
- Faster on a large ledger (111,000 entries): the load, BQL queries and
  `beancount_get_prices`. Garbage collection no longer stops a call for more
  than half a second.
- A long whole number in metadata without quotes is masked like the same
  number in quotes; it is then served as text.
- The traceback of a ledger plugin that crashes shows file names, not full paths.
- A query time or memory limit that is not a number above 0 stops the start
  with a clear message. An on/off variable that is not on or off does too, and
  an empty one is the default: before, an empty `BEAN_MCP_MASK` turned masking
  off.

## 0.1.0a1 (2026-12-17)

First alpha. Read-only over stdio. Tool names, argument names and output
schemas can still change before 0.1.0.

- Tools: `beancount_describe_ledger`, `beancount_list_accounts`,
  `beancount_search_transactions`, `beancount_get_entry`,
  `beancount_get_balances`, `beancount_report_period`, `beancount_get_prices`,
  `beancount_find_unmatched_transfers`, `beancount_check_ledger` and the fenced
  BQL tool `beancount_query` (`--no-bql` removes it).
- Resources: `beancount://accounts` and `beancount://bql-guide`.
- Masking of account and card numbers in free text (`--no-mask` turns it off);
  paths relative to the ledger folder.
- `--check` loads the ledger, prints the settings and errors, and exits.
- A Claude Code plugin in `plugin/`, with a skill.

## 0.1.0.dev0 (2026-12-17)

Placeholder release that reserves the name on PyPI. No tools.
