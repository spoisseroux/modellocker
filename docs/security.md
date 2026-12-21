# Security

## Sign-in

```sh
docker run --rm -it ghcr.io/spoisseroux/modellocker hash-password
```

Put the result in `modellocker.env` in single quotes: `MODELLOCKER_PASSWORD_HASH='pbkdf2_sha256$...'`. In a compose
file (the NAS templates), write every `$` in the hash as `$$`. Or set `MODELLOCKER_PASSWORD` to a plain password and
it is hashed at startup. The web UI
then needs the password (signed session cookie, rate-limited login, *Sign out everywhere*). Tools and agents use
API keys from the Connect page. Pulls (Ollama, `/hf`, file URLs) stay open on your network unless you set
`MODELLOCKER_DOWNLOADS=key`; then they need a key too (`Authorization: Bearer ...`).

**Without a password, anyone who can reach the port can do anything the web UI can**: add, change and delete
models, create API keys, replace source tokens and turn on automatic pruning. The cross-site checks below stop other
web pages from doing it through your browser; they don't stop a script on your network. So:

- The default install listens on `127.0.0.1` only.
- The NAS templates open the port to your network, so they set `MODELLOCKER_REQUIRE_PASSWORD=1`: until a password is
  set the app shows only a page asking for one. Set `MODELLOCKER_OPEN=1` instead if everyone who can reach it is
  trusted.
- Reached by any address other than localhost without a password, every page carries a warning.

Otherwise keep it on a private network ([Tailscale](tailscale.md) works well), or put a reverse proxy with
authentication in front. API key scopes and `MODELLOCKER_ANON_SCOPES` only mean something once a password is set.

Without a password ModelLocker also only answers to addresses a web page can't take over: IP addresses, short names
(`http://nas:8770`), local names (`.local`, `.lan`, `.home.arpa`, `.ts.net`) and the address you set as
`MODELLOCKER_PUBLIC_URL`. Another domain gets a short error instead of the app; add it to `MODELLOCKER_ALLOWED_HOSTS`
(comma-separated) or set a password. This stops DNS rebinding: a site you visit pointing its own name at your server.
Behind a reverse proxy on your own domain, that usually means `MODELLOCKER_ALLOWED_HOSTS=models.example.com`.
`/healthz` answers on any name, for uptime checks.

## What it fetches

ModelLocker downloads whatever URL you add, including addresses on your own network, so anyone who may add models
can make it read a page on your LAN and keep the result. It refuses link-local and cloud metadata addresses
(`169.254.x.x`, `fe80::`, `100.100.100.200`, `fd00:ec2::254`), on every redirect hop. The same rule covers the `/v1`
gateway's requests to a machine's model server and the update webhook. A model server address may only be a host,
port and path (no query, `#` or `user:pass@`). With a password set, only signed-in people and API keys with the
`queue` scope can add models or report a machine.

Tokens given to agents (`set_source_key`) and secret settings are shown as `(hidden)` in the agent log. Source
tokens are never sent back by the API or shown on a page, and `list_settings` hides the webhook URL. Tokens saved on
the Connect page are stored in the registry database (in `/data`, which should be local disk); registry snapshots in
the library folder and on S3 leave them out, along with the webhook URL and the sign-in secret.

## The container

Read-only root filesystem, all capabilities dropped, `no-new-privileges`, a process limit, no Docker socket. It
runs as your `PUID` (the installer never uses root: run as root, it uses uid 1000), as `99:100` on Unraid and as
your DSM or TrueNAS user. The CasaOS template is the exception: CasaOS creates its folders as root, so it runs as
root, still with no capabilities.

## Downloads

- Nothing downloaded is ever imported or run; `trust_remote_code` is not used anywhere.
- Pickle weights (`.bin .pt .pth .ckpt .pkl`) are skipped when a safetensors/GGUF copy exists; pickle-only repos go
  to `quarantine/`. A quarantined revision is never served: not through `/files`, `/hf`, the Ollama registry,
  `/v1`, ComfyUI, aliases or agents. **Release from quarantine** on the model page (or the `release_quarantine`
  tool, which needs the revision's commit id as confirmation) lists the pickle files, asks, moves the revision to
  `models/` and logs who released it; **Quarantine again** moves it back. The Status field can't release it.
- Zip archives are unpacked only when their SHA-256 is pinned, and never outside their own folder (see
  [sources](sources.md#zip-archives-and-other-links)).
- Model cards are shown as escaped text. POSTs must come from the app's own origin. Scripts use the JSON API
  (`POST /api/models`, `/mcp`), which takes JSON only, so a web page on another site can't send it as a form.
- Files from upstream with unsafe paths (`..`, absolute) are refused.
