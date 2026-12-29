"""Download one complete local API snapshot to a new v1 delivery directory."""

import argparse
import csv
import json
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

import requests

from ae_etl.extract.raw import _json
from ae_etl.extract.reader import FIELDS, SourceError, _reject_constant, _unique_keys, read_batch


def fetch(session, url, page, limit):
    try:
        with session.get(
            url, params={"page": page, "limit": limit}, timeout=(2, 5), allow_redirects=False
        ) as response:
            if response.status_code != 200:
                raise SourceError(f"{url} page {page}: HTTP {response.status_code}")
            if (
                response.headers.get("Content-Type", "").split(";")[0].strip().lower()
                != "application/json"
            ):
                raise SourceError(f"{url} page {page}: expected application/json")
            content = response.content
    except requests.RequestException as exc:
        raise SourceError(f"{url} page {page}: {type(exc).__name__}") from exc
    try:
        return json.loads(
            content.decode("utf-8"),
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_keys,
        )
    except (ValueError, RecursionError) as exc:
        raise SourceError(f"{url} page {page}: invalid JSON") from exc


def download(output: Path, *, port: int = 8765, limit: int = 100):
    if not 1 <= limit <= 100 or not 1 <= port <= 65535:
        raise ValueError("Invalid port or limit")
    if output.exists():
        raise FileExistsError(output)
    snapshot = None
    counts = {}
    with TemporaryDirectory(dir=output.parent) as temp, requests.Session() as session:
        session.trust_env = False
        for name, fields in FIELDS.items():
            url = f"http://127.0.0.1:{port}/v1/{Path(name).stem}"
            rows = []
            total = None
            page = 1
            while True:
                data = fetch(session, url, page, limit)
                if not isinstance(data, dict) or data.keys() != {
                    "page",
                    "limit",
                    "total",
                    "snapshot",
                    "items",
                }:
                    raise SourceError(f"{name}: invalid response fields")
                if (
                    any(type(data[k]) is not int for k in ("page", "limit", "total"))
                    or data["page"] != page
                    or data["limit"] != limit
                    or not 0 <= data["total"] <= 1_000_000
                    or not isinstance(data["snapshot"], str)
                    or not data["snapshot"]
                ):
                    raise SourceError(f"{name}: invalid metadata")
                if snapshot is None:
                    snapshot = data["snapshot"]
                if total is None:
                    total = data["total"]
                if data["snapshot"] != snapshot or data["total"] != total:
                    raise SourceError(f"{name}: snapshot or total changed")
                items = data["items"]
                if not isinstance(items, list) or len(items) != min(limit, total - len(rows)):
                    raise SourceError(f"{name}: incomplete or oversized page")
                for row in items:
                    if not isinstance(row, dict) or row.keys() != set(fields):
                        raise SourceError(f"{name}: invalid record fields")
                    if name.endswith(".csv") and not all(isinstance(v, str) for v in row.values()):
                        raise SourceError(f"{name}: CSV fields must be strings")
                rows.extend(items)
                if len(rows) == total:
                    break
                page += 1
            counts[name] = total
            path = Path(temp) / name
            if name.endswith(".json"):
                path.write_text(_json(rows) + "\n", encoding="utf-8", newline="\n")
            else:
                with path.open("w", encoding="utf-8", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
                    writer.writeheader()
                    writer.writerows(rows)
        read_batch(Path(temp))
        output.mkdir()
        try:
            for name in FIELDS:
                (Path(temp) / name).replace(output / name)
        except OSError:
            for name in FIELDS:
                (output / name).unlink(missing_ok=True)
            output.rmdir()
            raise
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    try:
        counts = download(**vars(args))
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"files={len(counts)} source={sum(counts.values())} output={args.output}")


if __name__ == "__main__":
    main()
