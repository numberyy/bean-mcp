# Security

## Report a problem

Do not open a public issue. Use GitHub's private vulnerability reporting: on this repository, open the **Security** tab and click **Report a vulnerability**.

## Supported versions

The project is pre-release. Only the latest commit on `main` gets fixes.

## Threat model (summary)

- **Ledger text is untrusted.** A bank import copies payee and narration text that other people wrote. The server returns such text as data, and escapes markdown in the text half of each result, so the text cannot show as a link or an image.
- **Account numbers in free text are masked.** Each load is turned into a served view. In free text (payee, narration, notes, events, cost labels and metadata values), IBANs and long card or account numbers show only their last four characters. The same holds for a long whole number in metadata without quotes. File paths are relative to the ledger folder. Every tool, BQL query and error message sees only this view. Masking is best effort: it finds numbers by pattern. It never changes identifiers (account names, commodity codes, tags, links and metadata keys), so do not put account numbers in them. `--no-mask` turns masking off; paths stay relative.
- **The ledger owner is trusted.** Beancount runs the plugins that the ledger names when it loads the ledger. The server runs them too. Do not point the server at a ledger that you do not trust.
- **Read-only by default.** The write tools exist only with `--write-file`; see "Writes".
- **Fixed ledger path.** The ledger path comes from configuration. No tool takes a file path, the write tools included. The server refuses a ledger whose entries come from a file outside the folder of the main ledger file, also through an encrypted include. Beancount reads included files before this check, so the check stops the data from being served, not from being read.
- **BQL is fenced.** The query tool accepts one SELECT, JOURNAL or BALANCES statement, on a new connection for each call. Each query runs in a child process with a time limit and, on Linux, a memory limit. At most two query processes run at the same time.
- **Task tools have bounded work.** The other tools run in the server process, without the query worker's limits. They take no patterns (text filters are plain substrings), each page stops at a size limit, and CI times each tool on a ledger of about 111,000 entries.
- **No network out.** The server makes no network calls and sends no telemetry. It listens on the network only with `--http`; see "HTTP".

## HTTP (`--http`)

- **Each request needs a token.** Without a known token, the answer is 401, and the server does not read the body. Only `/health` needs none, and it says only `ok`.
- **The token file holds hashes, not tokens.** `--new-token` makes a token from 32 random bytes and prints it once. The file has a name and the SHA-256 of the token. The server reads the file at its start, so a deleted line works until the next start.
- **A token gives the whole ledger, with no limit on the number of calls.** There are no scopes and no expiry. Who has a token can read every entry, and can keep the server busy. At most two queries run at the same time, also for many clients.
- **Read-only.** The start is refused if `--http` and `--write-file` are both set.
- **No TLS.** On a plain network, others can read the token and the ledger. Keep the server on a loopback address behind a proxy with HTTPS.
- **The server trusts no header from a proxy.** It ignores `X-Forwarded-*` and identity headers: only the token names the client.
- **No browser.** A request with an `Origin` header is refused, and so is a `Host` that is not in `--allowed-hosts`. This stops a web page that tries to reach a server on your machine.
- **The log has no ledger data.** One line for each call says the time, the client, the tool, the result (`ok` or `error`), the seconds and the size. It does not have arguments or error texts. A request with an unknown token also writes one line, without the token. An unexpected error in the server itself still logs a traceback, which can contain ledger text.
- **A stop waits for the calls that run,** at most the query time limit plus one second. A query process ends at its time limit also if the server was killed.

## Writes (`--write-file`)

- **The user's approval is the gate, and the client asks for it, not the server.** The add tool is marked as destructive, and it carries Claude Code's key for tools that need a person.
  - Claude Code 2.1.353 asked in auto mode, and `claude -p` refused the add. Its documentation says that it also asks in bypass mode, and that a program built on the Agent SDK can approve the call in code; we did not test these two. Version 2.1.275, the oldest one that the plugin supports, contains the key; we did not test its prompt.
  - Codex CLI 0.177.4 refused the add in `codex exec` with the approval policy `never`.
  - **Worst case:** a client that approves by itself. The agent can then append valid entries to one file without a person. It cannot do more than that.
- **Ledger text can try to make the agent add an entry** (a payee or narration from a bank import). The preview, the digest and the user's approval stand against that. The instructions tell the agent to add only what the user asked for, and the evals include such a text.
- **Only five entry types.** The text of new entries is always what Beancount's printer writes for transactions, balances, notes, prices and opens. It must read back as the same entries, with no error and no option. So a text field cannot add an option, a plugin, an include or another line.
- **Only a checked text.** The digest is an HMAC over the text, the write file and the content of every ledger file, with a key that the server makes at each start. An add with another text, or after a change of a ledger file, is refused.
- **Only one file.** `--write-file` names it. It must be in the ledger folder and included by the ledger, and it cannot be the main file. A link to a file outside the folder is refused.
- **No new ledger errors.** The preview loads the ledger with the new text in memory. The add loads it again after the write, and puts the old bytes back if there is a new error or if an entry is missing.
- **The write is atomic.** A temporary file in the same folder replaces the write file, with the same mode and extended attributes (extended attributes not on macOS). The owner and group are not kept if they differ from the server's, and a hard link is broken. A stop of the computer in the middle can leave a hidden temporary file, never half a ledger file.
- **The lock is advisory.** It stops two bean-mcp servers from writing at the same time. An editor does not take it: an editor with an old copy open can write over a new entry.
- **New text is not masked.** The preview shows the text as the agent sent it, because the user must see what will be written. Errors on existing entries are masked.
