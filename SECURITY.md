# Security

## Report a problem

Do not open a public issue. Use GitHub's private vulnerability reporting: on this repository, open the **Security** tab and click **Report a vulnerability**.

## Supported versions

The project is pre-release. Only the latest commit on `main` gets fixes.

## Threat model (summary)

- **Ledger text is untrusted.** A bank import copies payee and narration text that other people wrote. The server returns such text as data, and escapes markdown in the text half of each result, so the text cannot show as a link or an image.
- **Account numbers in free text are masked.** Each load is turned into a served view. In free text (payee, narration, notes, events, cost labels and metadata values), IBANs and long card or account numbers show only their last four characters. The same holds for a long whole number in metadata without quotes. File paths are relative to the ledger folder. Every tool, BQL query and error message sees only this view. Masking is best effort: it finds numbers by pattern. It never changes identifiers (account names, commodity codes, tags, links and metadata keys), so do not put account numbers in them. `--no-mask` turns masking off; paths stay relative.
- **The ledger owner is trusted.** Beancount runs the plugins that the ledger names when it loads the ledger. The server runs them too. Do not point the server at a ledger that you do not trust.
- **Read-only by default.** The two write tools exist only with `--write`. They can only append transactions, balances, notes, prices and opens to the one file that `--write-file` names, and only a text that a preview checked on the same ledger files. The approval of the user is the gate, and the client asks for it, not the server: Claude Code asks on each add, also in auto mode (tested with 2.1.353). A client that approves by itself can append entries without a person.
- **Fixed ledger path.** The ledger path comes from configuration. No tool takes a file path. The server refuses a ledger whose entries come from a file outside the folder of the main ledger file, also through an encrypted include. Beancount reads included files before this check, so the check stops the data from being served, not from being read.
- **BQL is fenced.** The query tool accepts one SELECT, JOURNAL or BALANCES statement, on a new connection for each call. Each query runs in a child process with a time limit and, on Linux, a memory limit. At most two query processes run at the same time.
- **Task tools have bounded work.** The other tools run in the server process, without the query worker's limits. They take no patterns (text filters are plain substrings), each page stops at a size limit, and CI times each tool on a ledger of about 111,000 entries.
- **No network out.** The server makes no network calls and sends no telemetry.
