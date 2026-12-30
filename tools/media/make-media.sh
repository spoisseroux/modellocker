#!/bin/sh
# Retake the README screenshots, the poster and social preview, the two videos and the tour GIF from the current code.
# Needs only Docker. Steps: shots, posters, video, gifs (default: all four; gifs needs video first).
# These show demo data (real models, placeholder files). Real footage (an ollama pull, a revision folder, an
# update) is make-real.sh.
#
#   tools/media/make-media.sh                # everything, ~6 minutes
#   tools/media/make-media.sh shots posters  # skip the video
#
# Screenshots land in docs/ (commit them); posters in docs/brand/; videos in tools/media/out/ (upload them);
# stills for posts in tools/media/work/post-*.png.
set -eu
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
M="$ROOT/tools/media"
W="$M/work"
STEPS="${*:-shots posters video gifs}"
PY=mcr.microsoft.com/playwright/python:v1.55.0-noble
NODE=mcr.microsoft.com/playwright:v1.55.0-noble
APP=ml-media-app
NET=ml-media
mkdir -p "$W" "$M/out"

has() { case " $STEPS " in *" $1 "*) return 0 ;; esac; return 1; }
owner() { docker run --rm -v "$ROOT":/repo alpine chown -R "$(id -u):$(id -g)" "/repo/$1"; }

if has shots; then
  echo "== app with demo data"
  docker build -q -t modellocker:media "$ROOT" >/dev/null
  docker network create "$NET" >/dev/null 2>&1 || true
  docker rm -f "$APP" >/dev/null 2>&1 || true
  docker run -d --name "$APP" --network "$NET" \
    -e MODELLOCKER_RUNNER_NAME=my-pc -e MODELLOCKER_RUNNER_VRAM_GB=16 \
    -e MODELLOCKER_PUBLIC_URL=http://nas:8770 -e MODELLOCKER_UPDATE_CHECK=0 -e MODELLOCKER_OPEN=1 modellocker:media >/dev/null
  i=0
  until docker exec "$APP" python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz')" 2>/dev/null; do
    i=$((i + 1)); [ "$i" -lt 60 ] || { docker logs "$APP"; exit 1; }; sleep 1
  done
  docker exec "$APP" python -m modellocker demo --yes
  echo "== screenshots"
  docker run --rm --network "$NET" -v "$ROOT":/repo -w /repo "$PY" \
    sh -c "pip install -q playwright==1.55.0 2>/dev/null; python tools/media/shoot.py http://$APP:8080"
  docker rm -f "$APP" >/dev/null
  owner docs; owner tools/media/work
fi

if has posters; then
  echo "== posters"
  P="$W/posters"; rm -rf "$P"; mkdir -p "$P"
  cp "$M"/posters/*.html "$M"/fonts/*.ttf "$ROOT/docs/brand/logo.svg" "$ROOT/docs/brand/wordmark.svg" "$W"/*.png "$P/"
  docker run --rm -v "$ROOT":/repo "$PY" \
    sh -c "pip install -q playwright==1.55.0 2>/dev/null; python /repo/tools/media/posters/render.py /repo/tools/media/work/posters fit social"
  owner tools/media/work
  cp "$P/fit.png" "$ROOT/docs/brand/linkedin-fit.png"
  cp "$P/social.png" "$ROOT/docs/brand/social-preview.png"
fi

if has video; then
  echo "== video"
  mkdir -p "$M/video/public"
  cp "$M"/fonts/*.ttf "$ROOT/docs/brand/logo.svg" "$ROOT/docs/brand/wordmark.svg" "$W/library.png" "$W/starter.png" "$M/video/public/"
  # the soundtrack is synthesised (no third-party audio), its hits on the frames in video/timeline.json
  docker run --rm -v "$M/video":/v -w /v python:3.13-slim sh -c \
    "pip install -q numpy==2.1.3 2>/dev/null; python soundtrack.py public/soundtrack.wav"
  docker run --rm -v "$M/video":/v -w /v "$NODE" sh -c \
    "npm install --no-audit --no-fund --loglevel=error && npx remotion render src/index.ts Main out/modellocker-4x5.mp4 && npx remotion render src/index.ts Wide out/modellocker-16x9.mp4"
  owner tools/media/video
  cp "$M"/video/out/*.mp4 "$M/out/"
fi

if has gifs; then
  echo "== gifs"
  # the tour is the 16:9 video at 12 fps; the hero is a still of its library scene
  docker run --rm -v "$ROOT":/repo -w /repo alpine sh -c "apk add -q ffmpeg && \
    ffmpeg -v error -y -i tools/media/out/modellocker-16x9.mp4 -vf 'fps=12,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle' tools/media/out/tour.gif && \
    ffmpeg -v error -y -ss 15.2 -i tools/media/out/modellocker-16x9.mp4 -frames:v 1 docs/brand/hero-16x9.png"
  owner docs; owner tools/media/work
fi
echo "done: docs/ (screenshots), docs/brand/ (poster, social preview, hero), tools/media/out/ (videos and the tour GIF)"
