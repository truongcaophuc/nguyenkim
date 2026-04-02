"""
Group crawled Nguyễn Kim JSONL into category files for RAGFlow.

Grouping strategy:
  - Products: group by category level 1 (Điện Lạnh, Điện Tử, Gia Dụng...)
  - Articles/Blog: group into "Tin tức"
  - Policy/FAQ/Contact: group into "Hỗ trợ khách hàng"
  - Delimiter: `#@#` between entries, each ≤ --max-tokens

Usage:
    python group_nguyenkim.py --input ./output/nguyenkim/crawl_results.jsonl --output ./output/nguyenkim/grouped
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

MAX_CHARS = 12000  # ~3000 tokens


def truncate(text: str, max_chars: int = MAX_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    last_break = cut.rfind("\n\n")
    if last_break > max_chars * 0.7:
        cut = cut[:last_break]
    return cut.rstrip() + "\n\n...(nội dung được rút gọn)"


# Pages to classify as "Hỗ trợ khách hàng"
SUPPORT_PATHS = {
    "cau-hoi-thuong-gap", "lien-he", "chinh-sach-dich-vu-khach-hang",
    "chinh-sach-bao-mat-thong-tin-ca-nhan", "chinh-sach-dich-vu-khach-hang-vuot-troi",
    "quy-trinh-bao-hanh-tai-nguyen-kim", "dieu-khoan-va-dieu-kien-tra-gop-vi",
    "bang-gia-dich-vu-lap-dat",
}

# Paths to skip entirely (login, index, flash sale, etc.)
SKIP_PATHS = {
    "login", "index.php", "tra-cuu", "flashsale", "uu-dai-doi-tac",
    "doc-quyen-online", "tang1001demtiendien", "khuyen-mai-dich-vu-nguyen-kim",
    "giai-phap-doanh-nghiep",
}


def classify_record(record: dict) -> tuple:
    """Classify a record into (group_name, sub_group). Returns (None, None) to skip."""
    path = record.get("path", "").strip("/").replace(".html", "")
    category = record.get("category", "")
    page_type = record.get("page_type", "")

    # Skip noise pages
    if path in SKIP_PATHS or path == "":
        return None, None

    # Support/policy pages
    if path in SUPPORT_PATHS:
        return "Hỗ trợ khách hàng", path

    # Blog/articles
    cat_top = category.split(" > ")[0] if category else ""
    if cat_top == "Tin tức mới, kinh nghiệm hay":
        return "Tin tức & Hướng dẫn", cat_top

    # Hướng dẫn articles (by path)
    if path.startswith("huong-dan-"):
        return "Tin tức & Hướng dẫn", "Hướng dẫn"

    # Products with category
    if page_type == "Product" and cat_top:
        return cat_top, category

    # Products without category (listing pages)
    if page_type == "Product" and not cat_top:
        return None, None  # skip category listing pages without content

    # Remaining pages with category
    if cat_top:
        return cat_top, category

    # Blog page, store locator, etc.
    if "blog" in path:
        return "Tin tức & Hướng dẫn", "Blog"
    if "cac-trung-tam" in path:
        return "Hỗ trợ khách hàng", "Hệ thống cửa hàng"

    return None, None


def format_product_entry(record: dict, max_chars: int) -> str:
    """Format a product record as a single chunk."""
    content = record.get("content", "").strip()
    if content:
        return truncate(content, max_chars)

    # Fallback: build from metadata
    name = record.get("product_name", "") or record.get("title", "")
    lines = [f"# {name}"]
    if record.get("brand"):
        lines.append(f"**Thương hiệu:** {record['brand']}")
    if record.get("price"):
        lines.append(f"**Giá:** {record['price']}")
    if record.get("description"):
        lines.append(f"\n{record['description']}")
    lines.append(f"\n[Xem sản phẩm]({record.get('source', '')})")
    return truncate("\n".join(lines), max_chars)


def format_article_entry(record: dict, max_chars: int) -> list:
    """Format an article. Split if > max_chars. Returns list of chunks."""
    content = record.get("content", "").strip()
    title = record.get("title", "")
    source = record.get("source", "")

    if not content:
        content = f"# {title}\n\n{record.get('description', '')}\n\n[Xem trang]({source})"

    # Short → 1 chunk
    if len(content) <= max_chars:
        return [content]

    # Long → split by ## headings
    chunks = []
    header = f"# {title}\n**URL:** {source}\n\n"
    current_lines = []
    current_len = len(header)

    for line in content.split("\n"):
        is_heading = line.strip().startswith("## ")
        if is_heading and current_len > max_chars * 0.3 and current_lines:
            chunks.append(truncate(header + "\n".join(current_lines), max_chars))
            current_lines = []
            current_len = len(header)
        current_lines.append(line)
        current_len += len(line) + 1

    if current_lines:
        chunks.append(truncate(header + "\n".join(current_lines), max_chars))

    return chunks


def build_meta(group_name: str, items: list, is_product: bool = False) -> dict:
    """Build sidecar .meta.json for RAGFlow."""
    import unicodedata
    # Normalize Vietnamese → ASCII (Điện Lạnh → dien-lanh)
    nfkd = unicodedata.normalize("NFKD", group_name.lower())
    ascii_name = "".join(c for c in nfkd if not unicodedata.combining(c))
    ascii_name = ascii_name.replace("đ", "d")
    cat_id = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")
    meta = {
        "category_id": cat_id,
        "category_name": group_name,
        "item_count": len(items),
        "source": "nguyenkim",
    }
    if is_product:
        brands = sorted(set(r.get("brand", "") for r in items if r.get("brand")))
        prices = []
        for r in items:
            p = r.get("price", "")
            # Extract number before "VND" — e.g. "7390000 VND" → 7390000
            m = re.match(r"([\d]+)", p) if p else None
            if m:
                prices.append(float(m.group(1)))
        meta["schema"] = {
            "attributes": [
                {"display_name": "Brand", "field": "brand", "values": brands},
                {"display_name": "Price", "field": "price",
                 "min": min(prices) if prices else 0,
                 "max": max(prices) if prices else 0},
            ],
        }
    return meta


def write_file(output: Path, filename: str, entries: list, metadata: dict = None) -> float:
    content = "\n\n`#@#`\n\n".join(entries)
    filepath = output / filename
    filepath.write_text(content, encoding="utf-8")
    if metadata:
        meta_path = output / (filename.rsplit(".", 1)[0] + ".meta.json")
        meta_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
    return filepath.stat().st_size / 1024


def main():
    parser = argparse.ArgumentParser(description="Group Nguyễn Kim data by category for RAGFlow")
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

    # Classify all records
    groups = defaultdict(list)
    skipped = 0
    for r in records:
        group, _ = classify_record(r)
        if group:
            groups[group].append(r)
        else:
            skipped += 1

    print(f"Skipped: {skipped} (noise/empty pages)\n")

    # Product categories
    product_groups = ["Điện Lạnh", "Điện Tử", "Gia Dụng", "Laptop - Vi Tính",
                      "Điện Thoại - Máy Tính Bảng", "Sản Phẩm Phụ Kiện",
                      "Thiết Bị Văn Phòng", "Mẹ Và Bé", "Phụ Kiện - Thiết Bị Số",
                      "Sức Khỏe Và Làm Đẹp", "Công Cụ Dụng Cụ", "Apple",
                      "Máy Ảnh - Quay Phim"]

    total_chunks = 0

    # === Products by category ===
    print("=== Sản phẩm (by category) ===")
    for cat in product_groups:
        items = groups.pop(cat, [])
        if not items:
            continue
        meta = build_meta(cat, items, is_product=True)
        entries = []
        for item in items:
            entries.append(format_product_entry(item, max_chars))
        total_chunks += len(entries)
        filename = f"{cat}.md"
        size = write_file(output, filename, entries, meta)
        print(f"  {filename:45s} {len(items):3d} SP  {len(entries):3d} chunks  {size:7.1f} KB")

    # === Articles ===
    print("\n=== Tin tức & Hướng dẫn ===")
    items = groups.pop("Tin tức & Hướng dẫn", [])
    if items:
        meta = build_meta("Tin tức & Hướng dẫn", items)
        entries = []
        for item in items:
            entries.extend(format_article_entry(item, max_chars))
        total_chunks += len(entries)
        filename = "Tin tức & Hướng dẫn.md"
        size = write_file(output, filename, entries, meta)
        print(f"  {filename:45s} {len(items):3d} bài  {len(entries):3d} chunks  {size:7.1f} KB")

    # === Support ===
    print("\n=== Hỗ trợ khách hàng ===")
    items = groups.pop("Hỗ trợ khách hàng", [])
    if items:
        meta = build_meta("Hỗ trợ khách hàng", items)
        entries = []
        for item in items:
            entries.extend(format_article_entry(item, max_chars))
        total_chunks += len(entries)
        filename = "Hỗ trợ khách hàng.md"
        size = write_file(output, filename, entries, meta)
        print(f"  {filename:45s} {len(items):3d} bài  {len(entries):3d} chunks  {size:7.1f} KB")

    # === Remaining groups ===
    if groups:
        print("\n=== Khác ===")
        for name, items in sorted(groups.items()):
            meta = build_meta(name, items)
            entries = []
            for item in items:
                if item.get("page_type") == "Product":
                    entries.append(format_product_entry(item, max_chars))
                else:
                    entries.extend(format_article_entry(item, max_chars))
            total_chunks += len(entries)
            filename = f"{name}.md"
            size = write_file(output, filename, entries, meta)
            print(f"  {filename:45s} {len(items):3d} items {len(entries):3d} chunks  {size:7.1f} KB")

    # === Summary ===
    all_files = sorted(output.glob("*.md"))
    total_kb = sum(f.stat().st_size / 1024 for f in all_files)

    print(f"\n{'='*60}")
    print(f"Files: {len(all_files)}")
    print(f"Total chunks: {total_chunks}")
    print(f"Total size: {total_kb:.0f} KB")
    print(f"Output: {output}")


if __name__ == "__main__":
    main()
