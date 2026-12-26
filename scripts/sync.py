#!/usr/bin/env python3
"""Sync the hackingtools.ai catalog into data/tools.json and README.md."""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "tools.json"
README_PATH = ROOT / "README.md"
SITEMAP_URL = "https://hackingtools.ai/sitemap.xml"
SITE_ORIGIN = "https://hackingtools.ai"
USER_AGENT = (
    "hackingtools-github-sync/1.0 "
    "(+https://github.com/hackingtools-ai/hacking-tools)"
)
REQUEST_INTERVAL_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 4
TOOL_DROP_LIMIT = 0.10

JSON_LD_RE = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
CATEGORIES_BLOCK_RE = re.compile(
    r">Categories</dt>\s*<dd[^>]*>(.*?)</dd>",
    re.IGNORECASE | re.DOTALL,
)
CATEGORY_LINK_RE = re.compile(
    r'href="(/categories/[^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
PRICING_RE = re.compile(
    r">Pricing</dt>\s*<dd>.*?<span[^>]*>(Free|Freemium|Paid)</span>",
    re.IGNORECASE | re.DOTALL,
)
LICENSE_RE = re.compile(
    r">License</dt>\s*<dd>.*?<span[^>]*>([^<]+)</span>",
    re.IGNORECASE | re.DOTALL,
)
TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")
TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "utm_id",
    "gclid",
    "fbclid",
    "mc_cid",
    "mc_eid",
    "ref",
    "ref_src",
}
SOCIAL_HOSTS = {
    "x.com",
    "www.x.com",
    "twitter.com",
    "www.twitter.com",
    "linkedin.com",
    "www.linkedin.com",
    "facebook.com",
    "www.facebook.com",
    "youtube.com",
    "www.youtube.com",
}
PRICING_LABELS = {
    "free": "Free",
    "freemium": "Freemium",
    "paid": "Paid",
}


class SyncError(Exception):
    """Raised when the sync must abort without writing output files."""


class Fetcher:
    def __init__(self, delay: float = REQUEST_INTERVAL_SECONDS) -> None:
        self.delay = delay
        self._last_request = 0.0

    def get(self, url: str) -> str:
        last_error: Exception | None = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._wait()
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            try:
                with urllib.request.urlopen(
                    request, timeout=REQUEST_TIMEOUT_SECONDS
                ) as response:
                    charset = response.headers.get_content_charset() or "utf-8"
                    return response.read().decode(charset, errors="replace")
            except urllib.error.HTTPError as exc:
                last_error = exc
                if exc.code not in {429, 500, 502, 503, 504} or attempt == MAX_ATTEMPTS:
                    raise SyncError(f"Failed to fetch {url}: HTTP {exc.code}") from exc
                self._backoff(attempt, exc.headers.get("Retry-After") if exc.headers else None)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = exc
                if attempt == MAX_ATTEMPTS:
                    raise SyncError(f"Failed to fetch {url}: {exc}") from exc
                self._backoff(attempt, None)
        raise SyncError(f"Failed to fetch {url}: {last_error}")

    def _wait(self) -> None:
        elapsed = time.monotonic() - self._last_request
        if self._last_request and elapsed < self.delay:
            time.sleep(self.delay - elapsed)
        self._last_request = time.monotonic()

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        delay = min(30.0, 2.0 ** attempt)
        if retry_after:
            try:
                delay = max(delay, float(retry_after))
            except ValueError:
                pass
        time.sleep(delay)


def strip_tags(value: str) -> str:
    text = html.unescape(TAG_RE.sub("", value or ""))
    return WHITESPACE_RE.sub(" ", text).strip()


def clean_url(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    query_pairs = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    cleaned = parsed._replace(
        query=urllib.parse.urlencode(query_pairs, doseq=True),
        fragment="",
    )
    return urllib.parse.urlunsplit(cleaned)


def host_of(url: str) -> str:
    return urllib.parse.urlsplit(url).netloc.lower()


def is_social_url(url: str) -> bool:
    return host_of(url) in SOCIAL_HOSTS


def is_github_url(url: str) -> bool:
    host = host_of(url)
    return host == "github.com" or host.endswith(".github.com")


def parse_json_ld(page_html: str) -> list[Any]:
    blocks: list[Any] = []
    for raw in JSON_LD_RE.findall(page_html):
        try:
            data = json.loads(html.unescape(raw.strip()))
        except json.JSONDecodeError:
            continue
        if isinstance(data, list):
            blocks.extend(data)
        else:
            blocks.append(data)
    return blocks


def json_ld_of_type(blocks: list[Any], *types: str) -> dict[str, Any] | None:
    wanted = set(types)
    for block in blocks:
        if isinstance(block, dict) and block.get("@type") in wanted:
            return block
    return None


def slug_from_url(url: str, prefix: str) -> str:
    path = urllib.parse.urlsplit(url).path.rstrip("/")
    marker = prefix.rstrip("/") + "/"
    if marker not in path + "/":
        raise SyncError(f"URL {url} does not contain {prefix}")
    return path.split(marker, 1)[1]


def parse_sitemap(xml_text: str) -> dict[str, list[dict[str, str | None]]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise SyncError(f"Sitemap XML is invalid: {exc}") from exc

    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}", 1)[0] + "}"

    grouped: dict[str, list[dict[str, str | None]]] = {
        "tools": [],
        "categories": [],
        "guides": [],
    }
    for url_node in root.findall(f"{ns}url"):
        loc = (url_node.findtext(f"{ns}loc") or "").strip()
        lastmod = (url_node.findtext(f"{ns}lastmod") or "").strip() or None
        if not loc.startswith(SITE_ORIGIN):
            continue
        path = urllib.parse.urlsplit(loc).path.rstrip("/")
        entry = {"url": loc.rstrip("/"), "lastmod": lastmod}
        if path.startswith("/tools/") and path != "/tools":
            grouped["tools"].append(entry)
        elif path.startswith("/categories/") and path != "/categories":
            grouped["categories"].append(entry)
        elif path.startswith("/guides/") and path != "/guides":
            grouped["guides"].append(entry)
    if not grouped["tools"]:
        raise SyncError("Sitemap contained no tool URLs")
    if not grouped["categories"]:
        raise SyncError("Sitemap contained no category URLs")
    return grouped


def official_url_from_page(page_html: str, name: str, same_as: list[str]) -> str | None:
    if name:
        pattern = re.compile(
            r'<a[^>]+href="([^"]+)"[^>]*aria-label="'
            + re.escape(name)
            + r' official website[^"]*"',
            re.IGNORECASE,
        )
        match = pattern.search(page_html)
        if not match:
            pattern = re.compile(
                r'<a[^>]+aria-label="'
                + re.escape(name)
                + r' official website[^"]*"[^>]+href="([^"]+)"',
                re.IGNORECASE,
            )
            match = pattern.search(page_html)
        if match:
            cleaned = clean_url(html.unescape(match.group(1)))
            if cleaned:
                return cleaned

    candidates = [clean_url(item) for item in same_as]
    cleaned_candidates = [item for item in candidates if item and not is_social_url(item)]
    for item in cleaned_candidates:
        if not is_github_url(item):
            return item
    if cleaned_candidates:
        return cleaned_candidates[0]
    return None


def parse_tool_page(page_html: str, url: str, lastmod: str | None) -> dict[str, Any]:
    blocks = parse_json_ld(page_html)
    breadcrumb = json_ld_of_type(blocks, "BreadcrumbList")
    webpage = json_ld_of_type(blocks, "WebPage")
    app = json_ld_of_type(blocks, "SoftwareApplication", "WebApplication")
    if not app:
        raise SyncError(f"No SoftwareApplication or WebApplication JSON-LD on {url}")

    name = strip_tags(str(app.get("name") or (webpage or {}).get("name") or ""))
    summary = strip_tags(str(app.get("description") or ""))
    if not name or not summary:
        raise SyncError(f"Missing name or description on {url}")

    slug = slug_from_url(url, "/tools/")
    same_as_raw = app.get("sameAs") or []
    if isinstance(same_as_raw, str):
        same_as = [same_as_raw]
    else:
        same_as = [str(item) for item in same_as_raw]

    category_name = None
    category_slug = None
    category_url = None
    if breadcrumb:
        items = breadcrumb.get("itemListElement") or []
        if isinstance(items, list) and len(items) >= 2 and isinstance(items[1], dict):
            category_name = strip_tags(str(items[1].get("name") or ""))
            category_url = clean_url(str(items[1].get("item") or ""))
            if category_url:
                category_slug = slug_from_url(category_url, "/categories/")

    secondary: list[dict[str, str]] = []
    cat_block = CATEGORIES_BLOCK_RE.search(page_html)
    if cat_block:
        for href, label in CATEGORY_LINK_RE.findall(cat_block.group(1)):
            cat_slug = href.rstrip("/").split("/")[-1]
            cat_name = strip_tags(label)
            if not category_slug:
                category_slug = cat_slug
                category_name = cat_name
                category_url = f"{SITE_ORIGIN}/categories/{cat_slug}"
            if cat_slug != category_slug:
                secondary.append(
                    {
                        "name": cat_name,
                        "slug": cat_slug,
                        "url": f"{SITE_ORIGIN}/categories/{cat_slug}",
                    }
                )

    if not category_slug or not category_name:
        raise SyncError(f"Missing primary category on {url}")

    pricing = None
    pricing_match = PRICING_RE.search(page_html)
    if pricing_match:
        pricing = pricing_match.group(1).strip().lower()

    open_source = None
    license_match = LICENSE_RE.search(page_html)
    if license_match:
        license_label = strip_tags(license_match.group(1)).lower()
        if license_label == "open source":
            open_source = True

    last_reviewed = None
    date_modified = None
    if webpage:
        last_reviewed = webpage.get("lastReviewed") or None
        date_modified = webpage.get("dateModified") or None
        if last_reviewed == "null":
            last_reviewed = None
        if date_modified == "null":
            date_modified = None

    official_url = official_url_from_page(page_html, name, same_as)
    secondary.sort(key=lambda item: item["slug"])

    return {
        "name": name,
        "slug": slug,
        "hackingtools_url": f"{SITE_ORIGIN}/tools/{slug}",
        "official_url": official_url,
        "category": category_name,
        "category_slug": category_slug,
        "category_url": category_url or f"{SITE_ORIGIN}/categories/{category_slug}",
        "secondary_categories": secondary,
        "pricing": pricing,
        "open_source": open_source,
        "summary": summary,
        "last_reviewed": last_reviewed,
        "date_modified": date_modified,
        "lastmod": lastmod,
    }


def parse_category_page(page_html: str, url: str, lastmod: str | None) -> dict[str, Any]:
    blocks = parse_json_ld(page_html)
    collection = json_ld_of_type(blocks, "CollectionPage")
    breadcrumb = json_ld_of_type(blocks, "BreadcrumbList")
    name = ""
    description = ""
    if collection:
        name = strip_tags(str(collection.get("name") or ""))
        description = strip_tags(str(collection.get("description") or ""))
    if not name and breadcrumb:
        items = breadcrumb.get("itemListElement") or []
        if isinstance(items, list) and items:
            last = items[-1]
            if isinstance(last, dict):
                name = strip_tags(str(last.get("name") or ""))
    if not name:
        raise SyncError(f"Missing category name on {url}")
    slug = slug_from_url(url, "/categories/")
    return {
        "name": name,
        "slug": slug,
        "url": f"{SITE_ORIGIN}/categories/{slug}",
        "description": description,
        "lastmod": lastmod,
    }


def parse_guide_page(page_html: str, url: str, lastmod: str | None) -> dict[str, Any]:
    blocks = parse_json_ld(page_html)
    article = json_ld_of_type(blocks, "Article")
    webpage = json_ld_of_type(blocks, "WebPage")
    breadcrumb = json_ld_of_type(blocks, "BreadcrumbList")
    title = ""
    description = ""
    date_modified = None
    if article:
        title = strip_tags(str(article.get("headline") or article.get("name") or ""))
        description = strip_tags(str(article.get("description") or ""))
        date_modified = article.get("dateModified") or None
    if not title and webpage:
        title = strip_tags(str(webpage.get("name") or ""))
        description = description or strip_tags(str(webpage.get("description") or ""))
    if not title and breadcrumb:
        items = breadcrumb.get("itemListElement") or []
        if isinstance(items, list) and items and isinstance(items[-1], dict):
            title = strip_tags(str(items[-1].get("name") or ""))
    if not title:
        raise SyncError(f"Missing guide title on {url}")
    slug = slug_from_url(url, "/guides/")
    return {
        "title": title,
        "slug": slug,
        "url": f"{SITE_ORIGIN}/guides/{slug}",
        "description": description,
        "date_modified": date_modified,
        "lastmod": lastmod,
    }


def load_existing() -> dict[str, Any] | None:
    if not DATA_PATH.exists():
        return None
    try:
        data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SyncError(f"Existing {DATA_PATH} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SyncError(f"Existing {DATA_PATH} must be a JSON object")
    return data


def index_by_slug(items: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for item in items or []:
        slug = item.get("slug")
        if slug:
            indexed[str(slug)] = item
    return indexed


def needs_fetch(
    slug: str,
    lastmod: str | None,
    existing: dict[str, dict[str, Any]],
    full: bool,
) -> bool:
    if full or slug not in existing:
        return True
    if not lastmod:
        return True
    return existing[slug].get("lastmod") != lastmod


def guard_tool_count(previous_count: int | None, new_count: int) -> None:
    if previous_count is None or previous_count <= 0:
        return
    minimum = previous_count * (1.0 - TOOL_DROP_LIMIT)
    if new_count < minimum:
        raise SyncError(
            "Tool count dropped by more than 10% "
            f"({previous_count} -> {new_count}); aborting without writing files"
        )


def latest_date(catalog: dict[str, Any]) -> str:
    dates: list[str] = []
    for tool in catalog.get("tools", []):
        for key in ("last_reviewed", "date_modified", "lastmod"):
            value = tool.get(key)
            if isinstance(value, str) and value:
                dates.append(value[:10])
    for group in ("categories", "guides"):
        for item in catalog.get(group, []):
            for key in ("date_modified", "lastmod"):
                value = item.get(key)
                if isinstance(value, str) and value:
                    dates.append(value[:10])
    if dates:
        return max(dates)
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def github_anchor(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    return text.replace(" ", "-")


def sanitize_readme_text(value: str) -> str:
    return (
        value.replace("\u2014", " - ")
        .replace("\u2013", "-")
        .replace("\r\n", "\n")
        .strip()
    )


def render_readme(catalog: dict[str, Any]) -> str:
    tools = catalog["tools"]
    categories = catalog["categories"]
    guides = catalog["guides"]
    used_pricing = sorted(
        {tool["pricing"] for tool in tools if tool.get("pricing") in PRICING_LABELS}
    )
    used_open_source = any(tool.get("open_source") is True for tool in tools)

    lines: list[str] = [
        "# Hacking Tools: Curated Cybersecurity and Penetration Testing Tools",
        "",
        "This is a curated list of hacking tools, cybersecurity tools, and penetration testing tools published on [hackingtools.ai](https://hackingtools.ai). Each entry links to the catalog page and the official website, and includes a one-sentence summary taken from the published listing.",
        "",
        "The weekly [hackingtools.ai brief](https://hackingtools.ai/newsletter) covers newly added tools, notable security news, and practical guides. It is sent every Tuesday.",
        "",
        "Use these tools only on systems you own or are authorized to test. This list is for authorized security testing, research, and education.",
        "",
        f"Last updated: {latest_date(catalog)}. Tools: {len(tools)}. Categories: {len(categories)}. Guides: {len(guides)}.",
        "",
    ]

    legend_items: list[str] = []
    for key in ("free", "freemium", "paid"):
        if key in used_pricing:
            legend_items.append(f"`{PRICING_LABELS[key]}`")
    if used_open_source:
        legend_items.append("`Open Source`")
    if legend_items:
        lines.extend(
            [
                "## Legend",
                "",
                "Labels appear only when hackingtools.ai publishes them on the tool page: "
                + ", ".join(legend_items)
                + ".",
                "",
            ]
        )

    lines.extend(["## Table of Contents", ""])
    for category in categories:
        lines.append(f"- [{category['name']}](#{github_anchor(category['name'])})")
    lines.extend(
        [
            "- [Guides and Comparisons](#guides-and-comparisons)",
            "- [Machine-readable data](#machine-readable-data)",
            "- [Contributing](#contributing)",
            "- [Legal and authorized use](#legal-and-authorized-use)",
            "- [License](#license)",
            "",
        ]
    )

    tools_by_category: dict[str, list[dict[str, Any]]] = {
        category["slug"]: [] for category in categories
    }
    uncategorized: list[dict[str, Any]] = []
    for tool in tools:
        slug = tool.get("category_slug")
        if slug in tools_by_category:
            tools_by_category[slug].append(tool)
        else:
            uncategorized.append(tool)
    if uncategorized:
        names = ", ".join(tool["slug"] for tool in uncategorized)
        raise SyncError(f"Tools missing a known category: {names}")

    for category in categories:
        lines.extend(
            [
                f"## {sanitize_readme_text(category['name'])}",
                "",
                f"Category page: [{sanitize_readme_text(category['name'])}]({category['url']})",
                "",
            ]
        )
        if category.get("description"):
            lines.extend([sanitize_readme_text(category["description"]), ""])
        entries = sorted(
            tools_by_category[category["slug"]],
            key=lambda item: (item["name"].casefold(), item["slug"]),
        )
        if not entries:
            raise SyncError(f"Category {category['slug']} has no tools")
        for tool in entries:
            lines.append(render_tool_entry(tool))
        lines.append("")

    lines.extend(["## Guides and Comparisons", ""])
    if not guides:
        raise SyncError("No guides available to render")
    for guide in guides:
        title = sanitize_readme_text(guide["title"])
        description = sanitize_readme_text(guide.get("description") or "")
        if description:
            lines.append(f"- [{title}]({guide['url']}) - {description}")
        else:
            lines.append(f"- [{title}]({guide['url']})")
    lines.append("")

    lines.extend(
        [
            "## Machine-readable data",
            "",
            "- [`data/tools.json`](data/tools.json): names, slugs, categories, summaries, official URLs, and published pricing or open source flags.",
            "- [`llms.txt`](llms.txt): short machine-oriented summary of this repository.",
            "- [hackingtools.ai llms.txt](https://hackingtools.ai/llms.txt): site-level overview of categories and guides.",
            "- [hackingtools.ai brief](https://hackingtools.ai/newsletter): weekly cybersecurity newsletter covering newly added tools, notable security news, and practical guides.",
            "",
            "## Contributing",
            "",
            "Tools are reviewed and published on [hackingtools.ai](https://hackingtools.ai) first, then synced here automatically. Direct pull requests that edit this README are not accepted because the file is generated. See [CONTRIBUTING.md](CONTRIBUTING.md) and the issue templates to suggest a tool or report a problem.",
            "",
            "## Legal and authorized use",
            "",
            "This repository lists publicly documented security tools for authorized testing, defense, research, and education. You are responsible for complying with applicable law and for obtaining permission before testing any system you do not own. The maintainers do not endorse unauthorized access, disruption, or abuse.",
            "",
            "## License",
            "",
            "The curated list and data files (`README.md`, `data/tools.json`, and `llms.txt`) are licensed under [CC BY 4.0](LICENSE). Source code in `scripts/` and GitHub workflow files is licensed under the [MIT License](LICENSE-CODE).",
            "",
        ]
    )
    return "\n".join(lines)


def render_tool_entry(tool: dict[str, Any]) -> str:
    name = sanitize_readme_text(tool["name"])
    summary = sanitize_readme_text(tool["summary"])
    parts = [f"- [{name}]({tool['hackingtools_url']}) - {summary}"]
    badges: list[str] = []
    if tool.get("open_source") is True:
        badges.append("`Open Source`")
    pricing = tool.get("pricing")
    if pricing in PRICING_LABELS:
        badges.append(f"`{PRICING_LABELS[pricing]}`")
    if badges:
        parts.append(" ".join(badges))
    if tool.get("official_url"):
        parts.append(f"[Website]({tool['official_url']})")
    return " ".join(parts)


def dump_catalog(catalog: dict[str, Any]) -> str:
    return json.dumps(catalog, indent=2, sort_keys=True, ensure_ascii=True) + "\n"


def write_outputs(catalog: dict[str, Any], readme: str) -> None:
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_json = DATA_PATH.with_suffix(".json.tmp")
    tmp_readme = README_PATH.with_suffix(".md.tmp")
    tmp_json.write_text(dump_catalog(catalog), encoding="utf-8")
    tmp_readme.write_text(readme, encoding="utf-8")
    tmp_json.replace(DATA_PATH)
    tmp_readme.replace(README_PATH)


def sync(full: bool = False) -> dict[str, Any]:
    fetcher = Fetcher()
    try:
        sitemap_xml = fetcher.get(SITEMAP_URL)
    except SyncError:
        raise
    except Exception as exc:
        raise SyncError(f"Sitemap fetch failed: {exc}") from exc

    sitemap = parse_sitemap(sitemap_xml)
    existing = load_existing()
    previous_tools = index_by_slug((existing or {}).get("tools"))
    previous_categories = index_by_slug((existing or {}).get("categories"))
    previous_guides = index_by_slug((existing or {}).get("guides"))
    previous_count = len(previous_tools) if existing else None

    tools: list[dict[str, Any]] = []
    fetched_tools = 0
    for entry in sitemap["tools"]:
        slug = slug_from_url(str(entry["url"]), "/tools/")
        lastmod = entry["lastmod"] if isinstance(entry["lastmod"], str) else None
        if needs_fetch(slug, lastmod, previous_tools, full or existing is None):
            page = fetcher.get(str(entry["url"]))
            tools.append(parse_tool_page(page, str(entry["url"]), lastmod))
            fetched_tools += 1
        else:
            kept = dict(previous_tools[slug])
            kept["lastmod"] = lastmod
            tools.append(kept)

    guard_tool_count(previous_count, len(tools))

    categories: list[dict[str, Any]] = []
    fetched_categories = 0
    for order, entry in enumerate(sitemap["categories"]):
        slug = slug_from_url(str(entry["url"]), "/categories/")
        lastmod = entry["lastmod"] if isinstance(entry["lastmod"], str) else None
        if needs_fetch(slug, lastmod, previous_categories, full or existing is None):
            page = fetcher.get(str(entry["url"]))
            category = parse_category_page(page, str(entry["url"]), lastmod)
            fetched_categories += 1
        else:
            category = dict(previous_categories[slug])
            category["lastmod"] = lastmod
        category["order"] = order
        categories.append(category)

    guides: list[dict[str, Any]] = []
    fetched_guides = 0
    for order, entry in enumerate(sitemap["guides"]):
        slug = slug_from_url(str(entry["url"]), "/guides/")
        lastmod = entry["lastmod"] if isinstance(entry["lastmod"], str) else None
        if needs_fetch(slug, lastmod, previous_guides, full or existing is None):
            page = fetcher.get(str(entry["url"]))
            guide = parse_guide_page(page, str(entry["url"]), lastmod)
            fetched_guides += 1
        else:
            guide = dict(previous_guides[slug])
            guide["lastmod"] = lastmod
        guide["order"] = order
        guides.append(guide)

    tools.sort(key=lambda item: item["slug"])
    catalog = {
        "categories": categories,
        "guides": guides,
        "source": SITEMAP_URL,
        "tools": tools,
    }
    readme = render_readme(catalog)
    if "\u2014" in readme:
        raise SyncError("Generated README contains an em dash")
    write_outputs(catalog, readme)
    print(
        "Synced "
        f"{len(tools)} tools ({fetched_tools} fetched), "
        f"{len(categories)} categories ({fetched_categories} fetched), "
        f"{len(guides)} guides ({fetched_guides} fetched)."
    )
    return catalog


def run_check() -> int:
    from check import main as check_main

    return check_main()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full",
        action="store_true",
        help="Fetch every tool, category, and guide page.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate generated files without fetching.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.check:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        return run_check()
    try:
        sync(full=args.full)
    except SyncError as exc:
        print(f"Sync aborted: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
