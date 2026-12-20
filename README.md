> **Alpha, not announced.** Tool names, argument names and output schemas can
> still change before the first stable release.

<!-- mcp-name: io.github.numberyy/bean-mcp -->

# bean-mcp

An [MCP](https://modelcontextprotocol.io) server for
[Beancount](https://github.com/beancount/beancount) ledgers. It runs on your
machine, reads one ledger, and gives an AI client read-only tools: balances,
reports, transaction search, prices, transfer checks and fenced BQL queries.
Two tools can add entries to the ledger. They are off until you
[turn them on](#add-entries).

## Try it in one minute

Needs [uv](https://docs.astral.sh/uv/). Make a demo ledger with Beancount's
example generator, then add the server to Claude Code:

```bash
uvx --from beancount bean-example > example.beancount
claude mcp add beancount -e BEANCOUNT_FILE="$PWD/example.beancount" -- uvx bean-mcp
```

Start `claude` and ask, for example: "What did I spend on restaurants each
quarter last year?"

To check your own ledger before you use it:

```bash
uvx bean-mcp --check --ledger /absolute/path/to/main.beancount
```

It prints the settings it found and the ledger's errors, and exits with 1 if
the ledger does not load cleanly.

## Add it to a client

Every client starts the same command, `uvx bean-mcp`, with `BEANCOUNT_FILE`
set to the absolute path of your main ledger file.

**Claude Code plugin** (Claude Code 2.1.275 or later). The plugin asks for
the ledger file, starts the server, and adds a skill that picks the right
tool:

```
/plugin install bean-mcp --marketplace numberyy/bean-mcp
```

**Claude Code** without the plugin:

```bash
claude mcp add beancount -e BEANCOUNT_FILE=/absolute/path/to/main.beancount -- uvx bean-mcp
```

**Codex CLI**

```bash
codex mcp add beancount --env BEANCOUNT_FILE=/absolute/path/to/main.beancount -- uvx bean-mcp
```

**Claude Desktop** (`claude_desktop_config.json`). Desktop apps do not get
your shell's PATH, so give the full path of `uvx` (`which uvx` prints it):

```json
{
  "mcpServers": {
    "beancount": {
      "command": "/full/path/to/uvx",
      "args": ["bean-mcp"],
      "env": { "BEANCOUNT_FILE": "/absolute/path/to/main.beancount" }
    }
  }
}
```

**VS Code** (`.vscode/mcp.json`):

```json
{
  "servers": {
    "beancount": {
      "type": "stdio",
      "command": "uvx",
      "args": ["bean-mcp"],
      "env": { "BEANCOUNT_FILE": "/absolute/path/to/main.beancount" }
    }
  }
}
```

## Tools

All tools are read-only except `beancount_add_entries`. The last two tools in
the table are on only with [`--write`](#add-entries). Amounts are decimal strings with a currency, never
floats. Dates are inclusive. Each result has a structured half and a complete
markdown copy, because some clients show the model only one of them.

<!-- tools:start -->
| Tool | What it does |
|---|---|
| `beancount_describe_ledger` | Describe the ledger: title, date span, operating currencies, entry counts, load errors and revision. With include_bql, also the BQL guide, tables and columns for beancount_query. |
| `beancount_list_accounts` | List accounts: the account tree with open and close dates and allowed currencies. Filter by account (with its subaccounts) and date. |
| `beancount_search_transactions` | Search transactions by account, payee, narration, date range, amount, tag, link or flag. Returns each match with its postings, file, line and entry_id (for beancount_get_entry), oldest first. |
| `beancount_get_entry` | Get one entry by entry_id: its full Beancount text, file and line, and for a transaction the balance of each of its accounts just before and after it. |
| `beancount_get_balances` | Get balances of an account or a subtree at a date: units, cost or market value, optionally converted to one currency. Includes a total. |
| `beancount_report_period` | Report totals for a period: an income statement (income and spending per account) or a balance sheet, by year, quarter or month. Each row sums an account and its subaccounts. |
| `beancount_get_prices` | Get the price history of a commodity, with explicit price directives kept apart from prices implied by postings. |
| `beancount_find_unmatched_transfers` | Find unmatched transfers: postings to a transfer or clearing account with no partner of the opposite amount within a number of days. BQL cannot do this (no self-join). |
| `beancount_check_ledger` | Check the ledger: list its load and validation errors (bean-check), with file and line, in pages. |
| `beancount_query` | Run one read-only BQL query (SELECT, JOURNAL or BALANCES) on the ledger and return its rows. Use the task tools first. Before writing BQL, call beancount_describe_ledger with include_bql: it returns the BQL guide (also the resource beancount://bql-guide) and every table's columns. |
| `beancount_preview_entries` | Check new entries for the ledger; write nothing. Returns their Beancount text, the balance change per account, existing duplicates, the new ledger errors, and a digest for beancount_add_entries. Entries that cause a new ledger error get no digest and cannot be added. |
| `beancount_add_entries` | Write previewed entries at the end of the ledger's write file, then check the ledger again; a failed check undoes the write. Takes only the text and digest of a beancount_preview_entries call, and only while the ledger files are unchanged. |
<!-- tools:end -->

Resources, for clients that attach context: `beancount://accounts` (the open
accounts) and `beancount://bql-guide` (how to write queries).

## Add entries

The tools that add entries are off by default. To turn them on:

1. Make a file in the ledger folder for the new entries, for example
   `inbox.beancount`.
2. Include it in your main ledger file: `include "inbox.beancount"`.
3. Turn writing on and name the file. In Claude Code:

   ```bash
   claude mcp add beancount -e BEANCOUNT_FILE=/absolute/path/to/main.beancount -e BEAN_MCP_WRITE=1 -e BEAN_MCP_WRITE_FILE=inbox.beancount -- uvx bean-mcp
   ```

   With the plugin, run `/plugin configure bean-mcp@bean-mcp` and set "Allow
   adding entries" and "File for new entries". Then restart Claude Code.

An add has two steps. `beancount_preview_entries` writes nothing: it returns the
exact text, the balance change of each account, entries that already say the
same, and the new ledger errors. `beancount_add_entries` then appends that text
to the file, loads the ledger again and undoes the write if something is wrong.

- **What it can add:** transactions, balance assertions, notes, prices and
  account openings, at most 20 in one call. It cannot change or delete an
  entry, and it cannot add options, plugins, includes or other lines.
- **What it refuses:** entries that cause a new ledger error, also an error in
  another entry, such as a later balance assertion. It also refuses a text that
  was not previewed, and any text after the ledger files changed.
- **Who approves:** your client, not this server. Claude Code asks you on each
  add, also in auto mode, and shows the text (tested with 2.1.353). Without a
  person, `claude -p` refused the add in our tests, and so did `codex exec` with
  the approval policy `never`. Check what your client does before you turn
  writing on.
- **Limits:** a total price (`@@`) is not supported; give the price per unit.
  A note cannot hold a double quote or a backslash. Each step loads the whole
  ledger (about 15 to 20 seconds at 100,000 entries). Save and close the file
  in your editor first: an editor can write an old copy over a new entry.

The server does not commit to git. Use `git diff` to see what was added.

## Use it over HTTP

By default the client starts the server and talks to it over stdio. With
`--http`, the server runs by itself, and clients connect to it with a token.
HTTP mode is read-only: it cannot be used together with `--write`.

[docs/remote.md](docs/remote.md) shows how to use it from another machine, with
Caddy, Tailscale, systemd or Docker compose. It also shows the way over SSH, which
needs no HTTP mode.

1. Make a token for each client. The command prints the token once, and a line
   with its hash:

   ```bash
   uvx bean-mcp --new-token laptop
   ```

2. Put the line in a file, for example `tokens`. The file has one line for each
   client. To remove a client, delete its line and start the server again.
3. Start the server:

   ```bash
   uvx bean-mcp --ledger /absolute/path/to/main.beancount --http 127.0.0.1:8321 --token-file tokens
   ```

4. Add it to the client. In Claude Code:

   ```bash
   claude mcp add --transport http beancount http://127.0.0.1:8321/mcp --header "Authorization: Bearer THE_TOKEN"
   ```

- **The server has no TLS.** Keep it on `127.0.0.1`. For other machines, put a
  proxy with HTTPS in front of it and give the name that clients use in the URL:
  `--allowed-hosts bean.example.com`. These names replace the default ones, so
  add `127.0.0.1` if a client on the same machine uses it. A request for another
  name gets the status 421.
- **A token gives the whole ledger** to the client that has it. There are no
  tokens for a part of the ledger.
- **Web pages cannot use it.** The server refuses a request from a page in a
  browser.
- `GET /health` answers `ok` without a token, also while the ledger loads.
- The server writes one line to stderr for each call: the time, the client, the
  tool, `ok` or `error`, the seconds and the size of the result. It has no
  arguments and no ledger data.

## Settings

Each setting has a flag and an environment variable. The flag wins. For an
on/off variable use `1` or `0`; other text stops the start with a message.

| Setting | Flag | Environment variable | Default | Since |
|---|---|---|---|---|
| Ledger file (absolute path) | `--ledger PATH` | `BEANCOUNT_FILE` | none | 0.1.0 |
| BQL tool `beancount_query` | `--no-bql` | `BEAN_MCP_BQL=0` | on | 0.1.0 |
| Mask account and card numbers | `--no-mask` | `BEAN_MCP_MASK=0` | on | 0.1.0 |
| Tools that add entries | `--write` | `BEAN_MCP_WRITE=1` | off | 0.2.0 |
| File that gets new entries: included by the ledger, not the main file | `--write-file PATH` | `BEAN_MCP_WRITE_FILE` | none | 0.2.0 |
| Time limit of one BQL query, seconds | `--query-timeout` | `BEAN_MCP_QUERY_TIMEOUT` | 30 | 0.1.0 |
| Memory of one BQL query, MB (Linux) | `--query-memory-mb` | `BEAN_MCP_QUERY_MEMORY_MB` | 1024 | 0.1.0 |
| Serve HTTP on this address instead of stdio | `--http HOST:PORT` | `BEAN_MCP_HTTP` | off | 0.3.0 |
| File with the clients that may use HTTP | `--token-file PATH` | `BEAN_MCP_TOKEN_FILE` | none | 0.3.0 |
| Host names in the URL of HTTP clients, with commas | `--allowed-hosts NAMES` | `BEAN_MCP_ALLOWED_HOSTS` | `127.0.0.1`, `localhost`, `[::1]` | 0.3.0 |
| Print a new token for one client and exit | `--new-token NAME` | | | 0.3.0 |
| Check the ledger and exit | `--check` | | | 0.1.0 |

## Privacy

- The server reads the ledger file and the files it includes. It refuses to
  serve a ledger that includes a file outside the ledger's folder. It connects
  to nothing, and it listens on the network only with `--http`. Plugins named in
  your ledger run as code when Beancount loads it.
- Everything a tool returns goes to your AI client and to the model provider
  that the client uses.
- IBANs and long card or account numbers in free text (payee, narration,
  notes, metadata values) show only their last four characters. This is best
  effort, by pattern. Account names, commodities, tags and links are never
  changed, so do not put account numbers in them. File paths are relative to
  the ledger folder.
- Payee and narration text can come from outside parties, such as a bank
  import. The tools mark it as untrusted data and escape it in the markdown.

Details: [SECURITY.md](SECURITY.md).

## Troubleshooting

- **The client cannot start the server** (`spawn uvx ENOENT`): give the full
  path of `uvx` as the command.
- **The first start times out**: the first `uvx` run downloads and builds the
  package. Start it once in a terminal (`uvx bean-mcp --check --ledger ...`),
  or raise the client's start timeout (Claude Code: `MCP_TIMEOUT`, in
  milliseconds).
- **"No ledger is set"**: set `BEANCOUNT_FILE` to an absolute path.
- **"The ledger does not include the write file"**: make the file and add an
  `include` line for it to the main ledger file.
- **A large ledger is slow on the first call**: the first call waits for the
  load (about 15 seconds at 100,000 entries). Later calls use the loaded
  ledger until a file changes.

## Development

Needs [uv](https://docs.astral.sh/uv/). Supported Python versions: 3.11, 3.12
and 3.13, on Linux and macOS (Windows through WSL).

```bash
uv sync
uv run pytest
uv run python tests/fixtures/build.py               # small fixture ledger, about 7.5k entries
uv run python tests/fixtures/build.py --size large  # large fixture ledger, about 111k entries
```

The fixture ledgers come from Beancount's `bean-example` and from
`tests/fixtures/invented.beancount`. All data in them is invented.

After a reviewed change to the tools, update `tests/snapshots/tools_list.json`
and the tool table above with
`UPDATE_SNAPSHOT=1 uv run pytest tests/test_e2e_tools_list.py`.

Install the git hooks with `uv run pre-commit install`. The hooks need
[gitleaks](https://github.com/gitleaks/gitleaks) on your PATH.

## Licence

GPL-2.0-or-later. See [LICENSE](LICENSE). Beancount itself is GPL-2.0-only.
