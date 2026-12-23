# Phosphite Browser

Phosphite is an ultra-lite, cross-platform, open-source Chromium fork. It is built
as a **patch-overlay repository** on top of `ungoogled-chromium`. This repository
contains only build scripts, `.gn` configs, `.patch` files, branding assets, and
GitHub Actions workflows. It does **not** contain the Chromium source tree.

## Architecture

- Base upstream: `ungoogled-chromium` (Windows, macOS, Linux portable builds).
- Local folder stays small (< 10 MB): only patches, configs, scripts, branding, CI.
- License: BSD-3-Clause / MPL-2.0 compatible open-source.

## Performance and "super-lite" goals

- Telemetry, Google Account sync, Safe Browsing pings, crashpad, metrics, and
  background updaters are removed via ungoogled-chromium patches.
- Background tabs are frozen and discarded after 30 seconds (High Efficiency Mode).
- Renderer process cap defaults to 4 (`--renderer-process-limit=4`).
- Background networking, DNS prefetch, and speculative preconnect are disabled.
- Official build with thin-LTO and GPU rasterization for fast scrolling/video.

## Custom flags

Phosphite exposes these command-line switches and `chrome://flags` toggles:

- `--renderer-process-limit=N` (default 4)
- `--disable-background-networking`
- `--enable-features=HighEfficiencyModeAvailable,BatterySaverModeAvailable`
- `chrome://flags/#omnibox-ui`
- Tab Sleep Timer, Process Cap, Aggressive Ad/Tracker Request Blocking

## Customizing build/args.gn

Edit `build/args.gn` to change compile-time options. Common edits:

- `is_official_build = true` (keep for speed)
- `enable_widevine = true` (keep for DRM video)
- `symbol_level = 0` (keep for small binary size)
- Add `pgo_data_path` to enable PGO.

## Cloud build via GitHub Actions

1. Push to `main` or run the workflow manually (`workflow_dispatch`).
2. The workflow frees disk space, restores the sccache cache, applies patches,
   configures GN, builds, and uploads portable packages to GitHub Releases.
3. Download the artifact for your OS from the release page.

## Local build

```bash
python scripts/apply_phosphite.py --target linux
cd build-work/chromium-src
gn gen out/Release --args="$(cat ../../args.gn)"
ninja -C out/Release chrome
```

## Branding

See `branding/README.md` for icon and theme requirements. Executable names:
`phosphite.exe` (Windows), `Phosphite.app` (macOS), `phosphite` (Linux).