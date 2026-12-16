# Security

## Report a problem

Do not open a public issue. Use GitHub's private vulnerability reporting: on this repository, open the **Security** tab and click **Report a vulnerability**.

## Supported versions

The project is pre-release. Only the latest commit on `main` gets fixes.

## Threat model (summary)

- **Ledger text is untrusted.** A bank import copies payee and narration text that other people wrote. The server returns such text as data, and escapes markdown in the text half of each result, so the text cannot show as a link or an image.
- **Account numbers are masked.** IBANs and long card or account numbers in ledger text show only their last four characters. `--no-mask` turns this off.
- **The ledger owner is trusted.** Beancount runs the plugins that the ledger names when it loads the ledger. The server runs them too. Do not point the server at a ledger that you do not trust.
- **Read-only.** The server has no write tools.
- **Fixed ledger path.** The ledger path comes from configuration. No tool takes a file path. The server refuses a ledger that includes a file outside the folder of the main ledger file.
- **BQL is fenced.** The query tool accepts one SELECT, JOURNAL or BALANCES statement, on a new connection for each call. Each query runs in a child process with a time limit and, on Linux, a memory limit.
- **No network out.** The server makes no network calls and sends no telemetry.
