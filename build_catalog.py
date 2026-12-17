#!/usr/bin/env python3
"""Build catalog_new.json from source.json + each remote manifest.json.

Flow:
  1. Load source.json and validate it is a JSON array of {id, manifest_url}.
  2. For every entry, download its manifest_url and validate the JSON.
  3. Pick the manifest object(s) whose "id" matches the source entry's id.
  4. Merge all matched objects into the "plugins" array of a new catalog
     and write it to catalog_new.json.

Only the Python standard library is used. Paths default to the directory
containing this script, so it can be launched from anywhere.
"""

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

# Fields a catalog plug-in entry is expected to carry, mirroring catalog.json.
REQUIRED_PLUGIN_FIELDS = (
    "id",
    "name",
    "version",
    "category",
    "summary",
    "screenshot",
    "plugin_info_url",
    "package_url",
    "package_size",
    "package_sha256",
)

HTTP_TIMEOUT = 30
USER_AGENT = "skyward-catalog-builder/1.0"


class BuildError(Exception):
    """A fatal problem that should stop the whole build."""


def load_source(path: Path):
    """Read and validate source.json -> list of (id, manifest_url) tuples."""
    if not path.is_file():
        raise BuildError(f"source.json not found: {path}")

    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise BuildError(f"cannot read {path}: {exc}") from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BuildError(f"source.json is not valid JSON: {exc}") from exc

    if not isinstance(data, list):
        raise BuildError("source.json must be a JSON array of {id, manifest_url}")

    pairs = []
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise BuildError(f"source.json item #{index} is not a JSON object")
        pid = item.get("id")
        url = item.get("manifest_url")
        if not isinstance(pid, str) or not pid.strip():
            raise BuildError(f"source.json item #{index} has no non-empty string 'id'")
        if not isinstance(url, str) or not url.strip():
            raise BuildError(f"source.json item #{index} has no non-empty string 'manifest_url'")
        pairs.append((pid.strip(), url.strip()))

    if not pairs:
        raise BuildError("source.json contains no entries")

    return pairs


def fetch_json(url: str):
    """Download url and parse it as JSON. Raises ValueError on bad JSON."""
    request = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=HTTP_TIMEOUT) as response:
        raw = response.read()
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"response is not valid UTF-8 JSON: {exc}") from exc


def matching_entries(manifest, pid: str):
    """Return the object(s) inside manifest whose id equals pid.

    A manifest is normally a single object with an "id" field. A list of
    objects is also accepted, in which case every matching element is used.
    """
    if isinstance(manifest, dict):
        candidates = [manifest]
    elif isinstance(manifest, list):
        candidates = [item for item in manifest if isinstance(item, dict)]
    else:
        raise ValueError("manifest JSON is neither an object nor an array of objects")

    found = [item for item in candidates if item.get("id") == pid]
    if not found:
        raise ValueError(f"no entry with id '{pid}' found in manifest")
    return found


def build(pairs):
    """Download every manifest, validate and merge. Returns (plugins, failed)."""
    plugins = []
    failed = []
    seen_ids = set()

    for pid, url in pairs:
        label = f"[{pid}]"
        try:
            manifest = fetch_json(url)
        except HTTPError as exc:
            reason = f"HTTP {exc.code} fetching {url}"
            failed.append((pid, reason))
            print(f"WARN {label} {reason}", file=sys.stderr)
            continue
        except (URLError, TimeoutError, OSError) as exc:
            reason = f"cannot fetch {url}: {exc}"
            failed.append((pid, reason))
            print(f"WARN {label} {reason}", file=sys.stderr)
            continue
        except ValueError as exc:
            reason = f"invalid manifest JSON from {url}: {exc}"
            failed.append((pid, reason))
            print(f"WARN {label} {reason}", file=sys.stderr)
            continue

        try:
            entries = matching_entries(manifest, pid)
        except ValueError as exc:
            failed.append((pid, str(exc)))
            print(f"WARN {label} {exc}", file=sys.stderr)
            continue

        for entry in entries:
            missing = [field for field in REQUIRED_PLUGIN_FIELDS if field not in entry]
            if missing:
                print(
                    f"WARN {label} entry is missing fields: {', '.join(missing)}",
                    file=sys.stderr,
                )
            entry_id = entry.get("id")
            if entry_id in seen_ids:
                print(f"WARN {label} duplicate id '{entry_id}' skipped", file=sys.stderr)
                continue
            seen_ids.add(entry_id)
            plugins.append(entry)
            print(f"OK   {label} -> {entry_id}")

    return plugins, failed


def write_catalog(path: Path, plugins, schema: int = 1):
    catalog = {
        "schema": schema,
        "generated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "plugins": plugins,
    }
    try:
        path.write_text(
            json.dumps(catalog, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise BuildError(f"cannot write {path}: {exc}") from exc
    return catalog


def parse_args():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=here / "source.json",
                        help="path to source.json (default: next to this script)")
    parser.add_argument("--output", type=Path, default=here / "catalog_new.json",
                        help="output catalog path (default: next to this script)")
    parser.add_argument("--schema", type=int, default=1,
                        help="schema value written to the catalog (default: 1)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        pairs = load_source(args.source)
    except BuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Loaded {len(pairs)} entr(y/ies) from {args.source}")
    plugins, failed = build(pairs)

    try:
        catalog = write_catalog(args.output, plugins, args.schema)
    except BuildError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"Wrote {len(catalog['plugins'])} plug-in(s) to {args.output}; "
        f"{len(failed)} failed."
    )
    # Fail the process if nothing usable was collected, so CI can catch it.
    return 0 if plugins else 1


if __name__ == "__main__":
    sys.exit(main())
