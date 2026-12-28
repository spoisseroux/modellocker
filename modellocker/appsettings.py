"""Settings you can change on the Settings page. An environment variable, when set, wins and the page shows it
locked; otherwise the saved value (the kv table, key "setting:<ENV>") is used, else the built-in default.
Docker-level things (folders, ports, user, memory) and security (password, proxies, anonymous access) stay in
the environment on purpose."""
from __future__ import annotations

import dataclasses
import os
import re
from dataclasses import dataclass

from . import db
from .config import ACCENTS, EVAL_MODES, Settings, _hours


@dataclass(frozen=True)
class Field:
    env: str
    attr: str
    kind: str              # int, bool, choice, text, url, hours, list, gb
    label: str
    help: str
    section: str
    choices: tuple = ()
    lo: int = 0
    hi: int = 100000

    @property
    def key(self) -> str:
        return "setting:" + self.env


FIELDS = [
    Field("MODELLOCKER_PUBLIC_URL", "public_url", "url", "Address other machines use",
          "Used in the commands and URLs ModelLocker shows you, e.g. http://nas:8770. Empty: the address in your browser.",
          "General"),
    Field("MODELLOCKER_EVALS", "evals", "choice", "Scores for new models",
          "Published: imported from model cards and leaderboards. Local: run on your machine. Each model can override it.",
          "General", choices=tuple(EVAL_MODES)),
    Field("MODELLOCKER_PICTURES", "fetch_pictures", "bool", "Publisher logos",
          "Fetch each publisher's logo once and keep it in the archive.", "General"),
    Field("MODELLOCKER_HINTS", "hints", "bool", "Explain terms",
          "Dotted-underlined words like Q4_K_M, Offload or mmproj show what they mean when you hover or tap them.",
          "General"),
    Field("MODELLOCKER_ACCENT", "accent", "choice", "Default accent colour",
          "For everyone who hasn't picked their own under Appearance above.", "General", choices=tuple(ACCENTS)),
    Field("MODELLOCKER_UPDATE_CHECK", "update_check", "bool", "Check for new ModelLocker versions",
          "Once a day, from GitHub. Nothing about your library is sent.", "General"),

    Field("MODELLOCKER_CAP_GB", "cap_bytes", "gb", "Archive size limit (GB)",
          "Downloads stop before the archive passes this.", "Storage", lo=1, hi=10**7),
    Field("MODELLOCKER_KEEP_REVISIONS", "keep_revisions", "int", "Revisions kept per model",
          "Older ones are suggested for pruning.", "Storage", lo=1, hi=100),
    Field("MODELLOCKER_VERIFY_DAYS", "verify_days", "int", "Re-check every file every (days)",
          "Re-hashes archived files to catch disk damage. 0: never.", "Storage", lo=0, hi=3650),
    Field("MODELLOCKER_REGISTRY_SNAPSHOTS", "registry_snapshots", "int", "Daily registry copies kept",
          "Kept next to the models, so the registry can be restored. 0: off.", "Storage", lo=0, hi=365),
    Field("MODELLOCKER_MAINTENANCE_HOURS", "maintenance_hours", "hours", "Background work only between",
          "Hours like 2-6 (wraps midnight: 22-6). Re-hashing, pruning and snapshots wait for it. Empty: any time.",
          "Storage"),
    Field("MODELLOCKER_PRUNE", "prune_mode", "choice", "Scheduled pruning",
          "Off; Report: list what could go; Auto: delete it after the grace period.", "Storage",
          choices=("off", "report", "auto")),
    Field("MODELLOCKER_PRUNE_GRACE_DAYS", "prune_grace_days", "int", "Pruning grace period (days)",
          "How long something waits as a candidate before automatic pruning deletes it.", "Storage", lo=0, hi=365),

    Field("MODELLOCKER_WATCH_HOURS", "watch_interval_hours", "int", "Check upstream every (hours)",
          "How often archived models are checked for new revisions, license changes and removals.",
          "Keeping current", lo=1, hi=24 * 90),
    Field("MODELLOCKER_AUTO_UPDATE", "auto_update_default", "bool", "Update new models automatically",
          "New models start on Auto-update (Hugging Face, Civitai and ModelScope; others start on Ask me) when "
          "added from Add, Discover, the starter list, Watching or an agent. Models already in the library keep "
          "their choice.",
          "Keeping current"),
    Field("MODELLOCKER_WATCH_AUTHORS", "watch_authors", "list", "Publishers to watch",
          "Hugging Face orgs or users, comma-separated. Their new models show under Watching.", "Keeping current"),
    Field("MODELLOCKER_NOTIFY_URL", "notify_url", "url", "Webhook for the update summary",
          "Slack, Discord or Mattermost incoming webhook, posted after each upstream check.", "Keeping current"),
]
BY_ENV = {f.env: f for f in FIELDS}
SECTIONS = list(dict.fromkeys(f.section for f in FIELDS))
_DEFAULTS = {f.name: f.default for f in dataclasses.fields(Settings) if f.default is not dataclasses.MISSING}
_DEFAULTS.update({f.name: f.default_factory() for f in dataclasses.fields(Settings)
                  if f.default_factory is not dataclasses.MISSING})


def locked(f: Field) -> bool:
    return bool(os.environ.get(f.env, "").strip())


def parse(f: Field, raw: str):
    """Text from the form or the kv table -> the Settings value. Raises ValueError with a readable message."""
    raw = (raw or "").strip()
    if f.kind == "bool":
        return raw.lower() in ("1", "true", "yes", "on")
    if f.kind == "choice":
        if raw not in f.choices:
            raise ValueError(f"pick one of {', '.join(f.choices)}")
        return raw
    if f.kind in ("int", "gb"):
        if not re.fullmatch(r"\d+", raw):
            raise ValueError("a whole number")
        n = int(raw)
        if not f.lo <= n <= f.hi:
            raise ValueError(f"between {f.lo} and {f.hi}")
        return n * 10**9 if f.kind == "gb" else n
    if f.kind == "hours":
        if not raw:
            return None
        h = _hours(raw)
        if h is None:
            raise ValueError("two hours like 2-6, or empty")
        return h
    if f.kind == "url":
        if not raw:
            return None
        if not re.fullmatch(r"https?://[^\s]+", raw):
            raise ValueError("a URL starting with http:// or https://")
        return raw.rstrip("/") if f.attr == "public_url" else raw
    if f.kind == "list":
        return [a.strip() for a in raw.split(",") if a.strip()]
    return raw


def show(f: Field, value) -> str:
    """A Settings value -> the text the form shows."""
    if f.kind == "bool":
        return "1" if value else "0"
    if f.kind == "gb":
        return str(int(value // 10**9))
    if f.kind == "hours":
        return f"{value[0]}-{value[1]}" if value else ""
    if f.kind == "list":
        return ", ".join(value or [])
    return "" if value is None else str(value)


def apply(conn, settings: Settings) -> None:
    """Put saved values onto settings, for every field no environment variable sets."""
    for f in FIELDS:
        if locked(f):
            continue
        raw = db.kv_get(conn, f.key)
        if raw is None:
            continue
        try:
            setattr(settings, f.attr, parse(f, raw))
        except ValueError:
            pass                                    # a stale value: keep the default


def save(conn, settings: Settings, form: dict) -> dict[str, str]:
    """Save the submitted fields that aren't locked. Returns {env: error}; nothing is saved if there are any."""
    errors, values = {}, {}
    for f in FIELDS:
        if locked(f):
            continue
        raw = form.get(f.env, "0" if f.kind == "bool" else "")
        try:
            values[f] = parse(f, raw)
        except ValueError as e:
            errors[f.env] = str(e)
    if errors:
        return errors
    for f, v in values.items():
        if v == _DEFAULTS.get(f.attr):
            conn.execute("DELETE FROM kv WHERE k=?", (f.key,))     # back to the default: forget it
        else:
            db.kv_set(conn, f.key, show(f, v))
        setattr(settings, f.attr, v)
    return {}


SECRET_URLS = {"MODELLOCKER_NOTIFY_URL"}       # a Slack or Discord webhook URL is itself the password


def masked(f: Field, value):
    """For list_settings: a webhook's address says where it goes, not the part that lets anyone post to it."""
    if f.env in SECRET_URLS and value:
        from urllib.parse import urlparse
        u = urlparse(str(value))
        return f"{u.scheme}://{u.hostname}/… (hidden)"
    return value


def rows(settings: Settings) -> list[dict]:
    return [{"f": f, "value": show(f, getattr(settings, f.attr)), "locked": locked(f),
             "default": show(f, _DEFAULTS.get(f.attr))} for f in FIELDS]
