# Changelog

All notable changes. Versions follow [semantic versioning](https://semver.org); the container image is tagged
`ghcr.io/spoisseroux/modellocker:<version>`, `:<major>.<minor>` and `:latest`. Upgrade notes are in
[docs/upgrading.md](docs/upgrading.md).

## Unreleased

- The demo library (`python -m modellocker demo`) now includes one quarantined model, so you can see the quarantine
  note and **Release from quarantine** without downloading pickle files. Like the rest of the demo, its files are
  empty placeholders.
- **Discover** page directly under **Library** in the sidebar for searching Hugging Face, Ollama, ModelScope and
  Civitai, with Hugging Face sort options (Trending, Downloads, Likes, Recent), a GGUF-only filter and a quick
  browse entry for trending models. Renamed **Discovered** in the UI to **Watching** (the `/discovered` URL is
  unchanged) so it stays distinct from **Discover**.
- Search results on **Discover** and **Add** now show sortable column headers (Source, Model, Kind, Capabilities,
  Fits, Details, Likes, Downloads, Updated, Size) with a **Columns** picker saved per browser to show or hide
  optional columns. Model capabilities (Tools, Vision, Reasoning, Coding, Chat, Image, Video, Audio, Embedding,
  GGUF, Gated) appear as compact color-dot tags that can be sorted by capability richness or clicked to filter.
- **Discover** adds a registered graphics card dropdown to filter results to models that fit in that card's VRAM
  (**Fits GPU** or **GPU + RAM**), estimated from Hugging Face GGUF/safetensors metadata and Civitai file sizes.
- **Library** and **Discover** remember their active search, filters and column sort in the current browser tab when
  you switch to another page and come back; clicking the active menu item again resets it.

## 0.3.4

### Security

- **Quarantined revisions are never served.** Before, only the ComfyUI view skipped them: `/files`, `/hf`, the Ollama
  registry, the `/v1` gateway, aliases, alias policies, Copy path, "Use it" and agents could all hand out a pickle
  revision. Now each of them uses the newest safe revision, or says there is none.
- **Release from quarantine** on the model page lists the pickle files, asks, then moves the revision from
  `quarantine/` to `models/`, updates its manifest and logs the release; **Quarantine again** reverses it. Agents
  use `release_quarantine`, with the revision's commit id as confirmation. The Status field no longer pretends to
  release anything.
- `/mcp` and the new `POST /api/models` take JSON only, so a page on another site can't send them as a form.
- Removing an old revision no longer makes the next revision's shared (hard-linked) files writable.

### Downloads

- **Zip archives and other links, pinned by SHA-256.** A `.zip` link needs `#sha256=`; with one, any https link
  works. The archive is checked, kept, and unpacked into a folder beside it, refusing path tricks, symlinks,
  encrypted entries, case collisions, more than 10,000 entries and zip bombs. A pickle inside (by name or by its
  first bytes) quarantines the revision. The pin is stored, so retries and re-downloads must match it, and a pinned
  link whose file changes upstream says so instead of offering an update that would fail. A file whose name gives
  no hint is quarantined if its first bytes are a pickle, and a zip is unpacked only if the disk can hold it.
- A deleted or corrupt revision can be downloaded again (it used to fail with "refusing to overwrite").
- Adding another quant of a repo you already have downloads it; the file patterns are merged, not replaced. A
  revision you quarantined or released by hand keeps that choice when files are added to it.
- Downloads commit in one step: a crash mid-commit leaves either the old state or the new one, never a revision with
  no files.
- **Try again** continues a failed download from the files it already has. A download that the disk can't hold is
  refused before it starts. Staging folders that no job can resume are removed at start-up; cancelling or deleting
  cleans staging in every storage location.
- One download per model: a second request (from the page, an agent, or the API) returns the job already queued.
- Moving, backing up and restoring a revision keep its manifest, so the registry can always be rebuilt from disk.
- A model's status follows its revisions: one pickle revision no longer marks a model with safe revisions as
  quarantined, and Auto-update no longer reports a quarantined download as "auto-updated".

### Scripts and agents

- `GET /api/models` (filter by `repo`, `source`, `status`, `category`, `quarantined`) and `GET /api/models/{id}`:
  each model with its path, revisions, files and hashes. See [docs/agents.md](docs/agents.md#scripts-without-mcp).
- `POST /api/models` adds a model from a script (JSON, a key with the `queue` scope) and returns
  `{model_id, job_id, url}`. A script that posts to a web form gets a 403 that names this endpoint.
- Agents: `push_to_ollama` works for Ollama-library and Civitai models and pushes files from the revision it names;
  sharded GGUFs are refused with a reason. `set_alias` checks names and machines like the web form does.

### History and small fixes

- Edits appear in History once per save, listing what changed (long values shortened, secrets hidden): status,
  priority, notes, patterns, category, pin and unpin, alias removal, approval. A save that changes nothing logs
  nothing. Empty names, unknown priorities and system statuses are refused.
- Dismissing a Discovered model that has downloads explains itself instead of failing with a 500.
- The model page warns when the only downloaded version is quarantined, with **Release from quarantine**.

## 0.3.3

### Updates: auto-update, ask me, or don't update

- Each model page has an **Updates** panel with one choice: **Auto-update**, **Ask me** (the default) or **Don't
  update**. It replaces the Lock button; the lock shows only on models set to Don't update. The add forms, Explore
  and the Ollama page offer the same choice, and **Update new models automatically** on the Settings page
  (`MODELLOCKER_AUTO_UPDATE=1`) sets the starting choice.
- Auto-update (Hugging Face, Civitai, ModelScope) downloads the new revision after each upstream check and verifies
  every file; the version you have stays until it's pruned. *auto-updated* appears under Updates only once the new
  revision has verified. It is *held* while it would pass the archive size limit, *skipped* after a Hugging Face
  license change until you review it, and a failed download is tried again at the next check (three times per
  revision).
- **Update available** badges on library cards and model pages, with **Update**, **Review changes** and **Dismiss**
  on the model page and under Updates. A dismissed version is never offered again on any source; a newer one is.
  Changed your mind? The model page keeps it, with **Bring it back** and **Update to it**. A failed update says why
  on the model page, with **Try again**.
- Every change to a model's Updates choice asks first, saying what will happen; Cancel keeps the old choice.
- Switching a model off Don't update checks it right away ("Checking for a new version now…"), so a newer version
  shows up, or downloads on Auto-update, without waiting for the weekly check. Agents' `lock_model` and
  `set_auto_update` do the same.
- A spinner in the corner of a card while its model downloads or updates; the library refreshes when that changes,
  never while you're typing or a dialog is open.
- Upstream changes: a renamed Hugging Face repo is noted and holds Auto-update until you look (Hugging Face keeps
  redirecting the old name), a model that returns after being removed says so, Civitai and direct links treat
  410 Gone as removed, and a failed check keeps a waiting update or a removed state visible instead of replacing
  it, with the error on the model page.
- Agents: `set_auto_update`, `skip_update`; `add_model` takes `auto_update` and reports the model's `updates`
  choice; `model_details` and `check_updates` report it, and the MCP instructions explain the choices.
- Migrations tolerate two processes starting at once.
- Discovered has **Dismiss all**. The library's kind filters stay on one line and scroll sideways, with arrows when
  some are out of view; the fit filters stay put. On Updates, **Check now** is a link, with what it does in its
  tooltip, and History is folded (with a count of new events), as it is on model pages.

### Changed

- ModelLocker is described as what it is day to day: a self-hosted model manager, server and archive. New tagline:
  *Manage your local AI models. Serve them across your network.*
- The README is shorter: two screenshots instead of a gallery.
- `docs/agents.md`: `test_source_key` is listed under `mutate`, where it has been since 0.3.2.

## 0.3.2

### Security (from a pre-launch review)

- The Synology, TrueNAS, Unraid and CasaOS templates now show only a "set a password" page until a password is set
  (`MODELLOCKER_REQUIRE_PASSWORD=1`); `MODELLOCKER_OPEN=1` runs without one on purpose. Without a password, every
  page reached by anything but localhost says so.
- Deleting a model refuses while a revision is pinned or the model is gone upstream.
- The `/v1` gateway and the update webhook go through the same address guard as downloads (no link-local or cloud
  metadata addresses), and a model server address can't carry a query, `#` or `user:pass@`.
- Registry snapshots leave out saved source tokens and the webhook URL. `list_settings` hides the webhook URL,
  token endings are no longer shown, and `test_source_key` needs the `mutate` scope.
- The Unraid template gets the same hardening as the others (read-only, no capabilities, no-new-privileges, process
  limit) and a plain password field. The installer never runs the container as root.

### Fixed

- Files reused from an earlier revision are re-hashed before they count.
- Rebuilding the registry with no `library.json` keeps categories like `llm/general`.
- A webhook saved on the Settings page works without a restart.
- Files a source publishes no hash for are marked "not checked" on the model page; small files say "git hash".
- README and docs say exactly what is checked, how, and what sign-in being off means.

From a pre-launch audit of the first run, the workflows and the UI:

- **Delete a model** from its page. A confirmation names the revisions and the size freed. It is refused while an
  alias points at the model or a download for it is running. The partial files of a paused download go too.
- Pasting a Hugging Face repo into Add opens its quant picker, with each file's size and fit, instead of a form
  that would fetch the whole repo.
- A model's page shows the download as it happens (waiting, downloading x of y, paused) and refreshes until it's
  archived.
- "What changed upstream" no longer contradicts itself when you already have the newest revision. That page now
  clears the stale flag, and it has its Download button at the top. The demo's update has a canned review that
  works offline.
- **Machines:**
  - "Add a machine" no longer overwrites a machine with the same name.
  - The first real computer you add replaces the placeholder (now called `my-pc` everywhere) as the default.
  - The welcome card links straight to describing it, and adding models comes first.
- **Connect:**
  - It says when only this computer can reach the archive, and how to change that.
  - Its commands use your newest model instead of `<org>/<repo>:<quant>`.
  - A new API key appears at the top of the page, once. A refresh can't create a second key, key names
    must be unique, and revoked keys can be removed from the list.
- The Updates badge counts upstream news, not your own actions.
- **Forms:** mistakes in a form come back as a page that says what to fix, never as raw JSON. The API-key and
  alias name checks work in Chrome again.
- **Confirmations:**
  - These actions now ask first: removing an alias, deleting a collection, cancelling a download, dismissing a
    discovery from its page, and switching pruning to Auto.
  - In dark mode the red button's text is readable.
  - Enter cancels instead of confirming.
- **Layout:**
  - On a phone, the Updates table no longer runs off the screen.
  - On short laptop screens the sidebar tightens and fades to show there's more.
  - Filter chips wrap on desktop.
  - Library rows put a gap between fit and speed.
  - Activity shows readable times.
  - The Ollama tab no longer reads like an error.

## 0.3.1

- **Fix:** on the computer running ModelLocker, `ollama pull` with the command from Connect, Aliases or a model
  page stopped partway through. Ollama tries IPv6 for `localhost` and doesn't fall back when fetching the model
  file, while the default install listens on 127.0.0.1 only. Commands now name `127.0.0.1` when you browse at
  `localhost`.
- New tagline: *Download AI models once. Serve them across your network.* The README examples use an HTTPS address.

## 0.3.0

- **Connect leads with loading a model.** The archive's address comes first (with a nudge to HTTPS when it's plain
  HTTP), then tabs for Ollama, ComfyUI, LM Studio (new), llama.cpp, Hugging Face tools and direct URLs, using one
  of your real aliases in every command. Chat apps, agents and API keys follow; source tokens, agent activity and
  Ollama recipes are folded at the bottom. Tabs work with the arrow keys and copy buttons are labelled.
- Locked models carry a lock in the library, the discovery notice can be dismissed, the logo keeps turning across
  page changes (and winks when hovered), and Firefox no longer shows an unstyled frame between pages.

- **Graphite accent, or any colour.** The accent is graphite by default, so the logo and the status colours
  (fits, with RAM, errors) carry the colour. Settings → Appearance offers violet, cobalt (the old blue), berry, and a
  rainbow swatch that opens a hue slider; any hue is kept dark or light enough to read (WCAG AA in both themes).
  The choice is saved per browser; the default for everyone is under General (`MODELLOCKER_ACCENT`). Links in text
  are underlined, keyboard focus is a solid ring with a gap, and the current page and recommended rows get a bar as
  well as a tint, so nothing depends on colour alone. The first GPU in placement bars takes the accent too. The hue
  slider is vanilla-colorful (MIT), served from the container, no CDN.
- **Launch review fixes.** The library no longer overflows at laptop widths (Scores hides below 1400 px), the lock
  icon is text-sized, the mobile menu toggle no longer shows on desktop, and the sidebar scrolls on short screens.
  Unknown pages get a page with a way back instead of raw JSON. On phones the library rows show fit, size and
  status under the name. Faint text and form borders meet contrast minimums. "All" searches Hugging Face, Ollama
  and ModelScope with exact name matches first; Civitai is searched when you pick it.
- **Small motions.** Copy buttons swap to a drawn check; confirmations (settings saved, watching a publisher,
  dismissed) are toasts that leave faster than they arrive; refused fields and error messages shake once; search
  boxes have a clear button; the search on Add shows skeleton rows and what it is asking while it waits; popovers
  and the confirm dialog grow out of place; checkboxes draw their check; library numbers pop in once per visit.
  All of it is off when the system asks for reduced motion.
- **Fix:** Copy buttons did nothing over plain http (e.g. `http://nas:8770`); they now fall back to a selection copy.
- **Quieter design.** The library opens as a table (Cards is still one click away). Formats and quants are one
  line of text instead of pills, fit and status only use colour when something needs attention (needs RAM,
  won't fit, damaged, removed upstream), stats sit on a plain line instead of boxes, cards have no outlines,
  numbers line up, and the dark theme uses warmer greys with a calmer accent.
  The same treatment runs through every page: panels without outlines, tables without boxes, plain-text specs
  and hardware, one metadata line on model pages, quieter history lists, and Storage and Updates point to
  Settings instead of environment variables.
- **One search on Add.** Explore and Add are one page: a single box searches Hugging Face, Ollama, ModelScope and
  Civitai at once (Civitai without adult content), or takes a pasted link. Hugging Face repos open the quant picker,
  Ollama models open a tag picker with sizes and fit, and the rest open the filled-in Add form. `/explore` redirects
  there, and `GET /api/search` does the same for agents.
  If ollama.com's search or tags page fails, an exact name is still found through the Ollama registry, and a
  weekly CI job (`live sources`) checks every source's search so a changed page is caught early.
- **Watch a publisher** from its model page instead of typing it into Settings.
- **New alias** form on the Aliases page.
- Primary buttons are plain ink instead of blue; blue is kept for links, the current page and counts.
- **Plainer interface.** Library filters sit on one scrollable line, fit filters say "Fits on GPU" and "Fits with
  RAM", and *Save view* only appears once there's a search or filter to save. Discovered lists one model per row with
  a guessed category: *Review* opens it with the quant picker; *Dismiss* works in place. Gated models warn when no
  Hugging Face token is set. Actions that come back to the same page keep your scroll position, and pages change
  without a white flash in browsers that support view transitions.
- **Terms explained.** Quants (Q4_K_M, IQ2_S...), fit, vision projectors, commits and locks show a plain-language
  tooltip; turn them off with *Explain terms* in Settings.
- **Settings page.** Size limit, checks, pruning, maintenance hours, the webhook, watched publishers and more can be
  changed in the app, and apply right away. An environment variable still wins and shows as locked. Agents can
  use `list_settings` and `set_settings`.
- **One endpoint for harnesses.** `/v1` is OpenAI-compatible: `GET /v1/models` lists aliases and archived models,
  and chat, completion and embedding requests are forwarded (streamed) to the model server on a machine
  (llama-swap, Ollama, LM Studio, vLLM). Ollama servers pull from the archive on first use.
  `/api/llama-swap.yaml?machine=` writes a llama-swap config for every archived GGUF that fits
  ([docs](docs/harnesses.md)).
- **Same computer.** Mark the machine ModelLocker runs on: model pages get a **This computer** tab that loads files
  in place, its fit holds RAM back for ModelLocker, and `MODELLOCKER_MAINTENANCE_HOURS` keeps re-hashing, pruning
  and snapshots to a window ([docs](docs/same-machine.md)).
- **Agent-first setup.** Hugging Face and Civitai tokens can be saved on Connect, over MCP (`set_source_key`,
  `test_source_key`, `list_sources`) or with `python -m modellocker source-key set`. `server_status`,
  `GET /api/status` and `python -m modellocker status` report what's left to set up. `/llms.txt` points agents at
  everything ([docs](docs/agents.md#set-it-up-with-an-agent-no-browser-needed)).
- **Update check.** ModelLocker looks for a new release once a day and says so in the sidebar and on the new
  **About** page, with the upgrade command. `MODELLOCKER_UPDATE_CHECK=0` turns it off.
- **Light, dark or automatic**, from a switch at the bottom of the sidebar. Calmer styling: no coloured strips
  or rainbow accents.
- Unlocking a model asks for confirmation instead of a countdown.
- `X-Forwarded-For` is only believed from localhost and Docker networks (`MODELLOCKER_TRUSTED_PROXIES` adds
  more). Before, anyone reaching the port could fake their address and get around the sign-in rate limit.
- The HTTP API is described at `/api/openapi.json`. Release images carry an SBOM, build provenance and the MCP
  registry label. New guides: [reverse proxy](docs/reverse-proxy.md), [dashboards and monitoring](docs/integrations.md),
  [network connections](docs/privacy.md), [Tailscale](docs/tailscale.md) (with a sidecar compose file in
  `deploy/tailscale/`). A CasaOS app template is in `deploy/casaos/`.
- **Machines.** List the computers that run your models, by hand or with one command on each
  (`curl …/machines/report.sh | sh`, or `irm …/machines/report.ps1 | iex` on Windows). Fit marks are per machine,
  with a picker in the sidebar, and each model page shows the fit on every machine. Alias profiles are now
  machines. `MODELLOCKER_RUNNER_*` only creates the first machine. New MCP tool `list_machines`, and a `machine`
  argument on `search_library` ([docs](docs/machines.md)).
- **Several GPUs, unified memory and speed.** A machine can have any number of GPUs (pick a card and its memory is
  filled in), Apple-style unified memory and a RAM type. Language models split across every card; image, video and
  audio models use the largest one. Each model page shows the split as a bar per GPU and RAM, with a rough
  tokens-per-second estimate from memory bandwidth (mixture-of-experts models count their active experts). The
  report scripts find every NVIDIA and AMD card and, on Windows, the RAM type and speed.
- **A gentler first run.** An empty library shows three steps (machines, models, tools), and a new **starter list**
  page offers hand-checked open models with fit and speed for your machine, ticked and downloaded in one go.
- **Inter** is bundled as the interface font (SIL Open Font License), with warmer paper and ink colours; times read
  *today 07:08* instead of ISO stamps.
- **Clearer start-up error** when the library or data folder isn't writable; the image now creates both folders
  owned by the app user, so a plain `docker run` works.
- **A livelier library.** Each publisher's logo next to its models (fetched once into the archive, a lettered tile
  when there is none; `MODELLOCKER_PICTURES=0` turns fetching off), a colour and icon per kind of model, chips for
  size, quantization and format, and a *verified N days ago* seal from the last checksum pass.
- **Works on phones.** A compact header with a menu button below 900 px; wide tables scroll sideways.
- **Aliases page redesigned**: one card per alias, a row per machine with its Ollama command and URL, and a plain
  description of how it stays current.
- **ComfyUI.** Image and video models sorted into ComfyUI's folders, two ways: a one-line sync script that copies
  them to the PC running ComfyUI (verified, resumable, re-runnable), or a hard-linked `views/comfyui` folder on
  the archive for `extra_model_paths.yaml`. On **Connect > ComfyUI** ([docs](docs/connect.md#comfyui)).
- **Interrupted Hugging Face downloads resume** where they stopped, after a pause or a restart: downloads use plain
  HTTP by default (`HF_HUB_DISABLE_XET=0` switches Xet back on).
- **Scheduled integrity checks.** Every archived file is re-hashed every 90 days (`MODELLOCKER_VERIFY_DAYS`), one
  revision at a time in the background. Damage marks the revision and says which files; **Storage** shows progress.
- **Lock a model** to keep the version you have: no upstream checks and never offered an update. One button on
  the model page, a checkbox when adding (also in Explore), and `lock` on the MCP `add_model` tool plus a new
  `lock_model` tool. Replaces the *Check upstream weekly* checkbox.
- **New logo and wordmark**, and the display name is now ModelLocker.
- **Renamed to ModelLocker** (was ai-library): the package, command, image, settings (`MODELLOCKER_*`) and
  per-revision manifest (`modellocker-manifest.json`). Import and `rebuild` still read the old `ai-library-manifest.json`.
- **The registry can be recovered.** Daily snapshots of the registry go next to the models (and to S3 when it is
  set up), a copy is kept before an upgrade migrates it, and `python -m modellocker rebuild` re-registers every
  revision folder from its manifest, in place, with aliases, collections and policies from `library.json`
  ([storage](docs/storage.md#if-the-registry-is-lost)).
- **`/healthz` fails (503) when a download or push thread has died**, so Docker marks the container unhealthy.
- **Pinned dependencies:** the image is built from `requirements.lock`, and `pyproject.toml` caps major versions.
- An empty `MODELLOCKER_ANON_SCOPES` now means the default (`read`, or nothing once a password is set), and `none`
  turns anonymous agent access off. Before, the empty value that `compose.yaml` passes meant no access at all.
- The port the app listens on inside the container is `MODELLOCKER_LISTEN_PORT` (was `MODELLOCKER_PORT`, which
  clashed with the host port setting in `.env`).
- The weekly summary webhook also works with Discord. `MODELLOCKER_S3_REGION` is passed through `compose.yaml`.
- The Compose container is named `modellocker`, so `docker exec modellocker ...` works.
- NAS templates: sign-in guidance (the port is open to the network), an optional import folder, and download
  memory caps matching `compose.yaml`.
- `SECURITY.md`, `CONTRIBUTING.md`, issue templates, and a new logo.

### Hardening before the first public release

None of these shipped in an installable version; listed so the code history makes sense.

- **Security.**
  - A source token saved by an agent (`set_source_key`) was written to the agent log, visible on Connect and through
    `/api/agent/log`. Tokens and secret settings are now logged as `(hidden)`, and existing rows are cleaned on upgrade.
  - *Sign out everywhere* now needs you to be signed in; before, anyone who could reach the port could sign everyone out.
  - The sign-in page no longer follows a `next=` address like `/\\example.com` to another site.
  - Without a password, the app only answers to IP addresses, short and local names and its public URL
    (`MODELLOCKER_ALLOWED_HOSTS` adds more), which stops DNS rebinding.
  - Pages send `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy` and a frame/form `Content-Security-Policy`.
  - Downloads refuse link-local and cloud metadata addresses on every redirect hop.
  - The CasaOS template has a password field and says to set it.
- Privacy page: the search on Add contacts every source picked, now listed.
- `pip install` from a built package now includes the logo templates.

## 0.2.0

### Find and add models
- **Explore Hugging Face** in the app: search, sort by downloads, likes or recency, and open a repo to see every
  quantization with its size and whether it fits your GPU machine. The largest one that fits is preselected.
- **Peek inside a GGUF** before downloading: architecture, parameter count, quantization and context length, read
  from the file header with a few HTTP range requests (no full download).
- **New sources:** ModelScope (`modelscope.cn/models/org/name`), the Ollama library (`ollama.com/library/qwen3:8b`,
  served back to Ollama byte for byte), and any `https://` model file, optionally with `#sha256=` so the download is
  checked.
- **Import models you already have:** a Hugging Face cache, an Ollama models folder, or loose GGUF/safetensors
  files. Each file is hashed (and checked against the source's hash where one exists) and copied in; the originals
  are never touched.

### Keep it current
- **Review an update before applying it:** files added, changed and removed upstream, how much has to be
  downloaded and how much is reused from the copy you already have. Unchanged files are hard-linked, not fetched again.
- **Alias upgrade policies:** an alias can follow the newest verified revision of its model, or the best-scoring
  model in a category (by a benchmark you choose) that fits your GPU. Notify-only or automatic, with a soak time and
  one-click rollback.
- **Scheduled pruning** (`MODELLOCKER_PRUNE=report|auto`): a daily plan of old revisions with a delete-after date;
  `report` is a dry run, `auto` deletes after the grace period unless you pin the revision.

### Downloads
- Pause, resume and cancel downloads; choose how many run at once (1 to 4).
- Dropped connections resume where they stopped.
- Errors in plain language, with what to do next (gated repo, wrong token, disk full, rate limited...).

### Storage
- **Several storage locations** (`MODELLOCKER_LOCATIONS`): choose per model where new revisions go, and move
  revisions between locations. Every file is re-hashed at the destination before the old copy is removed.
- **Off-site copies on S3-compatible storage** (AWS, R2, B2, Wasabi, MinIO): back up revisions by hand or
  automatically, and restore a damaged or deleted revision from its model page.

### Organize
- **Saved views:** save any library filter and find it in the sidebar.
- **Collections:** hand-picked sets of models with notes. Agents can list them and add to them over MCP.

### Security
- **Optional sign-in** (`MODELLOCKER_PASSWORD_HASH`): one password, signed session cookie, rate-limited login,
  "sign out everywhere". Tools keep working with API keys; `MODELLOCKER_DOWNLOADS=key` requires a key for pulls too.

### Install
- Multi-arch images (amd64, arm64) on GHCR, built and released from tags.
- One-command install (`install.sh`) and templates for Unraid, TrueNAS SCALE and Synology.

## 0.1.0

First version: archive Hugging Face and Civitai models pinned to a commit and checked against the
publisher's SHA-256; watch for updates; serve models to Ollama (registry API), llama.cpp, Hugging Face tools
(`HF_ENDPOINT`) and agents (MCP with scoped API keys); fits-your-GPU marks and published benchmark scores.
