# Upgrading

```sh
cd ~/modellocker
cp -a data data.bak-$(date +%F)          # the registry; upgrades never touch the models folder
docker compose pull && docker compose up -d
```

Or run `install.sh` again: it does the same and keeps your settings.

The registry migrates itself on start. New tables and columns are added and nothing is dropped. The first start of
a new version also keeps the old registry as `library/registry-backups/before-<version>-*.sqlite3`.

To go back, restore `data.bak-*` and pin the previous version in `.env`, for example
`MODELLOCKER_IMAGE=ghcr.io/spoisseroux/modellocker:0.3.0`.

Images are tagged `:latest`, `:<major>.<minor>` (patch updates only) and `:<version>`. Pin `:<major>.<minor>` if
you only want fixes.

## Knowing when there's a new version

ModelLocker checks GitHub for a new release once a day. When there is one, the sidebar says so and **About** (click
the version at the bottom of the sidebar) shows what changed and the command to upgrade. Agents see it in
`server_status`. Only the version number is fetched: nothing about your library is sent. Turn it off on the
Settings page or with `MODELLOCKER_UPDATE_CHECK=0`.

ModelLocker doesn't upgrade itself: that would need access to the Docker socket, which is the same as root on the
host. To upgrade on a schedule, use what you already have: Watchtower, Diun, or your NAS's app updater all work
with the `:<major>.<minor>` tag below.

## Before each upgrade

Read that version's section in the [changelog](../CHANGELOG.md). When `compose.yaml` or `.env.example` change, take
the new `compose.yaml` and compare your `.env` with `.env.example`; `install.sh` fetches the new `compose.yaml` for
you and leaves `.env` alone.

## Version notes

### 0.3.4

- Quarantined revisions stop being served the moment you upgrade. If a tool loaded a pickle-only model from
  ModelLocker before, it now gets a 404 or "quarantined" until you open the model and click **Release from
  quarantine**. Models whose status label you set to "active" by hand are still quarantined: release them.
- Scripts that posted to `/add` without an Origin header now get a 403 with a JSON message. Use `POST /api/models`
  (JSON, a key with the `queue` scope) instead.
- `/mcp` requires `Content-Type: application/json`, which every MCP client sends.
- A new registry column (`models.pinned_sha256`) is added on first start; nothing to do.

### 0.3.0

- App settings moved to the new **Settings** page. Any you set in `.env` or `modellocker.env` keep working and show
  as locked there; delete them from the file (then `docker compose up -d`) to manage them on the page instead.
  Older example files set several to their defaults (`MODELLOCKER_EVALS=published`, `MODELLOCKER_PRUNE=off`,
  `MODELLOCKER_CAP_GB=1000`...), which also locks them.
- Your `MODELLOCKER_RUNNER_*` settings become the first machine on the **Machines** page. Later changes to them are
  ignored: edit the machine there instead. Existing alias profiles other than `default` need a machine of the same
  name before you can set new aliases for them; pulling by those profiles keeps working.
- If you ran the pre-release under its old name, ai-library: rename `ai-library.env` to `modellocker.env` and every
  `AI_LIBRARY_*` setting to `MODELLOCKER_*`, and switch the image to `ghcr.io/spoisseroux/modellocker`. Existing
  libraries keep working; their `ai-library-manifest.json` files are still read.
- Running without Compose: the listen port setting is now `MODELLOCKER_LISTEN_PORT`.
