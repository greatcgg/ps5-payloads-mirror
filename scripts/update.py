#!/usr/bin/env python3
"""Update a PS5 payloads mirror index from upstream GitHub releases.

Pure standard library. Reads config/payloads.json, queries each upstream
repository for its latest non-prerelease, non-draft release, downloads the
selected asset into dist/, and regenerates payloads_v2.json.

Environment:
  GITHUB_TOKEN     optional; sent as a Bearer token to api.github.com only
  MIRROR_BASE_URL  base URL prepended to each mirrored filename in the
                   generated index (default: a placeholder OWNER/REPO URL)

A payload that fails for any reason (API error / rate limit, ambiguous or
missing asset, download or extraction error) keeps its previous entry from
the existing payloads_v2.json, if any, and does not abort the whole run.
The process exits non-zero only if every selected payload failed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIRROR_BASE_URL = (
    "https://github.com/OWNER/REPO/releases/download/payloads-mirror/"
)
API_BASE = "https://api.github.com"
USER_AGENT = "ps5-payloads-mirror-updater"


class UpdateError(Exception):
    """A per-payload failure; the old entry is kept and the run continues."""


def api_get_json(url: str, token: str | None):
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": USER_AGENT,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8", "replace"))
                detail = body.get("message", "")
            except Exception:
                pass
            if exc.code in (403, 429):
                reset = exc.headers.get("X-RateLimit-Reset", "")
                hint = f" (rate-limit reset epoch: {reset})" if reset else ""
                raise UpdateError(
                    f"GitHub API HTTP {exc.code}: {detail or exc.reason}{hint}"
                ) from exc
            if exc.code < 500:
                raise UpdateError(
                    f"GitHub API HTTP {exc.code}: {detail or exc.reason}"
                ) from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise UpdateError(f"GitHub API request failed: {last_error}")


def cleanup_removed_assets(removed_filenames: list[str], token: str | None) -> None:
    """Delete mirror-release assets of payloads dropped from the config.

    Runs only inside GitHub Actions (GITHUB_REPOSITORY + token present).
    Best effort: failures are warnings, never abort the update.
    """
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not removed_filenames or not repo or not token:
        return
    try:
        release = api_get_json(
            f"{API_BASE}/repos/{repo}/releases/tags/payloads-mirror", token)
        assets = {a["name"]: a["id"] for a in release.get("assets", [])}
        for name in removed_filenames:
            asset_id = assets.get(name)
            if asset_id is None:
                continue
            request = urllib.request.Request(
                f"{API_BASE}/repos/{repo}/releases/assets/{asset_id}",
                method="DELETE",
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": USER_AGENT,
                    "Authorization": f"Bearer {token}",
                },
            )
            with urllib.request.urlopen(request, timeout=30):
                pass
            print(f"[removed] deleted mirror asset {name}")
    except Exception as exc:
        print(f"warning: could not clean up removed assets: {exc}",
              file=sys.stderr)


def latest_stable_release(repo: str, token: str | None) -> dict:
    """First release in API order that is neither draft nor prerelease."""
    releases = api_get_json(f"{API_BASE}/repos/{repo}/releases?per_page=100", token)
    if not isinstance(releases, list):
        raise UpdateError(f"unexpected API response for {repo}: {releases!r:.200}")
    for release in releases:
        if not release.get("draft") and not release.get("prerelease"):
            return release
    raise UpdateError(f"no non-prerelease, non-draft release found for {repo}")


def select_asset(cfg: dict, release: dict) -> dict:
    assets = release.get("assets") or []
    if not assets:
        raise UpdateError(f"release {release.get('tag_name')} has no assets")
    pattern = cfg.get("asset_pattern")
    candidates = assets
    if pattern:
        candidates = [a for a in candidates if pattern.lower() in a["name"].lower()]
    if cfg.get("extract_file"):
        candidates = [a for a in candidates if a["name"].lower().endswith(".zip")]
        kind = "zip asset"
    else:
        extensions = tuple(
            e.lower() for e in cfg.get("asset_extensions", [".elf", ".bin"])
        )
        candidates = [
            a for a in candidates if a["name"].lower().endswith(extensions)
        ]
        kind = "/".join(extensions) + " asset"
    if len(candidates) != 1:
        names = ", ".join(a["name"] for a in assets)
        raise UpdateError(
            f"expected exactly one {kind}"
            + (f" matching asset_pattern={pattern!r}" if pattern else "")
            + f", found {len(candidates)}; release assets: {names}. "
            "Set asset_pattern in config/payloads.json to disambiguate."
        )
    return candidates[0]


def download(url: str, dest: Path) -> None:
    """Download a public release asset (no token: redirects leave GitHub)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=120) as response, \
                    open(dest, "wb") as fh:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk)
            return
        except urllib.error.HTTPError as exc:
            if exc.code < 500:
                raise UpdateError(f"download HTTP {exc.code}: {url}") from exc
            last_error = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = exc
        if attempt < 2:
            time.sleep(2 * (attempt + 1))
    raise UpdateError(f"download failed for {url}: {last_error}")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 256), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract_from_zip(zip_path: Path, extract_file: str, dest: Path) -> None:
    try:
        with zipfile.ZipFile(zip_path) as archive:
            members = [
                name for name in archive.namelist()
                if not name.endswith("/")
                and (name == extract_file or Path(name).name == extract_file)
            ]
            if len(members) != 1:
                raise UpdateError(
                    f"expected exactly one {extract_file!r} in {zip_path.name}, "
                    f"found {len(members)}: {archive.namelist()}"
                )
            with archive.open(members[0]) as src, open(dest, "wb") as fh:
                while True:
                    chunk = src.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk)
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"{zip_path.name} is not a valid zip: {exc}") from exc


def safe_version_for_filename(version: str) -> str:
    return re.sub(r"[^A-Za-z0-9._+-]+", "-", version)


def build_entry(cfg, release, asset, filename, checksum, mirror_base_url):
    """Assemble one index entry in the original field order."""
    entry = OrderedDict()
    entry["id"] = cfg["id"]
    entry["name"] = cfg["name"]
    entry["filename"] = filename
    entry["url"] = mirror_base_url + filename
    entry["source"] = f"https://github.com/{cfg['repo']}/releases"
    entry["source_direct"] = asset["browser_download_url"]
    if cfg.get("asset_pattern"):
        entry["asset_pattern"] = cfg["asset_pattern"]
    if cfg.get("extract_file"):
        entry["extract_file"] = cfg["extract_file"]
    entry["description"] = cfg["description"]
    published = release.get("published_at") or ""
    entry["last_update"] = published[:10]
    entry["version"] = release["tag_name"]
    entry["category"] = cfg["category"]
    entry["checksum"] = checksum
    if cfg.get("icon_key"):
        entry["icon_key"] = cfg["icon_key"]
    return entry


def load_json(path: Path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh, object_pairs_hook=OrderedDict)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true",
                        help="only query versions; download and write nothing")
    parser.add_argument("--only", metavar="ID1,ID2",
                        help="comma-separated payload ids to process "
                             "(others keep their existing entries)")
    parser.add_argument("--config", type=Path, default=ROOT / "config" / "payloads.json")
    parser.add_argument("--output", type=Path, default=ROOT / "payloads_v2.json")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--mirror-base-url",
                        default=os.environ.get("MIRROR_BASE_URL",
                                               DEFAULT_MIRROR_BASE_URL),
                        help="defaults to $MIRROR_BASE_URL")
    args = parser.parse_args(argv)

    mirror_base_url = args.mirror_base_url
    if not mirror_base_url.endswith("/"):
        mirror_base_url += "/"
    token = os.environ.get("GITHUB_TOKEN") or None

    config = load_json(args.config)
    configs = config["payloads"]
    known_ids = {c["id"] for c in configs}
    if args.only:
        selected = [s.strip() for s in args.only.split(",") if s.strip()]
        unknown = [s for s in selected if s not in known_ids]
        if unknown:
            parser.error(f"unknown payload id(s): {', '.join(unknown)}")
    else:
        selected = [c["id"] for c in configs]
    selected_set = set(selected)

    existing: dict[str, OrderedDict] = {}
    if args.output.exists():
        try:
            for entry in load_json(args.output).get("payloads", []):
                existing[entry["id"]] = entry
        except (json.JSONDecodeError, KeyError) as exc:
            print(f"warning: cannot parse existing {args.output}: {exc}",
                  file=sys.stderr)

    entries: dict[str, OrderedDict] = {}
    # Unselected payloads keep their existing entries untouched.
    for cfg in configs:
        if cfg["id"] not in selected_set and cfg["id"] in existing:
            entries[cfg["id"]] = existing[cfg["id"]]

    summary = []  # dicts: id, status, old/new version+filename, detail
    counts = {"new": 0, "updated": 0, "unchanged": 0, "failed": 0}

    if not args.dry_run:
        args.dist.mkdir(parents=True, exist_ok=True)

    for cfg in configs:
        pid = cfg["id"]
        if pid not in selected_set:
            continue
        old = existing.get(pid)
        try:
            release = latest_stable_release(cfg["repo"], token)
            asset = select_asset(cfg, release)
            version = release["tag_name"]
            filename = cfg["filename_template"].format(
                version=safe_version_for_filename(version))
            if args.dry_run:
                checksum = old.get("checksum", "") if old else ""
                entry = build_entry(cfg, release, asset, filename, checksum,
                                    mirror_base_url)
            else:
                tmp = args.dist / f".{filename}.tmp"
                downloaded = args.dist / f".{filename}.download"
                try:
                    download(asset["browser_download_url"], downloaded)
                    if cfg.get("extract_file"):
                        extract_from_zip(downloaded, cfg["extract_file"], tmp)
                    else:
                        downloaded.replace(tmp)
                    checksum = sha256_of(tmp)
                    tmp.replace(args.dist / filename)
                finally:
                    for leftover in (tmp, downloaded):
                        if leftover.exists():
                            leftover.unlink()
                entry = build_entry(cfg, release, asset, filename, checksum,
                                    mirror_base_url)
            entries[pid] = entry
            if old is None:
                status = "new"
            elif (old.get("version") != entry["version"]
                  or old.get("filename") != entry["filename"]
                  or old.get("source_direct") != entry["source_direct"]
                  or (not args.dry_run
                      and old.get("checksum") != entry["checksum"])):
                status = "updated"
            else:
                status = "unchanged"
            counts[status] += 1
            summary.append({
                "id": pid, "status": status,
                "old_version": old.get("version") if old else None,
                "new_version": entry["version"],
                "old_filename": old.get("filename") if old else None,
                "new_filename": entry["filename"],
                "checksum": entry["checksum"] or None,
            })
            print(f"[{status}] {pid}: "
                  f"{old.get('version') if old else '-'} -> {entry['version']} "
                  f"({entry['filename']})")
        except Exception as exc:  # keep old entry; never abort the whole run
            counts["failed"] += 1
            if old is not None:
                entries[pid] = old
            summary.append({
                "id": pid, "status": "failed",
                "old_version": old.get("version") if old else None,
                "new_version": None,
                "old_filename": old.get("filename") if old else None,
                "new_filename": None,
                "error": str(exc),
            })
            print(f"[failed] {pid}: {exc}"
                  + (" (kept previous entry)" if old else " (no previous entry)"),
                  file=sys.stderr)

    # Original index order: last_update descending, config order as tie-break.
    config_order = {c["id"]: i for i, c in enumerate(configs)}
    ordered = sorted(
        entries.values(),
        key=lambda e: (config_order.get(e["id"], len(configs)),),
    )
    ordered.sort(key=lambda e: e.get("last_update", ""), reverse=True)

    if not args.dry_run:
        document = OrderedDict()
        document["name"] = config.get("name", "PS5 Payloads")
        document["icons_url"] = config.get("icons_url", "icons.json")
        document["payloads"] = ordered
        tmp_output = args.output.with_suffix(".json.tmp")
        with open(tmp_output, "w", encoding="utf-8") as fh:
            json.dump(document, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        tmp_output.replace(args.output)
        # Machine-readable summary for the workflow (old-asset cleanup).
        with open(args.dist / "update-summary.json", "w", encoding="utf-8") as fh:
            json.dump({"counts": counts, "results": summary}, fh,
                      ensure_ascii=False, indent=2)
            fh.write("\n")

    if not args.dry_run and not args.only:
        removed = [entry["filename"] for pid, entry in existing.items()
                   if pid not in known_ids and entry.get("filename")]
        cleanup_removed_assets(removed, token)

    print(f"summary: new={counts['new']} updated={counts['updated']} "
          f"unchanged={counts['unchanged']} failed={counts['failed']}"
          + (" (dry-run, nothing written)" if args.dry_run else ""))
    if selected and counts["failed"] == len(selected):
        print("error: every selected payload failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
