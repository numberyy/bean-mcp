# bean-mcp

A public MCP server for Beancount ledgers. The repository is public:

- Test data is invented or comes from `bean-example`. Never add a real ledger, a real name, a real account number or a private host name.
- Keep ledger logic in a core with no MCP types; the MCP adapter stays thin.
- Test end to end first: `tests/harness.py` starts the real server over stdio on the fixture ledger. Add a unit test only where that path cannot reach.
- Work on a branch and open a pull request. An agent never merges it; the maintainer merges after CI passes.

`AGENTS.md` is a symlink to this file, so every agent gets the same text. Edit `CLAUDE.md` only.

## Quality gates

Pre-commit hooks enforce them. Commit stage: ruff, gitleaks and hygiene. Pre-push stage: pyright and deptry. To reproduce:

```bash
uv run ruff check . && uv run ruff format --check .
uv run pyright
uv run deptry .
uv run pytest
uv run pre-commit run --all-files && uv run pre-commit run --hook-stage pre-push --all-files
```

Rules:
- **Zero-error gates.** Never commit with a failing gate; fix or suppress-with-reason in the same change.
- **Suppressions carry reasons.** Every `# noqa` / `# type: ignore` / `# pyright: ignore` gets a one-line reason on the same line.
- **Ratchet only.** Never loosen lint config (rule removals, ceiling raises). `max-complexity = 15` is fixed — refactor, or `# noqa: C901 <reason>` for pre-existing offenders only.
- Every source file starts with `# SPDX-License-Identifier: GPL-2.0-or-later`.
