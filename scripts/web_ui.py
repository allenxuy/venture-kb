#!/usr/bin/env python3
"""Tiny web page in front of the Venture KB retrieval API.

Serves scripts/web_ui.html on http://127.0.0.1:8090 and proxies
POST /ask to the sci-rag server at http://127.0.0.1:8000/v1/query,
deduplicating results by document and returning the top few.

Usage (with `uv run sci-rag serve` running in another terminal):

    uv run python scripts/web_ui.py
"""

from __future__ import annotations

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import httpx

HERE = Path(__file__).resolve().parent
HTML_FILE = HERE / "web_ui.html"
UPSTREAM = "http://127.0.0.1:8000"
HOST, PORT = "127.0.0.1", 8090
MAX_RESULTS = 6


class Handler(BaseHTTPRequestHandler):
    server_version = "VentureKB/0.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def do_GET(self):
        if urlparse(self.path).path in ("/", "/index.html"):
            try:
                self._send(200, HTML_FILE.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._send(404, b"web_ui.html not found", "text/plain; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain; charset=utf-8")

    def _read_question(self) -> str | None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 10_000:
                return None
            payload = json.loads(self.rfile.read(length))
            question = str(payload.get("question", "")).strip()
            return question or None
        except (ValueError, UnicodeDecodeError):
            return None

    def do_POST(self):
        path = urlparse(self.path).path
        if path not in ("/ask", "/answer"):
            self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        question = self._read_question()
        if not question:
            self._json(400, {"error": "write a question first"})
            return
        if path == "/answer":
            self._answer(question)
        else:
            self._search(question)

    def _answer(self, question: str) -> None:
        try:
            resp = httpx.post(
                f"{UPSTREAM}/v1/answer",
                json={"query": question, "top_k": 6, "stream": False},
                timeout=180.0,
                trust_env=False,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            self._json(502, {"error": "the answer service could not be reached"})
            return

        citations = [
            {
                "index": c.get("index"),
                "title": c.get("title") or "",
                "citation": c.get("citation") or "",
                "cited": bool(c.get("cited")),
                "document_id": c.get("document_id"),
            }
            for c in (data.get("citations") or [])
        ]
        self._json(200, {
            "question": question,
            "answer": data.get("answer") or "",
            "finish_reason": data.get("finish_reason") or "",
            "model": data.get("model") or "",
            "citations": citations,
            "error": data.get("error"),
        })

    def _search(self, question: str) -> None:
        try:
            resp = httpx.post(
                f"{UPSTREAM}/v1/query",
                json={"query": question, "top_k": 15, "profile": "deep"},
                timeout=60.0,
                trust_env=False,  # localhost: bypass any system proxy
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception:
            self._json(502, {"error": "retrieval service is not reachable on port 8000"})
            return

        results: list[dict] = []
        seen: set[str] = set()
        for item in data.get("items", []):
            doc_id = item.get("document_id")
            if doc_id in seen:
                continue
            seen.add(doc_id)
            citation = item.get("citation") or ""
            url_match = re.search(r"https?://\S+", citation)
            snippet = " ".join((item.get("content") or "").split())
            results.append({
                "document_id": doc_id,
                "title": item.get("title") or "",
                "source": item.get("source") or "",
                "citation": citation,
                "url": url_match.group(0) if url_match else None,
                "snippet": snippet[:340],
                "truncated": len(snippet) > 340,
                "layers": item.get("layers") or [],
            })
            if len(results) >= MAX_RESULTS:
                break

        self._json(200, {"question": question, "results": results})


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"Venture KB web UI on http://{HOST}:{PORT}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
