<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/brand/banner-dark.png">
  <img alt="ModelLocker" src="docs/brand/banner-light.png" width="560">
</picture>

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

<p align="center">
  <img alt="ModelLocker in six slides: manage your local AI models; your own local copy, auto-update or lock it; every model pinned and verified; know what runs where and how fast; load from your network, not the internet; one place for every model" src="docs/tour.gif" width="760"><br>
  <sub><a href="https://github.com/spoisseroux/modellocker/releases/download/v0.3.3/modellocker-16x9.mp4">Full 32-second video with sound (MP4)</a></sub>
</p>

It's also an archive, because models disappear: repos get deleted, gated, renamed or rewritten. Every revision is
pinned to an upstream commit, checked against the hashes its source publishes, kept read-only and re-hashed on a
schedule. Nothing is deleted because of what happens upstream.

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

Each download is a revision pinned to an upstream commit (a version id or digest for Civitai, Ollama and links).
Weights are checked against the source's SHA-256 and small repo files against their git hash; the few files a source
publishes no hash for are marked "not checked". Revisions are plain folders of the original files with a JSON
manifest, kept read-only and re-hashed every 90 days. The model card, license, config, tokenizer and chat template
are kept with the weights, and the registry can be rebuilt from the folders alone. Downloads can be paused, resumed
(a failed one continues from the files it has), cancelled and run in parallel.

### Quarantine

Pickle weights (`.bin .pt .ckpt` and friends) can run code when loaded. They're skipped when a safetensors or GGUF
copy exists; a revision that has only pickles goes to `quarantine/` and is never served, by any route or agent.
To use one anyway, **Release from quarantine** on the model page lists its pickle files, asks, and logs the release;
**Quarantine again** reverses it. Nothing downloaded is ever run by ModelLocker. See [security](docs/security.md).

### Sources

| Source | Paste | Verified against |
|---|---|---|
| Hugging Face | `Qwen/Qwen3-8B` | LFS SHA-256, git blob hash for small files |
| Ollama library | `ollama.com/library/qwen3:8b` | each blob's SHA-256 digest |
| ModelScope | `ms:Qwen/Qwen3-8B-GGUF` | ModelScope's SHA-256 per file |
| Civitai | `civitai.com/models/123?modelVersionId=456` | Civitai's SHA-256 |
| A file or .zip | `https://example.com/pack.zip#sha256=<64 hex>` | the hash you pin; zips are unpacked safely |

New here? A hand-checked starter list of open models (language, image, audio, video, embeddings) shows which run at
full speed on your machine. Search Hugging Face, Ollama and ModelScope (or Civitai) from one box, see every quantization with its size and
whether it fits your GPU, and peek inside a GGUF before downloading. Models you already have (a Hugging Face cache,
an Ollama folder, loose GGUFs) can be [imported](docs/import.md). See [sources](docs/sources.md).

### Updates

Upstream is checked weekly, and each model has one choice: **Auto-update** (verified, with size-limit and
license-change guards), **Ask me** (an Update available badge, with Update or Dismiss) or **Don't update**. When a
repo is deleted, gated, renamed or relicensed you're told, and your copy stays. See [keeping current](docs/keeping-current.md).

### Machines and aliases

Describe each computer once (several GPUs, Apple unified memory, RAM type), by hand or with one command on it. Every
model then gets an estimate of how it splits across GPU and RAM and a rough tokens per second, so a 2×3090 box and a
laptop each get a straight answer. Aliases like `best-coding` can point to a different model per machine, and can
upgrade to the best-scoring model that fits. See [machines](docs/machines.md).

---

## Screenshots

![The library: every model with its kind, format, where it runs and when it was last checked](docs/library.png)

<table>
  <tr>
    <td width="50%"><img alt="A model page: what fits on each machine and how fast, its Updates choice, and the commands to load it" src="docs/screenshots/model.png"><br><sub><b>Model page:</b> fit per machine, Updates choice, load commands</sub></td>
    <td width="50%"><img alt="Machines: each computer's GPUs and memory" src="docs/screenshots/machines.png"><br><sub><b>Machines:</b> describe each computer once</sub></td>
  </tr>
  <tr>
    <td><img alt="Aliases: names like best-coding that pick a model per machine" src="docs/screenshots/aliases.png"><br><sub><b>Aliases:</b> one name, the right model per machine</sub></td>
    <td><img alt="Connect: commands for each tool" src="docs/screenshots/connect.png"><br><sub><b>Connect:</b> commands for each tool</sub></td>
  </tr>
  <tr>
    <td><img alt="Starter list of open models" src="docs/screenshots/starter.png"><br><sub><b>Starter list:</b> a hand-checked set to begin with</sub></td>
    <td><img alt="Storage locations and off-site copies" src="docs/screenshots/storage.png"><br><sub><b>Storage:</b> locations and off-site copies</sub></td>
  </tr>
</table>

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

| Topic | Doc |
|-------|-----|
| Installing by hand, storage locations, network access | [Install](docs/install.md) |
| Ollama, Hugging Face tools, llama.cpp, LM Studio, ComfyUI | [Connect tools](docs/connect.md) |
| One `/v1` endpoint for OpenHands, Continue, Open WebUI, aider | [Harnesses (OpenAI API)](docs/harnesses.md) |
| MCP server, API keys and the JSON API | [Agents (MCP)](docs/agents.md) |
| Describing computers, fit and speed estimates | [Machines](docs/machines.md) |
| Hugging Face, Ollama, ModelScope, Civitai, files and zips | [Sources](docs/sources.md) |
| Bringing in models you already have | [Import](docs/import.md) |
| Update checks, aliases, pruning | [Keeping current](docs/keeping-current.md) |
| Storage locations and off-site backups | [Storage and backups](docs/storage.md) |
| Running on the GPU box itself | [Same machine](docs/same-machine.md) |
| Sign-in, API keys, quarantine, container hardening | [Security](docs/security.md) |
| Every setting | [Configuration](docs/configuration.md) |
| Remote access | [Tailscale](docs/tailscale.md) · [Reverse proxy](docs/reverse-proxy.md) |
| Dashboards and monitoring | [Integrations](docs/integrations.md) |
| What it connects to on the internet | [Network connections](docs/privacy.md) |
| Version notes | [Upgrading](docs/upgrading.md) · [Changelog](CHANGELOG.md) |
| Working on the code | [Development](docs/development.md) |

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
