# What ModelLocker connects to

No telemetry, analytics or crash reporting, and no account. Pages load nothing from other sites: fonts, icons and
publisher logos are served by ModelLocker itself, so a browser on your network only ever talks to your server.

The server makes these outbound connections, and no others:

| Host | When | Turn it off |
| --- | --- | --- |
| `huggingface.co` (and its file CDNs) | You search or browse on Discover or the Add page, add or download a Hugging Face model; the weekly update check for archived ones | Lock a model and it's never checked; `MODELLOCKER_WATCH_HOURS` sets how often. Models set to download new versions automatically fetch them right after the check |
| `civitai.com` | You search on Discover or the Add page with Civitai picked; you add or download a Civitai model; its update check | Pick another source before searching |
| `modelscope.cn` | You search on Discover or the Add page with All or ModelScope picked; you add or download a ModelScope model | Pick one source before searching |
| `ollama.com`, `registry.ollama.ai` | You search on Discover or the Add page with All or Ollama picked; you add or download from the Ollama library | Pick one source before searching |
| Any URL you give it | You add a model by URL. Link-local and cloud metadata addresses (169.254.x.x and the like) are refused | |
| `api.github.com` | Once a day: the newest ModelLocker release number. Nothing about you or your library is sent | Settings page, or `MODELLOCKER_UPDATE_CHECK=0` |
| `huggingface.co`, `civitai.com` | Once per publisher: their logo, then kept in `<library>/assets/` | Settings page, or `MODELLOCKER_PICTURES=0` |
| Your S3 / R2 / B2 / MinIO endpoint | Backups you start, or `MODELLOCKER_S3_AUTO=1` | Leave `MODELLOCKER_S3_URL` unset |
| Your webhook | After each update check | Leave the webhook empty on the Settings page |
| Your Ollama servers, model servers | You push a model, or a harness calls `/v1` | |

Source tokens (`HF_TOKEN`, `CIVITAI_TOKEN`) are sent only to the site they belong to.

Published benchmark scores ship with ModelLocker; showing them contacts nobody.

To run with no internet access at all, import models from folders ([import](import.md)) and turn off
the update check and publisher logos on the Settings page.
