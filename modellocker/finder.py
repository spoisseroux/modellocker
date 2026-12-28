"""Search every source from one box: Hugging Face (via explore.search), Ollama, Civitai and ModelScope.

Each search returns plain dicts: source, id (what goes in the Add form or a picker URL), title, org, downloads,
category, href (where a click goes), note. A source that fails is reported, never fatal.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable
from urllib.parse import quote

from . import db
from . import fit as fitmod
from .explore import estimate_size, extract_capabilities, guess_category
from .providers import OLLAMA_REGISTRY

SOURCES = {"hf": "Hugging Face", "ollama": "Ollama", "modelscope": "ModelScope", "civitai": "Civitai"}
OLLAMA_ACCEPT = "application/vnd.docker.distribution.manifest.v2+json"

CIVITAI_CATEGORY = {"Checkpoint": "image/checkpoints", "LORA": "image/loras", "LoCon": "image/loras",
                    "DoRA": "image/loras", "Controlnet": "image/controlnets", "VAE": "image/vae",
                    "Upscaler": "image/upscalers", "TextualInversion": "image/loras"}
MODELSCOPE_TASK = {"text-generation": "llm/general", "chat": "llm/general", "image-text-to-text": "llm/vision",
                   "text-to-image-synthesis": "image/checkpoints", "text-to-image": "image/checkpoints",
                   "image-to-image": "image/checkpoints", "text-to-video-synthesis": "video", "image-to-video": "video",
                   "auto-speech-recognition": "audio/speech-to-text", "text-to-speech": "audio/text-to-speech",
                   "sentence-embedding": "embeddings", "text-ranking": "rerankers", "translation": "translation"}


def looks_like_source(text: str) -> bool:
    """True for something to add directly (a link, org/name, ollama:x, ms:x); False for search words."""
    t = (text or "").strip()
    if not t or " " in t:
        return False
    return ("://" in t or t.startswith(("ollama:", "ms:", "hf:", "civitai:"))
            or re.match(r"^(huggingface\.co|hf\.co|civitai\.com|modelscope\.cn|ollama\.com)/", t) is not None
            or re.fullmatch(r"[\w.-]+/[\w.-]+", t) is not None)


def civitai(http: Any, q: str, limit: int = 20, token: str | None = None) -> list[dict]:
    params = f"query={quote(q)}&limit={limit}&nsfw=false&sort=Most%20Downloaded"
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = http.get(f"https://civitai.com/api/v1/models?{params}", headers=headers, timeout=20, follow_redirects=True)
    r.raise_for_status()
    out = []
    for item in r.json().get("items", []):
        if item.get("nsfw") or item.get("poi"):
            continue
        versions = item.get("modelVersions") or [{}]
        files = versions[0].get("files") or []
        size = sum(int(f.get("sizeKB") or 0) for f in files[:1]) * 1024
        mid = item["id"]
        stats = item.get("stats") or {}
        likes = int(stats.get("thumbsUpCount") or stats.get("favoriteCount") or 0)
        updated = str(versions[0].get("publishedAt") or versions[0].get("createdAt") or "")
        cat = CIVITAI_CATEGORY.get(item.get("type", ""), "image/checkpoints")
        out.append({"source": "civitai", "id": f"civitai.com/models/{mid}", "title": item.get("name") or str(mid),
                    "org": (item.get("creator") or {}).get("username", ""),
                    "downloads": int(stats.get("downloadCount") or 0), "likes": likes, "updated": updated,
                    "category": cat, "capabilities": extract_capabilities(item.get("name") or "", cat),
                    "note": " · ".join(x for x in (item.get("type", ""), versions[0].get("baseModel", "")) if x),
                    "size": size, "size_estimated": False, "href": f"/add?source={quote(f'civitai.com/models/{mid}')}"})
    return out


def modelscope(http: Any, q: str, limit: int = 20) -> list[dict]:
    body = {"PageSize": limit, "PageNumber": 1, "SortBy": "Default", "Target": "", "SingleCriterion": [], "Name": q}
    r = http.put("https://www.modelscope.cn/api/v1/dolphin/models", json=body, timeout=20, follow_redirects=True)
    r.raise_for_status()
    out = []
    for m in ((r.json().get("Data") or {}).get("Model") or {}).get("Models") or []:
        repo = f"{m.get('Path')}/{m.get('Name')}"
        tasks = [t.get("Name", "") for t in (m.get("Tasks") or []) if isinstance(t, dict)]
        cat = next((MODELSCOPE_TASK[t] for t in tasks if t in MODELSCOPE_TASK), "")
        if not cat or cat == "llm/general":
            cat = guess_category(repo, "text-generation" if cat else None, ["gguf"] if "gguf" in repo.lower() else [])
        is_gguf = "gguf" in repo.lower()
        size, est = estimate_size(repo, is_gguf=is_gguf, category=cat)
        out.append({"source": "modelscope", "id": f"ms:{repo}", "title": m.get("Name", ""), "org": m.get("Path", ""),
                    "downloads": int(m.get("Downloads") or 0), "likes": int(m.get("Likes") or 0), "updated": "",
                    "category": cat, "capabilities": extract_capabilities(repo, cat, tags=tasks, is_gguf=is_gguf),
                    "note": ", ".join(tasks[:2]),
                    "size": size, "size_estimated": est, "href": f"/add?source={quote('ms:' + repo)}"})
    return out


def _ollama_hit(n: str) -> dict:
    cat = guess_category(n, None, ["gguf"])
    return {"source": "ollama", "id": f"ollama:{n}", "title": n, "org": "library", "downloads": 0, "likes": 0,
            "updated": "", "category": cat, "capabilities": extract_capabilities(n, cat, is_gguf=True),
            "note": "", "size": 0, "size_estimated": False,
            "href": f"/add/ollama/{quote(n)}"}


def ollama_exact(http: Any, q: str) -> str:
    """The library name q (or q without a :tag) if the Ollama registry has it, else ''. Uses the registry API that
    `ollama pull` uses, so it keeps working if ollama.com's search page changes."""
    name = q.strip().lower().removeprefix("ollama:").split(":", 1)[0]
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,80}", name):
        return ""
    r = http.get(f"{OLLAMA_REGISTRY}/library/{name}/manifests/latest", headers={"Accept": OLLAMA_ACCEPT}, timeout=10)
    return name if r.status_code == 200 else ""


def ollama(http: Any, q: str, limit: int = 20) -> list[dict]:
    """ollama.com has no search API, so this reads its search page. If that fails or misses an exact name, the
    registry is asked directly."""
    names: list[str] = []
    page_error: Exception | None = None
    try:
        r = http.get(f"https://ollama.com/search?q={quote(q)}", timeout=20, follow_redirects=True)
        r.raise_for_status()
        names = list(dict.fromkeys(re.findall(r'href="/library/([a-z0-9][a-z0-9._-]*)"', r.text)))[:limit]
    except Exception as exc:  # noqa: BLE001 - fall back to the registry below
        page_error = exc
    exact = ""
    if " " not in q.strip() and q.strip().lower().split(":", 1)[0] not in names:
        try:
            exact = ollama_exact(http, q)
        except Exception:  # noqa: BLE001
            exact = ""
    if exact:
        names = [exact] + names
    elif page_error is not None and not names:
        raise page_error
    return [_ollama_hit(n) for n in names[:limit]]


def ollama_tags(conn, http: Any, name: str, runner: fitmod.Runner, limit: int = 16) -> list[dict]:
    """Tags of an Ollama library model with their size and fit. Cached for a day."""
    key = f"ollama-tags:{name}"
    cached = db.kv_get(conn, key)
    rows = None
    if cached:
        data = json.loads(cached)
        if data.get("at", "") >= db.now()[:10]:
            rows = data["rows"]
    fallback = False
    if rows is None:
        try:   # ollama.com lists the tags; the registry API can't, so this is a page read
            r = http.get(f"https://ollama.com/library/{quote(name)}/tags", timeout=20, follow_redirects=True)
            r.raise_for_status()
            tags = list(dict.fromkeys(re.findall(rf'href="/library/{re.escape(name)}:([a-z0-9._-]+)"', r.text)))
        except Exception:  # noqa: BLE001 - still offer the default tag, straight from the registry
            tags, fallback = [], True
        if not tags:
            tags, fallback = ["latest"], True
        tags.sort(key=lambda t: ("fp16" in t or "q8" in t or "bf16" in t, t != "latest"))   # plain tags first
        rows = []
        for tag in tags[:limit]:
            m = http.get(f"{OLLAMA_REGISTRY}/library/{name}/manifests/{tag}", headers={"Accept": OLLAMA_ACCEPT}, timeout=20, follow_redirects=True)
            if m.status_code != 200:
                continue
            layers = m.json().get("layers") or []
            size = sum(int(x.get("size") or 0) for x in layers if "model" in x.get("mediaType", "")
                       or "projector" in x.get("mediaType", ""))
            rows.append({"tag": tag, "size": size})
        if not fallback:
            db.kv_set(conn, key, json.dumps({"at": db.now()[:10], "rows": rows}))
    cat = guess_category(name, None, ["gguf"])
    out = [dict(r, level=fitmod.level_for(cat, r["size"] / 1e9, runner)) for r in rows]
    fitting = [r for r in out if r["level"] == "gpu"]
    best = max(fitting, key=lambda r: r["size"])["tag"] if fitting else ""
    for r in out:
        r["recommended"] = r["tag"] == best
    return out


# "All" leaves Civitai out: its matches are mostly image add-ons (LoRAs, styles) that crowd out the models
# people search for. Picking Civitai searches it on its own.
ALL_SOURCES = ("hf", "ollama", "modelscope")


def _relevance(q: str, r: dict) -> int:
    words = [w for w in q.lower().replace("/", " ").split() if w]
    name = f"{r.get('org') or ''}/{r.get('title') or ''}".lower()
    hits = sum(w in name for w in words)
    return 0 if words and hits == len(words) else (1 if hits else 2)


def search_all(q: str, sources: list[str], hf: Callable[[], list[dict]], http: Any,
               civitai_token: str | None = None) -> tuple[list[dict], dict[str, str]]:
    """Results from every source asked for, and {source: error} for the ones that failed."""
    jobs: dict[str, Callable[[], list[dict]]] = {}
    if "hf" in sources:
        jobs["hf"] = hf
    if http is not None:
        if "ollama" in sources:
            jobs["ollama"] = lambda: ollama(http, q)
        if "modelscope" in sources:
            jobs["modelscope"] = lambda: modelscope(http, q)
        if "civitai" in sources:             # last: its matches are mostly image add-ons
            jobs["civitai"] = lambda: civitai(http, q, token=civitai_token)
    results: dict[str, list[dict]] = {}
    errors: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {s: pool.submit(f) for s, f in jobs.items()}
        for s, fut in futures.items():
            try:
                results[s] = fut.result(timeout=30)
            except Exception as exc:  # noqa: BLE001 - shown next to the results
                errors[s] = f"{exc.__class__.__name__}: {exc}"[:160]
    # interleave so one source doesn't bury the others
    merged, i = [], 0
    while any(i < len(v) for v in results.values()):
        for s in jobs:
            if i < len(results.get(s, [])):
                merged.append(results[s][i])
        i += 1
    merged.sort(key=lambda r: _relevance(q, r))        # stable: keeps the interleave within each group
    return merged, errors
