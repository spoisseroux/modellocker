# ModelLocker brand

One page so the app, the README, social images and videos look like the same thing.

## Name and voice

- **ModelLocker**, one word, capital M and L. The wordmark sets *Model* in regular and *Locker* in bold.
- The package, command and image are lowercase: `modellocker`.
- Plain, calm and specific. Say what happens ("checked against the hashes its source publishes"), not how amazing it is.
  No exclamation marks, no "AI-powered", no emoji in the product.
- Tagline: **Manage your local AI models. Serve them across your network.** Supporting line: *A self-hosted model manager, server and archive for open-weight models: see what each one does and which of your computers runs it, keep it updated or locked, and load it from Ollama, llama.cpp, LM Studio, ComfyUI, Hugging Face tools and agents. Every copy is verified and kept, even if upstream deletes it.*
  Say "model manager, server and archive", in that order: what it is day to day first, why it lasts second.

## Logo

| File | Use |
| --- | --- |
| [`logo.svg`](logo.svg) | App icon, favicon, avatars. A white locker cube with a smiling face, on a rounded square of spectrum light. `icons/` has one-colour light and dark versions for dashboards. |
| [`wordmark.svg`](wordmark.svg) | Logo plus name, for headers and banners. |
| [`icon-512.png`](icon-512.png) | Raster icon for stores and templates (Unraid, TrueNAS, Synology). |
| [`banner.svg`](banner.svg) | README header: lockers in the kind-of-model hues, with the logo's cube among them. One file for light and dark pages. |
| [`readme/`](readme/) | README art in the same style: how it works (wide, and narrow for phones) and an icon for each core concept. |
| [`banner-light.png`](banner-light.png), [`banner-dark.png`](banner-dark.png) | Plain header, for places that don't show SVG. |
| [`social-preview.png`](social-preview.png) | GitHub social preview, 1280×640. |
| [`linkedin-fit.png`](linkedin-fit.png) | Portrait post image, 2160×2700: fit and speed per machine. |
| [`hero-16x9.png`](hero-16x9.png) | Landscape post image, 1920×1080, for X, Reddit and Bluesky: a still from the 16:9 video. |

Pictures show the interface as it is. Don't draw seals, badges, hashes or captions over a screenshot, and don't
put a number or a hash in a picture unless the app or a command printed it. Demo screenshots come from
`tools/media/make-media.sh`; real footage (an `ollama pull`, a revision folder, an update) from `tools/media/make-real.sh`.

Keep clear space of a quarter of the icon's width around it. Don't recolour, outline, rotate or put it on a busy
photo. The spectrum belongs to the logo: the interface itself stays quiet.

**The README art is the one exception:** the banner and the pictures in `readme/`. They use the kind-of-model hues as
decoration, show the cube without its tile and touching other lockers, and move a little on their own (vents light up,
the cube blinks, blocks travel). They stay still when the system asks for reduced motion. Don't carry any of that into
the app or other images.

## Colour

The interface is ink on warm paper with one blue accent. Colour carries meaning; it isn't decoration.

| Token | Light | Dark | Use |
| --- | --- | --- | --- |
| Paper `--bg` | `#f7f6f2` | `#131312` | Page background |
| Surface `--surface` | `#ffffff` | `#1a1a18` | Panels, the sidebar, table hover |
| Ink `--ink` | `#16171a` | `#ecebe7` | Text, and primary buttons (ink on paper) |
| Muted `--muted` | `#676b72` | `#a3a29c` | Secondary text |
| Faint `--faint` | `#6f737a` | `#8d8c86` | Hashes, timestamps, section labels (still 4.5:1) |
| Control `--control` | `#8f9298` | `#6d6c67` | Input, checkbox and switch borders (3:1) |
| Accent `--accent` | `#33363b` | `#dcdbd6` | Graphite, the default: links, the current page, counts, meters, focus. Never a button fill |
| OK `--ok` | `#1d7347` | `#6fcf98` | Verified, fits in the GPU |
| Warn `--warn` | `#8a5800` | `#e6b45c` | Runs with part in RAM, updates |
| Bad `--bad` | `#b3261e` | `#ff8f86` | Damage, too big, errors |

**Accent choices.** People can pick violet `#6a3cb8`/`#c8a6f0`, cobalt `#2f4fa3`/`#a3b5e6` or berry `#a3306f`/`#f0a6cb` (light/dark) instead of graphite, or any hue from the rainbow swatch: that hue is set to OKLCH lightness
0.48 (light) / 0.80 (dark) with the most chroma sRGB allows, which keeps text at 5.3:1 or better at every hue. Presets never
include red, green or amber: they mean errors, fits and with-RAM. A custom hue can land there; it's the person's choice and
the statuses keep their icons and words: they mean errors, fits and with-RAM. Marketing images always use graphite. Because graphite is close to
the ink, state never relies on the accent alone: text links are underlined, focus is a 2 px ring with a gap, and
selected items are also bold or barred.

**Hardware**, in placement bars: GPU 1 is the accent, GPU 2 `#0f9bb5`, GPU 3 `#d9468f`, GPU 4 `#8a5be8`, RAM `#b8b2a6`
(hatched).

**Kinds of model**, a hue each, taken from the logo's spectrum: Language `#3b6fe0`, Image `#d9468f`,
Video `#e0702b`, Audio `#16a37a`, Embeddings `#0f9bb5`, Reranker `#5b7d2e`, Vision `#7a6af0`, 3D `#8a5be8`,
Translation `#c0892a`, Other `#7d8288`.

**Spectrum**, for the logo only. It never appears in the interface, and in marketing only inside the logo:
`#ff3d6e → #ff9a1f → #ffd30a → #3ddc84 → #22b8ff → #6b5bff → #d64bff`.

Light and dark follow the system setting (`prefers-color-scheme`).

## Type

- **Inter** for everything, bundled with the app (SIL Open Font License, see
  [`inter-LICENSE.txt`](../../modellocker/static/inter-LICENSE.txt)). Character variant `cv11` (single-storey a) on.
  Headings 700 with tight tracking (−0.022 em); body 400 at 14.5 px; labels 600.
- **Monospace** (system: `ui-monospace`, SF Mono, Cascadia, Consolas) for sizes, hashes, commands and numbers in
  tables.

## Shapes

Radius 8 px on panels, 6 px on inputs and buttons, 4 px on the few tags left. Rows and text over boxes and pills:
tables have no outer frame, panels no border, and status is a word, coloured only when it needs attention
(damaged, update available, too big). Icons are 1.75 px stroke outlines at 14–18 px.

## Motion

Small and quick, and only to confirm something happened: toasts that arrive with a spring and leave faster, text
that swaps through a short blur, checks that draw themselves, a shake on a refused field, skeleton rows while a search
runs. Everything is off when the system asks for reduced motion.

## Screenshots and images

- Take them from the demo data (`python -m modellocker demo --yes`), never a real archive.
- 1080 px wide at 2× for the README; 1400 px at 1.5× for posts.
- Light mode first; dark mode as the companion.
- Never screenshot live search results or a real library: they show whatever is trending that day.
- Marketing frames: paper `#f7f6f2` or ink `#16171a` backgrounds, Inter, the wordmark top-left, one sentence of
  copy in ink (no gradient text, no glow, no floating badges), and a screenshot with a 16 px radius and a soft shadow.
