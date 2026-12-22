#!/usr/bin/env python3
"""Validate generated catalog files."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent.parent
DATA_PATH = ROOT / "data" / "tools.json"
README_PATH = ROOT / "README.md"
LINK_RE = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001FAFF"
    "\U00002700-\U000027BF"
    "\U0001F1E6-\U0001F1FF"
    "]+"
)
TRACKING_RE = re.compile(r"(?:[?&](?:utm_[^=]+|gclid|fbclid|ref)=)", re.IGNORECASE)


def fail(message: str) -> None:
    print(f"CHECK FAILED: {message}", file=sys.stderr)


def valid_http_url(url: str) -> bool:
    parsed = urlsplit(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def main() -> int:
    errors: list[str] = []

    if not DATA_PATH.exists():
        errors.append(f"Missing {DATA_PATH.relative_to(ROOT)}")
        catalog = None
    else:
        try:
            catalog = json.loads(DATA_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            errors.append(f"data/tools.json is not valid JSON: {exc}")
            catalog = None

    if not README_PATH.exists():
        errors.append("Missing README.md")
        readme = ""
    else:
        readme = README_PATH.read_text(encoding="utf-8")

    if "\u2014" in readme:
        errors.append("README.md contains an em dash")

    if catalog is not None:
        if not isinstance(catalog, dict):
            errors.append("data/tools.json must be a JSON object")
        else:
            tools = catalog.get("tools")
            categories = catalog.get("categories")
            guides = catalog.get("guides")
            if not isinstance(tools, list) or not tools:
                errors.append("data/tools.json must contain a non-empty tools list")
                tools = []
            if not isinstance(categories, list) or not categories:
                errors.append("data/tools.json must contain a non-empty categories list")
                categories = []
            if not isinstance(guides, list) or not guides:
                errors.append("data/tools.json must contain a non-empty guides list")
                guides = []

            category_slugs = set()
            for category in categories:
                if not isinstance(category, dict):
                    errors.append("Each category must be an object")
                    continue
                name = str(category.get("name") or "").strip()
                slug = str(category.get("slug") or "").strip()
                if not name or not slug:
                    errors.append("Each category must have a non-empty name and slug")
                category_slugs.add(slug)

            tools_by_category = {slug: 0 for slug in category_slugs}
            seen_slugs: set[str] = set()
            for tool in tools:
                if not isinstance(tool, dict):
                    errors.append("Each tool must be an object")
                    continue
                slug = str(tool.get("slug") or "").strip()
                name = str(tool.get("name") or "").strip()
                summary = str(tool.get("summary") or "").strip()
                category_slug = str(tool.get("category_slug") or "").strip()
                if not slug or not name or not summary:
                    errors.append(f"Tool is missing name, slug, or summary: {tool!r}")
                if slug in seen_slugs:
                    errors.append(f"Duplicate tool slug: {slug}")
                seen_slugs.add(slug)
                if category_slug not in category_slugs:
                    errors.append(f"Tool {slug} has unknown category {category_slug}")
                else:
                    tools_by_category[category_slug] += 1
                hackingtools_url = str(tool.get("hackingtools_url") or "")
                if hackingtools_url != f"https://hackingtools.ai/tools/{slug}":
                    errors.append(f"Tool {slug} has unexpected hackingtools_url")
                official_url = tool.get("official_url")
                if official_url:
                    if not valid_http_url(str(official_url)):
                        errors.append(f"Tool {slug} has invalid official_url")
                    if TRACKING_RE.search(str(official_url)):
                        errors.append(f"Tool {slug} official_url contains tracking parameters")
                pricing = tool.get("pricing")
                if pricing not in {None, "free", "freemium", "paid"}:
                    errors.append(f"Tool {slug} has unexpected pricing value {pricing!r}")
                open_source = tool.get("open_source")
                if open_source not in {True, False, None}:
                    errors.append(f"Tool {slug} has unexpected open_source value")

            for slug, count in tools_by_category.items():
                if count == 0:
                    errors.append(f"Category {slug} is empty")

            for guide in guides:
                if not isinstance(guide, dict):
                    errors.append("Each guide must be an object")
                    continue
                if not str(guide.get("title") or "").strip() or not str(guide.get("url") or "").strip():
                    errors.append("Each guide must have a title and url")

            if readme:
                expected_count = f"Tools: {len(tools)}."
                if expected_count not in readme:
                    errors.append("README.md tool count does not match data/tools.json")

    if readme:
        if not readme.startswith(
            "# Hacking Tools: Curated Cybersecurity and Penetration Testing Tools\n"
        ):
            errors.append("README.md is missing the required H1")
        for line in readme.splitlines():
            heading = HEADING_RE.match(line)
            if heading and EMOJI_RE.search(heading.group(2)):
                errors.append(f"Heading contains an emoji: {line}")
        for text, url in LINK_RE.findall(readme):
            if not text.strip():
                errors.append(f"Markdown link has empty text: {url}")
            if url.startswith("#"):
                continue
            if url.startswith("data/") or url in {
                "LICENSE",
                "LICENSE-CODE",
                "CONTRIBUTING.md",
                "llms.txt",
            }:
                target = ROOT / url
                if not target.exists():
                    errors.append(f"Relative link target is missing: {url}")
                continue
            if not valid_http_url(url):
                errors.append(f"Markdown link is not a clean URL: [{text}]({url})")
            if TRACKING_RE.search(url):
                errors.append(f"Markdown link contains tracking parameters: {url}")

        required_sections = [
            "## Table of Contents",
            "## Guides and Comparisons",
            "## Machine-readable data",
            "## Contributing",
            "## Legal and authorized use",
            "## License",
        ]
        for section in required_sections:
            if section not in readme:
                errors.append(f"README.md is missing section {section}")
        if "https://hackingtools.ai/newsletter" not in readme:
            errors.append("README.md is missing the newsletter link")

    extra_docs = [
        ROOT / "CONTRIBUTING.md",
        ROOT / "llms.txt",
        ROOT / "LICENSE-CODE",
    ]
    for path in extra_docs:
        if path.exists() and "\u2014" in path.read_text(encoding="utf-8"):
            errors.append(f"{path.name} contains an em dash")

    if errors:
        for message in errors:
            fail(message)
        return 1

    print("Validation passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
