"""Browse Hugging Face from the app: search, see every quant of a repo with its size and whether it fits
the runner, peek inside a GGUF (architecture, parameters, context) before downloading anything."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Callable
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import db, fit as fitmod, gguf
from .config import CATEGORIES
from .fetch import is_weight

QUANT = re.compile(r"(?i)(?:UD-)?(?:I?Q\d(?:_[A-Z0-9]+)*|BF16|F16|F32|MXFP4(?:_MOE)?|TQ\d_\d)(?=[-.])")
EXTRA = re.compile(r"(?i)mmproj|imatrix|(^|[/_-])mtp[-_.]|draft|dspark|engram")   # not a main model file
SORTS = {"trending": "trending_score", "downloads": "downloads", "likes": "likes", "recent": "last_modified"}
EXPAND = ["downloads", "likes", "pipeline_tag", "lastModified", "gated", "tags", "library_name", "gguf", "safetensors"]

DTYPE_BYTES = {
    "F64": 8.0, "I64": 8.0, "U64": 8.0,
    "F32": 4.0, "I32": 4.0, "U32": 4.0,
    "F16": 2.0, "BF16": 2.0, "I16": 2.0, "U16": 2.0,
    "F8_E4M3": 1.0, "F8_E5M2": 1.0, "FP8": 1.0, "I8": 1.0, "U8": 1.0,
    "I4": 0.5, "U4": 0.5, "Q4": 0.5,
}
GGUF_Q4_BPP = 0.62          # Q4_K_M is ~0.62 bytes per parameter (weights + quant scales)


def estimate_size(repo_id: str, *, gguf: Any = None, safetensors: Any = None,
                  is_gguf: bool = False, category: str = "") -> tuple[int, bool]:
    """Estimate a repo's runnable weight size in bytes from list_models metadata. -> (bytes, is_estimated)."""
    if isinstance(gguf, dict) and gguf.get("total"):
        return int(float(gguf["total"]) * GGUF_Q4_BPP), True
    if safetensors:
        params = safetensors.get("parameters") if isinstance(safetensors, dict) else getattr(safetensors, "parameters", None)
        if isinstance(params, dict) and params:
            total_b = sum(float(n or 0) * DTYPE_BYTES.get(str(dt).upper(), 2.0) for dt, n in params.items())
            if total_b > 0:
                return int(total_b), True
        total = safetensors.get("total") if isinstance(safetensors, dict) else getattr(safetensors, "total", None)
        if total:
            return int(float(total) * 2.0), True
    m = fitmod.TOTAL_RE.search(repo_id or "")
    if m:
        params_b = float(m.group(1))
        if is_gguf or "gguf" in (repo_id or "").lower():
            return int(params_b * GGUF_Q4_BPP * 1e9), True
        if category.startswith("llm"):
            return int(params_b * 2.0 * 1e9), True
    return 0, False


CAP_LABELS = {
    "tools": "Tools", "vision": "Vision", "reasoning": "Reasoning", "coding": "Coding",
    "chat": "Chat", "image": "Image", "video": "Video", "audio": "Audio",
    "embedding": "Embedding", "gguf": "GGUF", "gated": "Gated",
}


def extract_capabilities(repo_id: str, category: str, *, pipeline: str = "", tags: list[str] | None = None,
                         gguf: Any = None, is_gguf: bool = False, gated: bool = False) -> list[tuple[str, str]]:
    """Derive compact model capability tags [(slug, label), ...] from metadata."""
    low_tags = {str(t).lower() for t in (tags or [])}
    name = (repo_id or "").lower()
    tpl = str(gguf.get("chat_template") or "").lower() if isinstance(gguf, dict) else ""
    found: list[str] = []

    def add(slug: str) -> None:
        if slug not in found:
            found.append(slug)

    if (any(k in low_tags for k in ("tool-use", "tool_use", "function-calling", "function_calling", "tools"))
            or re.search(r"tool[-_]?call|function[-_]?call", name)
            or any(k in tpl for k in ("tool_calls", "<tool_call>", "<tools>", "tool_call"))):
        add("tools")
    if (pipeline in ("image-text-to-text", "any-to-any") or category == "llm/vision"
            or any(k in low_tags for k in ("vision", "vlm", "multimodal", "image-text-to-text"))
            or any("vl" in t.split("_") or "vl" in t.split("-") for t in low_tags)
            or re.search(r"(?:^|[-_/])(vl|vlm|vision|llava)(?:$|[-_/])", name)
            or "image_url" in tpl or "<|vision_start|>" in tpl):
        add("vision")
    if (category == "llm/reasoning"
            or any(k in low_tags for k in ("reasoning", "thinking"))
            or re.search(r"reason|thinking|-r1\b|qwq", name)
            or "<think>" in tpl or "reasoning_content" in tpl):
        add("reasoning")
    if (category == "llm/coding"
            or any(k in low_tags for k in ("code", "coding", "code-generation"))
            or re.search(r"coder|coding|devstral|starcoder|codellama|swe", name)):
        add("coding")
    if category.startswith("llm") and ("conversational" in low_tags or re.search(r"instruct|chat", name)):
        add("chat")
    if category.startswith("image") or pipeline in ("text-to-image", "image-to-image"):
        add("image")
    if category == "video" or pipeline in ("text-to-video", "image-to-video", "video-to-video"):
        add("video")
    if category.startswith("audio") or pipeline in ("automatic-speech-recognition", "text-to-speech", "text-to-audio"):
        add("audio")
    if category in ("embeddings", "rerankers") or pipeline in ("feature-extraction", "sentence-similarity", "text-ranking"):
        add("embedding")
    if is_gguf or "gguf" in low_tags or "gguf" in name:
        add("gguf")
    if gated:
        add("gated")
    return [(s, CAP_LABELS[s]) for s in found]


# ---------- category guess ----------

PIPELINE_CATEGORY = {
    "text-generation": "llm/general", "image-text-to-text": "llm/general", "text2text-generation": "llm/general",
    "any-to-any": "llm/general", "text-to-image": "image/checkpoints", "image-to-image": "image/checkpoints",
    "text-to-video": "video", "image-to-video": "video", "video-to-video": "video",
    "automatic-speech-recognition": "audio/speech-to-text", "text-to-speech": "audio/text-to-speech",
    "text-to-audio": "audio/music", "feature-extraction": "embeddings", "sentence-similarity": "embeddings",
    "text-ranking": "rerankers", "translation": "translation", "image-classification": "computer-vision",
    "object-detection": "computer-vision", "image-segmentation": "computer-vision",
    "depth-estimation": "computer-vision", "image-to-3d": "3d", "text-to-3d": "3d",
}


def guess_category(repo_id: str, pipeline: str | None, tags: list[str] | None) -> str:
    tags = [t.lower() for t in (tags or [])]
    name = repo_id.lower()
    cat = PIPELINE_CATEGORY.get(pipeline or "", "")
    if not cat and "gguf" in tags:
        cat = "llm/general"
    if cat == "llm/general":
        if re.search(r"coder|code|devstral|swe", name):
            cat = "llm/coding"
        elif re.search(r"reason|thinking|-r1\b|qwq", name):
            cat = "llm/reasoning"
    if cat.startswith("image") and ("lora" in tags or "lora" in name):
        cat = "image/loras"
    if cat.startswith("image") and "controlnet" in name:
        cat = "image/controlnets"
    return cat if cat in CATEGORIES else "other"


# ---------- variants (quants) ----------

def quant_of(path: str) -> str:
    m = QUANT.search(PurePosixPath(path).name)
    return m.group(0) if m else ""


def repo_variants(siblings: list[Any], category: str, runner: fitmod.Runner) -> dict:
    """Group a repo's weight files into choices. GGUF repos: one choice per quant (shards summed);
    other repos: one choice, the whole set of weights. Projectors are offered separately."""
    files = [(s.rfilename, int(s.size or 0)) for s in siblings]
    projectors = sorted(((p, s) for p, s in files if p.lower().endswith(".gguf") and "mmproj" in p.lower()),
                        key=lambda ps: ("f16" not in ps[0].lower(), ps[1]))
    ggufs = [(p, s) for p, s in files if p.lower().endswith(".gguf") and not EXTRA.search(p)]
    out = []
    if ggufs:
        groups: dict[str, list[tuple[str, int]]] = {}
        for p, s in ggufs:
            groups.setdefault(fitmod.SHARD.sub("", p), []).append((p, s))
        for key, members in groups.items():
            size = sum(s for _, s in members)
            level = fitmod.level_for(category, size / 1e9, runner)
            first = sorted(p for p, _ in members)[0]
            folder = key.rsplit("/", 1)[0] + "/" if "/" in key else ""
            out.append({"key": key, "label": (quant_of(key) or PurePosixPath(key).name) + (f" ({folder})" if folder else ""), "files": sorted(p for p, _ in members),
                        "first": first, "size": size, "level": level, "shards": len(members)})
        rank = {"gpu": 0, "offload": 1, "no": 2}
        out.sort(key=lambda v: v["size"])
        fitting = [v for v in out if v["level"] == "gpu"]
        best = max(fitting, key=lambda v: v["size"])["key"] if fitting else (
            min(out, key=lambda v: (rank[v["level"]], v["size"]))["key"] if out else "")
        for v in out:
            v["recommended"] = v["key"] == best
        kind = "gguf"
    else:
        weights = [(p, s) for p, s in files if is_weight(p)]
        vs = fitmod.variants(weights, category)
        size = sum(vs.values()) if vs else sum(s for _, s in weights)
        if weights:
            out.append({"key": "*", "label": "All weights", "files": [], "first": "", "size": size,
                        "level": fitmod.level_for(category, max(vs.values(), default=size) / 1e9, runner),
                        "shards": len(weights), "recommended": True})
        kind = "weights"
    return {"kind": kind, "variants": out, "projectors": [{"file": p, "size": s} for p, s in projectors],
            "total": sum(s for _, s in files)}


def include_patterns(variant_files: list[str], projector: str = "") -> str:
    """Exact names keep the selection pinned to what was previewed (no pattern can match a renamed copy)."""
    return ", ".join([*variant_files, *([projector] if projector else [])])


# ---------- GGUF peek over HTTP ranges ----------

class RangeReader:
    """File-like reader over HTTP range requests, enough for gguf.read_header_from: read() and seek(n, 1)."""

    def __init__(self, http: Any, url: str, headers: dict | None = None, chunk: int = 2 << 20, limit: int = 96 << 20):
        self.http, self.url, self.headers = http, url, dict(headers or {})
        self.chunk, self.limit, self.pos = chunk, limit, 0
        self.cache: dict[int, bytes] = {}
        self.fetched = 0

    def _chunk(self, i: int) -> bytes:
        if i not in self.cache:
            start = i * self.chunk
            if start >= self.limit:
                raise gguf.GGUFError("GGUF header is larger than the preview limit")
            r = self.http.get(self.url, headers={**self.headers, "Range": f"bytes={start}-{start + self.chunk - 1}"},
                              follow_redirects=True, timeout=60)
            if r.status_code not in (200, 206):
                raise gguf.GGUFError(f"HTTP {r.status_code} while reading the header")
            data = r.content
            if r.status_code == 200:           # server ignored Range: keep only what we asked for
                data = data[start:start + self.chunk]
            self.cache[i] = data
            self.fetched += len(data)
        return self.cache[i]

    def read(self, n: int) -> bytes:
        out = bytearray()
        while n > 0:
            i, off = divmod(self.pos, self.chunk)
            data = self._chunk(i)[off:off + n]
            if not data:
                break
            out += data
            self.pos += len(data)
            n -= len(data)
        return bytes(out)

    def seek(self, n: int, whence: int = 0) -> int:
        self.pos = self.pos + n if whence == 1 else n
        return self.pos


def peek(conn, http: Any, repo: str, sha: str, filename: str, token: str | None = None,
         endpoint: str = "https://huggingface.co") -> dict:
    key = f"peek:{repo}@{sha}/{filename}"
    cached = db.kv_get(conn, key)
    if cached:
        return json.loads(cached)
    url = f"{endpoint}/{repo}/resolve/{sha}/{quote(filename)}"
    reader = RangeReader(http, url, {"Authorization": f"Bearer {token}"} if token else {})
    try:
        out = gguf.summarize(gguf.read_header_from(reader))
        out["chat_template"] = bool(out.get("chat_template"))
        out["read_bytes"] = reader.fetched
    except Exception as exc:  # noqa: BLE001 - shown to the user
        return {"error": f"{exc.__class__.__name__}: {exc}"}
    db.kv_set(conn, key, json.dumps(out))
    return out


# ---------- search ----------

@dataclass
class Hit:
    id: str
    downloads: int
    likes: int
    pipeline: str
    modified: str
    gated: bool
    gguf: bool
    category: str
    in_library: int | None
    size: int = 0
    size_estimated: bool = False
    capabilities: list[tuple[str, str]] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.capabilities is None:
            self.capabilities = []


def search(conn, api: Any, q: str = "", sort: str = "trending", gguf_only: bool = False, limit: int = 40,
           token: str | None = None) -> list[Hit]:
    kw: dict[str, Any] = {"sort": SORTS.get(sort, "trending_score"), "limit": limit, "token": token, "expand": EXPAND}
    if q:
        kw["search"] = q
    if gguf_only:
        kw["filter"] = "gguf"
    have = {r["repo_id"].lower(): r["id"] for r in conn.execute("SELECT id, repo_id FROM models WHERE source='hf'")}
    out = []
    for info in api.list_models(**kw):
        tags = list(getattr(info, "tags", None) or [])
        mod = getattr(info, "last_modified", None) or getattr(info, "lastModified", None)
        mod_iso = mod.isoformat() if hasattr(mod, "isoformat") else str(mod or "")
        is_gguf = "gguf" in [t.lower() for t in tags]
        pipe = getattr(info, "pipeline_tag", "") or ""
        gated = bool(getattr(info, "gated", False))
        cat = guess_category(info.id, pipe, tags)
        gguf_meta = getattr(info, "gguf", None)
        size, est = estimate_size(info.id, gguf=gguf_meta,
                                  safetensors=getattr(info, "safetensors", None), is_gguf=is_gguf, category=cat)
        caps = extract_capabilities(info.id, cat, pipeline=pipe, tags=tags, gguf=gguf_meta, is_gguf=is_gguf, gated=gated)
        out.append(Hit(info.id, int(getattr(info, "downloads", 0) or 0), int(getattr(info, "likes", 0) or 0),
                       pipe, mod_iso, gated, is_gguf, cat, have.get(info.id.lower()), size, est, caps))
    return out


def repo_detail(conn, api: Any, repo: str, runner: fitmod.Runner, token: str | None = None,
                category: str = "") -> dict:
    info = api.model_info(repo, files_metadata=True, token=token)
    tags = list(getattr(info, "tags", None) or [])
    cat = category if category in CATEGORIES else guess_category(repo, getattr(info, "pipeline_tag", ""), tags)
    card = getattr(info, "card_data", None)
    lic = card.get("license") if hasattr(card, "get") else getattr(card, "license", "") if card else ""
    m = conn.execute("SELECT id FROM models WHERE source='hf' AND lower(repo_id)=lower(?)", (repo,)).fetchone()
    return {"repo": info.id if getattr(info, "id", None) else repo, "sha": info.sha, "category": cat,
            "pipeline": getattr(info, "pipeline_tag", "") or "", "license": lic or "", "gated": bool(getattr(info, "gated", False)),
            "downloads": int(getattr(info, "downloads", 0) or 0), "likes": int(getattr(info, "likes", 0) or 0),
            "tags": tags[:20], "in_library": m["id"] if m else None,
            **repo_variants(list(info.siblings or []), cat, runner)}


def router(conn, settings, render: Callable, runner: fitmod.Runner | Callable, api_factory: Callable,
           http_factory: Callable):
    """`runner` is a Runner, or a function of the request that returns the machine to show fit marks for."""
    r = APIRouter()
    runner_for = runner if callable(runner) else (lambda _request=None: runner)
    state: dict[str, Any] = {}

    def api():
        if "api" not in state:
            state["api"] = api_factory()
        return state["api"]

    def http():
        if "http" not in state:
            state["http"] = http_factory()
        return state["http"]

    @r.get("/explore")
    def explore(q: str = ""):
        """Explore became the search on Add."""
        return RedirectResponse(f"/add?src=hf&q={quote(q)}" if q else "/add", status_code=307)

    @r.get("/explore/{org}/{name}", response_class=HTMLResponse)
    def explore_repo(request: Request, org: str, name: str, category: str = "", peek_file: str = ""):
        repo = f"{org}/{name}"
        try:
            d = repo_detail(conn, api(), repo, runner_for(request), settings.hf_token, category)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(404, f"{repo}: {exc.__class__.__name__}") from exc
        pk = None
        target = peek_file or next((v["first"] for v in d["variants"] if v.get("recommended") and v["first"]), "")
        if target and target.lower().endswith(".gguf"):
            pk = peek(conn, http(), d["repo"], d["sha"], target, settings.hf_token)
        return render(request, "explore_repo.html", d=d, peek=pk, peek_file=target, HF_TOKEN_SET=bool(settings.hf_token))

    @r.get("/api/explore")
    def api_explore(q: str = "", sort: str = "trending", gguf_only: bool = False):
        return [h.__dict__ for h in search(conn, api(), q, sort, gguf_only, token=settings.hf_token)]

    @r.get("/api/explore/{org}/{name}")
    def api_explore_repo(request: Request, org: str, name: str, peek_file: str = ""):
        d = repo_detail(conn, api(), f"{org}/{name}", runner_for(request), settings.hf_token)
        if peek_file:
            d["peek"] = peek(conn, http(), d["repo"], d["sha"], peek_file, settings.hf_token)
        return d

    return r
