"""Heading-aware recursive Chinese/English text chunking."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

SEPS = ("\n\n", "\n", "。", "！", "？", "；", "，", " ")


@dataclass(slots=True)
class Chunk:
    source: str
    section: str
    chunk_index: int
    text: str


def _split_recursive(text: str, max_chars: int = 360) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    for sep in SEPS:
        if sep in text:
            parts = text.split(sep)
            chunks: list[str] = []
            buf = ""
            for part in parts:
                piece = part if not buf else f"{sep}{part}"
                if len(buf) + len(piece) <= max_chars:
                    buf += piece
                else:
                    if buf.strip():
                        chunks.append(buf.strip())
                    if len(part) > max_chars:
                        chunks.extend(_split_recursive(part, max_chars))
                        buf = ""
                    else:
                        buf = part.strip()
            if buf.strip():
                chunks.append(buf.strip())
            if chunks:
                return chunks

    return [text[i : i + max_chars] for i in range(0, len(text), max_chars)]


def chunk_markdown(source: str, content: str, max_chars: int = 360) -> list[Chunk]:
    """Split Markdown by ## headings first, keeping heading context in every chunk."""
    doc_title = ""
    sections: list[tuple[str, str]] = []
    current_heading = "總覽"
    current_lines: list[str] = []

    for raw_line in content.splitlines():
        line = raw_line.rstrip()
        if line.startswith("# ") and not doc_title:
            doc_title = line[2:].strip()
            continue
        if line.startswith("## "):
            if current_lines:
                sections.append((current_heading, "\n".join(current_lines).strip()))
            current_heading = line[3:].strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_heading, "\n".join(current_lines).strip()))

    result: list[Chunk] = []
    idx = 0
    for heading, body in sections:
        if not body:
            continue
        prefix = f"【{doc_title}｜{heading}】\n" if doc_title else f"【{heading}】\n"
        budget = max(120, max_chars - len(prefix))
        for piece in _split_recursive(body, max_chars=budget):
            result.append(
                Chunk(
                    source=source,
                    section=heading,
                    chunk_index=idx,
                    text=f"{prefix}{piece}",
                )
            )
            idx += 1
    return result


def load_and_chunk_dir(docs_dir: str | Path, max_chars: int = 360) -> list[Chunk]:
    root = Path(docs_dir)
    chunks: list[Chunk] = []
    for path in sorted(root.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        chunks.extend(chunk_markdown(path.name, text, max_chars=max_chars))
    return chunks
