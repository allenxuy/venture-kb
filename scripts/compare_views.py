#!/usr/bin/env python3
"""Ask every VC firm the same question separately, then group the answers.

A single hybrid query tends to return several chunks from the same article.
This script runs one scoped query per source (the firms in /v1/status) and
keeps the best distinct document from each, which is a simple
diversity-aware "competing views" pass over the same retrieval API.

Usage (with `uv run sci-rag serve` running):

    uv run python scripts/compare_views.py "What is the future of software engineering jobs?"
"""

from __future__ import annotations

import argparse
import sys

import httpx


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    parser.add_argument("--top", type=int, default=2, help="distinct documents per firm")
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    with httpx.Client(timeout=60.0, trust_env=False) as client:
        status = client.get(f"{args.base}/v1/status").json()
        sources = sorted(status.get("sources", {}).keys())
        if not sources:
            print("No sources in the corpus.", file=sys.stderr)
            return 1

        for source in sources:
            resp = client.post(
                f"{args.base}/v1/query",
                json={
                    "query": args.question,
                    "top_k": max(args.top * 3, 6),
                    "profile": "deep",
                    "sources": [source],
                },
            )
            resp.raise_for_status()
            seen: set[str] = set()
            print(f"\n== {source} ==")
            for item in resp.json().get("items", []):
                doc_id = item.get("document_id")
                if doc_id in seen:
                    continue
                seen.add(doc_id)
                layers = "+".join(item.get("layers", []))
                snippet = " ".join(item.get("content", "").split())[:260]
                print(f"  {item.get('title')}")
                print(f"  score {item.get('score', 0):.4f} via {layers} | {item.get('citation')}")
                print(f"  {snippet}...")
                if len(seen) >= args.top:
                    break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
