"""
Upload grouped .md files to a RAGFlow dataset and trigger parsing.

Usage:
    python ragflow_upload.py \
        --api-key ragflow-xxxxx \
        --base-url https://ragflow.demo.securityzone.vn \
        --dataset-id abc123 \
        --input ./output/ecopharma/grouped

    # Or find dataset by name
    python ragflow_upload.py \
        --api-key ragflow-xxxxx \
        --base-url https://ragflow.demo.securityzone.vn \
        --dataset-name "Ecopharma" \
        --input ./output/ecopharma/grouped

    # Upload specific files only
    python ragflow_upload.py ... --input ./output/ecopharma/grouped --files "Sản phẩm.md" "Thuốc.md"

    # Limit number of files
    python ragflow_upload.py ... --input ./output/ecopharma/grouped --limit 5

    # Upload without parsing (parse later manually)
    python ragflow_upload.py ... --input ./output/ecopharma/grouped --no-parse
"""

import argparse
import json
import json
import time
from pathlib import Path

import requests


class RAGFlowClient:
    def __init__(self, base_url: str, api_key: str):
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def _get(self, endpoint, **kwargs):
        resp = requests.get(f"{self.base}{endpoint}", headers=self.headers, **kwargs)
        resp.raise_for_status()
        return resp.json()

    def _post(self, endpoint, **kwargs):
        resp = requests.post(f"{self.base}{endpoint}", headers=self.headers, **kwargs)
        resp.raise_for_status()
        return resp.json()

    def find_dataset(self, name: str) -> str:
        data = self._get("/api/v1/datasets", params={"name": name})
        datasets = data.get("data", [])
        if not datasets:
            raise RuntimeError(f"Dataset '{name}' not found")
        return datasets[0]["id"]

    def upload_file(self, dataset_id: str, filepath: Path) -> list:
        data = self._post(
            f"/api/v1/datasets/{dataset_id}/documents",
            files=[("file", (filepath.name, filepath.read_bytes()))],
        )
        result = data.get("data", [])
        return result if isinstance(result, list) else [result]

    def update_meta(self, dataset_id: str, doc_id: str, meta_fields: dict):
        resp = requests.put(
            f"{self.base}/api/v1/datasets/{dataset_id}/documents/{doc_id}",
            headers={**self.headers, "Content-Type": "application/json"},
            json={"meta_fields": meta_fields},
        )
        resp.raise_for_status()
        return resp.json()

    def parse_documents(self, dataset_id: str, doc_ids: list):
        self._post(
            f"/api/v1/datasets/{dataset_id}/chunks",
            json={"document_ids": doc_ids},
        )

    def list_documents(self, dataset_id: str, page: int = 1, page_size: int = 100) -> list:
        data = self._get(
            f"/api/v1/datasets/{dataset_id}/documents",
            params={"page": page, "page_size": page_size},
        )
        return data.get("data", {}).get("docs", [])


def main():
    parser = argparse.ArgumentParser(description="Upload files to RAGFlow dataset")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--base-url", default="https://ragflow.demo.securityzone.vn")
    parser.add_argument("--dataset-id", default="", help="Dataset ID (or use --dataset-name)")
    parser.add_argument("--dataset-name", default="", help="Dataset name (lookup ID automatically)")
    parser.add_argument("--input", required=True, help="Directory with .md files")
    parser.add_argument("--files", nargs="*", help="Specific filenames to upload (default: all .md)")
    parser.add_argument("--limit", type=int, default=0, help="Max files to upload (0 = all)")
    parser.add_argument("--no-parse", action="store_true", help="Skip parsing after upload")
    args = parser.parse_args()

    client = RAGFlowClient(args.base_url, args.api_key)

    # Resolve dataset ID
    dataset_id = args.dataset_id
    if not dataset_id:
        if not args.dataset_name:
            print("ERROR: provide --dataset-id or --dataset-name")
            return
        dataset_id = client.find_dataset(args.dataset_name)
    print(f"Dataset: {dataset_id}")

    # Collect files
    input_dir = Path(args.input)
    if args.files:
        md_files = [input_dir / f for f in args.files]
    else:
        md_files = sorted(input_dir.glob("*.md"))
        md_files = [f for f in md_files if not f.name.startswith("_")]

    if args.limit and args.limit > 0:
        md_files = md_files[:args.limit]

    print(f"Files to upload: {len(md_files)}\n")

    # Upload
    uploaded_ids = []
    for i, fpath in enumerate(md_files, 1):
        if not fpath.exists():
            print(f"  [{i}] SKIP {fpath.name} (not found)")
            continue

        size_kb = fpath.stat().st_size / 1024
        print(f"  [{i:3d}/{len(md_files)}] {fpath.name:50s} {size_kb:8.1f} KB", end="")

        try:
            docs = client.upload_file(dataset_id, fpath)
            for doc in docs:
                doc_id = doc.get("id", "")
                if doc_id:
                    uploaded_ids.append(doc_id)
                    # Set metadata from sidecar .meta.json if exists
                    meta_file = fpath.parent / (fpath.stem + ".meta.json")
                    if meta_file.exists():
                        meta = json.loads(meta_file.read_text(encoding="utf-8"))
                        try:
                            client.update_meta(dataset_id, doc_id, meta)
                        except Exception as me:
                            print(f" (meta err: {me})", end="")
            print(f"  OK")
        except Exception as e:
            print(f"  ERROR: {e}")

        # Rate limit
        if i % 5 == 0:
            time.sleep(1)

    print(f"\nUploaded: {len(uploaded_ids)} files")

    # Parse
    if not args.no_parse and uploaded_ids:
        print("Parsing...")
        for i in range(0, len(uploaded_ids), 20):
            batch = uploaded_ids[i:i+20]
            try:
                client.parse_documents(dataset_id, batch)
                print(f"  Batch {i//20+1}: {len(batch)} docs queued")
            except Exception as e:
                print(f"  Batch {i//20+1} ERROR: {e}")
            time.sleep(2)
        print("Parsing triggered.")

    # Show status
    print(f"\nCheck status:")
    print(f"  UI: {args.base_url}")
    print(f"  API: curl -s '{args.base_url}/api/v1/datasets/{dataset_id}/documents' "
          f"-H 'Authorization: Bearer {args.api_key[:15]}...'")
    print("Done!")


if __name__ == "__main__":
    main()
