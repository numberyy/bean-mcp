# Use bean-mcp from another machine

The ledger and the server stay on one machine, here called the server. The AI
client runs on another one. There are two ways:

- [SSH](#ssh): the simplest way for one person who can already log in with SSH.
- HTTP with a token: behind [Caddy](#https-with-caddy) or another HTTPS proxy, or
  in your [Tailscale](#tailscale) network. To keep the server running, use
  [systemd](#keep-it-running-with-systemd) or [Docker compose](#docker-compose).

Everything that a tool returns goes to the AI client and to its model provider.
[SECURITY.md](../SECURITY.md#http---http) says what a token can do.

## SSH

The client starts the server through SSH and talks to it over the connection.
There is no port, no token and no service. In Claude Code:

```bash
claude mcp add beancount -- ssh -T ledger-host /home/alice/.local/bin/uvx bean-mcp --ledger /home/alice/ledger/main.beancount
```

- Use the full path of `uvx`: a command over SSH often does not get your shell's
  PATH.
- Log in with a key. The client cannot type a password.
- The tools that [add entries](../README.md#add-entries) work this way too, with
  `--write --write-file inbox.beancount`.

## HTTPS with Caddy

The server listens on its own machine only, and [Caddy](https://caddyserver.com)
does the HTTPS. Start the server with the host name that the clients use:

```bash
uvx bean-mcp --ledger /home/alice/ledger/main.beancount --http 127.0.0.1:8321 --token-file /home/alice/bean-mcp-tokens --allowed-hosts bean.example.com
```

`Caddyfile`:

```
bean.example.com {
	reverse_proxy 127.0.0.1:8321
}
```

Another proxy works too if it keeps the `Host` header. If it does not, the server
answers with the status 421.

## Tailscale

[Tailscale Serve](https://tailscale.com/kb/1312/serve) does the HTTPS for the
devices in your tailnet. Start the server with the full name of the machine in the
tailnet:

```bash
uvx bean-mcp --ledger /home/alice/ledger/main.beancount --http 127.0.0.1:8321 --token-file /home/alice/bean-mcp-tokens --allowed-hosts ledger-host.example.ts.net
```

```bash
tailscale serve --bg 8321
```

- Clients use `https://ledger-host.example.ts.net/mcp` and still need a token. The
  server does not read the names of users that Tailscale sends.
- If the machine already uses port 443, take another one:
  `tailscale serve --bg --https=8443 8321`. Clients then use port 8443.
- The certificate puts the name of the machine in a public list.
- `tailscale serve --https=443 off` turns it off.

## Keep it running with systemd

Save this as `~/.config/systemd/user/bean-mcp.service`. It gives the server a
read-only view of your files, except the two folders of uv. `%h` is your home
folder.

```ini
[Unit]
Description=bean-mcp over HTTP

[Service]
ExecStart=%h/.local/bin/uvx bean-mcp@0.3.0a1 --ledger %h/ledger/main.beancount --http 127.0.0.1:8321 --token-file %h/bean-mcp-tokens
Restart=on-failure
# uvx ends with 143 after a normal stop.
SuccessExitStatus=143
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=%h/.cache/uv %h/.local/share/uv

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now bean-mcp
loginctl enable-linger   # run it also when you are not logged in
journalctl --user -u bean-mcp   # one line for each call
```

After a change of the token file: `systemctl --user restart bean-mcp`. A stop or a
restart ends the queries that run.

## Docker compose

There is no bean-mcp image. This file uses the public image of
[uv](https://docs.astral.sh/uv/guides/integration/docker/) and mounts the ledger
folder read-only. Save it as `compose.yaml` next to the file `tokens`:

```yaml
services:
  bean-mcp:
    image: ghcr.io/astral-sh/uv:python3.13-trixie-slim
    command: uvx bean-mcp@0.3.0a1
    environment:
      BEANCOUNT_FILE: /ledger/main.beancount
      BEAN_MCP_HTTP: 0.0.0.0:8321
      BEAN_MCP_TOKEN_FILE: /tokens
      UV_TOOL_DIR: /tmp/uv-tools
    volumes:
      - /home/alice/ledger:/ledger:ro
      - ./tokens:/tokens:ro
      - uv-cache:/root/.cache/uv
    ports:
      - 127.0.0.1:8321:8321
    read_only: true
    tmpfs: /tmp
    security_opt: ["no-new-privileges:true"]
    restart: unless-stopped

volumes:
  uv-cache:
```

Inside the container the server listens on each address, but `ports` opens it only
on the machine itself.

We tested this file with rootless Podman (`podman-compose`), not with Docker.

## Clients

Make one token for each client, so you can remove one without the others.

**Claude Code**

```bash
claude mcp add --transport http beancount https://bean.example.com/mcp --header "Authorization: Bearer THE_TOKEN"
```

**Codex CLI** reads the token from an environment variable:

```bash
codex mcp add beancount --url https://bean.example.com/mcp --bearer-token-env-var BEAN_MCP_TOKEN
```

**VS Code**, and Claude Code for one project: `.mcp.json` in the project folder.
Both read the token from the environment variable, so the file holds no secret. We
tested it with Claude Code; for VS Code it follows the documentation.

```json
{
  "mcpServers": {
    "beancount": {
      "type": "http",
      "url": "https://bean.example.com/mcp",
      "headers": { "Authorization": "Bearer ${BEAN_MCP_TOKEN}" }
    }
  }
}
```

**claude.ai.** Anthropic's cloud makes the connection, not your computer. So the
server needs a public HTTPS address on port 443; an address on a tailnet or a
home network does not work. Anyone can then reach the server, and the token is
its only protection.

1. On <https://claude.ai/customize/connectors>, add a custom connector with the
   URL `https://bean.example.com/mcp`.
2. As the sign-in method, choose "API key". Paste the token without the word
   `Bearer`.
3. Under "Send as", choose "Authorization: Bearer".

To see if the server runs: `curl https://bean.example.com/health` answers `ok`.
