# Website Crawler for RAGFlow

Crawl full websites using [crawl4ai](https://github.com/unclecode/crawl4ai), extract markdown content with rich metadata, smart chunking, and push to RAGFlow.

## Setup

```bash
cd /opt/core/deepseek-ocr/crawler
python -m venv .venv
source .venv/bin/activate
pip install -U crawl4ai jinja2 markdown
crawl4ai-setup
```

## Quick Start (full pipeline)

```bash
source .venv/bin/activate

# 1. Crawl website
python crawl_site.py \
  --url https://ecopharma.com.vn/ \
  --max-pages 500 --max-depth 3 \
  --format jsonl \
  --output ./output/ecopharma

# 2. Group by category + smart chunking (products → 3 chunks: Giới thiệu, Nghiên cứu, FAQ)
python group_by_category.py \
  --input ./output/ecopharma/crawl_results.jsonl \
  --output ./output/ecopharma/grouped \
  --max-tokens 3000

# 3. Create RAGFlow dataset (delimiter `#@#`, raptor enabled)
python ragflow_create_dataset.py \
  --api-key ragflow-xxxxx \
  --base-url https://ragflow.demo.securityzone.vn \
  --name "Ecopharma"

# 4. Upload to RAGFlow + trigger parsing
python ragflow_upload.py \
  --api-key ragflow-xxxxx \
  --base-url https://ragflow.demo.securityzone.vn \
  --dataset-name "Ecopharma" \
  --input ./output/ecopharma/grouped
```

## Scripts

### `crawl_site.py` - Website Crawler

```bash
python crawl_site.py --url <URL> [OPTIONS]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--url` | (required) | Starting URL to crawl |
| `--output` | `./output` | Output directory |
| `--max-depth` | `3` | Max crawl depth (BFS levels) |
| `--max-pages` | `100` | Max pages to crawl |
| `--format` | `markdown` | `markdown` (separate .md files) or `jsonl` (single file) |
| `--include-external` | `false` | Also follow external links |

Output: `crawl_results.jsonl`, `all_links.json`, `crawl_summary.json`

### `group_by_category.py` - Smart Chunking

```bash
python group_by_category.py --input <jsonl> --output <dir> [--max-tokens 3000]
```

| Flag | Default | Description |
|------|---------|-------------|
| `--input` | (required) | Path to `crawl_results.jsonl` |
| `--output` | (required) | Output directory for grouped `.md` files |
| `--max-tokens` | `3000` | Max tokens per chunk (~12K chars) |

**Chunking strategy:**
- **Products**: Each product split into 3 chunks (Giới thiệu, Nghiên cứu hiệu quả, FAQ), each with repeated metadata header
- **Articles ≤ 3K tokens**: 1 chunk
- **Articles > 3K tokens**: Split by `##` headings into chunks ≤ 3K tokens
- Delimiter: `` `#@#` `` between chunks
- Sidecar `.meta.json` per file for RAGFlow API metadata

Output structure:
```
grouped/
├── Sản phẩm - QIK.md          (4 SP × 3 chunks = ~12 chunks)
├── Sản phẩm - ALIPAS.md       (2 SP × 3 chunks)
├── ...                         (9 brand files total)
├── Tin tức - FAQ.md            (9 entries)
├── Giới thiệu.md              (22 entries)
├── Chính sách.md               (9 entries)
├── Hệ thống nhà thuốc.md      (3 entries)
├── Liên hệ.md                 (1 entry)
├── *.meta.json                 (sidecar metadata per file)
```

### `ragflow_create_dataset.py` - Create RAGFlow Dataset

```bash
python ragflow_create_dataset.py \
  --api-key ragflow-xxxxx \
  --base-url https://ragflow.demo.securityzone.vn \
  --name "Ecopharma"
```

| Flag | Default | Description |
|------|---------|-------------|
| `--api-key` | (required) | RAGFlow API key |
| `--base-url` | `https://ragflow.demo.securityzone.vn` | RAGFlow URL |
| `--name` | (required) | Dataset name |
| `--delimiter` | `` `#@#` `` | Chunk delimiter |
| `--chunk-tokens` | `1` | Token limit (1 = delimiter only) |

### `ragflow_upload.py` - Upload & Parse

```bash
python ragflow_upload.py \
  --api-key ragflow-xxxxx \
  --base-url https://ragflow.demo.securityzone.vn \
  --dataset-name "Ecopharma" \
  --input ./output/ecopharma/grouped
```

| Flag | Default | Description |
|------|---------|-------------|
| `--api-key` | (required) | RAGFlow API key |
| `--base-url` | `https://ragflow.demo.securityzone.vn` | RAGFlow URL |
| `--dataset-name` | (required) | Dataset name (auto-lookup ID) |
| `--dataset-id` | | Or provide dataset ID directly |
| `--input` | (required) | Directory with `.md` files |
| `--files` | | Upload specific files only |
| `--limit` | `0` | Max files to upload (0 = all) |
| `--no-parse` | | Skip auto-parsing after upload |

Auto-reads sidecar `.meta.json` and pushes metadata via `PUT /api/v1/datasets/{id}/documents/{doc_id}`.

### `push_to_ragflow.py` - Alternative Push (JSONL or md dir)

```bash
# Push JSONL directly (1 record = 1 document)
python push_to_ragflow.py \
  --input ./output/ecopharma/crawl_results.jsonl \
  --api-key ragflow-xxxxx \
  --dataset "Ecopharma All" \
  --parse
```

## Demo Website

```bash
# Build static site from crawled data
cd ecopharma-demo
python build.py

# Serve
cd dist && python -m http.server 8898
```

## Product Chunk Format

Each product is split into 3 chunks, each with metadata header:

```markdown
# Wit 60V

**Product Name:name_kwd** Wit 60V
**Brand:brand_kwd** WIT
**Category:primarycategoryid_kwd** san-pham-wit
**Price:price_flt** 590000
**Guide:** Giới thiệu
**Article Type:** Topic
**URL:** https://ecopharma.com.vn/san-pham/wit/

![Product Image](...)

## Available Variants
- Wit 15v, Wit 30v, Wit 60v

## Giới thiệu
(là gì, nguồn gốc, thành phần...)

[View Product](url)
```

Guides: `Giới thiệu` (Topic) → `Nghiên cứu hiệu quả` (How-to) → `FAQ` (Reference)

## RAGFlow Config

| Setting | Value |
|---------|-------|
| Delimiter | `` `#@#` `` |
| Chunk token num | `1` (delimiter only) |
| Raptor | enabled |
| Embedding | Vietnamese Embedding v2 (VLLM) |
| Max chunk | ~3000 tokens |

## Crawl Summary (ecopharma.com.vn)

```
Pages crawled:    499
Products:         22 (9 brands: QIK, ALIPAS, ANGELA GOLD, OTIV, JEX, FAZ, HEWEL, WIT, RITANA)
Categories:       51
RAGFlow chunks:   108 (62 product + 46 article)
Max chunk size:   ~3000 tokens
```
