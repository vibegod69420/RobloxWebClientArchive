#!/usr/bin/env python3
"""
Builds manifest-diff.json for every archived version and generates
docs/data/versions.json for the GitHub Pages archive viewer.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path
from typing import Any

from archiver import parse_fsindex, parse_metadata_json


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_manifest_map(version_dir: Path, meta: dict[str, Any]) -> dict[str, int]:
    mfile = meta.get("manifestFile")
    mfmt = meta.get("manifestFormat")
    if not mfile:
        return {}
    path = version_dir / mfile
    if not path.is_file():
        return {}
    raw = path.read_bytes()
    if mfmt == "fsindex" or mfile.endswith(".txt"):
        entries = parse_fsindex(raw)
    else:
        entries = parse_metadata_json(raw)
    return {e["path"]: int(e["size"]) for e in entries}


def compute_diff(
    prev_meta: dict[str, Any],
    prev_map: dict[str, int],
    curr_meta: dict[str, Any],
    curr_map: dict[str, int],
) -> dict[str, Any]:
    prev_keys = set(prev_map.keys())
    curr_keys = set(curr_map.keys())

    added_paths = sorted(curr_keys - prev_keys)
    removed_paths = sorted(prev_keys - curr_keys)
    common_paths = sorted(prev_keys & curr_keys)

    changed: list[dict[str, Any]] = []
    unchanged_count = 0
    for p in common_paths:
        old_sz = prev_map[p]
        new_sz = curr_map[p]
        if old_sz != new_sz:
            changed.append({"path": p, "oldSize": old_sz, "newSize": new_sz, "delta": new_sz - old_sz})
        else:
            unchanged_count += 1

    added = [{"path": p, "size": curr_map[p]} for p in added_paths]
    removed = [{"path": p, "size": prev_map[p]} for p in removed_paths]

    # Core file diffs
    prev_core = prev_meta.get("coreFiles", {})
    curr_core = curr_meta.get("coreFiles", {})
    core_diff: list[dict[str, Any]] = []
    for name in sorted(set(prev_core.keys()) | set(curr_core.keys())):
        p_info = prev_core.get(name)
        c_info = curr_core.get(name)
        if p_info and not c_info:
            core_diff.append({"file": name, "change": "removed", "oldSize": p_info["size"], "newSize": 0})
        elif c_info and not p_info:
            core_diff.append({"file": name, "change": "added", "oldSize": 0, "newSize": c_info["size"]})
        elif p_info and c_info:
            if p_info.get("sha256") != c_info.get("sha256") or p_info["size"] != c_info["size"]:
                core_diff.append(
                    {
                        "file": name,
                        "change": "modified",
                        "oldSize": p_info["size"],
                        "newSize": c_info["size"],
                        "delta": c_info["size"] - p_info["size"],
                    }
                )

    total_before = sum(prev_map.values())
    total_after = sum(curr_map.values())

    # Cap massive lists in JSON so browser stays snappy (e.g. f4a4->75f removed 27k files)
    MAX_LIST = 2000
    return {
        "versionHash": curr_meta["versionHash"],
        "robloxVersion": curr_meta["robloxVersion"],
        "previousVersionHash": prev_meta["versionHash"],
        "previousRobloxVersion": prev_meta["robloxVersion"],
        "summary": {
            "addedCount": len(added),
            "removedCount": len(removed),
            "changedCount": len(changed),
            "unchangedCount": unchanged_count,
            "totalSizeBefore": total_before,
            "totalSizeAfter": total_after,
            "sizeDelta": total_after - total_before,
            "wasmDelta": curr_meta.get("sizes", {}).get("wasmBytes", 0)
            - prev_meta.get("sizes", {}).get("wasmBytes", 0),
        },
        "coreDiff": core_diff,
        "added": added[:MAX_LIST],
        "addedTruncated": max(0, len(added) - MAX_LIST),
        "removed": removed[:MAX_LIST],
        "removedTruncated": max(0, len(removed) - MAX_LIST),
        "changed": changed[:MAX_LIST],
        "changedTruncated": max(0, len(changed) - MAX_LIST),
    }


def rebuild_catalog(repo_root: Path, repo_slug: str) -> dict[str, Any]:
    archive_root = repo_root / "archive"
    archive_root.mkdir(parents=True, exist_ok=True)

    loaded: list[tuple[Path, dict[str, Any]]] = []
    for vdir in sorted(archive_root.glob("version-*")):
        meta_path = vdir / "version.json"
        if not meta_path.is_file():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        # Normalize repo slug URLs if updated
        tag = meta.get("releaseTag") or meta["versionHash"]
        meta["releasePageUrl"] = f"https://github.com/{repo_slug}/releases/tag/{tag}"
        for kind in ("full", "core"):
            dl = meta.get("downloads", {}).get(kind)
            if dl and dl.get("filename"):
                dl["url"] = f"https://github.com/{repo_slug}/releases/download/{tag}/{dl['filename']}"
        loaded.append((vdir, meta))

    # Sort oldest -> newest by releaseDate, then versionHash
    loaded.sort(key=lambda pair: (pair[1].get("releaseDate") or "", pair[1]["versionHash"]))

    prev_meta: dict[str, Any] | None = None
    prev_map: dict[str, int] | None = None

    for vdir, meta in loaded:
        curr_map = load_manifest_map(vdir, meta)
        if prev_meta is not None and prev_map is not None:
            diff = compute_diff(prev_meta, prev_map, meta, curr_map)
            (vdir / "manifest-diff.json").write_text(json.dumps(diff, indent=2) + "\n", encoding="utf-8")
            meta["diffSummary"] = {
                "previousVersionHash": prev_meta["versionHash"],
                "previousRobloxVersion": prev_meta["robloxVersion"],
                **diff["summary"],
            }
        else:
            meta["diffSummary"] = None
            diff_file = vdir / "manifest-diff.json"
            if diff_file.exists():
                diff_file.unlink()

        (vdir / "version.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
        prev_meta = meta
        prev_map = curr_map

    # Build master docs/data/versions.json sorted newest -> oldest
    newest_first = [meta for _vdir, meta in reversed(loaded)]
    total_full_zip_bytes = sum(m.get("downloads", {}).get("full", {}).get("size", 0) for m in newest_first)
    total_core_zip_bytes = sum(m.get("downloads", {}).get("core", {}).get("size", 0) for m in newest_first)
    complete_count = sum(1 for m in newest_first if m.get("status") == "complete")
    wayback_count = sum(1 for m in newest_first if m.get("source") == "wayback")

    catalog = {
        "schemaVersion": 1,
        "generatedAt": utc_now_iso(),
        "repository": repo_slug,
        "repositoryUrl": f"https://github.com/{repo_slug}",
        "clientSettingsEndpoint": "https://clientsettings.roblox.com/v2/client-version/WebClientApp",
        "stats": {
            "totalVersions": len(newest_first),
            "completeVersions": complete_count,
            "waybackVersions": wayback_count,
            "totalFullZipBytes": total_full_zip_bytes,
            "totalCoreZipBytes": total_core_zip_bytes,
            "latestRobloxVersion": newest_first[0]["robloxVersion"] if newest_first else None,
            "latestVersionHash": newest_first[0]["versionHash"] if newest_first else None,
            "latestReleaseDate": newest_first[0]["releaseDate"] if newest_first else None,
        },
        "versions": newest_first,
    }

    out_path = repo_root / "docs" / "data" / "versions.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    print(f"[catalog] Wrote {out_path} ({len(newest_first)} version(s))")
    return catalog


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild manifest diffs and docs/data/versions.json")
    parser.add_argument("--repo-root", default=".", help="Path to repository root")
    parser.add_argument("--repo", default="vibegod69420/RobloxWebClientArchive", help="GitHub owner/repo slug")
    args = parser.parse_args()
    rebuild_catalog(Path(args.repo_root).resolve(), args.repo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
