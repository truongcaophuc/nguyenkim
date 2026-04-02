"""
Group crawled JSONL into category files for RAGFlow.
Hybrid chunking:
  - Sản phẩm: split each product into 3 chunks (Giới thiệu, Nghiên cứu, FAQ)
  - Articles: split long articles by ## headings
  - Delimiter: `#@#`, each chunk ≤ --max-tokens

Usage:
    python group_by_category.py --input ./output/ecopharma/crawl_results.jsonl --output ./output/ecopharma/grouped
    python group_by_category.py --input ... --output ... --max-tokens 3000
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

MAX_CHARS = 12000  # ~3000 tokens

# Section classification keywords
INTRO_KW = ("là gì", "giới thiệu", "nguồn gốc", "xuất xứ", "thành phần",
            "ingredient", "origin")
RESEARCH_KW = ("nghiên cứu", "hiệu quả", "công dụng", "tác dụng", "có tốt không",
               "phù hợp", "đối tượng", "lợi ích", "cơ chế")
FAQ_KW = ("câu hỏi", "cách sử dụng", "hướng dẫn sử dụng", "hướng dẫn",
          "tác dụng phụ", "giá bao nhiêu", "mua ở đâu", "bảo quản",
          "liều", "lưu ý", "quá liều", "có thai", "cho con bú")


def truncate(text: str, max_chars: int = MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    last_break = cut.rfind("\n\n")
    if last_break > max_chars * 0.7:
        cut = cut[:last_break]
    return cut.rstrip() + "\n\n...(nội dung được rút gọn)"


def clean_content(raw_md: str) -> str:
    """Strip nav/footer noise from raw markdown."""
    lines = []
    started = False
    stop_kw = ("sản phẩm liên quan", "**![ecopharma", "công ty cp",
               "chia sẻ:", "cập nhật lần cuối", "5/5", "icon facebook",
               "chính sách bảo mật", "#### [bác sĩ]", "### review",
               "### thông tin", "### liên kết với chúng tôi", "copyright ©")
    for line in raw_md.split("\n"):
        ls = line.strip()
        ll = ls.lower()
        if ll.startswith("[![") or ll.startswith("[trang chủ") or ll.startswith("* ["):
            continue
        if ls in ("‹", "›") or ll.startswith("](tel:") or re.match(r"^\[\s*\]\(", ls):
            continue
        if any(k in ll for k in stop_kw):
            break
        if not started and ls.startswith("#"):
            started = True
        if started:
            lines.append(line)
    return "\n".join(lines).strip()


def classify_heading(heading_text: str) -> str:
    """Classify a ## heading into intro/research/faq."""
    h = heading_text.lower().strip().strip("#").strip().strip("*").strip()
    if any(k in h for k in FAQ_KW):
        return "faq"
    if any(k in h for k in RESEARCH_KW):
        return "research"
    if any(k in h for k in INTRO_KW):
        return "intro"
    return "intro"  # default to intro for unclassified


def split_content_into_sections(cleaned_md: str) -> dict:
    """Split cleaned product markdown into 3 sections by ## headings."""
    sections = {"intro": [], "research": [], "faq": []}
    current = "intro"

    for line in cleaned_md.split("\n"):
        ls = line.strip()
        # Detect ## heading (but not ### which are sub-headings within a section)
        if ls.startswith("## ") or (ls.startswith("##  ") and "**" in ls):
            current = classify_heading(ls)
        sections[current].append(line)

    return {k: "\n".join(v).strip() for k, v in sections.items()}


def make_product_header(record: dict, guide: str, article_type: str) -> str:
    """Build repeated metadata header for a product chunk."""
    name = record.get("product_name", "") or record.get("title", "")
    brand = record.get("brand", "")
    price = record.get("price", "")
    source = record.get("source", "")
    category = record.get("category", "")
    subcategory = record.get("subcategory", "")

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
    lines.append(f"**Product Name:name_kwd** {name}  ")
    if brand:
        lines.append(f"**Brand:brand_kwd** {brand}  ")
    lines.append(f"**Category:primarycategoryid_kwd** {cat_slug}  ")
    if price_val:
        lines.append(f"**Currency:currency_kwd** {price_cur}  ")
        lines.append(f"**Price:price_flt** {price_val}  ")
    lines.append(f"**Guide:** {guide}  ")
    lines.append(f"**Article Type:** {article_type}  ")
    lines.append(f"**URL:** {source}  ")
    lines.append("")
    return "\n".join(lines)


def format_product(record: dict, max_chars: int = MAX_CHARS) -> list:
    """Format product into 3 chunks: Giới thiệu, Nghiên cứu, FAQ. Returns list of strings."""
    name = record.get("product_name", "") or record.get("title", "")
    source = record.get("source", "")
    description = record.get("description", "")
    images = record.get("images", [])
    variants = record.get("variants", [])
    related = record.get("related_products", [])

    # Clean and split content into 3 sections
    content = record.get("content", "")
    cleaned = clean_content(content) if content else ""
    sections = split_content_into_sections(cleaned)

    chunks = []

    # --- Chunk 1: Giới thiệu ---
    header = make_product_header(record, "Giới thiệu", "Topic")
    body = [header]
    if images:
        body.append(f"![Product Image]({images[0]['src']})")
        body.append("")
    if description:
        body.append(f"**Mô tả:** {description}")
        body.append("")
    if variants:
        body.append("## Available Variants")
        for v in variants:
            entry = f"- {v.get('name', '')}"
            if v.get("url"):
                entry += f" ([link]({v['url']}))"
            body.append(entry)
        body.append("")
    if related:
        body.append("## Related Products")
        for rp in related[:5]:
            entry = f"- [{rp.get('name', '')}]({rp.get('url', '')})"
            if rp.get("price"):
                entry += f" - {rp['price']}"
            body.append(entry)
        body.append("")
    if sections["intro"]:
        body.append("## Giới thiệu")
        body.append(sections["intro"])
    body.append(f"\n[View Product]({source})")
    chunks.append(truncate("\n".join(body), max_chars))

    # --- Chunk 2: Nghiên cứu hiệu quả ---
    if sections["research"]:
        header = make_product_header(record, "Nghiên cứu hiệu quả", "How-to")
        body = [header, "## Nghiên cứu hiệu quả", sections["research"]]
        body.append(f"\n[View Product]({source})")
        chunks.append(truncate("\n".join(body), max_chars))

    # --- Chunk 3: FAQ ---
    if sections["faq"]:
        header = make_product_header(record, "FAQ", "Reference")
        body = [header, "## FAQ", sections["faq"]]
        body.append(f"\n[View Product]({source})")
        chunks.append(truncate("\n".join(body), max_chars))

    return chunks


def format_article(record: dict, max_chars: int = MAX_CHARS) -> list:
    """Format article. Split by ## headings if > max_chars. Returns list of strings."""
    title = record.get("title", "")
    source = record.get("source", "")
    description = record.get("description", "")
    category = record.get("category", "")
    subcategory = record.get("subcategory", "")

    def make_header():
        lines = [f"# {title}", ""]
        if category:
            lines.append(f"**Category:primarycategoryid_kwd** {category}  ")
        if subcategory:
            lines.append(f"**Subcategory:subcategory_kwd** {subcategory}  ")
        lines.append(f"**URL:** {source}  ")
        if description:
            lines.append(f"**Description:** {description}  ")
        lines.append("")
        return "\n".join(lines)

    content = record.get("content", "")
    cleaned = clean_content(content) if content else ""
    header = make_header()

    # Short article → 1 chunk
    full = header + cleaned + f"\n\n[View Page]({source})"
    if len(full) <= max_chars:
        return [full]

    # Long article → split by ## headings
    chunks = []
    current_lines = []
    current_len = len(header)

    for line in cleaned.split("\n"):
        is_heading = line.strip().startswith("## ")

        # If heading and current chunk is big enough, flush
        if is_heading and current_len > max_chars * 0.3 and current_lines:
            chunk_body = "\n".join(current_lines)
            chunks.append(truncate(header + chunk_body + f"\n\n[View Page]({source})", max_chars))
            current_lines = []
            current_len = len(header)

        current_lines.append(line)
        current_len += len(line) + 1

    # Flush remaining
    if current_lines:
        chunk_body = "\n".join(current_lines)
        chunks.append(truncate(header + chunk_body + f"\n\n[View Page]({source})", max_chars))

    return chunks


def build_schema(items: list, category_id: str, category_name: str,
                 category_path: str, is_product: bool = False) -> dict:
    schema = {
        "category_id": category_id,
        "category_name": category_name,
        "category_path": category_path,
        "product_count": len(items),
        "source": "ecopharma",
    }
    if is_product:
        brands = sorted(set(r.get("brand", "") for r in items if r.get("brand")))
        names = sorted(set(r.get("product_name", "") for r in items if r.get("product_name")))
        prices = [r.get("price", "") for r in items if r.get("price")]
        price_vals = []
        for p in prices:
            m = re.match(r"([\d]+)", p.replace(",", "").replace(".", ""))
            if m:
                price_vals.append(float(m.group(1)))
        schema["schema"] = {
            "attributes": [
                {"display_name": "Brand", "es_field": "brand_kwd", "field": "brand",
                 "query_type": "terms", "value_count": len(brands), "values": brands},
                {"display_name": "Name", "es_field": "name_kwd", "field": "name",
                 "query_type": "terms", "value_count": len(names), "values": names},
                {"display_name": "Price", "es_field": "price_flt", "field": "price",
                 "query_type": "range",
                 "min_value": min(price_vals) if price_vals else 0,
                 "max_value": max(price_vals) if price_vals else 0},
            ],
            "auto_generated": True, "version": "1.0",
        }
    return schema


def write_file(output: Path, filename: str, entries: list, metadata: dict = None) -> float:
    content = "\n\n`#@#`\n\n".join(entries)
    filepath = output / filename
    filepath.write_text(content, encoding="utf-8")
    if metadata:
        meta_path = output / (filename.rsplit(".", 1)[0] + ".meta.json")
        meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return filepath.stat().st_size / 1024


PARENT_MAP = {
    "Giới thiệu": "Giới thiệu", "Thương hiệu tập đoàn": "Giới thiệu",
    "Tuyển dụng": "Giới thiệu", "Chuyên gia": "Giới thiệu",
    "Hoạt động xã hội": "Giới thiệu",
    "Hệ thống nhà thuốc": "Hệ thống nhà thuốc",
    "Liên hệ": "Liên hệ",
    "Chính sách bảo mật": "Chính sách", "Chính sách biên tập": "Chính sách",
    "Chính sách vận chuyển": "Chính sách", "Chính sách đổi trả và hoàn tiền": "Chính sách",
    "Chính sách nhân sự": "Chính sách", "Điều khoản sử dụng": "Chính sách",
    "Miễn trừ trách nhiệm": "Chính sách", "Phương thức thanh toán": "Chính sách",
    "Hướng dẫn mua hàng": "Chính sách",
}


def main():
    parser = argparse.ArgumentParser(description="Group crawled data by category for RAGFlow")
    parser.add_argument("--input", required=True, help="Path to crawl_results.jsonl")
    parser.add_argument("--output", required=True, help="Output directory for grouped .md files")
    parser.add_argument("--max-tokens", type=int, default=3000,
                        help="Max tokens per chunk (default: 3000, ~12K chars)")
    args = parser.parse_args()

    max_chars = args.max_tokens * 4
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)

    with open(args.input, encoding="utf-8") as f:
        records = [json.loads(line) for line in f]

    print(f"Total records: {len(records)}")
    print(f"Max tokens per chunk: {args.max_tokens} (~{max_chars} chars)\n")

    # === 1. Sản phẩm: 1 file per brand, 3 chunks per product ===
    products = [r for r in records if r.get("page_type") == "Product" or
                (r.get("category") == "Sản phẩm" and r.get("brand"))]
    brands = defaultdict(list)
    for p in products:
        brands[p.get("brand", "Other").upper()].append(p)

    total_product_chunks = 0
    print("=== Sản phẩm (by brand, 3 chunks/SP) ===")
    for brand_name, items in sorted(brands.items()):
        cat_id = f"san-pham-{re.sub(r'[^a-z0-9]+', '-', brand_name.lower()).strip('-')}"
        meta = build_schema(items, cat_id, f"Sản phẩm - {brand_name}",
                            f"Sản phẩm > {brand_name}", is_product=True)
        entries = []
        for item in items:
            chunks = format_product(item, max_chars)
            entries.extend(chunks)
        total_product_chunks += len(entries)
        filename = f"Sản phẩm - {brand_name}.md"
        size = write_file(output, filename, entries, meta)
        print(f"  {filename:45s} {len(items):2d} SP  {len(entries):3d} chunks  {size:7.1f} KB")

    # === 2. Tin tức: FAQ only ===
    faq = [r for r in records if r.get("category") == "FAQ"]
    meta = build_schema(faq, "faq", "FAQ", "Tin tức > FAQ")
    entries = []
    for item in faq:
        entries.extend(format_article(item, max_chars))
    filename = "Tin tức - FAQ.md"
    size = write_file(output, filename, entries, meta)
    print(f"\n=== Tin tức ===")
    print(f"  {filename:45s} {len(faq):2d} articles  {len(entries):3d} chunks  {size:7.1f} KB")

    # === 3. Giới thiệu, Chính sách, Hệ thống nhà thuốc, Liên hệ ===
    page_groups = defaultdict(list)
    for r in records:
        cat = r.get("category", "").strip()
        parent = PARENT_MAP.get(cat)
        if parent:
            page_groups[parent].append(r)

    print(f"\n=== Khác ===")
    for parent in ("Giới thiệu", "Chính sách", "Hệ thống nhà thuốc", "Liên hệ"):
        items = page_groups.get(parent, [])
        if not items:
            continue
        cat_id = re.sub(r"[^a-z0-9]+", "-", parent.lower()).strip("-")
        meta = build_schema(items, cat_id, parent, parent)
        entries = []
        for item in items:
            entries.extend(format_article(item, max_chars))
        filename = f"{parent}.md"
        size = write_file(output, filename, entries, meta)
        print(f"  {filename:45s} {len(items):2d} articles  {len(entries):3d} chunks  {size:7.1f} KB")

    # === Summary ===
    all_files = sorted(output.glob("*.md"))
    total_kb = sum(f.stat().st_size / 1024 for f in all_files)
    total_chunks = 0
    max_chunk_tokens = 0
    for f in all_files:
        chunks = f.read_text(encoding="utf-8").split("`#@#`")
        total_chunks += len(chunks)
        for c in chunks:
            t = len(c.strip()) // 4
            if t > max_chunk_tokens:
                max_chunk_tokens = t

    print(f"\n{'='*60}")
    print(f"Files: {len(all_files)}, Chunks: {total_chunks}, Size: {total_kb:.0f} KB")
    print(f"Product chunks: {total_product_chunks} (from {len(products)} products)")
    print(f"Max chunk: ~{max_chunk_tokens} tokens")
    print(f"Output: {output}")


if __name__ == "__main__":
    main()
