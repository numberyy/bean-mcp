# Security

## Report a problem

Do not open a public issue. Use GitHub's private vulnerability reporting: on this repository, open the **Security** tab and click **Report a vulnerability**.

## Supported versions

The project is pre-release. Only the latest commit on `main` gets fixes.

## Threat model (design rules for v0.1 and later)

The server has no tools yet. The rules below are the design that the tools must follow.

- **Ledger text is untrusted.** A bank import copies payee and narration text that other people wrote. The server will return such text as data only, in its own fields.
- **The ledger owner is trusted.** Beancount runs the plugins that the ledger names when it loads the ledger. The server will run them too. Do not point the server at a ledger that you do not trust.
- **Read-only by default.** The server will register no write tools unless you turn writes on.
- **No network out.** The server will make no network calls and send no telemetry.
- **Fixed ledger path.** The ledger path will come from configuration. No tool will take a file path.
