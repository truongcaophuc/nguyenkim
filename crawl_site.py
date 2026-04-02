"""
Full-site crawler using crawl4ai.
Crawls all internal links, outputs markdown files with metadata for RAGFlow ingestion.

Usage:
    source .venv/bin/activate
    python crawl_site.py --url https://example.com --max-pages 100 --max-depth 3
    python crawl_site.py --url https://example.com --output ./output --format jsonl
"""

import asyncio
import argparse
import hashlib
import json
import re
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, urlunparse, parse_qs, urlencode

from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig, CacheMode
from crawl4ai.deep_crawling import BFSDeepCrawlStrategy
from crawl4ai.content_filter_strategy import PruningContentFilter
from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator


def normalize_url(url: str) -> str:
    """Normalize URL to reduce duplicates (strip tracking params, trailing slash, fragments)."""
    parsed = urlparse(url)
    # Remove fragment
    # Remove common tracking query params
    skip_params = {"utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term",
                   "fbclid", "gclid", "ref", "source"}
    qs = parse_qs(parsed.query, keep_blank_values=False)
    filtered_qs = {k: v for k, v in qs.items() if k.lower() not in skip_params}
    # Sort params for consistency
    clean_query = urlencode(filtered_qs, doseq=True)
    # Normalize path: strip trailing slash (except root)
    path = parsed.path.rstrip("/") or "/"
    return urlunparse((parsed.scheme, parsed.netloc.lower(), path, "", clean_query, ""))


def content_hash(text: str) -> str:
    """Hash content for dedup (first 5000 chars to handle minor footer differences)."""
    # Strip whitespace to ignore layout differences
    clean = re.sub(r"\s+", " ", text[:5000]).strip()
    return hashlib.md5(clean.encode()).hexdigest()


def slugify(url: str) -> str:
    """Convert URL to a safe filename."""
    parsed = urlparse(url)
    path = parsed.path.strip("/").replace("/", "_") or "index"
    slug = re.sub(r"[^a-zA-Z0-9_\-]", "_", f"{parsed.netloc}_{path}")
    return slug[:200]


def parse_jsonld(html: str) -> list:
    """Extract all JSON-LD blocks from HTML."""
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


def extract_categories(result) -> dict:
    """Extract category/subcategory/brand/price from JSON-LD and page structure."""
    category = ""
    subcategory = ""
    breadcrumb = []
    page_type = ""
    brand = ""
    price = ""
    product_name = ""

    html = result.html or ""
    meta = result.metadata if isinstance(result.metadata, dict) else {}
    ld_items = parse_jsonld(html)

    for d in ld_items:
        dtype = d.get("@type", "")
        if isinstance(dtype, list):
            dtype = dtype[0] if dtype else ""

        # BreadcrumbList
        if dtype == "BreadcrumbList":
            items = sorted(d.get("itemListElement", []), key=lambda x: x.get("position", 0) if isinstance(x, dict) else 0)
            bc_names = []
            for item in items:
                if isinstance(item, str):
                    bc_names.append(item)
                elif isinstance(item, dict):
                    item_obj = item.get("item", {})
                    if isinstance(item_obj, str):
                        bc_names.append(item_obj)
                    elif isinstance(item_obj, dict):
                        bc_names.append(item_obj.get("name", "") or item.get("name", ""))
                    else:
                        bc_names.append(item.get("name", ""))
            breadcrumb = bc_names
            # Clean: skip Home, skip duplicates
            bc_clean = []
            seen = set()
            for b in breadcrumb:
                if b.lower() not in ("home", "trang chủ", "") and b not in seen:
                    bc_clean.append(b)
                    seen.add(b)
            if len(bc_clean) >= 1:
                category = bc_clean[0]
            if len(bc_clean) >= 2:
                subcategory = bc_clean[1]

        # Product (WooCommerce)
        elif dtype == "Product":
            product_name = d.get("name", "")
            brand_obj = d.get("brand", {})
            if isinstance(brand_obj, dict):
                brand = brand_obj.get("name", "")
            elif isinstance(brand_obj, str):
                brand = brand_obj
            cat = d.get("category", "")
            if cat and not subcategory:
                subcategory = cat
            # Price
            offers = d.get("offers", {})
            if isinstance(offers, list):
                offers = offers[0] if offers else {}
            if isinstance(offers, dict):
                p = offers.get("price", "")
                cur = offers.get("priceCurrency", "")
                if p:
                    price = f"{p} {cur}".strip()

        # Page type
        if dtype not in ("WebSite", "BreadcrumbList", "Organization", "CreativeWorkSeries", ""):
            if not page_type:
                page_type = dtype

    # For product pages: brand IS the subcategory (e.g., Sản phẩm > JEX)
    if brand:
        subcategory = brand

    # Fallback: infer from URL path segments
    if not category:
        parsed = urlparse(result.url)
        segments = [s for s in parsed.path.strip("/").split("/") if s]
        section_map = {
            "san-pham": "Sản phẩm",
            "benh": "Kiến thức bệnh học",
            "thuoc": "Thuốc",
            "hoat-chat": "Hoạt chất",
            "thao-duoc": "Thảo dược",
            "thuc-pham-chuc-nang": "Thực phẩm chức năng",
            "my-pham": "Mỹ phẩm",
            "co-the-nguoi": "Cơ thể người",
            "vaccine": "Vaccine",
            "virus": "Virus",
            "vi-khuan": "Vi khuẩn",
            "bac-si": "Bác sĩ",
            "benh-vien": "Bệnh viện",
            "tin-tuc-hoat-dong": "Tin tức",
            "faq": "FAQ",
            "khuyen-mai": "Khuyến mãi",
        }
        if segments:
            category = section_map.get(segments[0], segments[0])
        if len(segments) >= 2 and not subcategory:
            subcategory = section_map.get(segments[1], segments[1])

    # og:type as page_type fallback
    if not page_type:
        page_type = meta.get("og:type", "")

    return {
        "category": category,
        "subcategory": subcategory,
        "breadcrumb": breadcrumb,
        "page_type": page_type,
        "brand": brand,
        "price": price,
        "product_name": product_name,
    }


def extract_product_detail(result) -> dict:
    """Extract full product detail: images, variants, related products from a product page."""
    html = result.html or ""
    md = result.markdown.raw_markdown if hasattr(result.markdown, "raw_markdown") else str(result.markdown)
    domain = urlparse(result.url).netloc

    # --- Product images (from result.media, filter site chrome) ---
    images = []
    skip_patterns = ("logo", "hotline", "icon", "favicon", "dmca", "dathongbao",
                     "tinnhiemmang", "i-facebook", "i-twitter", "i-youtube", "tiktok-shop",
                     "dat-hang", "phone_dat")
    if result.media:
        for img in result.media.get("images", []):
            src = img.get("src", "")
            alt = img.get("alt", "")
            if not src or any(s in src.lower() for s in skip_patterns):
                continue
            if domain in src or src.startswith("/"):
                images.append({"src": src, "alt": alt})

    # --- Variants (detect from gallery images + internal links) ---
    # Ecopharma shows variant images (e.g., Wit 15v, Wit 30v, Wit 60v) in gallery
    # and sometimes links to variant pages
    variants = []
    seen_variant = set()

    # Method 1: Detect from gallery images with size/count patterns (e.g., "Wit 30v", "JEX 15 viên")
    # Only match images whose alt contains the brand name
    variant_pattern = re.compile(r"(\d+)\s*(?:v|viên|vien)", re.IGNORECASE)
    product_slug = result.url.rstrip("/").split("/")[-1]
    # Get brand from JSON-LD for filtering
    brand_ld = ""
    for d in parse_jsonld(html):
        if d.get("@type") == "Product":
            b = d.get("brand", {})
            brand_ld = (b.get("name", "") if isinstance(b, dict) else str(b)).lower()
            break
    # Also use slug-based brand (first word of slug)
    brand_slug = product_slug.split("-")[0].lower()

    for img in images:
        alt = img.get("alt", "")
        alt_lower = alt.lower()
        match = variant_pattern.search(alt)
        # Only count as variant if alt mentions the same brand
        if match and (brand_ld and brand_ld.lower() in alt_lower or brand_slug in alt_lower):
            if alt not in seen_variant:
                seen_variant.add(alt)
                variants.append({"name": alt, "image": img["src"]})

    # Method 2: Internal links to sibling products (same brand base slug)
    base_slug = re.sub(r"-?\d+v$", "", product_slug)
    if not base_slug or base_slug == product_slug:
        base_slug = "-".join(product_slug.split("-")[:-1]) if "-" in product_slug else product_slug
    internal_links = result.links.get("internal", []) if result.links else []
    for link in internal_links:
        href = link.get("href", "")
        text = link.get("text", "").strip()
        if not text or "/san-pham/" not in href:
            continue
        link_slug = href.rstrip("/").split("/")[-1]
        link_base = re.sub(r"-?\d+v$", "", link_slug)
        if not link_base or link_base == link_slug:
            link_base = "-".join(link_slug.split("-")[:-1]) if "-" in link_slug else link_slug
        if link_base == base_slug and href.rstrip("/") != result.url.rstrip("/"):
            norm = href.rstrip("/")
            if norm not in seen_variant:
                seen_variant.add(norm)
                variants.append({"name": text, "url": href})

    # --- Related products (from "SẢN PHẨM LIÊN QUAN" section in markdown) ---
    related_products = []
    lines = md.split("\n")
    in_related = False
    for line in lines:
        if re.search(r"sản phẩm liên quan|related product", line, re.IGNORECASE):
            in_related = True
            continue
        if in_related:
            # Extract markdown links: [![Name](img)Name](url)  or [Name](url)
            link_matches = re.findall(
                r'\[(?:!\[([^\]]*)\]\([^)]+\))?([^\]]*)\]\(([^)]+)\)',
                line
            )
            for alt_text, link_text, href in link_matches:
                name = (link_text or alt_text).strip()
                if name and "/san-pham/" in href and href != result.url:
                    related_products.append({"name": name, "url": href})
            # Price line
            price_match = re.search(r"([\d.,]+)\s*VNĐ", line)
            if price_match and related_products:
                related_products[-1]["price"] = price_match.group(0)
            # Stop at footer
            if line.strip().startswith("**![ecopharma") or "CÔNG TY" in line:
                break

    # Deduplicate related
    seen_rel = set()
    unique_related = []
    for rp in related_products:
        key = rp["url"].rstrip("/")
        if key not in seen_rel:
            seen_rel.add(key)
            unique_related.append(rp)

    return {
        "images": images,
        "variants": variants,
        "related_products": unique_related,
    }


def build_metadata(result) -> dict:
    """Extract metadata from a CrawlResult for RAGFlow."""
    parsed = urlparse(result.url)
    meta = result.metadata if isinstance(result.metadata, dict) else {}
    cats = extract_categories(result)

    metadata = {
        "source": result.url,
        "domain": parsed.netloc,
        "path": parsed.path,
        "title": meta.get("title", ""),
        "description": meta.get("description", ""),
        "language": meta.get("language", ""),
        "category": cats["category"],
        "subcategory": cats["subcategory"],
        "brand": cats["brand"],
        "product_name": cats["product_name"],
        "price": cats["price"],
        "breadcrumb": cats["breadcrumb"],
        "page_type": cats["page_type"],
        "depth": meta.get("depth", 0),
        "crawled_at": datetime.now(timezone.utc).isoformat(),
        "links_internal": len(result.links.get("internal", [])) if result.links else 0,
        "links_external": len(result.links.get("external", [])) if result.links else 0,
    }

    # Add product detail for product pages
    if cats["page_type"] == "Product" or "/san-pham/" in parsed.path:
        detail = extract_product_detail(result)
        metadata["images"] = detail["images"]
        metadata["variants"] = detail["variants"]
        metadata["related_products"] = detail["related_products"]

    return metadata


def save_as_markdown(result, metadata: dict, output_dir: Path):
    """Save as .md file with YAML frontmatter (RAGFlow compatible)."""
    filename = slugify(result.url) + ".md"
    filepath = output_dir / filename

    frontmatter_lines = ["---"]
    for k, v in metadata.items():
        frontmatter_lines.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
    frontmatter_lines.append("---\n")

    content = result.markdown.raw_markdown if hasattr(result.markdown, "raw_markdown") else str(result.markdown)

    filepath.write_text(
        "\n".join(frontmatter_lines) + content,
        encoding="utf-8",
    )
    return filepath


def save_as_jsonl(result, metadata: dict, output_file: Path):
    """Append as JSONL (one JSON per line, good for RAGFlow bulk import)."""
    content = result.markdown.raw_markdown if hasattr(result.markdown, "raw_markdown") else str(result.markdown)

    record = {
        **metadata,
        "content": content,
    }

    with open(output_file, "a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def format_product_card(metadata: dict, raw_md: str) -> str:
    """Format product page as structured product card for RAGFlow."""
    name = metadata.get("product_name", "") or metadata.get("title", "")
    brand = metadata.get("brand", "")
    category = metadata.get("category", "")
    subcategory = metadata.get("subcategory", "")
    price = metadata.get("price", "")
    breadcrumb = metadata.get("breadcrumb", [])
    images = metadata.get("images", [])
    variants = metadata.get("variants", [])
    related = metadata.get("related_products", [])

    cat_slug = "-".join(filter(None, [
        re.sub(r"[^a-z0-9]+", "-", category.lower()).strip("-"),
        re.sub(r"[^a-z0-9]+", "-", subcategory.lower()).strip("-"),
    ]))

    price_val, price_cur = "", "VND"
    if price:
        m = re.match(r"([\d.,]+)\s*(\w+)?", price)
        if m:
            price_val, price_cur = m.group(1), m.group(2) or "VND"

    lines = [f"# {name}", ""]

    # Product Info
    lines.append("## Product Info")
    lines.append(f"**Product Name:name_kwd** {name}  ")
    if brand:
        lines.append(f"**Brand:brand_kwd** {brand}  ")
    lines.append(f"**Category:primarycategoryid_kwd** {cat_slug}  ")
    lines.append(f"**Currency:currency_kwd** {price_cur}  ")
    if price_val:
        lines.append(f"**Price:price_flt** {price_val}  ")
    if breadcrumb:
        lines.append(f"**Breadcrumb** {' > '.join(breadcrumb)}  ")
    lines.append("")

    # Image
    if images:
        lines.append(f"![Product Image]({images[0]['src']})")
        lines.append("")

    # Description - extract main content only
    lines.append("## Description")
    desc_lines = []
    stop_kw = ("sản phẩm liên quan", "**![ecopharma", "công ty cp",
               "chia sẻ:", "cập nhật lần cuối", "5/5", "icon facebook")
    started = False
    for line in raw_md.split("\n"):
        ls = line.strip()
        ll = ls.lower()
        # Stop at footer/related section
        if any(k in ll for k in stop_kw):
            break
        # Skip noise lines
        if ls in ("‹", "›", "") or ll.startswith("](tel:") or ll.startswith("[!["):
            continue
        if ll.startswith("[trang chủ") or ll.startswith("* [") or ll.startswith("[ ]"):
            continue
        # Skip standalone image gallery lines (just ![alt](url) with no text)
        if re.match(r"^!\[.*\]\(.*\)$", ls):
            continue
        # Skip empty link lines [](url)
        if re.match(r"^\[\s*\]\(", ls):
            continue
        # Start from second heading (## = actual content, skip # title)
        if not started and ls.startswith("## "):
            started = True
        if started:
            desc_lines.append(line)
    desc = "\n".join(desc_lines).strip()
    lines.append(desc[:5000] + ("\n...(truncated)" if len(desc) > 5000 else ""))
    lines.append("--")

    # Variants
    if variants:
        lines.append("## Available Variants")
        for v in variants:
            vn = v.get("name", "")
            vu = v.get("url", "")
            entry = f"- {vn}"
            if vu:
                entry += f" - [link]({vu})"
            lines.append(entry)
        lines.append("")

    # Specifications
    lines.append("## Specifications")
    if brand:
        lines.append(f"- **Brand:var_brand_kwd** {brand}")
    if category:
        lines.append(f"- **Category** {category}")
    lines.append("")

    # Related
    if related:
        lines.append("## Related Products")
        for rp in related[:5]:
            entry = f"- [{rp.get('name','')}]({rp.get('url','')})"
            if rp.get("price"):
                entry += f" - {rp['price']}"
            lines.append(entry)
        lines.append("")

    lines += ["---", f"[View Product]({metadata.get('source', '')})"]
    return "\n".join(lines)


async def crawl_site(
    url: str,
    output_dir: str = "./output",
    max_depth: int = 3,
    max_pages: int = 100,
    output_format: str = "markdown",
    include_external: bool = False,
):
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)

    browser_cfg = BrowserConfig(
        headless=False,
        verbose=False,
        use_managed_browser=True,
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    )

    md_generator = DefaultMarkdownGenerator(
        content_filter=PruningContentFilter(
            threshold=0.48,
            threshold_type="fixed",
        )
    )

    deep_strategy = BFSDeepCrawlStrategy(
        max_depth=max_depth,
        include_external=include_external,
        max_pages=max_pages,
    )

    run_cfg = CrawlerRunConfig(
        cache_mode=CacheMode.BYPASS,
        deep_crawl_strategy=deep_strategy,
        markdown_generator=md_generator,
        stream=True,
        verbose=True,
        page_timeout=60000,
        delay_before_return_html=5.0,
        magic=True,
        scan_full_page=True,
        ignore_body_visibility=True,
        wait_for="css:body *",
    )

    jsonl_file = output_path / "crawl_results.jsonl" if output_format == "jsonl" else None
    all_links = []
    crawled = 0
    skipped_dedup = 0
    seen_urls = set()       # URL-level dedup (after normalization)
    seen_content = set()    # Content-level dedup (hash of markdown)

    print(f"Starting crawl: {url}")
    print(f"  max_depth={max_depth}, max_pages={max_pages}, format={output_format}")
    print(f"  output: {output_path.resolve()}\n")

    async with AsyncWebCrawler(config=browser_cfg) as crawler:
        async for result in await crawler.arun(url=url, config=run_cfg):
            if not result.success:
                print(f"  [FAIL] {result.url} - {result.error_message}")
                continue

            # --- Dedup: URL normalization ---
            norm_url = normalize_url(result.url)
            if norm_url in seen_urls:
                skipped_dedup += 1
                print(f"  [DEDUP-URL] {result.url}")
                continue
            seen_urls.add(norm_url)

            # --- Dedup: content hash ---
            raw_md = result.markdown.raw_markdown if hasattr(result.markdown, "raw_markdown") else str(result.markdown)
            c_hash = content_hash(raw_md)
            if c_hash in seen_content:
                skipped_dedup += 1
                print(f"  [DEDUP-CONTENT] {result.url}")
                continue
            seen_content.add(c_hash)

            crawled += 1
            metadata = build_metadata(result)

            # Collect links
            if result.links:
                for link in result.links.get("internal", []):
                    all_links.append({"type": "internal", "href": link.get("href", ""), "from": result.url})
                for link in result.links.get("external", []):
                    all_links.append({"type": "external", "href": link.get("href", ""), "from": result.url})

            # Save content
            if output_format == "jsonl":
                save_as_jsonl(result, metadata, jsonl_file)
            else:
                is_product = metadata.get("page_type") == "Product" or "/san-pham/" in metadata.get("path", "")
                if is_product and metadata.get("product_name"):
                    # Product card format
                    card = format_product_card(metadata, raw_md)
                    fp = output_path / (slugify(result.url) + ".md")
                    fp.write_text(card, encoding="utf-8")
                else:
                    # Regular markdown with frontmatter
                    fp = save_as_markdown(result, metadata, output_path)

            content_len = len(result.markdown.raw_markdown) if hasattr(result.markdown, "raw_markdown") else 0
            print(f"  [{crawled:3d}] {result.url} ({content_len} chars)")

    # Save link map
    links_file = output_path / "all_links.json"
    with open(links_file, "w", encoding="utf-8") as f:
        json.dump(all_links, f, ensure_ascii=False, indent=2)

    # Save crawl summary
    summary = {
        "start_url": url,
        "pages_crawled": crawled,
        "skipped_dedup": skipped_dedup,
        "total_links_found": len(all_links),
        "internal_links": len([l for l in all_links if l["type"] == "internal"]),
        "external_links": len([l for l in all_links if l["type"] == "external"]),
        "crawled_at": datetime.now(timezone.utc).isoformat(),
        "config": {
            "max_depth": max_depth,
            "max_pages": max_pages,
            "output_format": output_format,
        },
    }
    summary_file = output_path / "crawl_summary.json"
    with open(summary_file, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)

    print(f"\nDone! Crawled {crawled} pages (skipped {skipped_dedup} duplicates).")
    print(f"  Links found: {summary['internal_links']} internal, {summary['external_links']} external")
    print(f"  Output: {output_path.resolve()}")
    print(f"  Links map: {links_file}")
    print(f"  Summary: {summary_file}")


def main():
    parser = argparse.ArgumentParser(description="Crawl a website and export markdown for RAGFlow")
    parser.add_argument("--url", required=True, help="Starting URL to crawl")
    parser.add_argument("--output", default="./output", help="Output directory (default: ./output)")
    parser.add_argument("--max-depth", type=int, default=3, help="Max crawl depth (default: 3)")
    parser.add_argument("--max-pages", type=int, default=100, help="Max pages to crawl (default: 100)")
    parser.add_argument("--format", choices=["markdown", "jsonl"], default="markdown",
                        help="Output format: markdown (separate .md files) or jsonl (single file)")
    parser.add_argument("--include-external", action="store_true", help="Also follow external links")
    args = parser.parse_args()

    asyncio.run(crawl_site(
        url=args.url,
        output_dir=args.output,
        max_depth=args.max_depth,
        max_pages=args.max_pages,
        output_format=args.format,
        include_external=args.include_external,
    ))


if __name__ == "__main__":
    main()
