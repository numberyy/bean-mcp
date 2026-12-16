> **Pre-release, not announced.** Nothing here is ready to use. The server has no tools yet.

# bean-mcp

An [MCP](https://modelcontextprotocol.io) server for [Beancount](https://github.com/beancount/beancount) ledgers. It runs on your machine and reads your ledger file. Writes come later, off by default.

## Status

Phase 0: the project is set up. The server starts and lists its tools, but the list is empty.

Planned:

- **v0.1**: read-only over stdio. A small set of task tools and one fenced BQL query tool.
- **v0.2**: append-only writes, off by default, with a preview and a confirm step.
- **v0.3**: a remote mode over HTTP, always with auth.

## Development

Needs [uv](https://docs.astral.sh/uv/). Supported Python versions: 3.11, 3.12 and 3.13.

```bash
uv sync
uv run pytest
uv run python tests/fixtures/build.py               # small fixture ledger, about 7.5k entries
uv run python tests/fixtures/build.py --size large  # large fixture ledger, about 111k entries
```

The fixture ledgers come from Beancount's `bean-example` and from `tests/fixtures/invented.beancount`. All data in them is invented.

Install the git hooks with `uv run pre-commit install`. The hooks need [gitleaks](https://github.com/gitleaks/gitleaks) on your PATH.

## Licence

GPL-2.0-or-later. See [LICENSE](LICENSE). Beancount itself is GPL-2.0-only.
