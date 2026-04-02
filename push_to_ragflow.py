"""
Push crawled documents to RAGFlow via API.

Usage:
    # Upload markdown files
    python push_to_ragflow.py --input ./output/ecopharma --api-key ragflow-xxxxx

    # Upload with custom dataset name and RAGFlow URL
    python push_to_ragflow.py --input ./output/ecopharma \
        --api-key ragflow-xxxxx \
        --base-url http://localhost:9380 \
        --dataset "Ecopharma Products"

    # Upload JSONL file instead of markdown directory
    python push_to_ragflow.py --input ./output/ecopharma/crawl_results.jsonl \
        --api-key ragflow-xxxxx \
        --dataset "Ecopharma All"

    # Dry run (show what would be uploaded without actually uploading)
    python push_to_ragflow.py --input ./output/ecopharma --api-key ragflow-xxxxx --dry-run
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests


def parse_frontmatter(content: str) -> tuple[dict, str]:
    """Parse YAML-like frontmatter from markdown content."""
    meta = {}
    body = content
    if content.startswith("---"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            for line in parts[1].strip().split("\n"):
                if ": " in line:
                    key, val = line.split(": ", 1)
                    try:
                        meta[key.strip()] = json.loads(val.strip())
                    except (json.JSONDecodeError, ValueError):
                        meta[key.strip()] = val.strip()
            body = parts[2].strip()
    return meta, body


def parse_product_card(content: str) -> dict:
    """Parse structured product card format into metadata."""
    meta = {}
    # Extract from ## Product Info section
    info_match = re.search(r"## Product Info\n(.*?)(?=\n##|\Z)", content, re.DOTALL)
    if info_match:
        for line in info_match.group(1).split("\n"):
            # Match **Key:tag** Value or **Key** Value
            m = re.match(r"\*\*([^*]+?)(?::(\w+))?\*\*\s*(.*?)\s*$", line.strip())
            if m:
                key = m.group(1).strip()
                tag = m.group(2) or ""
                val = m.group(3).strip()
                key_clean = key.lower().replace(" ", "_")
                meta[key_clean] = val
                if tag:
                    meta[f"{key_clean}_tag"] = tag
    return meta


class RAGFlowClient:
    def __init__(self, base_url: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def _request(self, method, endpoint, **kwargs):
        url = f"{self.base_url}{endpoint}"
        resp = requests.request(method, url, headers=self.headers, **kwargs)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") not in (0, 200, None):
            raise RuntimeError(f"RAGFlow error: {data.get('message', data)}")
        return data.get("data", data)

    def create_dataset(self, name: str, chunk_method: str = "naive",
                       chunk_token_num: int = 512) -> str:
        """Create dataset, return dataset_id."""
        # Check if dataset already exists
        existing = self._request("GET", f"/api/v1/datasets?name={name}")
        if existing:
            ds = existing[0] if isinstance(existing, list) else existing
            print(f"  Dataset '{name}' already exists: {ds['id']}")
            return ds["id"]

        result = self._request("POST", "/api/v1/datasets", json={
            "name": name,
            "chunk_method": chunk_method,
            "parser_config": {"chunk_token_num": chunk_token_num},
        })
        ds_id = result["id"]
        print(f"  Created dataset '{name}': {ds_id}")
        return ds_id

    def upload_document(self, dataset_id: str, filename: str, content: bytes) -> dict:
        """Upload a single document, return doc info."""
        result = self._request("POST",
            f"/api/v1/datasets/{dataset_id}/documents",
            files=[("file", (filename, content))],
        )
        return result

    def update_document_meta(self, dataset_id: str, doc_id: str, meta_fields: dict):
        """Set metadata on a document."""
        self._request("PUT",
            f"/api/v1/datasets/{dataset_id}/documents/{doc_id}",
            json={"meta_fields": meta_fields},
        )

    def parse_documents(self, dataset_id: str, doc_ids: list):
        """Trigger async parsing for documents."""
        self._request("POST",
            f"/api/v1/datasets/{dataset_id}/chunks",
            json={"document_ids": doc_ids},
        )


def upload_markdown_dir(client: RAGFlowClient, dataset_id: str,
                        input_dir: Path, dry_run: bool = False, limit: int = 0):
    """Upload all .md files from a directory."""
    md_files = sorted(input_dir.glob("*.md"))
    md_files = [f for f in md_files if f.name not in ("OVERVIEW.md", "README.md")]

    if limit and limit > 0:
        md_files = md_files[:limit]
    print(f"\nFound {len(md_files)} markdown files to upload")
    uploaded_ids = []

    for i, fpath in enumerate(md_files, 1):
        content = fpath.read_text(encoding="utf-8")

        # Detect format: product card or frontmatter markdown
        if content.startswith("# ") and "## Product Info" in content[:500]:
            meta = parse_product_card(content)
        else:
            meta, _ = parse_frontmatter(content)

        title = meta.get("title", "") or meta.get("product_name", "") or fpath.stem
        category = meta.get("category", "")
        source = meta.get("source", "")

        print(f"  [{i:3d}/{len(md_files)}] {fpath.name:50s} cat={category:20s} title={title[:40]}")

        if dry_run:
            continue

        # Upload
        try:
            result = client.upload_document(dataset_id, fpath.name, content.encode("utf-8"))
            doc_list = result if isinstance(result, list) else [result]
            for doc in doc_list:
                doc_id = doc.get("id", "")
                if doc_id:
                    uploaded_ids.append(doc_id)
                    # Set metadata
                    meta_fields = {}
                    for key in ("source", "category", "subcategory", "brand",
                                "product_name", "price", "page_type"):
                        if meta.get(key):
                            meta_fields[key] = meta[key]
                    if meta_fields:
                        client.update_document_meta(dataset_id, doc_id, meta_fields)
        except Exception as e:
            print(f"    ERROR: {e}")

        # Rate limit: small delay between uploads
        if i % 10 == 0:
            time.sleep(1)

    return uploaded_ids


def upload_jsonl(client: RAGFlowClient, dataset_id: str,
                 jsonl_path: Path, dry_run: bool = False, limit: int = 0):
    """Upload JSONL file: each line becomes a separate markdown document."""
    records = []
    with open(jsonl_path, encoding="utf-8") as f:
        for line in f:
            records.append(json.loads(line))

    if limit and limit > 0:
        records = records[:limit]
    print(f"\nFound {len(records)} records to upload")
    uploaded_ids = []

    for i, record in enumerate(records, 1):
        title = record.get("title", "") or record.get("product_name", "") or f"page_{i}"
        category = record.get("category", "")
        content = record.get("content", "")
        source = record.get("source", "")

        # Create filename from URL path (cleaner than Vietnamese title)
        from urllib.parse import urlparse
        url_path = urlparse(source).path.strip("/").replace("/", "_") or f"page_{i}"
        filename = f"{url_path[:80]}.md"

        # Build markdown with frontmatter
        frontmatter = "---\n"
        for key in ("source", "title", "category", "subcategory", "brand",
                     "product_name", "price", "page_type"):
            val = record.get(key, "")
            if val:
                frontmatter += f"{key}: {json.dumps(val, ensure_ascii=False)}\n"
        frontmatter += "---\n\n"

        doc_content = frontmatter + content
        print(f"  [{i:3d}/{len(records)}] {filename:50s} cat={category:20s}")

        if dry_run:
            continue

        try:
            result = client.upload_document(dataset_id, filename, doc_content.encode("utf-8"))
            doc_list = result if isinstance(result, list) else [result]
            for doc in doc_list:
                doc_id = doc.get("id", "")
                if doc_id:
                    uploaded_ids.append(doc_id)
                    meta_fields = {k: record[k] for k in
                                   ("source", "category", "subcategory", "brand",
                                    "product_name", "price", "page_type")
                                   if record.get(k)}
                    if meta_fields:
                        client.update_document_meta(dataset_id, doc_id, meta_fields)
        except Exception as e:
            print(f"    ERROR: {e}")

        if i % 10 == 0:
            time.sleep(1)

    return uploaded_ids


def main():
    parser = argparse.ArgumentParser(description="Push crawled docs to RAGFlow")
    parser.add_argument("--input", required=True,
                        help="Path to output dir (with .md files) or .jsonl file")
    parser.add_argument("--api-key", required=True, help="RAGFlow API key")
    parser.add_argument("--base-url", default="http://localhost:9380",
                        help="RAGFlow base URL (default: http://localhost:9380)")
    parser.add_argument("--dataset", default="",
                        help="Dataset name (default: auto from input dir name)")
    parser.add_argument("--chunk-method", default="naive",
                        help="RAGFlow chunk method (default: naive)")
    parser.add_argument("--chunk-size", type=int, default=512,
                        help="Chunk token size (default: 512)")
    parser.add_argument("--parse", action="store_true",
                        help="Trigger parsing after upload")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be uploaded without uploading")
    parser.add_argument("--limit", type=int, default=0,
                        help="Limit number of documents to upload (0 = all)")
    args = parser.parse_args()

    input_path = Path(args.input)
    dataset_name = args.dataset or input_path.stem

    print(f"RAGFlow Push")
    print(f"  Target:   {args.base_url}")
    print(f"  Dataset:  {dataset_name}")
    print(f"  Input:    {input_path}")
    print(f"  Dry run:  {args.dry_run}")

    if args.dry_run:
        # Dry run doesn't need API connection
        client = None
        dataset_id = "DRY-RUN"
    else:
        client = RAGFlowClient(args.base_url, args.api_key)
        dataset_id = client.create_dataset(dataset_name, args.chunk_method, args.chunk_size)

    # Upload based on input type
    if input_path.suffix == ".jsonl":
        uploaded_ids = upload_jsonl(client, dataset_id, input_path, args.dry_run, args.limit)
    elif input_path.is_dir():
        uploaded_ids = upload_markdown_dir(client, dataset_id, input_path, args.dry_run, args.limit)
    else:
        print(f"ERROR: {input_path} must be a directory or .jsonl file")
        sys.exit(1)

    print(f"\nUploaded {len(uploaded_ids)} documents to dataset '{dataset_name}'")

    # Trigger parsing
    if args.parse and uploaded_ids and not args.dry_run:
        print("Triggering parsing...")
        # Parse in batches of 20
        for i in range(0, len(uploaded_ids), 20):
            batch = uploaded_ids[i:i+20]
            client.parse_documents(dataset_id, batch)
            print(f"  Parsing batch {i//20 + 1}: {len(batch)} docs")
            time.sleep(2)
        print("Parsing triggered for all documents.")

    print("Done!")


if __name__ == "__main__":
    main()
