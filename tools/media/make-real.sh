#!/bin/sh
# Real footage for posts and the README: nothing here is demo data or typed out.
#
#   tools/media/make-real.sh          # the stills, the folder listing and the ollama pull
#   tools/media/make-real.sh agent    # the same, then an agent (the claude CLI you are signed in to) using MCP
#
# What it does, in throwaway containers on a private Docker network (the app is also on 127.0.0.1:$PORT):
#   1. starts ModelLocker from this checkout and archives one small, openly licensed model (386 MB, Apache-2.0,
#      from Hugging Face) at its first commit, then lets the app's own check find the newer commit;
#   2. takes stills of that real update (terminal/real-shots.py), then applies it;
#   3. records `ls` and `head` of the revision folder, and `ollama pull` + `ollama list` + `ollama run` from an
#      Ollama container, with terminal/record.py: every byte after a "$" line is the command's own output;
#   4. renders the casts with agg (the asciinema GIF renderer) and ffmpeg. Pauses longer than 1.5 s are shortened
#      (agg --idle-time-limit); nothing else is cut, sped up or edited.
# Everything lands in tools/media/out/ and tools/media/work/. Containers, volumes and the network are removed at
# the end. Needs Docker, internet, and python3 on this computer (for record.py; standard library only).
set -eu
cd "$(dirname "$0")/../.."
ROOT=$(pwd -W 2>/dev/null || pwd)          # Git Bash on Windows: a path Docker understands
export MSYS_NO_PATHCONV=1                  # and no rewriting of /paths inside containers
M="$ROOT/tools/media"; W="$M/work"; OUT="$M/out"
PY=python3; "$PY" -c "" 2>/dev/null || PY=python     # Windows ships a python3 that only opens the Store
PORT=${PORT:-8770}
APP=${APP:-ml-real}; OLL=${OLL:-ml-real-ollama}; NET=${NET:-ml-real}
PW=mcr.microsoft.com/playwright/python:v1.55.0-noble
REPO=HuggingFaceTB/SmolLM2-360M-Instruct-GGUF
FILE=smollm2-360m-instruct-q8_0.gguf
FIRST=2633adad3eb0                         # the commit that added the weights; the next one adds the model card
PULL="nas:8770/$REPO:q8_0"
COLS=100
ROWS=17; [ "${1:-}" = agent ] && ROWS=30      # the pull alone needs 17 rows; the agent's answer needs more
FROWS=34                                    # the folder listing and 20 lines of manifest, in one still
mkdir -p "$W" "$OUT"

cleanup() {
  docker rm -fv "$APP" "$OLL" >/dev/null 2>&1 || true
  docker volume rm "$APP-lib" "$APP-data" "$OLL-data" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
}
[ "${KEEP:-}" = 1 ] || trap cleanup EXIT
inapp() { docker exec -i "$APP" python - "$@"; }
until_true() { i=0; until "$@" >/dev/null 2>&1; do i=$((i + 1)); [ "$i" -lt 180 ] || { echo "timed out: $*"; exit 1; }; sleep 1; done; }

if [ "${REUSE:-}" != 1 ]; then
  echo "== app with one real model"
  cleanup
  docker build -q -t modellocker:media "$ROOT" >/dev/null
  docker network create "$NET" >/dev/null
  docker run -d --name "$APP" --hostname nas --network "$NET" --network-alias nas -p "127.0.0.1:$PORT:8770" \
    -v "$APP-lib":/library -v "$APP-data":/data -e MODELLOCKER_LISTEN_PORT=8770 \
    -e MODELLOCKER_RUNNER_NAME=my-pc -e MODELLOCKER_RUNNER_VRAM_GB=16 \
    -e MODELLOCKER_PUBLIC_URL=http://nas:8770 -e MODELLOCKER_UPDATE_CHECK=0 -e MODELLOCKER_OPEN=1 modellocker:media >/dev/null
  until_true docker exec "$APP" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8770/healthz')"
  # a key made for this container only; it is never printed and goes away with the container
  docker exec "$APP" sh -c 'python -m modellocker keys create media --scopes read,queue 2>/dev/null > /tmp/key'
  inapp "$REPO" "$FILE" "$FIRST" <<'PYEOF'
import json, sys, time, urllib.request
repo, file, first = sys.argv[1:4]
base = "http://127.0.0.1:8770"
key = open("/tmp/key").read().strip()
def state():
    return json.load(urllib.request.urlopen(f"{base}/api/models?repo={repo}"))["models"][0]
def post(path, body=None, headers=None):
    urllib.request.urlopen(urllib.request.Request(base + path, data=json.dumps(body).encode() if body else b"",
                                                  headers=headers or {"Origin": base})).read()
def wait(what, ok):
    for _ in range(600):
        if ok(state()):
            return print(what)
        time.sleep(1)
    sys.exit(f"timed out waiting for: {what}")
post("/api/models", {"source": repo, "files": [file], "revision": first},
     {"Authorization": "Bearer " + key, "Content-Type": "application/json"})
wait("archived at the first commit", lambda m: any(r["status"] == "present" for r in m["revisions"]))
post("/updates/run")                       # the app's own upstream check, as the Updates page runs it
wait("the app found the newer commit", lambda m: m["upstream_state"] == "update-available")
PYEOF
  echo "== stills of the real update"
  docker run --rm --network "$NET" -v "$ROOT":/repo -w /repo "$PW" \
    sh -c "pip install -q playwright==1.55.0 2>/dev/null; python tools/media/terminal/real-shots.py http://nas:8770 tools/media/work"
  inapp "$REPO" <<'PYEOF'
import json, sys, time, urllib.request
base = "http://127.0.0.1:8770"
urllib.request.urlopen(urllib.request.Request(base + "/model/1/download", data=b"", headers={"Origin": base})).read()
for _ in range(600):                       # Update on the model page: the weights are reused, the card is downloaded
    m = json.load(urllib.request.urlopen(f"{base}/api/models?repo={sys.argv[1]}"))["models"][0]
    if sum(r["status"] == "present" for r in m["revisions"]) == 2:
        sys.exit(print("updated: two revisions"))
    time.sleep(1)
sys.exit("timed out waiting for the update")
PYEOF
  echo "== an Ollama that has never seen the model"
  docker run -d --name "$OLL" --hostname laptop --network "$NET" -v "$OLL-data":/root/.ollama ollama/ollama >/dev/null
  until_true docker exec "$OLL" ollama list
fi

echo "== recordings"
LATEST=$(docker exec "$APP" sh -c "ls -d /library/models/llm/general/*/* | grep -v /$FIRST | head -n 1")
DIR=$(dirname "$LATEST"); REV=$(basename "$LATEST")
"$PY" - "$W/steps-folder.json" "$W/steps-pull.json" "$APP" "$OLL" "$DIR" "$REV" "$PULL" "stty cols $COLS rows " "${1:-}" "$PORT" "$ROWS" "$FROWS" <<'PYEOF'
import json, sys
folder, pull, app, oll, d, rev, name, size, mode, port, rows, frows = sys.argv[1:13]
def inside(container, cmd, cwd=None, rows=rows, **kw):
    # the stty prefix only gives the container's terminal the recording's size; the command itself is `cmd`
    run = ["docker", "exec", "-t"] + (["-w", cwd] if cwd else []) + [container, "sh", "-c", f"{size}{rows}; {cmd}"]
    return {"show": cmd, "run": run, **kw}
json.dump([inside(app, "pwd", d, frows), inside(app, "ls -l", d, frows), inside(app, f"ls -l {rev}", d, frows),
           inside(app, f"head -n 20 {rev}/modellocker-manifest.json", d, frows, pause=3)], open(folder, "w"))
steps = [inside(oll, f"ollama pull --insecure {name}", title="a laptop: ollama pulls from the archive, not the internet"),
         inside(oll, "ollama list"),
         inside(oll, f'ollama run {name} "Say hello in five words."', pause=2.5)]
if mode == "agent":
    ask = "Find a small chat model in my ModelLocker archive that fits my GPU and tell me how to load it in Ollama. Answer in three short lines."
    tools = ["mcp__modellocker__" + t for t in ("search_library", "model_details", "how_to_use", "list_machines")]
    cfg = json.dumps({"mcpServers": {"modellocker": {"type": "http", "url": f"http://127.0.0.1:{port}/mcp"}}})
    # read tools only, no built-in tools, no personal settings, hooks or other MCP servers
    steps.append({"show": f'claude -p "{ask}" \\\r\n    --mcp-config \'{cfg}\' --strict-mcp-config \\\r\n    --allowedTools {" ".join(tools)}',
                  "run": ["claude", "-p", ask, "--mcp-config", cfg, "--strict-mcp-config", "--allowedTools", *tools,
                          "--tools", "", "--setting-sources", "project", "--no-session-persistence", "--disable-slash-commands"],
                  "title": "an agent uses the archive over MCP", "pause": 4})
json.dump(steps, open(pull, "w"))
PYEOF
"$PY" "$M/terminal/record.py" "$W/steps-folder.json" "$W/folder.cast" "$COLS" "$FROWS"
"$PY" "$M/terminal/record.py" "$W/steps-pull.json" "$W/pull.cast" "$COLS" "$ROWS"

echo "== render"
AGG="--cols $COLS --font-size 20 --line-height 1.35 --theme 131312,ecebe7,131312,ff8f86,6fcf98,e6b45c,a3b5e6,c8a6f0,6fd3e6,dcdbd6,6d6c67,ff8f86,6fcf98,e6b45c,a3b5e6,c8a6f0,6fd3e6,ffffff --idle-time-limit 1.5"
docker run --rm -v "$W":/data ghcr.io/asciinema/agg $AGG --rows $ROWS --last-frame-duration 4 /data/pull.cast /data/pull-raw.gif
docker run --rm -v "$W":/data ghcr.io/asciinema/agg $AGG --rows $FROWS --last-frame-duration 1 /data/folder.cast /data/folder-raw.gif
# onto a 1200x675 (GIF, MP4) and a 1600x900 (still) canvas of the terminal's own background; no other change
docker run --rm -v "$M":/m alpine sh -c "apk add -q ffmpeg && cd /m && \
  ffmpeg -v error -y -i work/pull-raw.gif -vf 'scale=1200:675:force_original_aspect_ratio=decrease:flags=lanczos,pad=1200:675:(ow-iw)/2:(oh-ih)/2:color=0x131312,split[a][b];[a]palettegen=max_colors=64[p];[b][p]paletteuse=dither=none' out/terminal.gif && \
  ffmpeg -v error -y -i work/pull-raw.gif -vf 'scale=1200:674:force_original_aspect_ratio=decrease:flags=lanczos,pad=1200:676:(ow-iw)/2:(oh-ih)/2:color=0x131312,fps=30' -pix_fmt yuv420p -movflags +faststart out/terminal.mp4 && \
  ffmpeg -v error -y -i work/folder-raw.gif -vf 'reverse,scale=1600:900:force_original_aspect_ratio=decrease:flags=lanczos,pad=1600:900:(ow-iw)/2:(oh-ih)/2:color=0x131312' -frames:v 1 -update 1 out/revision-folder.png"
echo "done: $OUT/terminal.gif, terminal.mp4, revision-folder.png; $W/post-real-*.png"
