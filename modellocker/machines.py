"""Machines that run the models. The archive usually lives on a NAS that never runs a model itself; what matters is
the GPU memory and RAM of the computers that pull from it. Each machine decides the "fits" marks shown for it.

Machines are added by hand on the Machines page, or report themselves with a one-line script (report.sh /
report.ps1) that reads nvidia-smi or the system RAM and POSTs it to /api/machines/report. The first start creates
one from the MODELLOCKER_RUNNER_* settings.

A machine's name is also an alias profile: `best-coding@laptop` is the pick for the machine called laptop, and the
profile `default` means the default machine.
"""
from __future__ import annotations

import json
from urllib.parse import urlparse
import re

from . import db
from . import fit as fitmod

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
COOKIE = "ml_machine"


def clean_name(raw: str) -> str:
    """Hostnames and labels become lowercase names usable in URLs and alias profiles (DESKTOP_AB12 -> desktop-ab12)."""
    name = re.sub(r"[^a-z0-9-]+", "-", (raw or "").strip().lower()).strip("-")[:32].strip("-")
    if not NAME.fullmatch(name or "") or name == "default":
        raise ValueError("use a short name: letters, digits and dashes (not 'default')")
    return name


def _gb(value, what: str, top: float) -> float:
    try:
        v = round(float(value), 1)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number of GB") from None
    if not 0 <= v <= top:
        raise ValueError(f"{what} must be between 0 and {top:g} GB")
    return v


def ensure(conn, settings) -> None:
    """The first start makes one machine from the MODELLOCKER_RUNNER_* settings, as the default."""
    if conn.execute("SELECT 1 FROM machines").fetchone():
        return
    try:
        name = clean_name(settings.runner_name)
    except ValueError:
        name = "my-pc"
    conn.execute("INSERT OR IGNORE INTO machines(name, vram_gb, ram_gb, is_default, source, updated_at) "
                 "VALUES (?,?,?,1,'settings',?)", (name, settings.runner_vram_gb, settings.runner_ram_gb, db.now()))


def all_machines(conn) -> list:
    return conn.execute("SELECT * FROM machines ORDER BY is_default DESC, name").fetchall()


def default(conn):
    return conn.execute("SELECT * FROM machines ORDER BY is_default DESC, id LIMIT 1").fetchone()


def by_name(conn, name: str):
    return conn.execute("SELECT * FROM machines WHERE name=?", ((name or "").strip().lower(),)).fetchone()


def gpu_list(row) -> list[dict]:
    """The machine's cards as [{name, vram_gb, bw}], bandwidth filled in from the table of known cards."""
    if row is None:
        return []
    try:
        raw = json.loads(row["gpus"] or "[]") if "gpus" in row.keys() else []
    except ValueError:
        raw = []
    if not raw and float(row["vram_gb"] or 0) > 0:
        raw = [{"name": row["gpu"] or "", "vram_gb": float(row["vram_gb"])}]
    out = []
    for g in raw:
        name = str(g.get("name") or "").strip()
        known = fitmod.known_gpu(name)
        out.append({"name": name, "vram_gb": float(g.get("vram_gb") or 0),
                    "bw": float(g.get("bw") or 0) or (known[2] if known else 0.0), "known": bool(known)})
    if row["unified"] and len(out) == 1:
        out[0]["vram_gb"] = float(row["vram_gb"] or 0)              # the GPU share of unified memory
    return out


def ram_speed(row) -> tuple[float, str]:
    """(GB/s, how we know) for the machine's system RAM."""
    keys = row.keys() if row is not None else []
    if row is not None and row["unified"]:
        cards = gpu_list(row)
        if cards and cards[0]["bw"]:
            return cards[0]["bw"], "unified memory"
    if "ram_bw" in keys and row["ram_bw"]:
        return float(row["ram_bw"]), "reported"
    kind = (row["ram_kind"] if "ram_kind" in keys else "") or ""
    label, bw = fitmod.RAM_KINDS.get(kind, fitmod.RAM_KINDS[""])
    return bw, ("assumed: a typical desktop" if not kind else label)


def runner(row) -> fitmod.Runner:
    if row is None:
        return fitmod.DEFAULT
    cards = tuple(fitmod.Gpu(g["name"] or "GPU", g["vram_gb"], g["bw"]) for g in gpu_list(row) if g["vram_gb"] > 0)
    keys = row.keys()
    bw = 0.0
    if row["unified"] and cards:
        bw = cards[0].bw
    elif "ram_bw" in keys and row["ram_bw"]:
        bw = float(row["ram_bw"])
    elif "ram_kind" in keys and row["ram_kind"] in fitmod.RAM_KINDS:
        bw = fitmod.RAM_KINDS[row["ram_kind"]][1]
    local = "local" in keys and bool(row["local"])
    return fitmod.Runner(row["name"], float(row["vram_gb"] or 0), float(row["ram_gb"] or 0), cards, bw,
                         bool(row["unified"]), fitmod.SELF_RESERVE_GB if local else 0.0)


def for_profile(conn, profile: str):
    """The machine an alias profile stands for: a machine of that name, else the default one."""
    p = (profile or "default").strip().lower()
    return (by_name(conn, p) if p != "default" else None) or default(conn)


def current(conn, request) -> dict:
    """The machine this browser looks at (chosen in the sidebar), else the default."""
    raw = request.cookies.get(COOKIE, "") if request is not None else ""
    row = by_name(conn, raw) if raw else None
    return row or default(conn)


def clean_gpus(gpus) -> list[dict]:
    """[{name, vram_gb, bw?}] from a form or a report: blank rows dropped, at most 16 cards."""
    out = []
    for g in gpus or []:
        if not isinstance(g, dict):
            raise ValueError("each GPU is an object with name and vram_gb")
        name = str(g.get("name") or "").strip()[:80]
        raw = g.get("vram_gb")
        if raw in (None, "") and not name:
            continue
        if raw in (None, ""):
            known = fitmod.known_gpu(name)
            if not known or not known[1]:
                raise ValueError(f"how much memory does the {name} have?")
            raw = known[1]
        item = {"name": name, "vram_gb": _gb(raw, "GPU memory", 1024)}
        if g.get("bw"):
            item["bw"] = _gb(g["bw"], "GPU bandwidth", 20000)
        if item["vram_gb"] > 0:
            out.append(item)
    if len(out) > 16:
        raise ValueError("at most 16 GPUs per machine")
    return out


def save(conn, name: str, vram_gb, ram_gb, gpu: str = "", source: str = "manual", unified: bool = False,
         rename_from: str = "", gpus=None, ram_kind: str | None = None, ram_bw=None,
         local: bool | None = None, runner_url: str | None = None) -> str:
    """Add or update a machine. `gpus` (a list of cards) wins over vram_gb/gpu. Returns its name."""
    name = clean_name(name)
    cards = clean_gpus(gpus) if gpus is not None else []
    if cards and not unified:
        vram_gb = sum(g["vram_gb"] for g in cards)
        gpu = " + ".join(dict.fromkeys(g["name"] for g in cards if g["name"])) if len(cards) > 1 else cards[0]["name"]
        if len(cards) > 1 and len({g["name"] for g in cards}) == 1 and cards[0]["name"]:
            gpu = f"{len(cards)}× {cards[0]['name']}"
    elif cards and unified:
        gpu = cards[0]["name"] or gpu
        cards = cards[:1]
        vram_gb = cards[0]["vram_gb"]
    vram, ram = _gb(vram_gb, "GPU memory", 4096), _gb(ram_gb, "RAM", 65536)
    gpu = (gpu or "").strip()[:80]
    if ram_kind is not None and ram_kind not in fitmod.RAM_KINDS:
        raise ValueError("unknown kind of RAM")
    bw = _gb(ram_bw, "RAM bandwidth", 20000) if ram_bw not in (None, "") else None
    old = by_name(conn, rename_from) if rename_from else None
    if old is not None and old["name"] != name:
        if by_name(conn, name):
            raise ValueError(f"there is already a machine called {name}")
        conn.execute("UPDATE machines SET name=? WHERE id=?", (name, old["id"]))
        conn.execute("UPDATE aliases SET profile=? WHERE profile=?", (name, old["name"]))
        conn.execute("UPDATE alias_policies SET profile=? WHERE profile=?", (name, old["name"]))
    first = conn.execute("SELECT 1 FROM machines").fetchone() is None
    conn.execute("INSERT INTO machines(name, vram_gb, ram_gb, gpu, unified, is_default, source, updated_at, gpus) "
                 "VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET vram_gb=excluded.vram_gb, "
                 "ram_gb=excluded.ram_gb, gpu=excluded.gpu, unified=excluded.unified, source=excluded.source, "
                 "updated_at=excluded.updated_at, gpus=excluded.gpus",
                 (name, vram, ram, gpu, 1 if unified else 0, 1 if first else 0, source, db.now(),
                  json.dumps(cards) if cards else ""))
    if ram_kind is not None:
        conn.execute("UPDATE machines SET ram_kind=? WHERE name=?", (ram_kind, name))
    if bw is not None:
        conn.execute("UPDATE machines SET ram_bw=? WHERE name=?", (bw, name))
    if local is not None:
        if local:                       # one computer can be the server itself
            conn.execute("UPDATE machines SET local=0")
        conn.execute("UPDATE machines SET local=? WHERE name=?", (1 if local else 0, name))
    if runner_url is not None:
        conn.execute("UPDATE machines SET runner_url=? WHERE name=?", (clean_url(runner_url), name))
    return name


def clean_url(url: str) -> str:
    """A model server's base URL: http(s)://host[:port][/path], trailing slash and /v1 dropped."""
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    bad = ValueError("the model server needs an address like http://gaming-pc:8080 (a host, a port, maybe a path)")
    if not url.startswith(("http://", "https://")) or len(url) > 300 or any(c in url for c in " ?#@\\\t\r\n"):
        raise bad                    # no query, fragment or user:pass@ that could turn it into some other request
    try:
        parsed = urlparse(url)
        parsed.port                  # raises on a port that isn't a number
    except ValueError:
        raise bad from None
    if not parsed.hostname:
        raise bad
    return url[:-3] if url.endswith("/v1") else url


def local_machine(conn):
    return conn.execute("SELECT * FROM machines WHERE local=1").fetchone()


def set_default(conn, name: str) -> None:
    row = by_name(conn, name)
    if row is None:
        raise ValueError("no such machine")
    conn.execute("UPDATE machines SET is_default = (id = ?)", (row["id"],))


def delete(conn, name: str) -> None:
    row = by_name(conn, name)
    if row is None:
        return
    if conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0] <= 1:
        raise ValueError("keep at least one machine: fit marks need one")
    used = conn.execute("SELECT COUNT(*) FROM aliases WHERE profile=?", (row["name"],)).fetchone()[0]
    if used:
        raise ValueError(f"{used} alias(es) are set for {row['name']}; remove them first")
    conn.execute("DELETE FROM alias_policies WHERE profile=?", (row["name"],))
    conn.execute("DELETE FROM machines WHERE id=?", (row["id"],))
    if row["is_default"]:
        conn.execute("UPDATE machines SET is_default=1 WHERE id=(SELECT MIN(id) FROM machines)")


def report(conn, data: dict) -> dict:
    """A machine reporting itself (from report.sh / report.ps1)."""
    if not isinstance(data, dict):
        raise ValueError("send a JSON object")
    gpus = data.get("gpus")
    if gpus is not None and not isinstance(gpus, list):
        raise ValueError("gpus must be a list")
    kind = str(data.get("ram_kind") or "").lower() or None
    if kind is not None and kind not in fitmod.RAM_KINDS:
        kind = None
    name = save(conn, str(data.get("name") or ""), data.get("vram_gb", 0), data.get("ram_gb", 0),
                str(data.get("gpu") or ""), source="reported", unified=bool(data.get("unified")), gpus=gpus,
                ram_kind=kind, ram_bw=data.get("ram_bw") or None,
                local=True if data.get("local") else None,
                runner_url=str(data["runner_url"]) if data.get("runner_url") else None)
    row = by_name(conn, name)
    db.event(conn, "machine", f"{name} reported {row['vram_gb']:g} GB GPU memory, {row['ram_gb']:g} GB RAM"
             + (f" ({row['gpu']})" if row["gpu"] else ""))
    return {"name": name, "vram_gb": row["vram_gb"], "ram_gb": row["ram_gb"], "gpu": row["gpu"],
            "default": bool(row["is_default"])}


def spec(row) -> str:
    if row is None:
        return ""
    cards = gpu_list(row)
    if row["unified"]:
        gpu = f"{row['vram_gb']:g} GB unified"
    elif len(cards) > 1:
        gpu = f"{len(cards)} GPUs · {row['vram_gb']:g} GB VRAM"
    else:
        gpu = f"{row['vram_gb']:g} GB VRAM" if row["vram_gb"] else "no GPU"
    return f"{gpu} · {row['ram_gb']:g} GB RAM"


def gpu_label(row) -> str:
    """Short dropdown label highlighting the registered graphics card(s) and machine name."""
    if row is None:
        return ""
    v, r = float(row["vram_gb"] or 0), float(row["ram_gb"] or 0)
    if row["unified"]:
        g = f"{row['gpu'] or 'Unified'} ({v:g} GB GPU)"
    else:
        cards = gpu_list(row)
        if len(cards) > 1:
            names = [c["name"] for c in cards if c["name"]]
            if len(names) == len(cards) and len(set(names)) == 1:
                g = f"{len(cards)}× {names[0]} ({v:g} GB)"
            elif names:
                g = f"{' + '.join(names)} ({v:g} GB)"
            else:
                g = f"{len(cards)} GPUs ({v:g} GB)"
        elif cards and cards[0]["name"]:
            g = f"{cards[0]['name']} ({v:g} GB)"
        else:
            g = f"{v:g} GB GPU" if v else f"CPU only ({r:g} GB RAM)"
    return f"{g} — {row['name']}"


REPORT_SH = r"""#!/bin/sh
# Tells ModelLocker which GPUs and how much RAM this computer has, so it can show which models fit and how fast.
# Run it on the computer that runs the models:  curl -fsSL __BASE__/machines/report.sh | sh
# Optional: MODELLOCKER_MACHINE=name (default: the hostname), MODELLOCKER_KEY=ak_... (when sign-in is on).
set -eu
NAME="${MODELLOCKER_MACHINE:-$(hostname 2>/dev/null | cut -d. -f1)}"
gpus=""; ram=0; unified=false; vram=0
add_gpu() { gpus="${gpus:+$gpus, }{\"name\": \"$1\", \"vram_gb\": $2}"; }
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits > /tmp/.ml-gpus.$$ || true
  while IFS=, read -r gname gmib; do
    [ -n "$gname" ] && add_gpu "$(echo "$gname" | sed 's/^ *//;s/ *$//')" "$(echo "$gmib" | awk '{printf "%.1f", $1 * 0.001048576}')"
  done < /tmp/.ml-gpus.$$
  rm -f /tmp/.ml-gpus.$$
fi
for f in /sys/class/drm/card[0-9]*/device/mem_info_vram_total; do          # AMD cards on Linux
  [ -r "$f" ] || continue
  d=$(dirname "$f"); gname=$(cat "$d/product_name" 2>/dev/null || echo "AMD GPU")
  add_gpu "$gname" "$(awk '{printf "%.1f", $1 / 1e9}' "$f")"
done
if [ -r /proc/meminfo ]; then
  ram=$(awk '/^MemTotal:/ {printf "%.1f", $2 * 1024 / 1e9}' /proc/meminfo)
elif command -v sysctl >/dev/null 2>&1; then
  ram=$(sysctl -n hw.memsize | awk '{printf "%.1f", $1 / 1e9}')
  if [ "$(uname -m)" = "arm64" ] && [ "$(uname -s)" = "Darwin" ]; then
    # Apple silicon: the GPU shares system memory; macOS lets it use about three quarters by default.
    unified=true; vram=$(awk -v r="$ram" 'BEGIN {printf "%.1f", r * 0.75}')
    chip=$(sysctl -n machdep.cpu.brand_string 2>/dev/null || echo "Apple silicon")
    gpus="{\"name\": \"$chip\", \"vram_gb\": $vram}"
  fi
fi
body=$(printf '{"name": "%s", "ram_gb": %s, "vram_gb": %s, "unified": %s, "gpus": [%s]}' "$NAME" "$ram" "$vram" "$unified" "$gpus")
echo "Reporting $NAME: ${ram} GB RAM, GPUs: [${gpus:-none}]"
if [ -n "${MODELLOCKER_KEY:-}" ]; then
  curl -fsS -X POST -H "Content-Type: application/json" -H "Authorization: Bearer $MODELLOCKER_KEY" -d "$body" "__BASE__/api/machines/report"
else
  curl -fsS -X POST -H "Content-Type: application/json" -d "$body" "__BASE__/api/machines/report"
fi
echo
"""

REPORT_PS1 = r"""# Tells ModelLocker which GPUs and how much RAM this computer has, so it can show which models fit and how fast.
# Run it in PowerShell on the computer that runs the models:  irm __BASE__/machines/report.ps1 | iex
# Optional: $env:MODELLOCKER_MACHINE = 'name' (default: the computer name), $env:MODELLOCKER_KEY = 'ak_...'.
$name = if ($env:MODELLOCKER_MACHINE) { $env:MODELLOCKER_MACHINE } else { $env:COMPUTERNAME }
$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1e9, 1)
$gpus = @()
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
  foreach ($line in (& nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits)) {
    $p = $line -split ','
    $gpus += @{ name = $p[0].Trim(); vram_gb = [math]::Round([double]$p[1] * 0.001048576, 1) }
  }
} else {
  # AMD and Intel cards: the driver records the real memory size in the registry (WMI caps it at 4 GB).
  $key = 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0*'
  Get-ItemProperty $key -ErrorAction SilentlyContinue | Where-Object { $_.'HardwareInformation.qwMemorySize' -gt 2GB } |
    ForEach-Object { $gpus += @{ name = "$($_.DriverDesc)"; vram_gb = [math]::Round($_.'HardwareInformation.qwMemorySize' / 1e9, 1) } }
}
# RAM speed: type and transfer rate of the installed modules (desktops run two channels)
$dimms = @(Get-CimInstance Win32_PhysicalMemory -ErrorAction SilentlyContinue)
$kind = ''; $bw = 0
if ($dimms.Count) {
  $type = ($dimms | Select-Object -First 1).SMBIOSMemoryType
  $kind = @{ 26 = 'ddr4'; 34 = 'ddr5' }[[int]$type]
  $mts = ($dimms | Measure-Object -Property ConfiguredClockSpeed -Minimum).Minimum
  if ($mts) { $bw = [math]::Round($mts * 8 * [math]::Min($dimms.Count, 2) / 1000, 0) }
}
Write-Host "Reporting ${name}: $ram GB RAM $(if ($kind) { "($kind, ~$bw GB/s)" }), GPUs: $(($gpus | ForEach-Object { "$($_.name) $($_.vram_gb) GB" }) -join ', ')"
$body = @{ name = $name; ram_gb = $ram; gpus = $gpus; ram_kind = "$kind"; ram_bw = $bw } | ConvertTo-Json -Depth 4
$headers = @{}
if ($env:MODELLOCKER_KEY) { $headers['Authorization'] = "Bearer $($env:MODELLOCKER_KEY)" }
Invoke-RestMethod -Method Post -Uri '__BASE__/api/machines/report' -ContentType 'application/json' -Body $body -Headers $headers
"""


def script(kind: str, base: str) -> str:
    return (REPORT_SH if kind == "sh" else REPORT_PS1).replace("__BASE__", base.rstrip("/"))
