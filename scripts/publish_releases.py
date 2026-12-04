#!/usr/bin/env python3
"""
Publish or update GitHub Releases for all locally built ZIP archives in dist/.
Uses GitHub CLI (`gh`).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from release_notes import build_release_notes


def run(cmd: list[str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, text=True, capture_output=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Upload dist/ ZIP archives to GitHub Releases")
    parser.add_argument("--repo-root", default=".", help="Repository root")
    parser.add_argument("--repo", default="vibegod69420/RobloxWebClientArchive", help="GitHub owner/repo")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    archive_root = repo_root / "archive"
    dist_root = repo_root / "dist"

    versions = []
    for meta_path in sorted(archive_root.glob("version-*/version.json")):
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        versions.append(meta)

    # Publish oldest -> newest so GitHub Releases displays newest at the top!
    versions.sort(key=lambda m: (m.get("releaseDate") or "", m["versionHash"]))

    for meta in versions:
        vhash = meta["versionHash"]
        rver = meta["robloxVersion"]
        tag = meta.get("releaseTag") or vhash
        vdist = dist_root / vhash
        full_zip = vdist / meta["downloads"]["full"]["filename"]
        core_zip = vdist / meta["downloads"]["core"]["filename"]
        checksums = vdist / "SHA256SUMS.txt"
        report = vdist / "download-report.json"

        assets = [str(p) for p in (full_zip, core_zip, checksums, report) if p.is_file()]
        if not full_zip.is_file() or not core_zip.is_file():
            print(f"[skip] Missing ZIPs for {vhash} in {vdist}", flush=True)
            continue

        title = f"WebClientApp {rver} ({vhash})"
        notes = build_release_notes(meta)

        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tf:
            tf.write(notes)
            notes_path = Path(tf.name)

        try:
            view = run(["gh", "release", "view", tag, "--repo", args.repo], check=False)
            if view.returncode == 0:
                print(f"[update] Updating release {tag} ({rver}) ...", flush=True)
                run(["gh", "release", "edit", tag, "--repo", args.repo, "--title", title, "--notes-file", str(notes_path)])
                run(["gh", "release", "upload", tag, "--repo", args.repo, "--clobber", *assets])
            else:
                print(f"[create] Creating release {tag} ({rver}) with {len(assets)} assets ...", flush=True)
                run(
                    [
                        "gh",
                        "release",
                        "create",
                        tag,
                        *assets,
                        "--repo",
                        args.repo,
                        "--title",
                        title,
                        "--notes-file",
                        str(notes_path),
                    ]
                )
            print(f"[ok] Published {tag}", flush=True)
        finally:
            notes_path.unlink(missing_ok=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
