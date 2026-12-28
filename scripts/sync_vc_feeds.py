#!/usr/bin/env python3
"""Pull recent VC articles from public RSS feeds into the corpus.

Each run fetches the configured feeds, ranks unseen items (AI-related and
recent first), downloads the article HTML into ``data/raw/<firm>/``, and adds
a manifest line to ``data/corpus.jsonl``. Seen URLs live in
``data/feed_state.json`` so later runs only add what is new.

Run from the repository root:

    uv run python scripts/sync_vc_feeds.py --limit 4
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
import trafilatura

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
MANIFEST = ROOT / "data" / "corpus.jsonl"
STATE = ROOT / "data" / "feed_state.json"

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"

FEEDS = [
    {
        "firm": "battery-ventures",
        "name": "Battery Ventures",
        "url": "https://www.battery.com/feed/",
    },
    {
        "firm": "insight-partners",
        "name": "Insight Partners",
        "url": "https://www.insightpartners.com/feed/",
    },
    {
        "firm": "sequoia",
        "name": "Sequoia Capital",
        "url": "https://www.sequoiacap.com/feed/",
    },
    {
        "firm": "nea",
        "name": "NEA",
        "url": "https://www.nea.com/feed",
        "url_fix": [("https://statamic.nea.com/", "https://www.nea.com/")],
    },
]

AI_KEYWORDS = (
    " ai ", "ai's", "artificial intelligence", "agent", "llm", "model",
    "machine learning", "data", "compute", "gpu", "cyber", "software",
    "automation", "infrastructure", "robot",
)

ATOM = "{http://www.w3.org/2005/Atom}"
DC = "{http://purl.org/dc/elements/1.1/}"


def text_of(el: ET.Element | None) -> str:
    return "".join(el.itertext()).strip() if el is not None else ""


def parse_date(raw: str) -> tuple[datetime | None, int | None]:
    raw = (raw or "").strip()
    if not raw:
        return None, None
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None, None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt, dt.year


def parse_feed(xml_bytes: bytes, feed: dict) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    items: list[dict] = []
    rss_items = root.findall(".//item")
    if rss_items:
        for it in rss_items:
            link = text_of(it.find("link"))
            items.append({
                "title": html.unescape(text_of(it.find("title"))).strip(),
                "link": link,
                "date_raw": text_of(it.find("pubDate")) or text_of(it.find(DC + "date")),
                "author": text_of(it.find(DC + "creator")) or text_of(it.find("author")),
                "summary": html.unescape(text_of(it.find("description"))),
            })
    else:
        for it in root.findall(f"{ATOM}entry"):
            link_el = it.find(f"{ATOM}link")
            link = link_el.get("href", "") if link_el is not None else ""
            author_el = it.find(f"{ATOM}author/{ATOM}name")
            items.append({
                "title": html.unescape(text_of(it.find(f"{ATOM}title"))).strip(),
                "link": link,
                "date_raw": text_of(it.find(f"{ATOM}published"))
                or text_of(it.find(f"{ATOM}updated")),
                "author": text_of(author_el),
                "summary": html.unescape(text_of(it.find(f"{ATOM}summary"))),
            })
    for item in items:
        for old, new in feed.get("url_fix", []):
            if item["link"].startswith(old):
                item["link"] = new + item["link"][len(old):]
        dt, year = parse_date(item["date_raw"])
        item["date"] = dt
        item["year"] = year
        haystack = f" {item['title'].lower()} {item['summary'].lower()} "
        item["ai_score"] = sum(1 for kw in AI_KEYWORDS if kw in haystack)
    return items


def slug_from_url(url: str) -> str:
    tail = urlparse(url).path.rstrip("/").split("/")[-1] or "article"
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", tail).strip("-").lower()[:80] or "article"


def load_state() -> dict:
    if STATE.is_file():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except ValueError:
            pass
    return {"seen": {}}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_manifest() -> list[dict]:
    entries = []
    if MANIFEST.is_file():
        for line in MANIFEST.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    pass
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=4, help="new articles per firm per run")
    parser.add_argument("--firm", action="append", help="only these firm slugs")
    parser.add_argument("--all", action="store_true", help="ignore the AI relevance ranking")
    args = parser.parse_args()

    state = load_state()
    seen = state.setdefault("seen", {})
    manifest = load_manifest()
    manifest_urls = {e.get("url") for e in manifest if e.get("url")}

    feeds = [f for f in FEEDS if not args.firm or f["firm"] in args.firm]
    added = 0
    skipped = 0

    with httpx.Client(
        follow_redirects=True,
        timeout=30.0,
        headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
    ) as client:
        for feed in feeds:
            firm = feed["firm"]
            try:
                resp = client.get(feed["url"])
                resp.raise_for_status()
                items = parse_feed(resp.content, feed)
            except Exception as exc:  # network or parse failure: report and continue
                print(f"[{firm}] feed failed: {exc}", file=sys.stderr)
                continue

            fresh = [it for it in items if it["link"] and it["link"] not in seen and it["title"]]
            fresh.sort(
                key=lambda it: (
                    not args.all and it["ai_score"] > 0,
                    it["date"] or datetime.min.replace(tzinfo=timezone.utc),
                ),
                reverse=True,
            )
            picked = fresh[: args.limit]
            print(f"[{firm}] {len(items)} items, {len(fresh)} unseen, taking {len(picked)}")

            folder = RAW / firm
            folder.mkdir(parents=True, exist_ok=True)

            for item in picked:
                url = item["link"]
                try:
                    page = client.get(url)
                    body = page.text
                    if page.status_code != 200 or len(body) < 5000 or "Just a moment..." in body:
                        raise ValueError(f"blocked or empty (HTTP {page.status_code})")
                    article = trafilatura.extract(
                        body,
                        output_format="markdown",
                        include_tables=True,
                        include_comments=False,
                        include_images=False,
                        favor_precision=True,
                        url=url,
                    )
                except Exception as exc:
                    skipped += 1
                    print(f"  skip {url}: {exc}", file=sys.stderr)
                    continue

                if article and len(article.strip()) >= 500:
                    suffix, content = ".md", article.strip() + "\n"
                else:
                    # Some sites (e.g. Framer pages) defeat readability extraction;
                    # keep the HTML and let sci-rag-kit's own HTML parser read it.
                    suffix, content = ".html", body

                slug = slug_from_url(url)
                path = folder / f"{slug}{suffix}"
                n = 2
                while path.exists():
                    path = folder / f"{slug}-{n}{suffix}"
                    n += 1
                path.write_text(content, encoding="utf-8")

                authors = [feed["name"]]
                if item["author"] and item["author"] not in authors:
                    authors.append(item["author"])
                rel = path.relative_to(MANIFEST.parent).as_posix()
                entry = {
                    "path": rel,
                    "title": item["title"],
                    "authors": authors,
                    "year": item["year"],
                    "url": url,
                    "source": firm,
                    "license_class": "restricted",
                    "license_source": "Public web article. Internal research copy only.",
                }
                manifest.append(entry)
                seen[url] = {
                    "firm": firm,
                    "title": item["title"],
                    "published": item["date"].isoformat() if item["date"] else None,
                    "path": rel,
                    "first_seen": datetime.now(timezone.utc).isoformat(),
                }
                added += 1
                print(f"  + {rel} ({item['year']}) {item['title'][:70]}")
                time.sleep(0.4)

    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in manifest) + "\n",
        encoding="utf-8",
    )
    save_state(state)
    print(f"done: {added} added, {skipped} skipped; manifest has {len(manifest)} entries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
