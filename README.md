# Roblox WebClient Archive

Automated preservation archive for Roblox's WebAssembly browser client (`WebClientApp`), hosted at `setup.rbxcdn.com/webclient/`.

- **Archive Browser & Downloads (GitHub Pages):** https://vibegod69420.github.io/RobloxWebClientArchive/
- **ZIP Releases:** https://github.com/vibegod69420/RobloxWebClientArchive/releases

---

## What Files Make Up a Roblox WebClient Build?

Analysis of `archivedurls.txt`, `WasmPlayer.js`, and live `setup.rbxcdn.com/webclient/{version}-RobloxWebClient/` deployments shows that every build consists of two layers:

### 1. Core Runtime Files (CDN Root)

Loaded directly by `WasmLoader.js` and `WasmPlayer.js` (`fileLocations`):

| File | Description |
| --- | --- |
| `WebClient.wasm` | Compiled C++ Roblox engine WebAssembly binary (~100 MB raw; CDN also mirrors `.wasm.br` and `.wasm.gz` precompressed variants) |
| `WebClient.js` | Emscripten JavaScript glue / pthread worker runtime |
| `WasmPlayer.js` | Browser bootstrapper, WebGL/WebGPU setup, VFS loader, and UI bridge |
| `audio-processor-fast.js` | Web Audio `AudioWorkletProcessor` script |
| `WebClient.fsindex.txt` | Prefix-encoded VFS index (`rbxfsindex 1` TSV), introduced in `0.748` (`version-1ef59424f70d4932`) |
| `WebClient.metadata.json` | JSON array VFS manifest used in earlier builds (`0.745`–`0.747`) |
| `WebFlags.json` | Legacy static flag overrides (present in `version-f4a4dba57f874ad0`; later builds fetch flags from `clientsettingscdn.roblox.com/v2/settings/application/WebClientApp`) |

*(The archiver also inspects `WasmPlayer.js`'s `fileLocations` dynamically so newly introduced root runtime files in future updates are automatically discovered.)*

### 2. Virtual File System (VFS) Assets

Every entry listed in `WebClient.fsindex.txt` (or `WebClient.metadata.json`) is fetched from `https://setup.rbxcdn.com/webclient/{version}-RobloxWebClient{path}`:

- `/content/` — Fonts, configs, GUAC policies, core scripts & assets
- `/ExtraContent/` — LuaPackages, BuilderIcons, FoundationImages, `InExperience.rbxm`
- `/PlatformContent/` — Platform fonts (`NotoSansCJKjp-Regular.otf`), skybox textures, materials
- `/shaders/` — WebGL (`shaders_glsles3_web.pack`) and WebGPU (`shaders_webgpu.pack`, added in `0.749`)

---

## Archive Structure

Because full WebClient builds exceed GitHub's 100 MB Git object limit (~100–130 MB zipped), binaries and full bundles are published as **GitHub Release assets** (up to 2 GB/file, direct HTTPS downloads), while lightweight inspectable files live in Git:

- **GitHub Releases (`version-<hash>`):**
  - `RobloxWebClient-<version>-<hash>-full.zip` — Complete build (`WebClient.wasm`, JS runtime, manifest, all VFS assets in exact CDN directory layout, plus `archive-metadata/`).
  - `RobloxWebClient-<version>-<hash>-core.zip` — Lightweight reverse-engineering bundle (WASM + JS runtime + AudioWorklet + manifest + flags + metadata, without the VFS asset tree).
  - `SHA256SUMS.txt` & `download-report.json`.
- **Git Repository (`archive/version-<hash>/`):**
  - `version.json`, `download-report.json`, `manifest-diff.json`
  - `WasmPlayer.js`, `WebClient.js`, `audio-processor-fast.js`, `WebFlags.json`, `client-version.json`
  - `WebClient.fsindex.txt` or `WebClient.metadata.json`
- **GitHub Pages (`docs/`):**
  - Static web viewer powered by `docs/data/versions.json` and `archive/` with 1-click ZIP downloads, SHA-256 verification, in-browser VFS manifest explorer, and version-to-version diffs.

### Note on `version-f4a4dba57f874ad0` (`0.745.0.7451142`)

Roblox removed the earliest WebClient build (`version-f4a4dba57f874ad0`, deployed 2026-10-28) from `setup.rbxcdn.com` shortly after upload — its manifest contained 30,566 files including `ExtraContent` packages and `content/hidden/rcc/` modules that were stripped in the next build (`version-75f1039cb4964863`). This repository automatically recovered all available HTTP 200 captures from the Internet Archive Wayback Machine (`WebClient.wasm`, full 30,566-entry `WebClient.metadata.json`, `WebFlags.json`, and `content/hidden/rcc/modules/BotInfo.lua`).

---

## Automation

- **`.github/workflows/archive-check.yml`** runs hourly (`17 * * * *`) and via manual `workflow_dispatch`:
  1. Queries `https://clientsettings.roblox.com/v2/client-version/WebClientApp`.
  2. When a new `version-*` hash appears, downloads all core runtime files and VFS assets (verifying every file size against the manifest and validating WASM magic bytes).
  3. Builds both `-full.zip` and `-core.zip`, generates `SHA256SUMS.txt` and `manifest-diff.json`, and publishes a GitHub Release.
  4. Commits updated metadata and `docs/data/versions.json` to `main` and immediately redeploys GitHub Pages.
- **`.github/workflows/deploy-pages.yml`** stages `docs/` together with `archive/` and deploys the live site to GitHub Pages.

---

## Local Usage

```bash
pip install -r scripts/requirements.txt

# Check current live Roblox WebClientApp version
python scripts/archiver.py check

# Archive current live version (or specify --version-hash)
python scripts/archiver.py archive --live --output-dir dist

# Archive a removed version using automatic Wayback Machine fallback
python scripts/archiver.py archive --version-hash version-f4a4dba57f874ad0 --source wayback

# Backfill all known historical versions
python scripts/backfill.py

# Rebuild manifest diffs and docs/data/versions.json
python scripts/catalog.py
```
