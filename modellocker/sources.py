"""Parse what the user pastes into "Add model"."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import parse_qs, urlparse

HF_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass
class Source:
    source: str          # hf | civitai | modelscope | ollama | url | local
    repo_id: str         # org/name, or civitai model id
    revision: str = ""   # commit/branch, or civitai version id
    name: str = ""

    @property
    def publisher(self) -> str:
        return self.repo_id.split("/")[0] if self.source in ("hf", "modelscope") and "/" in self.repo_id else ""

    @property
    def key(self) -> str:
        return f"{self.source}:{self.repo_id}"


OLLAMA_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)?(:[A-Za-z0-9._-]+)?$")
WEIGHT_URL = re.compile(r"(?i)\.(gguf|safetensors|ckpt|pt|pth|bin|onnx|sft)$")
ARCHIVE_URL = re.compile(r"(?i)\.zip$")


def _ollama(ref: str) -> Source:
    ref = ref.strip().strip("/")
    if not OLLAMA_NAME.match(ref):
        raise ValueError("Ollama models look like qwen3, qwen3:8b or user/model:tag")
    name, _, tag = ref.partition(":")
    repo = (name if "/" in name else f"library/{name}") + f":{tag or 'latest'}"
    return Source("ollama", repo, name=f"{name.split('/')[-1]}:{tag or 'latest'}")


def parse(text: str) -> Source:
    text = text.strip()
    if not text:
        raise ValueError("enter a Hugging Face repo, or a Civitai, ModelScope, Ollama or file link")
    low = text.lower()
    for prefix in ("ms:", "modelscope:"):
        if low.startswith(prefix):
            repo = text[len(prefix):].strip()
            if not HF_ID.match(repo):
                raise ValueError("ModelScope repos look like org/name")
            return Source("modelscope", repo, name=repo.split("/")[1])
    if low.startswith("ollama:"):
        return _ollama(text[7:])
    if HF_ID.match(text) and not re.match(r"(?i)(www\.)?(ollama\.com|modelscope\.(cn|ai)|civitai\.com|huggingface\.co)/", text):
        return Source("hf", text, name=text.split("/")[1])
    u = urlparse(text if "://" in text else "https://" + text)
    host = (u.hostname or "").lower()
    parts = [p for p in u.path.split("/") if p]
    if host in ("huggingface.co", "www.huggingface.co", "hf.co"):
        if len(parts) < 2 or parts[0] in ("datasets", "spaces"):
            raise ValueError("only Hugging Face model repos are supported")
        repo = f"{parts[0]}/{parts[1]}"
        if not HF_ID.match(repo):
            raise ValueError("not a valid repo id")
        rev = parts[3] if len(parts) >= 4 and parts[2] in ("tree", "blob", "resolve") else ""
        return Source("hf", repo, rev, parts[1])
    if host in ("civitai.com", "www.civitai.com", "civitai.green", "civitai.red"):
        if len(parts) >= 2 and parts[0] == "models" and parts[1].isdigit():
            version = (parse_qs(u.query).get("modelVersionId") or [""])[0]
            name = parts[2] if len(parts) > 2 else f"civitai-{parts[1]}"
            return Source("civitai", parts[1], version if version.isdigit() else "", name)
        raise ValueError("Civitai links must look like civitai.com/models/<id>")
    if host in ("modelscope.cn", "www.modelscope.cn", "modelscope.ai", "www.modelscope.ai"):
        if len(parts) >= 3 and parts[0] == "models" and HF_ID.match(f"{parts[1]}/{parts[2]}"):
            return Source("modelscope", f"{parts[1]}/{parts[2]}", name=parts[2])
        raise ValueError("ModelScope links must look like modelscope.cn/models/<org>/<name>")
    if host in ("ollama.com", "www.ollama.com", "registry.ollama.ai"):
        if parts and parts[0] == "library":
            parts = parts[1:]
        if not parts:
            raise ValueError("Ollama links must look like ollama.com/library/<model>:<tag>")
        return _ollama("/".join(parts[:2]))
    frag = text.split("#", 1)[1] if "#" in text else ""
    sha = frag.removeprefix("sha256=").lower() if frag.startswith("sha256=") else ""
    if u.scheme == "https" and (WEIGHT_URL.search(u.path) or ARCHIVE_URL.search(u.path) or sha):
        if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("#sha256= must be 64 hex characters")
        if ARCHIVE_URL.search(u.path) and not sha:
            raise ValueError("a .zip link needs its SHA-256 pinned, so the archive can be checked before it is "
                             "unpacked: add #sha256=<64 hex characters> to the link")
        return Source("url", text.split("#", 1)[0], sha, PurePosixPath(u.path).name)
    if u.scheme == "http" and (WEIGHT_URL.search(u.path) or ARCHIVE_URL.search(u.path)):
        raise ValueError("only https links are downloaded")
    raise ValueError("unrecognised source: paste a Hugging Face repo (org/name), a Civitai, ModelScope or Ollama link, "
                     "an https link to a model file (.gguf, .safetensors...), or any https link (a .zip, say) with "
                     "#sha256=<its SHA-256> at the end")


NAMES = {"hf": "Hugging Face", "civitai": "Civitai", "modelscope": "ModelScope", "ollama": "Ollama library",
         "url": "URL", "local": "Imported"}


def upstream_url(source: str, repo_id: str) -> str:
    if source == "hf":
        return f"https://huggingface.co/{repo_id}"
    if source == "civitai":
        return f"https://civitai.com/models/{repo_id}"
    if source == "modelscope":
        return f"https://modelscope.cn/models/{repo_id}"
    if source == "ollama":
        name = repo_id.split(":")[0]
        return f"https://ollama.com/{name.removeprefix('library/')}" if name.startswith("library/") else f"https://ollama.com/{name}"
    if source == "url":
        return repo_id
    return ""


def label(source: str, repo_id: str) -> str:
    """Short 'where it came from' text for lists."""
    if source in ("hf", "modelscope"):
        return repo_id
    if source == "civitai":
        return f"civitai {repo_id}"
    if source == "ollama":
        return f"ollama {repo_id.removeprefix('library/')}"
    if source == "url":
        return urlparse(repo_id).netloc
    return "imported"


def org(source: str, repo_id: str) -> str:
    if source in ("hf", "modelscope") and "/" in repo_id:
        return repo_id.split("/")[0]
    return NAMES.get(source, source).lower()
