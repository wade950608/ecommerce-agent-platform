"""CLI entry point to ingest data/docs Markdown files into Qdrant."""

from __future__ import annotations

import argparse
from pathlib import Path

from rag.store import PolicyVectorStore


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest policy Markdown files into Qdrant.")
    parser.add_argument("docs_dir", nargs="?", default="data/docs", help="Docs directory path")
    parser.add_argument("--recreate", action="store_true", help="Recreate collection from scratch")
    args = parser.parse_args()

    store = PolicyVectorStore()
    count = store.ingest_dir(Path(args.docs_dir), recreate=args.recreate or True)
    print(f"Ingested {count} chunks into Qdrant collection '{store.collection_name}'.")


if __name__ == "__main__":
    main()
