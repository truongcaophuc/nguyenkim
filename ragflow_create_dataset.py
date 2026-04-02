"""
Create a RAGFlow dataset with correct config for grouped category files.
Delimiter: --- , chunk_token_num: 0, use_raptor: true

Usage:
    python ragflow_create_dataset.py \
        --api-key ragflow-xxxxx \
        --base-url https://ragflow.demo.securityzone.vn \
        --name "Ecopharma"
"""

import argparse
import json
import requests


def main():
    parser = argparse.ArgumentParser(description="Create RAGFlow dataset")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--base-url", default="https://ragflow.demo.securityzone.vn")
    parser.add_argument("--name", required=True, help="Dataset name")
    parser.add_argument("--delimiter", default="`#@#`", help="Chunk delimiter (default: `#@#`)")
    parser.add_argument("--chunk-tokens", type=int, default=1,
                        help="Max tokens per chunk, 1 = delimiter only (default: 1)")
    args = parser.parse_args()

    headers = {
        "Authorization": f"Bearer {args.api_key}",
        "Content-Type": "application/json",
    }
    base = args.base_url.rstrip("/")

    # Check existing
    resp = requests.get(f"{base}/api/v1/datasets",
                        params={"name": args.name}, headers=headers)
    data = resp.json()
    if data.get("data"):
        ds = data["data"][0]
        print(f"Dataset '{args.name}' already exists: {ds['id']}")
        print(f"  Chunks: {ds['chunk_count']}, Docs: {ds['document_count']}")
        print(f"  Config: delimiter={ds['parser_config'].get('delimiter')}, "
              f"chunk_token_num={ds['parser_config'].get('chunk_token_num')}")
        return

    # Create
    payload = {
        "name": args.name,
        "chunk_method": "naive",
        "parser_config": {
            "chunk_token_num": args.chunk_tokens,
            "delimiter": args.delimiter,
            "layout_recognize": "DeepDOC",
            "raptor": {
                "use_raptor": True,
                "max_cluster": 64,
                "max_token": 256,
                "threshold": 0.1,
            },
        },
    }

    resp = requests.post(f"{base}/api/v1/datasets", headers=headers, json=payload)
    result = resp.json()

    if result.get("code") != 0:
        print(f"ERROR: {result.get('message', result)}")
        return

    ds = result["data"]
    print(f"Created dataset '{args.name}'")
    print(f"  ID:              {ds['id']}")
    print(f"  Embedding:       {ds.get('embedding_model', 'default')}")
    print(f"  Delimiter:       {args.delimiter}")
    print(f"  Chunk tokens:    {args.chunk_tokens} (0 = delimiter only)")
    print(f"  Raptor:          enabled")
    print(f"\nDataset ID: {ds['id']}")


if __name__ == "__main__":
    main()
