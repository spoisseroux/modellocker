# Keeping current

## Upstream checks

Every `MODELLOCKER_WATCH_HOURS` (default weekly) the archive checks each tracked model for a new revision, removal,
gating or a license change, and lists new releases from `MODELLOCKER_WATCH_AUTHORS` under **Watching**.
`MODELLOCKER_NOTIFY_URL` receives a short summary. What happens to a new revision depends on the model's
**Updates** choice.

## Updates: auto-update, ask me, or don't update

Each model page has an **Updates** panel with three choices (the add forms offer the same):

- **Auto-update** (Hugging Face, Civitai and ModelScope models with a copy archived): after each check the new
  revision downloads by itself, every file verified. On Hugging Face, files that didn't change are hard-linked
  instead of downloaded again. The version you have stays until it's pruned, and *auto-updated* appears under
  **Updates** only once the new revision has verified. Under **Updates** you may also see:
  - *held*: the download would pass the archive size limit. It goes ahead at a later check once there's room.
  - *skipped*: the license changed, or the repo was renamed, upstream (seen on Hugging Face). Nothing downloads by
    itself until you download an update yourself or pick Auto-update again. The model page says which.
  - *failed*: the download didn't finish. It's tried again at the next check, up to three times per revision. The
    model page shows why, with **Try again**.

  Aliases still move only if their own policy says so. Ollama tags and direct links have no exact revision to fetch,
  so they offer Ask me and Don't update.
- **Ask me** (the default): a new revision shows an **Update available** badge on the model's card and page and is
  listed under **Updates**. Choose **Update** to download it, **Review changes** to see what changed first, or
  **Dismiss** to stay on what you have: that revision isn't offered again, a newer one is. Changed your mind? The
  model page keeps it with **Bring it back** and **Update to it**. Picking Auto-update clears dismissals.
- **Don't update**: keep it exactly as downloaded, a known-good build, a version a project depends on. It isn't
  checked upstream, never listed under **Updates**, and shows a lock in the library. Switching it to Ask me or
  Auto-update checks that model right away instead of waiting for the next scheduled check.

While a model downloads or updates, its card shows a spinner in the corner and the version you have keeps working.

**Update new models automatically** on the Settings page (`MODELLOCKER_AUTO_UPDATE=1`) makes *Auto-update* the
starting choice for models you add (Add, Discover, the starter list, Watching, agents); models already in the
library keep theirs. A registry rebuilt from the manifests starts every model on Ask me. Agents use
`set_auto_update`, `lock_model`, `skip_update`, or `auto_update` / `lock` on `add_model`.

## When a model changes or disappears upstream

Nothing local is ever deleted because of what happens upstream.

- **Removed, gated or disabled** (404 or 410 Gone for Civitai and direct links): the model page says so, your copy stays and is still served, and pruning won't
  touch it: it may be the last copy anywhere. The checks continue, and *upstream-back* appears if it returns.
- **Renamed** (Hugging Face redirects the old name): *upstream-renamed* names the new repo. Checks and downloads
  still use the old name through that redirect; your copy keeps its name and folder. Because someone could later
  take the old name, Auto-update pauses until you update it yourself or pick Auto-update again.
- **A check that fails** (network, rate limit, an outage) doesn't hide an update that was waiting or a model that's
  gone. The model page shows the error, and the next check tries again.

## Review before updating

**Review changes** on a model or on **Updates** compares the new commit with your copy, for the files you archive:
added, changed and removed, how much must be downloaded and how much is reused. Unchanged files are hard-linked
into the new revision, not downloaded again. Old revisions stay until you prune them.

## Alias policies

An alias (`best-coding`, `best-coding@laptop`) is a stable name for the current pick. On **Aliases**, each one
can keep itself current:

- **Follow the model**: move to the newest verified revision of the same model.
- **Follow a category**: move to the downloaded model with the highest score on a benchmark you name (say
  `LiveCodeBench`) that fits the alias's machine (or fits with offload), and only if it wins by at least N points.

*Tell me* records an event; *switch the alias* moves it and keeps the previous pick for **Roll back**, which also
drops the policy to *tell me* so it does not flip straight back. A new revision must be at least `soak` hours old
(default 24) and fully hash-checked first. Agents can set policies with `set_alias_policy`.

## Pruning

Revisions beyond the newest `MODELLOCKER_KEEP_REVISIONS` per model are suggested on **Storage**, except pinned,
aliased and critical ones, and anything whose model vanished or was gated upstream.

`MODELLOCKER_PRUNE`:
- `off` (default): suggestions only; deleting needs you to type the revision id.
- `report`: once a day, a plan with a delete-after date for each suggestion (`MODELLOCKER_PRUNE_GRACE_DAYS`, default
  7), recorded as an event. Nothing is deleted.
- `auto`: the same plan, and revisions are deleted once their date passes. Pin one (**Keep**) to save it.

Start with `report` for a week and read the events before switching to `auto`.
