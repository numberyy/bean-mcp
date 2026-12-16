# Security

## Report a problem

Do not open a public issue. Use GitHub's private vulnerability reporting: on this repository, open the **Security** tab and click **Report a vulnerability**.

## Supported versions

The project is pre-release. Only the latest commit on `main` gets fixes.

## Threat model (summary)

- **Ledger text is untrusted.** A bank import copies payee and narration text that other people wrote. The server returns such text as data only, in its own fields.
- **The ledger owner is trusted.** Beancount runs the plugins that the ledger names when it loads the ledger. The server runs them too. Do not point the server at a ledger that you do not trust.
- **Read-only by default.** The server registers no write tools unless you turn writes on. Writes are not available yet.
- **No network out.** The server makes no network calls and sends no telemetry.
- **Fixed ledger path.** The ledger path comes from configuration. No tool takes a file path.
