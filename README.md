<div align="center">

<img alt="ModelLocker" src="docs/brand/banner.svg" width="1012">

**Manage your local AI models. Serve them across your network.**

[Install](docs/install.md) • [Connect tools](docs/connect.md) • [Agents (MCP)](docs/agents.md) • [Sources](docs/sources.md) • [Security](docs/security.md) • [Changelog](CHANGELOG.md)

[![Tests](https://img.shields.io/github/actions/workflow/status/spoisseroux/modellocker/test.yml?branch=main&label=tests&logo=github)](https://github.com/spoisseroux/modellocker/actions/workflows/test.yml)
[![Release](https://img.shields.io/github/v/release/spoisseroux/modellocker?label=release&color=blue)](https://github.com/spoisseroux/modellocker/releases)
[![Container](https://img.shields.io/badge/ghcr.io-modellocker-blue?logo=docker&logoColor=white)](https://github.com/spoisseroux/modellocker/pkgs/container/modellocker)
[![MCP](https://img.shields.io/badge/MCP-built%20in-333)](docs/agents.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

</div>

---

## What is ModelLocker?

ModelLocker is a self-hosted model manager, server and archive for open-weight AI models, running as one container
on your NAS or server. Download a model once and every machine on your network loads it from there: Ollama,
llama.cpp, LM Studio, ComfyUI, Hugging Face tools, OpenAI-compatible harnesses and agents over MCP.

<p>
<picture>
  <source media="(max-width: 540px), (min-width: 768px) and (max-width: 900px)" srcset="docs/brand/readme/how-it-works-narrow.svg">
  <img alt="How ModelLocker works: models from Hugging Face, the Ollama library, ModelScope, Civitai or a file are downloaded once to your NAS or server, pinned, checked against the hashes their source publishes and kept read-only, even if upstream deletes them. Every machine on your network loads them from there with Ollama, llama.cpp, LM Studio, ComfyUI, Hugging Face tools or agents over MCP." src="docs/brand/readme/how-it-works.svg" width="911">
</picture>
</p>

It's also an archive, because models disappear: repos get deleted, gated, renamed or rewritten. Every revision is
pinned to an upstream commit, checked against the hashes its source publishes, kept read-only and re-hashed on a
schedule. Nothing is deleted because of what happens upstream.

![The library: every model with its kind, format, where it runs, its published scores and when it was last checked](docs/library.png)

**Watch it:** [32-second tour with sound (MP4)](https://github.com/spoisseroux/modellocker/releases/download/v0.3.4/modellocker-16x9.mp4)

**Contents**

- [Quick Start](#quick-start): [start the server](#1-start-the-server) · [connect your tools](#2-connect-your-tools) · [agents and scripts](#3-agents-and-scripts)
- [Core Concepts](#core-concepts): [revisions](#revisions) · [quarantine](#quarantine) · [sources](#sources) · [updates](#updates) · [machines and aliases](#machines-and-aliases)
- [Screenshots](#screenshots)
- [How It Compares](#how-it-compares)
- [Running in Production](#running-in-production)
- [Resources](#resources)

---

## Quick Start

### 1. Start the server

**Prerequisites:** Docker with Compose v2.

```sh
curl -fsSL https://raw.githubusercontent.com/spoisseroux/modellocker/main/install.sh | sh
```

> Web UI: http://localhost:8770

It installs to `~/modellocker`, and running it again upgrades without touching your settings. It listens on
localhost until you change that; [Tailscale](docs/tailscale.md) is the easy way to reach it from other machines.

#### On a NAS

| Platform | Template |
|----------|----------|
| Unraid | [deploy/unraid/modellocker.xml](deploy/unraid/modellocker.xml) |
| TrueNAS SCALE | [deploy/truenas/compose.yaml](deploy/truenas/compose.yaml) |
| Synology | [deploy/synology/compose.yaml](deploy/synology/compose.yaml) |
| CasaOS | [deploy/casaos/docker-compose.yml](deploy/casaos/docker-compose.yml) |

Installing by hand, storage locations and network access are in the [install guide](docs/install.md).

### 2. Connect your tools

Every machine loads from ModelLocker at LAN speed instead of the internet:

```sh
ollama pull nas.your-tailnet.ts.net/library/best-coding        # an alias, or any archived GGUF / Ollama model
export HF_ENDPOINT=https://nas.your-tailnet.ts.net/hf           # huggingface_hub, transformers, vLLM, SGLang
llama-server -mu https://nas.your-tailnet.ts.net/dl/best-coding # stable URL per alias for llama.cpp
```

| Tool | How it connects |
|------|-----------------|
| Ollama | `ollama pull` from ModelLocker, or push straight to an Ollama server |
| Hugging Face tools | `HF_ENDPOINT` |
| llama.cpp | Stable download URL per alias |
| LM Studio, ComfyUI | One command syncs the models |
| OpenHands, Continue, Open WebUI, aider | One OpenAI-compatible `/v1` endpoint, routed to llama-swap, Ollama or LM Studio |
| Claude Code, Codex, any MCP client | Built-in MCP server |

See [connect tools](docs/connect.md) and [harnesses (OpenAI API)](docs/harnesses.md).

<p align="center">
  <img alt="A terminal recording: ollama pull from a ModelLocker archive, ollama list showing the model, and ollama run answering" src="docs/ollama-pull.gif" width="760"><br>
  <sub>A real <code>ollama pull</code> from an archive (recorded with <code>tools/media/make-real.sh</code>; both ends were containers on one computer, so the speed is not a network speed).</sub>
</p>

### 3. Agents and scripts

```sh
claude mcp add --transport http modellocker http://nas:8770/mcp --header "Authorization: Bearer $MODELLOCKER_KEY"
```

Agents can search the archive, download, check what fits each machine and get load commands. An agent can install,
configure and run the whole thing without the web UI.

Scripts use the JSON API with the same keys:

```sh
curl -s "http://nas:8770/api/models?repo=Qwen/Qwen3-8B-GGUF"           # path, revisions, files, hashes, quarantine
curl -s -X POST http://nas:8770/api/models -H "Authorization: Bearer $MODELLOCKER_KEY" \
  -H "Content-Type: application/json" -d '{"source": "Qwen/Qwen3-8B-GGUF", "files": ["*Q4_K_M*"]}'
```

See [agents (MCP)](docs/agents.md). The full HTTP API is described at `/api/openapi.json` on your server.

---

## Core Concepts

### Revisions

<img align="right" alt="" src="docs/brand/readme/icon-revisions.svg" width="88" height="88">

Each download is a revision pinned to an upstream commit (a version id or digest for Civitai, Ollama and links).
Weights are checked against the source's SHA-256 and small repo files against their git hash; the few files a source
publishes no hash for are marked "not checked". Revisions are plain folders of the original files with a JSON
manifest, kept read-only and re-hashed every 90 days. The model card, license, config, tokenizer and chat template
are kept with the weights, and the registry can be rebuilt from the folders alone. Downloads can be paused, resumed
(a failed one continues from the files it has), cancelled and run in parallel.

### Quarantine

<img align="right" alt="" src="docs/brand/readme/icon-quarantine.svg" width="88" height="88">

Pickle weights (`.bin .pt .ckpt` and friends) can run code when loaded. They're skipped when a safetensors or GGUF
copy exists; a revision that has only pickles goes to `quarantine/` and is never served, by any route or agent.
To use one anyway, **Release from quarantine** on the model page lists its pickle files, asks, and logs the release;
**Quarantine again** reverses it. Nothing downloaded is ever run by ModelLocker. See [security](docs/security.md).

### Sources

<img align="right" alt="" src="docs/brand/readme/icon-sources.svg" width="88" height="88">

New here? A hand-checked starter list of open models (language, image, audio, video, embeddings) shows which run at
full speed on your machine. Search Hugging Face, Ollama and ModelScope (or Civitai) from one box, see every quantization with its size and
whether it fits your GPU, and peek inside a GGUF before downloading. Models you already have (a Hugging Face cache,
an Ollama folder, loose GGUFs) can be [imported](docs/import.md). See [sources](docs/sources.md).

| Source | Paste | Verified against |
|---|---|---|
| Hugging Face | `Qwen/Qwen3-8B` | LFS SHA-256, git blob hash for small files |
| Ollama library | `ollama.com/library/qwen3:8b` | each blob's SHA-256 digest |
| ModelScope | `ms:Qwen/Qwen3-8B-GGUF` | ModelScope's SHA-256 per file |
| Civitai | `civitai.com/models/123?modelVersionId=456` | Civitai's SHA-256 |
| A file or .zip | `https://example.com/pack.zip#sha256=<64 hex>` | the hash you pin; zips are unpacked safely |

### Updates

<img align="right" alt="" src="docs/brand/readme/icon-updates.svg" width="88" height="88">

Upstream is checked weekly, and each model has one choice: **Auto-update** (verified, with size-limit and
license-change guards), **Ask me** (an Update available badge, with Update or Dismiss) or **Don't update**. When a
repo is deleted, gated, renamed or relicensed you're told, and your copy stays. See [keeping current](docs/keeping-current.md).

### Machines and aliases

<img align="right" alt="" src="docs/brand/readme/icon-machines.svg" width="88" height="88">

Describe each computer once (several GPUs, Apple unified memory, RAM type), by hand or with one command on it. Every
model then gets an estimate of how it splits across GPU and RAM and a rough tokens per second, so a 2×3090 box and a
laptop each get a straight answer. Aliases like `best-coding` can point to a different model per machine, and can
upgrade to the best-scoring model that fits. See [machines](docs/machines.md).

---

## Screenshots

![A model page: its Updates choice with an update waiting, the commands to load it, and what fits on each machine and how fast](docs/screenshots/model.png)

**Model page:** the Updates choice, load commands, fit and estimated speed per machine.

<table>
<tr>
<td width="50%" valign="top"><a href="docs/screenshots/connect.png"><img alt="Connect: the archive's address and the command for each tool" src="docs/screenshots/connect.png"></a><br><b>Connect:</b> the command for each tool.</td>
<td width="50%" valign="top"><a href="docs/screenshots/quarantine.png"><img alt="A quarantined model's page: the note, its three pickle files and the Release from quarantine button" src="docs/screenshots/quarantine.png"></a><br><b>Quarantine:</b> pickle files, held until you release them.</td>
</tr>
<tr>
<td width="50%" valign="top"><a href="docs/screenshots/machines.png"><img alt="Machines: three computers with their GPUs and memory, and how many models run on each" src="docs/screenshots/machines.png"></a><br><b>Machines:</b> describe each computer once.</td>
<td width="50%" valign="top"><a href="docs/screenshots/library-dark.png"><img alt="The library in dark mode" src="docs/screenshots/library-dark.png"></a><br><b>Dark mode:</b> follows your system setting.</td>
</tr>
</table>

The pictures show [demo data](docs/install.md#try-it-with-demo-data): real models and their published scores, with
placeholder files and one made-up pending update. Click one to see it full size.

---

## How It Compares

| If you use… | What it does | What ModelLocker adds |
|-------------|--------------|-----------------------|
| A shared folder or Hugging Face cache on the NAS | Stores files | Pins them to a commit, checks them, tells you which machine can run them, and gives every tool one place to load from |
| Ollama, LM Studio and similar apps | Keep their own store on each computer | Becomes the copy they pull from, at LAN speed, so each model is downloaded from the internet once |
| llama-swap, Open WebUI and other runners | Run models | Keeps the models and routes requests to them through `/v1`; use both |
| Artifact registries (Artifactory, Nexus) | Can proxy Hugging Face, built for company package management | Built for a home or small-team setup with a few GPUs |

---

## Running in Production

- **Security.** The default install listens on localhost only. Sign-in is off until you set a password; the NAS
  templates ask for one before showing anything. The container has a read-only root filesystem and no
  capabilities, and runs as a normal user. Agents and scripts use scoped API keys (`read`, `queue`, `mutate`), and
  every call is logged. See [security](docs/security.md).
- **Storage and backups.** Several storage locations (fast SSD, big array) with verified moves, and off-site copies
  on S3, R2, B2 or MinIO. See [storage](docs/storage.md).
- **On the GPU box itself.** Tools load files in place with no second copy, and heavy checks wait for a maintenance
  window. See [same machine](docs/same-machine.md).
- **Upgrading.** `cd ~/modellocker && docker compose pull && docker compose up -d`. The registry migrates itself on
  start and keeps a copy of the old one first. See [upgrading](docs/upgrading.md).

---

## Resources

- **Set up:** [Install](docs/install.md) · [Import models you have](docs/import.md) · [Configuration](docs/configuration.md) · [Tailscale](docs/tailscale.md) · [Reverse proxy](docs/reverse-proxy.md)
- **Use:** [Connect tools](docs/connect.md) · [Harnesses (OpenAI API)](docs/harnesses.md) · [Agents (MCP) and JSON API](docs/agents.md) · [Machines](docs/machines.md) · [Sources](docs/sources.md)
- **Run:** [Keeping current](docs/keeping-current.md) · [Storage and backups](docs/storage.md) · [Same machine](docs/same-machine.md) · [Dashboards and monitoring](docs/integrations.md) · [Upgrading](docs/upgrading.md)
- **Trust:** [Security](docs/security.md) · [Network connections](docs/privacy.md)
- **Project:** [Changelog](CHANGELOG.md) · [Development](docs/development.md)

---

## Contributing

Bug reports and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md) and the
[code of conduct](CODE_OF_CONDUCT.md). Please report security problems privately, as described in
[SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). ModelLocker is an independent project and is not affiliated with Hugging Face, Ollama, Civitai or
ModelScope. Models you archive keep their own licenses, which ModelLocker records for each one.

ModelLocker is built on [FastAPI](https://github.com/fastapi/fastapi), [Uvicorn](https://github.com/encode/uvicorn),
[Jinja](https://github.com/pallets/jinja), [HTTPX](https://github.com/encode/httpx),
[huggingface_hub](https://github.com/huggingface/huggingface_hub) and
[vanilla-colorful](https://github.com/web-padawan/vanilla-colorful), and works alongside
[Ollama](https://github.com/ollama/ollama), [llama.cpp](https://github.com/ggml-org/llama.cpp),
[llama-swap](https://github.com/mostlygeek/llama-swap), [LM Studio](https://lmstudio.ai) and
[ComfyUI](https://github.com/comfyanonymous/ComfyUI).
