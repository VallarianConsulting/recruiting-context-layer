"""Person-tagged chunking (M4 groundwork). See docs/chunking.md."""

from .chunkers import Chunk, ChunkingError, chunk_email, chunk_note, chunk_transcript, estimate_tokens
from .writer import chunks_for_person, write_document_chunks

__all__ = [
    "Chunk", "ChunkingError", "chunk_email", "chunk_note", "chunk_transcript",
    "estimate_tokens", "chunks_for_person", "write_document_chunks",
]
