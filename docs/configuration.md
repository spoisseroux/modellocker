# Configuration

Settings live in two files next to `compose.yaml`:

- **`.env`**: Compose reads it to fill in `compose.yaml` (folders, port, image), and passes on the settings that
  `compose.yaml` lists under `environment:`. Settings marked `.env` below belong here. If you put them in
  `modellocker.env` instead, `compose.yaml` overrides them with the value from `.env`.
- **`modellocker.env`**: passed to the app as is. Keep it `chmod 600`: it holds tokens and the password hash.

After changing either file, run `docker compose up -d`.

**Most app settings are also on the Settings page** (the ones marked *Settings page* below) and take effect right
away, no restart. Setting one in a file as well locks it on the page: the file wins. Folders, ports, the user,
sign-in, proxies and storage locations are only set here, on purpose: they decide how the container starts, or
who can get in.

| Setting | File | Default | Meaning |
|---|---|---|---|
| `MODELLOCKER_MODELS_DIR` | `.env` | `./library` | the archive folder (big disk or NAS mount) |
| `MODELLOCKER_DATA_DIR` | `.env` | `./data` | the SQLite registry; local disk only, never a network share |
| `MODELLOCKER_IMPORT_DIR` | `.env` | `./import` | folder offered on the Import page, mounted read-only |
| `PUID`, `PGID` | `.env` | 1000 | user the container runs as; must own the folders above |
| `MODELLOCKER_BIND`, `MODELLOCKER_PORT` | `.env` | `127.0.0.1`, 8770 | address and port on the host |
| `MODELLOCKER_IMAGE` | `.env` | `ghcr.io/spoisseroux/modellocker:latest` | pin a version, e.g. `:0.3` |
| `MODELLOCKER_ENV_FILE` | `.env` | `./modellocker.env` | where the secrets file is |
| `MODELLOCKER_MEM_LIMIT` | `.env` | `3g` | container memory limit |
| `MODELLOCKER_PUBLIC_URL` | `.env`, *Settings page* | | base URL other machines use, for copyable commands |
| `MODELLOCKER_RUNNER_NAME`, `_VRAM_GB`, `_RAM_GB` | `.env` | my-pc, 12, 64 | the first machine, created on first start; after that, use the **Machines** page ([machines](machines.md)) |
| `MODELLOCKER_EVALS` | `.env`, *Settings page* | published | `published`, `local` or `off` (each model can override it) |
| `MODELLOCKER_OLLAMA` | `.env` | | Ollama servers you can push to, `name=url,...` |
| `MODELLOCKER_DOWNLOADS` | `.env` | open | `key`: pulls by tools need an API key |
| `MODELLOCKER_ANON_SCOPES` | `.env` | empty | what agents may do without a key: `read`, `queue`, `mutate`, or `none`. Empty means `read`, or nothing once a password is set |
| `MODELLOCKER_PARALLEL_DOWNLOADS` | `.env` | 1 | downloads at once, 1 to 4 (also on the Activity page) |
| `MODELLOCKER_LOCATIONS`, `_DEFAULT_LOCATION` | `.env` | | extra storage ([storage](storage.md)) |
| `MODELLOCKER_S3_URL`, `_ENDPOINT`, `_REGION`, `_AUTO` | `.env` | | off-site copies ([storage](storage.md)) |
| `MODELLOCKER_PRUNE`, `_PRUNE_GRACE_DAYS` | `.env`, *Settings page* | off, 7 | scheduled pruning ([keeping current](keeping-current.md)) |
| `MODELLOCKER_REGISTRY_SNAPSHOTS` | `.env`, *Settings page* | 14 | daily registry copies kept, 0 = off ([storage](storage.md#if-the-registry-is-lost)) |
| `MODELLOCKER_UPDATE_CHECK` | `.env`, *Settings page* | 1 | look for a new ModelLocker release once a day, 0 = off ([upgrading](upgrading.md)) |
| `MODELLOCKER_TRUSTED_PROXIES` | `.env` | `127.0.0.1,::1,172.16.0.0/12` | addresses whose `X-Forwarded-For` is believed: add your reverse proxy if it runs on another machine ([reverse proxy](reverse-proxy.md)) |
| `MODELLOCKER_MAINTENANCE_HOURS` | `.env`, *Settings page* | any time | e.g. `2-6`: re-hashing, pruning and snapshots only then ([same machine](same-machine.md)) |
| `MODELLOCKER_HOST_LIBRARY` | Compose | `MODELLOCKER_MODELS_DIR` | the archive's path on the host, for **This computer** commands |
| `MODELLOCKER_PASSWORD_HASH` | `modellocker.env` | | enables sign-in; wrap the hash in single quotes ([security](security.md)) |
| `MODELLOCKER_PASSWORD` | `modellocker.env` | | plain password, hashed at startup; use instead of the hash |
| `MODELLOCKER_REQUIRE_PASSWORD` | `modellocker.env` | off | `1`: show only a "set a password" page until one is set (the NAS templates turn it on) |
| `MODELLOCKER_OPEN` | `modellocker.env` | off | `1`: no password on purpose; turns off that page and the warning banner |
| `MODELLOCKER_CAP_GB` | `modellocker.env`, *Settings page* | 1000 | downloads stop before the archive passes this size |
| `MODELLOCKER_KEEP_REVISIONS` | `modellocker.env`, *Settings page* | 2 | revisions kept per model before pruning is suggested |
| `MODELLOCKER_WATCH_HOURS` | `modellocker.env`, *Settings page* | 168 | how often to check upstream for changes |
| `MODELLOCKER_VERIFY_DAYS` | `modellocker.env`, *Settings page* | 90 | re-hash every archived file this often to catch disk damage; 0 turns it off |
| `HF_HUB_DISABLE_XET` | `modellocker.env` | 1 | Hugging Face downloads use plain HTTP, so a paused or interrupted file resumes where it stopped; 0 uses Xet, which can be faster but restarts an interrupted file |
| `MODELLOCKER_PICTURES` | `modellocker.env`, *Settings page* | 1 | fetch each publisher's logo once (Hugging Face, Civitai) into `<library>/assets/`; 0 shows lettered tiles and contacts nobody |
| `MODELLOCKER_HINTS` | `modellocker.env`, *Settings page* | 1 | tooltips that explain terms like Q4_K_M, Offload and mmproj, 0 = off |
| `MODELLOCKER_ACCENT` | `modellocker.env`, *Settings page* | graphite | default accent colour: graphite, violet, cobalt or berry. Each browser can pick its own, or any hue, under Settings → Appearance |
| `MODELLOCKER_AUTO_UPDATE` | `modellocker.env`, *Settings page* | 0 | 1: models you add start on *Auto-update* ([keeping current](keeping-current.md)) |
| `MODELLOCKER_WATCH_AUTHORS` | `modellocker.env`, *Settings page* | | Hugging Face orgs whose new releases show under Watching |
| `MODELLOCKER_NOTIFY_URL` | `modellocker.env`, *Settings page* | | incoming webhook for the weekly summary (Slack, Discord, Mattermost) |
| `HF_TOKEN`, `CIVITAI_TOKEN` | `modellocker.env` | | for gated repos and some Civitai files |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | `modellocker.env` | | keys for `MODELLOCKER_S3_URL` |

Running without Compose (for example `pip install .` and `python -m modellocker`) reads every setting from the
environment. Set `MODELLOCKER_ROOT` (the archive, default `/library`), `MODELLOCKER_DB` (default
`/data/registry.sqlite3`), and optionally `MODELLOCKER_IMPORT_DIRS`, `MODELLOCKER_LISTEN_HOST` (default `0.0.0.0`)
and `MODELLOCKER_LISTEN_PORT` (default 8080).
