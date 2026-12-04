#!/usr/bin/env python3
"""Generate clean Markdown release notes for a given archived WebClientApp version."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def fmt_bytes(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    val = float(n)
    for unit in ("KB", "MB", "GB"):
        val /= 1024.0
        if val < 1024.0 or unit == "GB":
            return f"{val:.2f} {unit}"
    return f"{n} B"


def build_release_notes(meta: dict) -> str:
    vhash = meta["versionHash"]
    rver = meta["robloxVersion"]
    status = meta["status"]
    source = meta["source"]
    full_dl = meta["downloads"]["full"]
    core_dl = meta["downloads"]["core"]
    wasm_info = meta.get("coreFiles", {}).get("WebClient.wasm")
    counts = meta["counts"]
    sizes = meta["sizes"]

    status_badge = "Complete (setup.rbxcdn.com)" if status == "complete" else f"Partial ({source})"
    lines = [
        f"## Roblox WebClientApp `{rver}` (`{vhash}`)",
        "",
        f"- **Archive Status:** {status_badge}",
        f"- **Release Date (UTC):** `{meta.get('releaseDate', 'unknown')}`",
        f"- **Archived At (UTC):** `{meta.get('archivedAt', 'unknown')}`",
        f"- **Manifest:** `{meta.get('manifestFile') or 'none'}` (`{meta.get('manifestFormat') or 'none'}`)",
        f"- **WebClient.wasm:** {fmt_bytes(sizes.get('wasmBytes', 0))}"
        + (f" (`sha256:{wasm_info['sha256'][:16]}...`)" if wasm_info else ""),
        f"- **VFS Assets:** {counts['vfsDownloadedFiles']:,} / {counts['vfsDeclaredFiles']:,} files ({fmt_bytes(sizes.get('vfsDeclaredBytes', 0))} declared)",
        "",
    ]

    if meta.get("notes"):
        lines += [f"> **Note:** {meta['notes']}", ""]

    lines += [
        "### Downloads",
        "",
        "| Bundle | Contents | Size | SHA-256 |",
        "| --- | --- | ---: | --- |",
        f"| `{full_dl['filename']}` | Full build: WASM, JS runtime, manifest, all archived VFS assets & metadata ({full_dl['fileCount']:,} files) | {fmt_bytes(full_dl['size'])} | `{full_dl['sha256']}` |",
        f"| `{core_dl['filename']}` | Core only: WASM, JS runtime, AudioWorklet, manifest & metadata ({core_dl['fileCount']:,} files) | {fmt_bytes(core_dl['size'])} | `{core_dl['sha256']}` |",
        "",
    ]

    diff = meta.get("diffSummary")
    if diff:
        wasm_delta = diff.get("wasmDelta", 0)
        sign = "+" if wasm_delta > 0 else ""
        lines += [
            f"### Diff vs `{diff['previousRobloxVersion']}` (`{diff['previousVersionHash']}`)",
            "",
            f"- **VFS Assets:** `+{diff['addedCount']:,}` added / `-{diff['removedCount']:,}` removed / `~{diff['changedCount']:,}` size-changed",
            f"- **WASM Size Delta:** `{sign}{fmt_bytes(abs(wasm_delta)) if wasm_delta >= 0 else '-' + fmt_bytes(abs(wasm_delta))}`",
            "",
        ]

    return "\n".join(lines).strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Markdown release notes from version.json")
    parser.add_argument("version_json", help="Path to archive/<version>/version.json")
    parser.add_argument("--output", help="Optional path to write markdown file")
    args = parser.parse_args()

    meta = json.loads(Path(args.version_json).read_text(encoding="utf-8"))
    notes = build_release_notes(meta)
    if args.output:
        Path(args.output).write_text(notes, encoding="utf-8")
    else:
        print(notes, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
