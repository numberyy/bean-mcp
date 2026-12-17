# Changelog

All notable changes to bean-mcp. Versions follow semantic versioning; tool
names, argument names and output schemas are public API.

## Unreleased (0.1.0)

Read-only over stdio.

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
