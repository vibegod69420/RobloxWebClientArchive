#!/usr/bin/env python3
"""
Backfill all known historical Roblox WebClientApp builds (from CDN or Wayback Machine)
and rebuild the catalog + manifest diffs.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from archiver import archive_version, fetch_live_client_version, make_session, normalize_version_hash
from catalog import rebuild_catalog

KNOWN_VERSIONS = [
    ("version-f4a4dba57f874ad0", "0.745.0.7451142", "wayback"),
    ("version-75f1039cb4964863", "0.745.0.7451145", "auto"),
    ("version-db62701aba0b4bcd", "0.746.0.7461265", "auto"),
    ("version-f807b21caba84809", "0.747.0.7471481", "auto"),
    ("version-1ef59424f70d4932", "0.748.0.7481526", "auto"),
    ("version-aef21dbbee1e453e", "0.749.0.7491426", "auto"),
]


def main() -> int:
    parser = argparse.ArgumentParser(description="Backfill known historical WebClientApp builds")
    parser.add_argument("--repo-root", default=".", help="Path to repository root")
    parser.add_argument("--repo", default="vibegod69420/RobloxWebClientArchive", help="GitHub owner/repo slug")
    parser.add_argument("--output-dir", default="dist", help="Directory for generated ZIP files")
    parser.add_argument("--workers", type=int, default=24, help="Parallel VFS download workers")
    parser.add_argument("--force", action="store_true", help="Re-archive versions even if already present")
    args = parser.parse_args()

    repo_root = Path(args.repo_root).resolve()
    out_dir = Path(args.output_dir).resolve()

    session = make_session(pool_size=4)
    live_payload = None
    live_hash = None
    try:
        live_payload = fetch_live_client_version(session)
        live_hash = normalize_version_hash(live_payload["clientVersionUpload"])
        print(f"[info] Current live version: {live_hash} ({live_payload.get('version')})", flush=True)
    except Exception as exc:
        print(f"[warn] Could not query live client version: {exc}", flush=True)

    targets = list(KNOWN_VERSIONS)
    if live_hash and all(v != live_hash for v, _, _ in targets):
        targets.append((live_hash, str(live_payload.get("version") or "unknown"), "auto"))

    for vhash, rver, src in targets:
        meta_file = repo_root / "archive" / vhash / "version.json"
        if meta_file.is_file() and not args.force:
            print(f"[skip] {vhash} already exists (use --force to re-archive)", flush=True)
            continue
        is_live = (vhash == live_hash)
        archive_version(
            repo_root=repo_root,
            version_hash=vhash,
            roblox_version=rver,
            source_mode=src,
            output_dir=out_dir,
            repo_slug=args.repo,
            workers=args.workers,
            include_live_settings=is_live,
            client_version_payload=live_payload if is_live else None,
        )

    rebuild_catalog(repo_root, args.repo)
    print("\n[backfill] All versions archived and catalog rebuilt.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
