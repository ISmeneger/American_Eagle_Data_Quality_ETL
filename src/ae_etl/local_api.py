"""Read-only loopback HTTP API for one synthetic v1 delivery."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from ae_etl.extract.raw import _json
from ae_etl.extract.reader import read_batch

SAMPLE = Path(__file__).resolve().parents[2] / "data/samples/valid"


def make_server(source: Path, port: int = 0) -> ThreadingHTTPServer:
    batch = read_batch(source)
    resources = {"/v1/" + Path(name).stem: records for name, records in batch.items()}
    snapshot = uuid4().hex

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body):
            data = _json(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if status == 405:
                self.send_header("Allow", "GET")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            self.reply(405, {"error": "method_not_allowed"})

        do_DELETE = do_PATCH = do_PUT = do_POST

        def do_GET(self):
            target = urlsplit(self.path)
            if target.path == "/health" and not target.query:
                return self.reply(200, {"status": "ok", "snapshot": snapshot})
            if target.path not in resources:
                return self.reply(404, {"error": "not_found"})
            try:
                params = parse_qs(
                    target.query, strict_parsing=True, keep_blank_values=True, max_num_fields=2
                )
                if params.keys() - {"page", "limit"}:
                    raise ValueError
                for values in params.values():
                    if len(values) != 1 or not values[0].isascii() or not values[0].isdecimal():
                        raise ValueError
                page = int(params.get("page", ["1"])[0])
                limit = int(params.get("limit", ["100"])[0])
                if not 1 <= page <= 1_000_000 or not 1 <= limit <= 100:
                    raise ValueError
            except ValueError:
                return self.reply(400, {"error": "invalid_pagination"})
            records = resources[target.path]
            start = (page - 1) * limit
            self.reply(
                200,
                {
                    "snapshot": snapshot,
                    "page": page,
                    "limit": limit,
                    "total": len(records),
                    "items": [r.values for r in records[start : start + limit]],
                },
            )

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SAMPLE)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        with make_server(args.source, args.port) as server:
            print(f"http://127.0.0.1:{server.server_port}/health", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        return
    except (OSError, ValueError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
