"""
Simple website crawler using requests + BeautifulSoup (no browser automation).
For sites that block Playwright/Selenium but allow normal HTTP requests.

Usage:
    python crawl_requests.py --url https://www.nguyenkim.com/ --max-pages 500 --max-depth 3
"""

import asyncio
import argparse
import hashlib
import json
import re
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse, urljoin, parse_qs, urlencode
from concurrent.futures import ThreadPoolExecutor

import requests
from bs4 import BeautifulSoup


def normalize_url(url: str) -> str:
    parsed = urlparse(url)
    skip_params = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
                   "fbclid", "gclid", "ref", "source"}
    qs = parse_qs(parsed.query, keep_blank_values=False)
    filtered_qs = {k: v for k, v in qs.items() if k.lower() not in skip_params}
    clean_query = urlencode(filtered_qs, doseq=True)
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme, parsed.netloc.lower(), path, "", clean_query, ""))


def content_hash(text: str) -> str:
    clean = re.sub(r"\s+", " ", text[:5000]).strip()
    return hashlib.md5(clean.encode()).hexdigest()


def extract_specs_table(soup: BeautifulSoup) -> list:
    """Extract product specification rows from HTML tables."""
    specs = []
    seen = set()
    for table in soup.find_all("table"):
        for row in table.find_all("tr"):
            cells = [td.get_text(strip=True) for td in row.find_all(["td", "th"])]
            # Spec rows typically have 2 cells: label | value
            if len(cells) == 2 and cells[0] and cells[1]:
                key = cells[0].rstrip(":").strip()
                val = cells[1].strip()
                if key and val and key not in seen:
                    seen.add(key)
                    specs.append((key, val))
    return specs


def html_to_markdown(soup: BeautifulSoup, url: str, metadata: dict) -> str:
    """Convert HTML to markdown, enriched with JSON-LD data and specs table."""
    is_product = metadata.get("page_type") == "Product"
    lines = []

    if is_product and metadata.get("product_name"):
        # --- Product page: structured format ---
        name = metadata["product_name"]
        lines.append(f"# {name}\n")

        # Product info block
        if metadata.get("brand"):
            lines.append(f"**Thương hiệu:** {metadata['brand']}  ")
        if metadata.get("category"):
            lines.append(f"**Danh mục:** {metadata['category']}  ")
        if metadata.get("price"):
            lines.append(f"**Giá:** {metadata['price']}  ")
        if metadata.get("product_sku"):
            lines.append(f"**SKU:** {metadata['product_sku']}  ")
        if metadata.get("rating"):
            lines.append(f"**Đánh giá:** {metadata['rating']}  ")
        if metadata.get("product_image"):
            lines.append(f"\n![{name}]({metadata['product_image']})\n")

        # Description from JSON-LD
        if metadata.get("product_description"):
            lines.append("\n## Mô tả sản phẩm\n")
            lines.append(metadata["product_description"].strip() + "\n")

        # Specs table
        specs = extract_specs_table(soup)
        if specs:
            lines.append("\n## Thông số kỹ thuật\n")
            for key, val in specs:
                lines.append(f"- **{key}:** {val}")
            lines.append("")

        lines.append(f"\n[Xem sản phẩm]({url})")

    else:
        # --- Non-product page: general extraction ---
        # Remove noise tags
        for tag in soup.find_all(["script", "style", "nav", "footer", "noscript", "iframe"]):
            tag.decompose()

        title = soup.find("title")
        if title:
            lines.append(f"# {title.get_text(strip=True)}\n")

        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc and meta_desc.get("content"):
            lines.append(f"> {meta_desc['content']}\n")

        main = soup.find("main") or soup.find("article") or soup.find("div", {"id": "content"}) or soup.find("body")
        if main:
            for el in main.find_all(["h1", "h2", "h3", "h4", "p", "li"]):
                text = el.get_text(strip=True)
                if not text or len(text) < 3:
                    continue
                if el.name == "h1":
                    lines.append(f"\n# {text}\n")
                elif el.name == "h2":
                    lines.append(f"\n## {text}\n")
                elif el.name == "h3":
                    lines.append(f"\n### {text}\n")
                elif el.name == "h4":
                    lines.append(f"\n#### {text}\n")
                elif el.name == "li":
                    lines.append(f"- {text}")
                elif el.name == "p":
                    lines.append(f"{text}\n")

    # Deduplicate consecutive identical lines
    result = []
    for line in lines:
        if not result or line != result[-1]:
            result.append(line)

    return "\n".join(result)


def extract_links(soup: BeautifulSoup, base_url: str) -> tuple:
    """Extract internal and external links."""
    parsed_base = urlparse(base_url)
    internal = []
    external = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue

        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)

        # Only http/https
        if parsed.scheme not in ("http", "https"):
            continue

        text = a.get_text(strip=True)
        link_info = {"href": full_url, "text": text}

        if parsed.netloc == parsed_base.netloc:
            internal.append(link_info)
        else:
            external.append(link_info)

    return internal, external


def parse_jsonld(html: str) -> list:
    blocks = re.findall(
        r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
        html, re.DOTALL
    )
    results = []
    for block in blocks:
        try:
            d = json.loads(block)
            if isinstance(d, dict):
                results.append(d)
            elif isinstance(d, list):
                results.extend([x for x in d if isinstance(x, dict)])
        except (json.JSONDecodeError, TypeError):
            continue
    return results


def extract_metadata(html: str, url: str, soup: BeautifulSoup) -> dict:
    parsed = urlparse(url)
    meta = {}
    # OG tags + meta
    for tag in soup.find_all("meta"):
        name = tag.get("property") or tag.get("name", "")
        content = tag.get("content", "")
        if name and content:
            meta[name] = content

    title = soup.find("title")
    title_text = title.get_text(strip=True) if title else ""

    # JSON-LD
    ld_items = parse_jsonld(html)
    category = ""
    brand = ""
    price = ""
    product_name = ""
    product_description = ""
    product_image = ""
    product_sku = ""
    rating = ""
    page_type = ""

    for d in ld_items:
        dtype = d.get("@type", "")
        if isinstance(dtype, list):
            dtype = dtype[0] if dtype else ""

        if dtype == "BreadcrumbList":
            items = d.get("itemListElement", [])
            bc = []
            for item in items:
                if isinstance(item, str):
                    bc.append(item)
                elif isinstance(item, dict):
                    # Prefer "name" field directly on the ListItem
                    name = item.get("name", "")
                    if not name:
                        item_obj = item.get("item", {})
                        if isinstance(item_obj, str):
                            name = item_obj
                        elif isinstance(item_obj, dict):
                            name = item_obj.get("name", "")
                    bc.append(name)
            category = " > ".join([b for b in bc if b and b.lower() not in ("home", "trang chủ", "")])

        elif dtype == "Product":
            product_name = d.get("name", "")
            product_description = d.get("description", "")
            product_image = d.get("image", [])
            if isinstance(product_image, list):
                product_image = product_image[0] if product_image else ""
            product_sku = d.get("sku", "")
            brand_obj = d.get("brand", {})
            brand = brand_obj.get("name", "") if isinstance(brand_obj, dict) else str(brand_obj)
            offers = d.get("offers", {})
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            if isinstance(offers, dict):
                p = offers.get("price", "")
                cur = offers.get("priceCurrency", "VND")
                if p:
                    price = f"{p} {cur}"
            rating_obj = d.get("aggregateRating", {})
            rating = ""
            if isinstance(rating_obj, dict) and rating_obj.get("ratingValue"):
                rating = f"{rating_obj['ratingValue']}/5 ({rating_obj.get('reviewCount', 0)} đánh giá)"

        if dtype and dtype not in ("WebSite", "BreadcrumbList", "Organization", ""):
            if not page_type:
                page_type = dtype

    return {
        "source": url,
        "domain": parsed.netloc,
        "path": parsed.path,
        "title": title_text,
        "description": meta.get("description", ""),
        "category": category,
        "brand": brand,
        "product_name": product_name,
        "product_description": product_description,
        "product_image": product_image,
        "product_sku": product_sku,
        "price": price,
        "rating": rating,
        "page_type": page_type,
        "crawled_at": datetime.now(timezone.utc).isoformat(),
    }


def fetch_page(url: str, session: requests.Session) -> tuple:
    """Fetch a page and return (url, html, status_code) or None on failure."""
    try:
        r = session.get(url, timeout=15)
        if r.status_code == 200 and len(r.text) > 200:
            return (url, r.text, r.status_code)
        else:
            return (url, None, r.status_code)
    except Exception as e:
        return (url, None, str(e))


def crawl_site(
    url: str,
    output_dir: str = "./output",
    max_depth: int = 3,
    max_pages: int = 100,
    delay: float = 0.5,
):
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    jsonl_file = output_path / "crawl_results.jsonl"

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate, br",
    })

    seen_urls = set()
    seen_content = set()
    all_links = []
    crawled = 0
    skipped = 0

    # BFS queue: (url, depth)
    queue = [(normalize_url(url), 0)]
    seen_urls.add(normalize_url(url))

    print(f"Starting crawl: {url}")
    print(f"  max_depth={max_depth}, max_pages={max_pages}, delay={delay}s")
    print(f"  output: {output_path.resolve()}\n")

    while queue and crawled < max_pages:
        current_url, depth = queue.pop(0)

        # Fetch
        _, html, status = fetch_page(current_url, session)
        if not html:
            print(f"  [FAIL] {current_url} (status={status})")
            continue

        # Content dedup
        c_hash = content_hash(html)
        if c_hash in seen_content:
            skipped += 1
            print(f"  [DEDUP] {current_url}")
            continue
        seen_content.add(c_hash)

        # Parse
        soup = BeautifulSoup(html, "lxml")
        metadata = extract_metadata(html, current_url, soup)
        markdown = html_to_markdown(soup, current_url, metadata)

        # Extract links
        internal, external = extract_links(soup, current_url)
        metadata["links_internal"] = len(internal)
        metadata["links_external"] = len(external)

        for link in internal:
            all_links.append({"type": "internal", "href": link["href"], "from": current_url})
        for link in external:
            all_links.append({"type": "external", "href": link["href"], "from": current_url})

        # Save
        record = {**metadata, "content": markdown}
        with open(jsonl_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")

        crawled += 1
        print(f"  [{crawled:3d}] {current_url} ({len(markdown)} chars, {len(internal)} links)")

        # Enqueue internal links (BFS)
        if depth < max_depth:
            for link in internal:
                norm = normalize_url(link["href"])
                if norm not in seen_urls:
                    seen_urls.add(norm)
                    queue.append((norm, depth + 1))

        # Polite delay
        if delay > 0:
            time.sleep(delay)

    # Save links + summary
    with open(output_path / "all_links.json", "w", encoding="utf-8") as f:
        json.dump(all_links, f, ensure_ascii=False, indent=2)

    summary = {
        "start_url": url,
        "pages_crawled": crawled,
        "skipped_dedup": skipped,
        "total_links_found": len(all_links),
        "crawled_at": datetime.now(timezone.utc).isoformat(),
        "config": {"max_depth": max_depth, "max_pages": max_pages},
    }
    with open(output_path / "crawl_summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"\nDone! Crawled {crawled} pages (skipped {skipped} duplicates).")
    print(f"  Output: {output_path.resolve()}")


def main():
    parser = argparse.ArgumentParser(description="Crawl website using requests (no browser)")
    parser.add_argument("--url", required=True, help="Starting URL")
    parser.add_argument("--output", default="./output", help="Output directory")
    parser.add_argument("--max-depth", type=int, default=3)
    parser.add_argument("--max-pages", type=int, default=100)
    parser.add_argument("--delay", type=float, default=0.5, help="Delay between requests (seconds)")
    args = parser.parse_args()

    crawl_site(
        url=args.url,
        output_dir=args.output,
        max_depth=args.max_depth,
        max_pages=args.max_pages,
        delay=args.delay,
    )


if __name__ == "__main__":
    main()
