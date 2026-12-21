"""Hand models to other machines: stable URLs per alias, and which file of a revision is "the model"."""
from __future__ import annotations

import re
from typing import Iterable

from . import fit
from .fetch import is_weight

FIRST_SHARD = re.compile(r"-0*1-of-\d{5}(?=\.)")
ANY_SHARD = re.compile(r"-\d{5}-of-\d{5}(?=\.)")
PROJECTOR = re.compile(r"(?i)mmproj")


def is_helper(category: str, path: str) -> bool:
    helpers = fit.LLM_HELPERS if category.startswith("llm") else fit.MEDIA_HELPERS
    return bool(helpers.search(path))


def primary_file(category: str, files: Iterable[tuple[str, int]]) -> str | None:
    """The file a runtime should load: the largest main weight variant (GGUF first). For a sharded
    GGUF that is shard 1; llama.cpp finds the others next to it."""
    files = list(files)
    vs = fit.variants(files, category)
    if not vs:
        return None
    best = max(vs, key=lambda k: (k.lower().endswith(".gguf"), vs[k]))
    candidates = [p for p, _ in files if is_weight(p) and not is_helper(category, p)
                  and fit.SHARD.sub("", p) == best]
    shard1 = [p for p in candidates if FIRST_SHARD.search(p)]
    return (shard1 or sorted(candidates))[0] if candidates else None


def projector_file(files: Iterable[tuple[str, int]]) -> str | None:
    """The vision projector (mmproj) GGUF that goes with a multimodal LLM, if the revision has one."""
    found = sorted(p for p, _ in files if p.lower().endswith(".gguf") and PROJECTOR.search(p))
    return found[0] if found else None


def is_sharded(path: str) -> bool:
    return bool(ANY_SHARD.search(path))


def alias_problem(conn, name: str, profile: str) -> str:
    """What is wrong with an alias name and profile, or "" (shared by the web form and the MCP tool)."""
    import re
    from . import machines
    if not name:
        return "an alias needs a name"
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", name):
        return "alias names use lowercase letters, digits, dots, dashes and underscores"
    if profile != "default" and machines.by_name(conn, profile) is None:
        return f"no machine called {profile}: add it on the Machines page first"
    return ""


def resolve_alias(conn, name: str, profile: str = "default"):
    return conn.execute(
        "SELECT r.*, m.category, m.name AS model_name, m.key AS model_key FROM aliases a "
        "JOIN revisions r ON r.id=a.revision_id JOIN models m ON m.id=r.model_id "
        "WHERE a.name=? AND a.profile=? AND r.status='present' AND NOT r.quarantined", (name.lower(), profile.lower() or "default")).fetchone()


def revision_files(conn, rev_id: int) -> list[tuple[str, int]]:
    return [(f["relpath"], f["size"]) for f in
            conn.execute("SELECT relpath, size FROM files WHERE revision_id=? ORDER BY relpath", (rev_id,))]
