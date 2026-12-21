"""Settings, read once from the environment."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

CATEGORIES = [
    "llm/general", "llm/coding", "llm/reasoning", "llm/base", "llm/vision",
    "image/checkpoints", "image/loras", "image/controlnets", "image/vae", "image/text-encoders",
    "image/upscalers", "video", "audio/speech-to-text", "audio/text-to-speech", "audio/music",
    "3d", "embeddings", "rerankers", "translation", "computer-vision", "other",
]

STATUSES = [
    "discovered", "approved", "downloading", "quarantined", "testing",
    "active", "retained", "archived", "prune-candidate",
]
# Set by the archive itself (downloads, quarantine, Discovered), never chosen in the edit form.
SYSTEM_STATUSES = ("discovered", "downloading", "quarantined")
PRIORITIES = ("low", "normal", "high", "critical")

_STARTER = [Path(__file__).resolve().parent.parent / "seed" / "starter-list.verified.json",   # a source checkout
            Path("/app/seed/starter-list.verified.json")]                                    # the container image
STARTER_LIST = next((p for p in _STARTER if p.is_file()), _STARTER[0])
VARIANTS = ["", "base", "instruct", "reasoning", "distilled", "low-refusal", "finetune", "quantized"]

# How a model gets scores: "published" = imported from leaderboards / model cards,
# "local" = run our own evals on the runner PC (falls back to published if it won't fit), "off" = none.
EVAL_MODES = ["published", "local", "off"]
# Accent colours for links, the current page, counts and meters. Graphite keeps the page in greys so the logo
# and the status colours (fits, with RAM, errors) carry the colour; red, green and amber are never offered.
ACCENTS = ["graphite", "violet", "cobalt", "berry"]

TOP_DIRS = ["models", "staging", "quarantine", "manifests", "reports", "evaluations", "workflows", "runtimes", "views"]


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    return int(raw) if raw else default


def _hours(text: str) -> tuple[int, int] | None:
    """'1-6' -> (1, 6): background work only from 01:00 to 06:00. '' -> any time."""
    m = re.fullmatch(r"\s*(\d{1,2})\s*-\s*(\d{1,2})\s*", text or "")
    if not m or text.strip() == "":
        return None
    a, b = int(m.group(1)) % 24, int(m.group(2)) % 24
    return (a, b) if a != b else None


def in_window(hours: tuple[int, int] | None, hour: int) -> bool:
    if hours is None:
        return True
    a, b = hours
    return a <= hour < b if a < b else (hour >= a or hour < b)   # 22-6 wraps midnight


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    return default if not raw else raw in ("1", "true", "yes", "on")


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


def _ollama(raw: str) -> dict[str, str]:
    from .ollama import parse_targets
    return parse_targets(raw)


def _scopes(raw: str) -> list[str]:
    out = [s.strip().lower() for s in raw.split(",") if s.strip()]
    bad = [s for s in out if s not in ("read", "queue", "mutate")]
    if bad:
        raise ValueError(f"MODELLOCKER_ANON_SCOPES: unknown scope(s) {bad}; use read, queue, mutate")
    return out


def _anon_scopes(has_password: bool) -> list[str]:
    """Empty means the default (read, or nothing once a password is set); "none" turns anonymous access off."""
    raw = os.environ.get("MODELLOCKER_ANON_SCOPES", "").strip()
    if not raw:
        return [] if has_password else ["read"]
    return [] if raw.lower() == "none" else _scopes(raw)


def _choice(name: str, allowed: list[str], default: str) -> str:
    raw = os.environ.get(name, "").strip().lower() or default
    if raw not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(allowed)} (got {raw!r})")
    return raw


def _locations(raw: str) -> dict[str, Path]:
    out = {}
    for item in raw.split(","):
        if not item.strip():
            continue
        name, sep, path = item.partition("=")
        name = name.strip().lower()
        if not sep or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,30}", name) or name == "main" or not path.strip():
            raise ValueError(f"MODELLOCKER_LOCATIONS: use name=/path pairs (got {item!r}); 'main' is the archive root")
        out[name] = Path(path.strip())
    return out


def _password_hash() -> str | None:
    h = os.environ.get("MODELLOCKER_PASSWORD_HASH", "").strip()
    if h:
        return h
    pw = os.environ.get("MODELLOCKER_PASSWORD", "")
    if not pw:
        return None
    global _HASHED
    if _HASHED is None:                          # hash once per process (it is deliberately slow)
        from .auth import hash_password
        _HASHED = hash_password(pw)
    return _HASHED


_HASHED: str | None = None


@dataclass
class Settings:
    root: Path
    db_path: Path
    cap_bytes: int = 1000 * 10**9
    keep_revisions: int = 2
    prune_mode: str = "off"              # off | report | auto (MODELLOCKER_PRUNE)
    prune_grace_days: int = 7
    registry_snapshots: int = 14         # daily registry copies kept in <library>/registry-backups (0 = off)
    hf_token: str | None = None
    civitai_token: str | None = None
    notify_url: str | None = None
    watch_authors: list[str] = field(default_factory=list)
    watch_interval_hours: int = 24 * 7
    auto_update_default: bool = False       # new models start with "Update automatically" on
    verify_days: int = 90                   # re-hash every archived file this often (0 = never)
    fetch_pictures: bool = True             # publisher logos, stored in <library>/assets
    starter_list: Path | None = STARTER_LIST  # vetted models offered on /starter
    update_check: bool = True               # look for a newer ModelLocker once a day
    hints: bool = True                      # tooltips that explain jargon (quants, fit, file types)
    host_library: str = ""                  # where /library is on the host, for tools running on the same computer
    maintenance_hours: tuple[int, int] | None = None   # (start, end) local hours for re-hashing, pruning, snapshots
    evals: str = "published"              # default eval mode; a model can override it
    accent: str = "graphite"              # default accent; each browser can pick its own
    runner_name: str = "my-pc"          # the machine models are meant to run on
    runner_vram_gb: float = 12.8
    runner_ram_gb: float = 64.0
    ollama_targets: dict[str, str] = field(default_factory=dict)   # name -> Ollama base URL
    public_url: str | None = None          # base URL other machines use to reach this app
    anon_scopes: list[str] = field(default_factory=lambda: ["read"])   # agent scopes without an API key
    import_dirs: list[Path] = field(default_factory=list)   # folders of existing models that can be imported
    parallel_downloads: int = 1             # download jobs at once (the Activity page can change it, max 4)
    password_hash: str | None = None        # sign-in for the web UI (off when unset)
    downloads: str = "open"                 # open | key: whether /hf /v2 /files /dl need an API key when signed in
    require_password: bool = False          # set by the NAS templates: without a password, only a setup page shows
    open_network: bool = False              # MODELLOCKER_OPEN=1: "no password on purpose" (silences both)
    locations: dict[str, Path] = field(default_factory=dict)   # extra storage locations, name -> folder
    default_location: str = "main"
    s3_url: str | None = None               # s3://bucket/prefix for off-site copies
    s3_endpoint: str | None = None          # MinIO, Backblaze B2, Cloudflare R2, Wasabi...
    s3_region: str | None = None
    s3_auto: bool = False                   # back up every new revision automatically

    def loc_root(self, name: str | None) -> Path:
        if not name or name == "main":
            return self.root
        return self.locations.get(name, self.root)

    def rev_dir(self, rev) -> Path:
        loc = rev["location"] if "location" in rev.keys() else ""
        return self.loc_root(loc) / rev["path"]

    def all_locations(self) -> dict[str, Path]:
        return {"main": self.root, **self.locations}

    @classmethod
    def from_env(cls) -> "Settings":
        authors = [a.strip() for a in os.environ.get("MODELLOCKER_WATCH_AUTHORS", "").split(",") if a.strip()]
        return cls(
            root=Path(os.environ.get("MODELLOCKER_ROOT", "/library")),
            db_path=Path(os.environ.get("MODELLOCKER_DB", "/data/registry.sqlite3")),
            cap_bytes=_int("MODELLOCKER_CAP_GB", 1000) * 10**9,
            keep_revisions=_int("MODELLOCKER_KEEP_REVISIONS", 2),
            prune_mode=(os.environ.get("MODELLOCKER_PRUNE", "off").strip().lower() or "off"),
            prune_grace_days=_int("MODELLOCKER_PRUNE_GRACE_DAYS", 7),
            registry_snapshots=_int("MODELLOCKER_REGISTRY_SNAPSHOTS", 14),
            hf_token=os.environ.get("HF_TOKEN") or None,
            civitai_token=os.environ.get("CIVITAI_TOKEN") or None,
            notify_url=os.environ.get("MODELLOCKER_NOTIFY_URL") or None,
            watch_authors=authors,
            watch_interval_hours=_int("MODELLOCKER_WATCH_HOURS", 24 * 7),
            auto_update_default=_bool("MODELLOCKER_AUTO_UPDATE", False),
            verify_days=_int("MODELLOCKER_VERIFY_DAYS", 90),
            fetch_pictures=_bool("MODELLOCKER_PICTURES", True),
            update_check=_bool("MODELLOCKER_UPDATE_CHECK", True),
            hints=_bool("MODELLOCKER_HINTS", True),
            host_library=os.environ.get("MODELLOCKER_HOST_LIBRARY", "").strip().rstrip("/"),
            maintenance_hours=_hours(os.environ.get("MODELLOCKER_MAINTENANCE_HOURS", "")),
            starter_list=Path(os.environ["MODELLOCKER_STARTER_LIST"]) if os.environ.get("MODELLOCKER_STARTER_LIST") else STARTER_LIST,
            evals=_choice("MODELLOCKER_EVALS", EVAL_MODES, "published"),
            accent=_choice("MODELLOCKER_ACCENT", ACCENTS, "graphite"),
            runner_name=os.environ.get("MODELLOCKER_RUNNER_NAME", "").strip() or "my-pc",
            runner_vram_gb=_float("MODELLOCKER_RUNNER_VRAM_GB", 12),
            runner_ram_gb=_float("MODELLOCKER_RUNNER_RAM_GB", 64.0),
            ollama_targets=_ollama(os.environ.get("MODELLOCKER_OLLAMA", "")),
            public_url=(os.environ.get("MODELLOCKER_PUBLIC_URL") or "").rstrip("/") or None,
            anon_scopes=_anon_scopes(bool(_password_hash())),
            password_hash=_password_hash(),
            downloads=_choice("MODELLOCKER_DOWNLOADS", ["open", "key"], "open"),
            require_password=_bool("MODELLOCKER_REQUIRE_PASSWORD", False),
            open_network=_bool("MODELLOCKER_OPEN", False),
            locations=_locations(os.environ.get("MODELLOCKER_LOCATIONS", "")),
            default_location=os.environ.get("MODELLOCKER_DEFAULT_LOCATION", "").strip() or "main",
            s3_url=os.environ.get("MODELLOCKER_S3_URL", "").strip() or None,
            s3_endpoint=os.environ.get("MODELLOCKER_S3_ENDPOINT", "").strip() or None,
            s3_region=os.environ.get("MODELLOCKER_S3_REGION", "").strip() or None,
            s3_auto=os.environ.get("MODELLOCKER_S3_AUTO", "").strip().lower() in ("1", "true", "yes", "on"),
            parallel_downloads=_int("MODELLOCKER_PARALLEL_DOWNLOADS", 1),
            import_dirs=[Path(p.strip()) for p in os.environ.get("MODELLOCKER_IMPORT_DIRS", "").split(",") if p.strip()],
        )

    def ensure_dirs(self) -> None:
        for d in TOP_DIRS:
            (self.root / d).mkdir(parents=True, exist_ok=True)
        for loc in self.locations.values():
            for d in ("models", "staging", "quarantine"):
                (loc / d).mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
