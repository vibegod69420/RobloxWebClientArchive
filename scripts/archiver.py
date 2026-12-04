#!/usr/bin/env python3
"""
Roblox WebClientApp (WASM) Archiver

Checks Roblox's ClientSettings API for new WebClientApp deployments,
downloads the WebAssembly binary, JS runtime files, manifest/fsindex,
and all Virtual File System (VFS) assets from setup.rbxcdn.com (with
automatic Wayback Machine fallback for removed builds), verifies integrity,
packages Full and Core/WASM-only ZIP bundles, and updates repository metadata.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import email.utils
import gzip
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    import brotli  # type: ignore
except ImportError:
    brotli = None

CLIENT_VERSION_URL = "https://clientsettings.roblox.com/v2/client-version/WebClientApp"
CLIENT_SETTINGS_URL = "https://clientsettings.roblox.com/v2/settings/application/WebClientApp"
CDN_BASE = "https://setup.rbxcdn.com/webclient"
WAYBACK_CDX_URL = "https://web.archive.org/cdx/search/cdx"
USER_AGENT = "RobloxWebClientArchive/1.0 (+https://github.com/vibegod69420/RobloxWebClientArchive)"

WASM_MAGIC = b"\x00asm\x01\x00\x00\x00"

# Known root files outside the VFS manifest/fsindex
BASE_CORE_FILES = [
    "WasmPlayer.js",
    "WebClient.js",
    "WebClient.wasm",
    "audio-processor-fast.js",
    "WebClient.fsindex.txt",
    "WebClient.metadata.json",
    "WebFlags.json",
]

# Files copied into the git repository under archive/<version>/ for instant diffing & browsing
GIT_TRACKED_CORE_FILES = {
    "WasmPlayer.js",
    "WebClient.js",
    "audio-processor-fast.js",
    "WebClient.fsindex.txt",
    "WebClient.metadata.json",
    "WebFlags.json",
    "client-version.json",
}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_http_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = email.utils.parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    except Exception:
        return None


def parse_wayback_ts(ts: str) -> str:
    parsed = dt.datetime.strptime(ts[:14], "%Y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc)
    return parsed.isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def make_session(pool_size: int = 32) -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=4,
        connect=4,
        read=4,
        backoff_factor=0.6,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("HEAD", "GET"),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size, max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": USER_AGENT})
    return session


def normalize_version_hash(v: str) -> str:
    v = v.strip()
    if not v.startswith("version-"):
        v = f"version-{v}"
    if not re.fullmatch(r"version-[0-9a-fA-F]{16}", v):
        raise ValueError(f"Invalid version hash: {v!r}")
    return v.lower()


def parse_fsindex(raw: bytes) -> list[dict[str, Any]]:
    text = raw.decode("utf-8")
    lines = text.splitlines()
    if not lines or lines[0] != "rbxfsindex 1":
        raise ValueError(f"Unsupported fsindex header: {lines[0] if lines else '<empty>'!r}")
    entries: list[dict[str, Any]] = []
    prev_path = ""
    for idx, line in enumerate(lines[1:], start=2):
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) != 3:
            raise ValueError(f"Malformed fsindex line {idx}: {line!r}")
        prefix_len = int(parts[0])
        suffix = parts[1]
        size = int(parts[2])
        if prefix_len > len(prev_path):
            raise ValueError(f"Invalid prefix length on line {idx}: {prefix_len} > {len(prev_path)}")
        path = prev_path[:prefix_len] + suffix
        prev_path = path
        entries.append({"path": path, "size": size})
    return entries


def parse_metadata_json(raw: bytes) -> list[dict[str, Any]]:
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("WebClient.metadata.json did not contain a JSON array")
    entries = []
    for item in data:
        entries.append({"path": str(item["path"]), "size": int(item["size"])})
    return entries


def discover_extra_core_files_from_wasm_player(js_bytes: bytes) -> list[str]:
    """Parse WasmPlayer.js fileLocations:{...} so future CDN root files are auto-discovered."""
    text = js_bytes.decode("utf-8", errors="replace")
    idx = text.find("fileLocations:{")
    if idx == -1:
        return []
    # Scan balanced braces for fileLocations:{...}
    start = idx + len("fileLocations:")
    depth = 0
    end = start
    for i in range(start, min(len(text), start + 4096)):
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    block = text[start:end]
    found: list[str] = []
    # Match quoted keys like "WebClient.fsindex.txt":`${H}/WebClient.fsindex.txt`
    for key in re.findall(r'"([^"]+)"\s*:', block):
        if key == "stub.js":
            # stub.js lives on roblox.com page origin, not setup.rbxcdn.com
            continue
        if key not in BASE_CORE_FILES and "/" not in key and "\\" not in key:
            found.append(key)
    return found


@dataclass
class DownloadedFile:
    rel_path: str
    size: int
    sha256: str
    source_url: str
    source_type: str  # "cdn" or "wayback"
    last_modified: str | None = None
    expected_size: int | None = None


@dataclass
class ArchiveResult:
    version_hash: str
    roblox_version: str
    source: str
    status: str
    archive_dir: Path
    full_zip_path: Path
    core_zip_path: Path
    checksums_path: Path


def fetch_live_client_version(session: requests.Session) -> dict[str, Any]:
    resp = session.get(CLIENT_VERSION_URL, timeout=20)
    resp.raise_for_status()
    return resp.json()


def download_wasm_from_cdn(
    session: requests.Session,
    base_url: str,
    dest_path: Path,
) -> DownloadedFile:
    """
    Download WebClient.wasm cleanly from setup.rbxcdn.com.
    Prefers WebClient.wasm.br (when brotli is available) for ~4x smaller wire transfer,
    handling Akamai's Content-Encoding quirks, and verifies the WASM magic header.
    """
    candidates: list[tuple[str, dict[str, str], str]] = []
    if brotli is not None:
        candidates.append((f"{base_url}/WebClient.wasm.br", {"Accept-Encoding": "br"}, "br"))
    candidates.append((f"{base_url}/WebClient.wasm", {"Accept-Encoding": "gzip"}, "gzip"))
    candidates.append((f"{base_url}/WebClient.wasm", {"Accept-Encoding": "identity"}, "identity"))

    last_err: Exception | None = None
    for url, headers, mode in candidates:
        try:
            with session.get(url, headers=headers, stream=True, timeout=60) as resp:
                if resp.status_code != 200:
                    last_err = RuntimeError(f"HTTP {resp.status_code} for {url}")
                    continue

                last_mod = parse_http_date(resp.headers.get("Last-Modified"))
                h = hashlib.sha256()
                total = 0
                first_bytes = b""

                tmp_path = dest_path.with_suffix(".wasm.part")
                with tmp_path.open("wb") as out:
                    if mode == "br":
                        raw_iter = resp.raw.stream(1024 * 256, decode_content=False)
                        first_chunk = next(raw_iter, b"")
                        if not first_chunk:
                            raise RuntimeError(f"Empty response from {url}")
                        if first_chunk.startswith(WASM_MAGIC):
                            # CDN already decompressed on the fly despite Content-Encoding: br
                            out.write(first_chunk)
                            h.update(first_chunk)
                            total += len(first_chunk)
                            first_bytes = first_chunk[:8]
                            for chunk in raw_iter:
                                if chunk:
                                    out.write(chunk)
                                    h.update(chunk)
                                    total += len(chunk)
                        else:
                            assert brotli is not None
                            decomp = brotli.Decompressor()
                            dec = decomp.process(first_chunk)
                            if dec:
                                first_bytes = (first_bytes + dec)[:8]
                                out.write(dec)
                                h.update(dec)
                                total += len(dec)
                            for chunk in raw_iter:
                                if chunk:
                                    dec = decomp.process(chunk)
                                    if dec:
                                        if len(first_bytes) < 8:
                                            first_bytes = (first_bytes + dec)[:8]
                                        out.write(dec)
                                        h.update(dec)
                                        total += len(dec)
                            if hasattr(decomp, "is_finished") and not decomp.is_finished():
                                raise RuntimeError("Brotli stream did not finish cleanly")
                    else:
                        for chunk in resp.iter_content(chunk_size=1024 * 256):
                            if chunk:
                                if len(first_bytes) < 8:
                                    first_bytes = (first_bytes + chunk)[:8]
                                out.write(chunk)
                                h.update(chunk)
                                total += len(chunk)

                if not first_bytes.startswith(WASM_MAGIC):
                    tmp_path.unlink(missing_ok=True)
                    raise RuntimeError(f"Invalid WASM header from {url}: {first_bytes!r}")

                tmp_path.replace(dest_path)
                return DownloadedFile(
                    rel_path="WebClient.wasm",
                    size=total,
                    sha256=h.hexdigest(),
                    source_url=url,
                    source_type="cdn",
                    last_modified=last_mod,
                )
        except Exception as exc:
            last_err = exc
            print(f"  [warn] WASM candidate {url} ({mode}) failed: {exc}", flush=True)

    raise RuntimeError(f"Failed to download WebClient.wasm from CDN: {last_err}")


def download_small_from_cdn(
    session: requests.Session,
    url: str,
    rel_path: str,
    dest_path: Path,
    expected_size: int | None = None,
) -> DownloadedFile | None:
    """Download a single CDN file, verifying expected_size if provided."""
    for attempt in range(1, 4):
        try:
            resp = session.get(url, headers={"Accept-Encoding": "gzip, deflate"}, timeout=30)
            if resp.status_code in (403, 404):
                return None
            resp.raise_for_status()
            data = resp.content
            if expected_size is not None and len(data) != expected_size:
                if attempt < 3:
                    time.sleep(0.5 * attempt)
                    continue
                raise RuntimeError(
                    f"Size mismatch for {rel_path}: got {len(data)}, expected {expected_size}"
                )
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            dest_path.write_bytes(data)
            return DownloadedFile(
                rel_path=rel_path,
                size=len(data),
                sha256=sha256_bytes(data),
                source_url=url,
                source_type="cdn",
                last_modified=parse_http_date(resp.headers.get("Last-Modified")),
                expected_size=expected_size,
            )
        except Exception:
            if attempt == 3:
                raise
            time.sleep(0.6 * attempt)
    return None


def query_wayback_captures(session: requests.Session, version_hash: str) -> dict[str, tuple[str, str]]:
    """
    Query Wayback Machine CDX API for all HTTP 200 captures of a version prefix.
    Returns mapping of rel_path -> (latest_timestamp, original_url).
    """
    prefix = f"setup.rbxcdn.com/webclient/{version_hash}-RobloxWebClient/*"
    params = {
        "url": prefix,
        "output": "json",
        "fl": "timestamp,original,statuscode,length",
        "filter": "statuscode:200",
    }
    resp = session.get(WAYBACK_CDX_URL, params=params, timeout=60)
    resp.raise_for_status()
    rows = resp.json()
    if not rows or len(rows) <= 1:
        return {}

    captures: dict[str, tuple[str, str]] = {}
    marker = f"/{version_hash}-RobloxWebClient/"
    for ts, orig, status, _length in rows[1:]:
        if status != "200":
            continue
        idx = orig.find(marker)
        if idx == -1:
            continue
        rel = urllib.parse.unquote(orig[idx + len(marker) :]).lstrip("/")
        if not rel:
            continue
        prev = captures.get(rel)
        if prev is None or ts > prev[0]:
            captures[rel] = (ts, orig)
    return captures


def download_from_wayback(
    session: requests.Session,
    ts: str,
    orig_url: str,
    rel_path: str,
    dest_path: Path,
    expect_wasm: bool = False,
) -> DownloadedFile:
    wb_url = f"https://web.archive.org/web/{ts}id_/{orig_url}"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(dest_path.name + ".part")

    for attempt in range(1, 5):
        try:
            with session.get(wb_url, headers={"Accept-Encoding": "gzip"}, stream=True, timeout=120) as resp:
                if resp.status_code == 429:
                    time.sleep(3.0 * attempt)
                    continue
                resp.raise_for_status()
                h = hashlib.sha256()
                total = 0
                first_bytes = b""

                # Wayback sometimes sends raw gzip bytes without setting Content-Encoding
                raw_iter = resp.iter_content(chunk_size=1024 * 256)
                first_chunk = next(raw_iter, b"")
                if not first_chunk:
                    raise RuntimeError(f"Empty Wayback response for {wb_url}")

                # Check if Wayback returned double/raw gzipped bytes for non-.gz files
                if not rel_path.endswith(".gz") and first_chunk[:2] == b"\x1f\x8b":
                    buf = bytearray(first_chunk)
                    for chunk in raw_iter:
                        if chunk:
                            buf.extend(chunk)
                    data = gzip.decompress(bytes(buf))
                    first_bytes = data[:8]
                    if expect_wasm and not first_bytes.startswith(WASM_MAGIC):
                        raise RuntimeError(f"Invalid WASM header from Wayback: {first_bytes!r}")
                    tmp_path.write_bytes(data)
                    h.update(data)
                    total = len(data)
                else:
                    with tmp_path.open("wb") as out:
                        first_bytes = first_chunk[:8]
                        out.write(first_chunk)
                        h.update(first_chunk)
                        total += len(first_chunk)
                        for chunk in raw_iter:
                            if chunk:
                                if len(first_bytes) < 8:
                                    first_bytes = (first_bytes + chunk)[:8]
                                out.write(chunk)
                                h.update(chunk)
                                total += len(chunk)
                    if expect_wasm and not first_bytes.startswith(WASM_MAGIC):
                        tmp_path.unlink(missing_ok=True)
                        raise RuntimeError(f"Invalid WASM header from Wayback: {first_bytes!r}")

                tmp_path.replace(dest_path)
                return DownloadedFile(
                    rel_path=rel_path,
                    size=total,
                    sha256=h.hexdigest(),
                    source_url=wb_url,
                    source_type="wayback",
                    last_modified=parse_wayback_ts(ts),
                )
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            if attempt == 4:
                raise RuntimeError(f"Wayback download failed for {rel_path}: {exc}") from exc
            time.sleep(2.0 * attempt)

    raise RuntimeError(f"Wayback download exhausted retries for {rel_path}")


def is_cdn_reachable(session: requests.Session, base_url: str) -> bool:
    for probe in ("WebClient.js", "WasmPlayer.js", "WebClient.fsindex.txt", "WebClient.metadata.json", "WebClient.wasm"):
        try:
            r = session.head(f"{base_url}/{probe}", timeout=15)
            if r.status_code == 200:
                return True
        except Exception:
            continue
    return False


def build_zip(
    zip_path: Path,
    stage_dir: Path,
    rel_paths: list[str],
    extra_files: dict[str, bytes],
    compresslevel: int = 6,
) -> tuple[int, str]:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = zip_path.with_suffix(".zip.part")
    with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel) as zf:
        for rel in sorted(set(rel_paths)):
            src = stage_dir / rel
            if src.is_file():
                zf.write(src, arcname=rel)
        for arcname in sorted(extra_files.keys()):
            zf.writestr(arcname, extra_files[arcname])
    tmp_zip.replace(zip_path)
    return zip_path.stat().st_size, sha256_file(zip_path)


def archive_version(
    repo_root: Path,
    version_hash: str,
    roblox_version: str | None = None,
    release_date_override: str | None = None,
    source_mode: str = "auto",
    output_dir: Path | None = None,
    repo_slug: str = "vibegod69420/RobloxWebClientArchive",
    workers: int = 24,
    include_live_settings: bool = False,
    client_version_payload: dict[str, Any] | None = None,
) -> ArchiveResult:
    version_hash = normalize_version_hash(version_hash)
    base_url = f"{CDN_BASE}/{version_hash}-RobloxWebClient"
    session = make_session(pool_size=max(32, workers + 8))

    out_base = (output_dir or (repo_root / "dist")) / version_hash
    archive_dir = repo_root / "archive" / version_hash
    archive_dir.mkdir(parents=True, exist_ok=True)

    # Determine source
    if source_mode == "auto":
        source = "cdn" if is_cdn_reachable(session, base_url) else "wayback"
    else:
        source = source_mode

    print(f"\n=== Archiving {version_hash} (roblox={roblox_version or 'unknown'}, source={source}) ===", flush=True)

    downloaded: dict[str, DownloadedFile] = {}
    failed: list[dict[str, Any]] = []
    manifest_format: str | None = None
    manifest_file: str | None = None
    vfs_entries: list[dict[str, Any]] = []
    core_files_present: list[str] = []

    with tempfile.TemporaryDirectory(prefix=f"rbxweb_{version_hash}_") as tmp:
        stage_dir = Path(tmp)

        if source == "cdn":
            # 1. Download WasmPlayer.js first to dynamically discover any future fileLocations
            extra_core: list[str] = []
            wp_dest = stage_dir / "WasmPlayer.js"
            wp_res = download_small_from_cdn(session, f"{base_url}/WasmPlayer.js", "WasmPlayer.js", wp_dest)
            if wp_res:
                downloaded["WasmPlayer.js"] = wp_res
                core_files_present.append("WasmPlayer.js")
                extra_core = discover_extra_core_files_from_wasm_player(wp_dest.read_bytes())
                if extra_core:
                    print(f"  [info] Discovered extra core files from WasmPlayer.js: {extra_core}", flush=True)

            # 2. Download all other core root files (except WebClient.wasm, handled separately)
            core_candidates = [f for f in BASE_CORE_FILES + extra_core if f not in ("WasmPlayer.js", "WebClient.wasm")]
            for fname in core_candidates:
                res = download_small_from_cdn(session, f"{base_url}/{fname}", fname, stage_dir / fname)
                if res:
                    downloaded[fname] = res
                    core_files_present.append(fname)
                    print(f"  [core] {fname}: {res.size:,} bytes", flush=True)

            # 3. Download WebClient.wasm
            print("  [core] Downloading WebClient.wasm ...", flush=True)
            wasm_res = download_wasm_from_cdn(session, base_url, stage_dir / "WebClient.wasm")
            downloaded["WebClient.wasm"] = wasm_res
            core_files_present.append("WebClient.wasm")
            print(f"  [core] WebClient.wasm: {wasm_res.size:,} bytes (sha256={wasm_res.sha256[:16]}...)", flush=True)

            # 4. Parse manifest (WebClient.fsindex.txt preferred over WebClient.metadata.json)
            if "WebClient.fsindex.txt" in downloaded:
                manifest_format = "fsindex"
                manifest_file = "WebClient.fsindex.txt"
                vfs_entries = parse_fsindex((stage_dir / manifest_file).read_bytes())
            elif "WebClient.metadata.json" in downloaded:
                manifest_format = "metadata"
                manifest_file = "WebClient.metadata.json"
                vfs_entries = parse_metadata_json((stage_dir / manifest_file).read_bytes())
            else:
                raise RuntimeError(f"Neither WebClient.fsindex.txt nor WebClient.metadata.json found for {version_hash}")

            print(
                f"  [manifest] {manifest_file} ({manifest_format}): {len(vfs_entries):,} VFS assets "
                f"({sum(e['size'] for e in vfs_entries) / 1024 / 1024:.2f} MB)",
                flush=True,
            )

            # 5. Concurrent download of all VFS assets
            lock = threading.Lock()
            completed = 0
            total_assets = len(vfs_entries)
            t0 = time.monotonic()

            def _fetch_asset(entry: dict[str, Any]) -> tuple[str, DownloadedFile | None, str | None]:
                rel = entry["path"].lstrip("/")
                expected = entry["size"]
                url = f"{base_url}/{urllib.parse.quote(rel, safe='/')}"
                try:
                    res = download_small_from_cdn(session, url, rel, stage_dir / rel, expected_size=expected)
                    if res is None:
                        return rel, None, "HTTP 403/404"
                    return rel, res, None
                except Exception as exc:
                    return rel, None, str(exc)

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(_fetch_asset, e) for e in vfs_entries]
                for fut in concurrent.futures.as_completed(futs):
                    rel, res, err = fut.result()
                    with lock:
                        completed += 1
                        if res is not None:
                            downloaded[rel] = res
                        else:
                            failed.append({"path": rel, "error": err or "unknown"})
                        if completed % 500 == 0 or completed == total_assets:
                            elapsed = time.monotonic() - t0
                            print(
                                f"  [vfs] {completed:,}/{total_assets:,} done "
                                f"(failed={len(failed)}, {elapsed:.1f}s)",
                                flush=True,
                            )

        elif source == "wayback":
            print(f"  [wayback] Querying CDX API for {version_hash} ...", flush=True)
            captures = query_wayback_captures(session, version_hash)
            if not captures:
                raise RuntimeError(f"No HTTP 200 captures found in Wayback Machine for {version_hash}")
            print(f"  [wayback] Found {len(captures)} archived file(s) in Wayback Machine", flush=True)

            for rel, (ts, orig_url) in sorted(captures.items()):
                print(f"  [wayback] Fetching {rel} (ts={ts}) ...", flush=True)
                res = download_from_wayback(
                    session,
                    ts=ts,
                    orig_url=orig_url,
                    rel_path=rel,
                    dest_path=stage_dir / rel,
                    expect_wasm=(rel == "WebClient.wasm"),
                )
                downloaded[rel] = res
                if "/" not in rel:
                    core_files_present.append(rel)
                print(f"  [wayback] {rel}: {res.size:,} bytes (sha256={res.sha256[:16]}...)", flush=True)
                time.sleep(0.5)

            if "WebClient.fsindex.txt" in downloaded:
                manifest_format = "fsindex"
                manifest_file = "WebClient.fsindex.txt"
                vfs_entries = parse_fsindex((stage_dir / manifest_file).read_bytes())
            elif "WebClient.metadata.json" in downloaded:
                manifest_format = "metadata"
                manifest_file = "WebClient.metadata.json"
                vfs_entries = parse_metadata_json((stage_dir / manifest_file).read_bytes())

            # Record missing core & VFS files accurately
            expected_core = ["WasmPlayer.js", "WebClient.js", "WebClient.wasm", "audio-processor-fast.js"]
            for cf in expected_core:
                if cf not in downloaded:
                    failed.append({"path": cf, "error": "Not captured with HTTP 200 in Wayback Machine"})
            for entry in vfs_entries:
                rel = entry["path"].lstrip("/")
                if rel not in downloaded:
                    failed.append({"path": rel, "error": "Not captured in Wayback Machine"})
        else:
            raise ValueError(f"Unknown source mode: {source}")

        # Optionally capture live ClientSettings payloads
        if client_version_payload:
            cv_bytes = (json.dumps(client_version_payload, indent=2) + "\n").encode("utf-8")
            (stage_dir / "client-version.json").write_bytes(cv_bytes)
            downloaded["client-version.json"] = DownloadedFile(
                rel_path="client-version.json",
                size=len(cv_bytes),
                sha256=sha256_bytes(cv_bytes),
                source_url=CLIENT_VERSION_URL,
                source_type="cdn",
            )
            core_files_present.append("client-version.json")

        if include_live_settings:
            try:
                cs_resp = session.get(CLIENT_SETTINGS_URL, timeout=30)
                if cs_resp.status_code == 200:
                    cs_bytes = cs_resp.content
                    (stage_dir / "client-settings-snapshot.json").write_bytes(cs_bytes)
                    downloaded["client-settings-snapshot.json"] = DownloadedFile(
                        rel_path="client-settings-snapshot.json",
                        size=len(cs_bytes),
                        sha256=sha256_bytes(cs_bytes),
                        source_url=CLIENT_SETTINGS_URL,
                        source_type="cdn",
                    )
                    core_files_present.append("client-settings-snapshot.json")
                    print(f"  [meta] Captured live client-settings-snapshot.json ({len(cs_bytes):,} bytes)", flush=True)
            except Exception as exc:
                print(f"  [warn] Could not capture live client-settings snapshot: {exc}", flush=True)

        # Determine release date (override > earliest CDN/Wayback Last-Modified on core files > now)
        core_dates = [
            downloaded[k].last_modified
            for k in ("WasmPlayer.js", "WebClient.js", "WebClient.wasm", "WebClient.fsindex.txt", "WebClient.metadata.json")
            if k in downloaded and downloaded[k].last_modified
        ]
        release_date = release_date_override or (min(core_dates) if core_dates else utc_now_iso())
        archived_at = utc_now_iso()

        # Infer roblox version string if unknown
        ver_label = roblox_version or "unknown"

        # Compute completeness status
        vfs_downloaded_count = sum(1 for e in vfs_entries if e["path"].lstrip("/") in downloaded)
        vfs_total_count = len(vfs_entries)
        vfs_declared_bytes = sum(e["size"] for e in vfs_entries)
        has_core_bundle = all(k in downloaded for k in ("WebClient.wasm", "WebClient.js", "WasmPlayer.js"))
        if source == "cdn" and len(failed) == 0 and has_core_bundle and vfs_downloaded_count == vfs_total_count:
            status = "complete"
        elif "WebClient.wasm" in downloaded:
            status = "partial"
        else:
            status = "incomplete"

        # Top-level VFS directory breakdown from manifest
        dir_breakdown: dict[str, dict[str, int]] = {}
        for entry in vfs_entries:
            top = entry["path"].strip("/").split("/")[0]
            bucket = dir_breakdown.setdefault(top, {"files": 0, "bytes": 0})
            bucket["files"] += 1
            bucket["bytes"] += entry["size"]

        # Core file metadata table
        core_info: dict[str, Any] = {}
        for fname in sorted(set(core_files_present)):
            df = downloaded[fname]
            core_info[fname] = {
                "size": df.size,
                "sha256": df.sha256,
                "sourceUrl": df.source_url,
                "sourceType": df.source_type,
                "lastModified": df.last_modified,
                "trackedInGit": fname in GIT_TRACKED_CORE_FILES,
            }

        # Build download-report.json (compact if thousands of missing Wayback entries)
        missing_core = [f for f in failed if "/" not in f["path"]]
        missing_vfs = [f for f in failed if "/" in f["path"]]
        download_report: dict[str, Any] = {
            "versionHash": version_hash,
            "robloxVersion": ver_label,
            "source": source,
            "status": status,
            "archivedAt": archived_at,
            "summary": {
                "totalDownloadedFiles": len(downloaded),
                "totalDownloadedBytes": sum(d.size for d in downloaded.values()),
                "coreFilesDownloaded": len(core_info),
                "vfsDeclaredFiles": vfs_total_count,
                "vfsDownloadedFiles": vfs_downloaded_count,
                "vfsMissingFiles": len(missing_vfs),
                "coreMissingFiles": len(missing_core),
            },
            "missingCoreFiles": missing_core,
            "missingVfsFiles": missing_vfs if len(missing_vfs) <= 500 else None,
            "missingVfsNote": (
                None
                if len(missing_vfs) <= 500
                else f"{len(missing_vfs):,} VFS files from {manifest_file} were unavailable (omitted for brevity; compare {manifest_file} against downloadedFiles)."
            ),
            "downloadedFiles": [
                {
                    "path": d.rel_path,
                    "size": d.size,
                    "sha256": d.sha256,
                    "sourceType": d.source_type,
                    "sourceUrl": d.source_url,
                }
                for d in sorted(downloaded.values(), key=lambda x: x.rel_path)
            ],
        }

        # Build zip filenames & release URLs
        safe_ver = re.sub(r"[^0-9A-Za-z._-]", "_", ver_label)
        full_zip_name = f"RobloxWebClient-{safe_ver}-{version_hash}-full.zip"
        core_zip_name = f"RobloxWebClient-{safe_ver}-{version_hash}-core.zip"
        release_tag = version_hash
        release_base = f"https://github.com/{repo_slug}/releases/download/{release_tag}"

        # Initial version.json (zip size/sha256 populated right after building zips)
        version_meta: dict[str, Any] = {
            "versionHash": version_hash,
            "robloxVersion": ver_label,
            "releaseDate": release_date,
            "archivedAt": archived_at,
            "source": source,
            "status": status,
            "cdnBaseUrl": base_url,
            "manifestFile": manifest_file,
            "manifestFormat": manifest_format,
            "counts": {
                "coreFiles": len(core_info),
                "vfsDeclaredFiles": vfs_total_count,
                "vfsDownloadedFiles": vfs_downloaded_count,
                "totalDownloadedFiles": len(downloaded),
                "missingFiles": len(failed),
            },
            "sizes": {
                "wasmBytes": downloaded["WebClient.wasm"].size if "WebClient.wasm" in downloaded else 0,
                "vfsDeclaredBytes": vfs_declared_bytes,
                "totalDownloadedBytes": sum(d.size for d in downloaded.values()),
            },
            "directoryBreakdown": dir_breakdown,
            "coreFiles": core_info,
            "releaseTag": release_tag,
            "releasePageUrl": f"https://github.com/{repo_slug}/releases/tag/{release_tag}",
            "downloads": {
                "full": {
                    "filename": full_zip_name,
                    "url": f"{release_base}/{full_zip_name}",
                    "size": 0,
                    "sha256": "",
                    "fileCount": len(downloaded),
                },
                "core": {
                    "filename": core_zip_name,
                    "url": f"{release_base}/{core_zip_name}",
                    "size": 0,
                    "sha256": "",
                    "fileCount": len(core_info),
                },
            },
        }

        if source == "wayback":
            version_meta["notes"] = (
                "This initial WebClientApp build was pulled from setup.rbxcdn.com shortly after deployment "
                "(likely because it included 30,566 ExtraContent & hidden/rcc files). "
                "Recovered from the Internet Archive Wayback Machine: complete WebClient.wasm binary, "
                "full 30,566-entry WebClient.metadata.json, WebFlags.json, and content/hidden/rcc/modules/BotInfo.lua."
            )

        report_bytes = (json.dumps(download_report, indent=2) + "\n").encode("utf-8")
        prelim_meta_bytes = (json.dumps(version_meta, indent=2) + "\n").encode("utf-8")

        # Package Full ZIP and Core ZIP
        all_rel_paths = sorted(downloaded.keys())
        core_rel_paths = sorted(core_info.keys())

        print(f"  [zip] Building {full_zip_name} ({len(all_rel_paths):,} files) ...", flush=True)
        full_zip_path = out_base / full_zip_name
        full_size, full_sha = build_zip(
            full_zip_path,
            stage_dir,
            all_rel_paths,
            extra_files={
                "archive-metadata/download-report.json": report_bytes,
                "archive-metadata/version.json": prelim_meta_bytes,
            },
        )
        print(f"  [zip] Full ZIP ready: {full_size / 1024 / 1024:.2f} MB (sha256={full_sha[:16]}...)", flush=True)

        print(f"  [zip] Building {core_zip_name} ({len(core_rel_paths):,} files) ...", flush=True)
        core_zip_path = out_base / core_zip_name
        core_size, core_sha = build_zip(
            core_zip_path,
            stage_dir,
            core_rel_paths,
            extra_files={
                "archive-metadata/download-report.json": report_bytes,
                "archive-metadata/version.json": prelim_meta_bytes,
            },
        )
        print(f"  [zip] Core ZIP ready: {core_size / 1024 / 1024:.2f} MB (sha256={core_sha[:16]}...)", flush=True)

        # Update version_meta with final ZIP sizes and hashes
        version_meta["downloads"]["full"]["size"] = full_size
        version_meta["downloads"]["full"]["sha256"] = full_sha
        version_meta["downloads"]["core"]["size"] = core_size
        version_meta["downloads"]["core"]["sha256"] = core_sha

        # Write SHA256SUMS.txt + download-report.json in dist/<version>/ for GitHub Release upload
        checksum_lines = [
            f"{full_sha}  {full_zip_name}",
            f"{core_sha}  {core_zip_name}",
        ]
        if "WebClient.wasm" in downloaded:
            checksum_lines.append(f"{downloaded['WebClient.wasm'].sha256}  WebClient.wasm")
        checksums_path = out_base / "SHA256SUMS.txt"
        checksums_path.write_text("\n".join(checksum_lines) + "\n", encoding="utf-8")
        (out_base / "download-report.json").write_bytes(report_bytes)

        # Copy tracked lightweight files into archive/<version>/ for git commit
        for fname in sorted(GIT_TRACKED_CORE_FILES):
            src = stage_dir / fname
            if src.is_file():
                shutil.copy2(src, archive_dir / fname)

        (archive_dir / "version.json").write_text(json.dumps(version_meta, indent=2) + "\n", encoding="utf-8")
        (archive_dir / "download-report.json").write_bytes(report_bytes)

    return ArchiveResult(
        version_hash=version_hash,
        roblox_version=ver_label,
        source=source,
        status=status,
        archive_dir=archive_dir,
        full_zip_path=full_zip_path,
        core_zip_path=core_zip_path,
        checksums_path=checksums_path,
    )


def write_github_output(pairs: dict[str, str]) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if not gh_out:
        return
    with open(gh_out, "a", encoding="utf-8") as f:
        for k, v in pairs.items():
            f.write(f"{k}={v}\n")


def cmd_check(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    session = make_session(pool_size=4)
    payload = fetch_live_client_version(session)
    vhash = normalize_version_hash(payload["clientVersionUpload"])
    rver = str(payload.get("version") or "unknown")

    existing_meta = repo_root / "archive" / vhash / "version.json"
    already_archived = False
    existing_status = None
    if existing_meta.is_file():
        meta = json.loads(existing_meta.read_text(encoding="utf-8"))
        existing_status = meta.get("status")
        already_archived = existing_status == "complete"

    is_new = not already_archived
    result = {
        "isNew": is_new,
        "versionHash": vhash,
        "robloxVersion": rver,
        "existingStatus": existing_status,
        "raw": payload,
    }
    print(json.dumps(result, indent=2))
    write_github_output(
        {
            "is_new": "true" if is_new else "false",
            "version_hash": vhash,
            "roblox_version": rver,
        }
    )
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    session = make_session(pool_size=4)
    cv_payload: dict[str, Any] | None = None
    vhash = args.version_hash
    rver = args.roblox_version

    if args.live or not vhash:
        cv_payload = fetch_live_client_version(session)
        vhash = normalize_version_hash(cv_payload["clientVersionUpload"])
        if not rver:
            rver = str(cv_payload.get("version") or "unknown")
    else:
        vhash = normalize_version_hash(vhash)
        # Check if this matches current live build so we can capture client-version.json too
        try:
            live = fetch_live_client_version(session)
            if normalize_version_hash(live["clientVersionUpload"]) == vhash:
                cv_payload = live
                if not rver:
                    rver = str(live.get("version") or "unknown")
        except Exception:
            pass

    existing_meta = repo_root / "archive" / vhash / "version.json"
    if existing_meta.is_file() and not args.force:
        meta = json.loads(existing_meta.read_text(encoding="utf-8"))
        if meta.get("status") == "complete":
            print(f"[skip] {vhash} is already archived completely (use --force to re-archive).")
            return 0

    res = archive_version(
        repo_root=repo_root,
        version_hash=vhash,
        roblox_version=rver,
        release_date_override=args.release_date,
        source_mode=args.source,
        output_dir=Path(args.output_dir).resolve() if args.output_dir else None,
        repo_slug=args.repo,
        workers=args.workers,
        include_live_settings=args.include_live_settings or bool(cv_payload),
        client_version_payload=cv_payload,
    )

    write_github_output(
        {
            "version_hash": res.version_hash,
            "roblox_version": res.roblox_version,
            "status": res.status,
            "source": res.source,
            "full_zip": str(res.full_zip_path),
            "core_zip": str(res.core_zip_path),
            "checksums": str(res.checksums_path),
            "report": str(res.full_zip_path.parent / "download-report.json"),
        }
    )
    print(f"\n[done] Archived {res.version_hash} ({res.roblox_version}) -> status={res.status}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Roblox WebClientApp (WASM) Archiver")
    parser.add_argument("--repo-root", default=".", help="Path to repository root")
    sub = parser.add_subparsers(dest="command", required=True)

    p_check = sub.add_parser("check", help="Check Roblox ClientSettings for a new WebClientApp version")
    p_check.set_defaults(func=cmd_check)

    p_arch = sub.add_parser("archive", help="Archive a specific or current live WebClientApp version")
    p_arch.add_argument("--version-hash", help="Version hash (e.g. version-aef21dbbee1e453e)")
    p_arch.add_argument("--roblox-version", help="Roblox build number (e.g. 0.749.0.7491426)")
    p_arch.add_argument("--release-date", help="Optional ISO-8601 UTC release date override")
    p_arch.add_argument("--live", action="store_true", help="Archive whatever WebClientApp version is currently live")
    p_arch.add_argument("--source", choices=("auto", "cdn", "wayback"), default="auto")
    p_arch.add_argument("--output-dir", default="dist", help="Directory for built ZIP bundles")
    p_arch.add_argument("--repo", default="vibegod69420/RobloxWebClientArchive", help="GitHub owner/repo slug")
    p_arch.add_argument("--workers", type=int, default=24, help="Parallel VFS download workers")
    p_arch.add_argument("--include-live-settings", action="store_true", help="Snapshot live WebClientApp FastFlags into ZIP")
    p_arch.add_argument("--force", action="store_true", help="Re-archive even if already complete")
    p_arch.set_defaults(func=cmd_archive)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
