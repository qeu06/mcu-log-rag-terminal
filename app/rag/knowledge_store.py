from __future__ import annotations

import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pymupdf

from app.rag.embeddings import BaseEmbedder, LocalLsaEmbedder
from app.rag.pdf_etl import ManualChunk, extract_manual_chunks
from app.rag.tokenizer import build_fts_match_query, tokenize_for_fts

_QUERY_REG_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]{1,8}_[A-Za-z0-9_]{1,16})\b")
_QUERY_SHORT_REG_RE = re.compile(r"\b(CFSR|HFSR|BFAR|MMFAR|CR1|CR2|SR|DR|BRR|APB1ENR|APB2ENR|AHBENR|CCR|CNT|PSC|ARR)\b", re.IGNORECASE)

_PERIPHERAL_ALIAS: dict[str, str] = {
    "TIM1": "TIM1",
    "TIM8": "TIM1",
    "TIM2": "TIM2",
    "TIM3": "TIM2",
    "TIM4": "TIM2",
    "TIM5": "TIM2",
    "TIM6": "TIM6",
    "TIM7": "TIM6",
    "UART4": "USART",
    "UART5": "USART",
    "USART1": "USART",
    "USART2": "USART",
    "USART3": "USART",
    "GPIOA": "GPIO",
    "GPIOB": "GPIO",
    "GPIOC": "GPIO",
    "GPIOD": "GPIO",
    "GPIOE": "GPIO",
    "I2C1": "I2C",
    "I2C2": "I2C",
    "SPI1": "SPI",
    "SPI2": "SPI",
    "SPI3": "SPI",
    "DMA1": "DMA",
    "DMA2": "DMA",
    "ADC1": "ADC",
    "ADC2": "ADC",
    "ADC3": "ADC",
    "CAN1": "CAN",
    "CAN2": "CAN",
}


def normalize_peripheral_filter(peripheral: str | None) -> str | None:
    if not peripheral:
        return None
    cleaned = peripheral.strip().upper()
    if not cleaned or cleaned == "ALL":
        return None
    return _PERIPHERAL_ALIAS.get(cleaned, cleaned)


@dataclass(frozen=True)
class ManualSummary:
    chip_id: str
    document_id: str
    pdf_path: str
    page_count: int
    chunk_count: int
    embedder_kind: str
    indexed_at_ms: int


@dataclass(frozen=True)
class SearchHit:
    chunk_id: str
    chip_id: str
    document_id: str
    chapter: str
    section: str
    peripheral: str
    register_name: str
    chunk_type: str
    page_start: int
    page_end: int
    offset_hex: str
    reset_value: str
    content_markdown: str
    rrf_score: float
    bm25_rank: int | None
    vector_rank: int | None


@dataclass
class _ChipVectorIndex:
    chunk_ids: list[str]
    peripherals: list[str]
    registers: list[str]
    sections: list[str]
    matrix: np.ndarray  # shape: (N, D), L2-normalized float32
    embedder: BaseEmbedder


class HybridKnowledgeStore:
    """
    Persistent hybrid manual RAG store combining SQLite FTS5 (BM25),
    NumPy dense semantic vectors, peripheral metadata filtering, and RRF fusion.
    """

    def __init__(self, knowledge_dir: Path) -> None:
        self._dir = knowledge_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._models_dir = self._dir / "models"
        self._models_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self._dir / "knowledge.db"
        self._lock = threading.RLock()
        self._vector_cache: dict[str, _ChipVectorIndex] = {}
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS manuals (
                    chip_id TEXT PRIMARY KEY,
                    document_id TEXT NOT NULL,
                    pdf_path TEXT NOT NULL,
                    page_count INTEGER NOT NULL,
                    chunk_count INTEGER NOT NULL,
                    embedder_kind TEXT NOT NULL,
                    indexed_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS chunks (
                    chunk_id TEXT PRIMARY KEY,
                    chip_id TEXT NOT NULL,
                    document_id TEXT NOT NULL,
                    chapter TEXT NOT NULL,
                    section TEXT NOT NULL,
                    peripheral TEXT NOT NULL,
                    register_name TEXT NOT NULL,
                    chunk_type TEXT NOT NULL,
                    page_start INTEGER NOT NULL,
                    page_end INTEGER NOT NULL,
                    offset_hex TEXT NOT NULL,
                    reset_value TEXT NOT NULL,
                    content_markdown TEXT NOT NULL,
                    embedding_blob BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chunks_chip_periph
                    ON chunks(chip_id, peripheral);
                CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                    chunk_id UNINDEXED,
                    chip_id UNINDEXED,
                    peripheral UNINDEXED,
                    register_name UNINDEXED,
                    tokens,
                    tokenize='ascii'
                );
                """
            )

    def ingest_pdf(
        self,
        chip_id: str,
        pdf_path: Path,
        document_id: str = "",
        embedder: BaseEmbedder | None = None,
    ) -> ManualSummary:
        """Extract structured chunks from a PDF manual and rebuild chip's hybrid index."""
        if not pdf_path.exists():
            raise FileNotFoundError(f"Manual PDF not found: {pdf_path}")

        with pymupdf.open(pdf_path) as doc:
            page_count = len(doc)

        chunks = extract_manual_chunks(
            pdf_path=pdf_path,
            chip_id=chip_id,
            document_id=document_id,
        )
        if not chunks:
            raise ValueError(f"No readable text chunks extracted from {pdf_path}")

        active_embedder = embedder or LocalLsaEmbedder(n_components=256)
        texts = [c.content_markdown for c in chunks]
        matrix = active_embedder.fit_documents(texts)
        if isinstance(active_embedder, LocalLsaEmbedder):
            active_embedder.save(self._models_dir / f"{chip_id}_lsa.pkl")

        now_ms = time.time_ns() // 1_000_000
        doc_id = document_id or pdf_path.stem

        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM chunks WHERE chip_id = ?", (chip_id,))
            conn.execute("DELETE FROM chunks_fts WHERE chip_id = ?", (chip_id,))

            chunk_rows = [
                (
                    c.chunk_id,
                    c.chip_id,
                    c.document_id,
                    c.chapter,
                    c.section,
                    c.peripheral,
                    c.register_name,
                    c.chunk_type,
                    c.page_start,
                    c.page_end,
                    c.offset_hex,
                    c.reset_value,
                    c.content_markdown,
                    np.asarray(matrix[idx], dtype=np.float32).tobytes(),
                )
                for idx, c in enumerate(chunks)
            ]
            fts_rows = [
                (
                    c.chunk_id,
                    c.chip_id,
                    c.peripheral,
                    c.register_name,
                    tokenize_for_fts(
                        f"{c.section} {c.peripheral} {c.register_name} {c.chapter} {c.content_markdown}"
                    ),
                )
                for c in chunks
            ]

            conn.executemany(
                """
                INSERT INTO chunks (
                    chunk_id, chip_id, document_id, chapter, section, peripheral,
                    register_name, chunk_type, page_start, page_end,
                    offset_hex, reset_value, content_markdown, embedding_blob
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                chunk_rows,
            )
            conn.executemany(
                """
                INSERT INTO chunks_fts (chunk_id, chip_id, peripheral, register_name, tokens)
                VALUES (?, ?, ?, ?, ?)
                """,
                fts_rows,
            )
            conn.execute(
                """
                INSERT INTO manuals (
                    chip_id, document_id, pdf_path, page_count, chunk_count,
                    embedder_kind, indexed_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(chip_id) DO UPDATE SET
                    document_id=excluded.document_id,
                    pdf_path=excluded.pdf_path,
                    page_count=excluded.page_count,
                    chunk_count=excluded.chunk_count,
                    embedder_kind=excluded.embedder_kind,
                    indexed_at_ms=excluded.indexed_at_ms
                """,
                (
                    chip_id,
                    doc_id,
                    str(pdf_path),
                    page_count,
                    len(chunks),
                    active_embedder.kind,
                    now_ms,
                ),
            )
            conn.commit()

            self._vector_cache[chip_id] = _ChipVectorIndex(
                chunk_ids=[c.chunk_id for c in chunks],
                peripherals=[c.peripheral for c in chunks],
                registers=[c.register_name for c in chunks],
                sections=[c.section for c in chunks],
                matrix=np.asarray(matrix, dtype=np.float32),
                embedder=active_embedder,
            )

        return ManualSummary(
            chip_id=chip_id,
            document_id=doc_id,
            pdf_path=str(pdf_path),
            page_count=page_count,
            chunk_count=len(chunks),
            embedder_kind=active_embedder.kind,
            indexed_at_ms=now_ms,
        )

    def list_manuals(self) -> list[ManualSummary]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM manuals ORDER BY chip_id").fetchall()
        return [
            ManualSummary(
                chip_id=r["chip_id"],
                document_id=r["document_id"],
                pdf_path=r["pdf_path"],
                page_count=r["page_count"],
                chunk_count=r["chunk_count"],
                embedder_kind=r["embedder_kind"],
                indexed_at_ms=r["indexed_at_ms"],
            )
            for r in rows
        ]

    def get_manual(self, chip_id: str) -> ManualSummary | None:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT * FROM manuals WHERE chip_id = ?", (chip_id,)).fetchone()
        if r is None:
            return None
        return ManualSummary(
            chip_id=r["chip_id"],
            document_id=r["document_id"],
            pdf_path=r["pdf_path"],
            page_count=r["page_count"],
            chunk_count=r["chunk_count"],
            embedder_kind=r["embedder_kind"],
            indexed_at_ms=r["indexed_at_ms"],
        )

    def list_peripherals(self, chip_id: str) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT peripheral FROM chunks WHERE chip_id = ? ORDER BY peripheral",
                (chip_id,),
            ).fetchall()
        return [r["peripheral"] for r in rows]

    def search(
        self,
        chip_id: str,
        query: str,
        peripheral: str | None = None,
        top_k: int = 5,
        candidate_k: int = 30,
        bm25_weight: float = 1.15,
        vector_weight: float = 1.0,
        rrf_k: int = 60,
    ) -> list[SearchHit]:
        """Execute dual-path BM25 + dense vector retrieval with RRF reranking."""
        norm_periph = normalize_peripheral_filter(peripheral)
        bm25_ids = self._search_bm25(chip_id, query, norm_periph, limit=candidate_k)
        vec_ids = self._search_vector(chip_id, query, norm_periph, limit=candidate_k)

        if not bm25_ids and not vec_ids:
            return []

        bm25_ranks = {cid: idx + 1 for idx, cid in enumerate(bm25_ids)}
        vec_ranks = {cid: idx + 1 for idx, cid in enumerate(vec_ids)}
        all_ids = set(bm25_ranks.keys()) | set(vec_ranks.keys())

        rows_by_id = self._fetch_chunks_by_ids(list(all_ids))
        q_upper = query.upper()
        explicit_regs = {m.group(1).upper() for m in _QUERY_REG_RE.finditer(query)}

        scored: list[tuple[float, str]] = []
        for cid in all_ids:
            score = 0.0
            if cid in bm25_ranks:
                score += bm25_weight / (rrf_k + bm25_ranks[cid])
            if cid in vec_ranks:
                score += vector_weight / (rrf_k + vec_ranks[cid])
            row = rows_by_id.get(cid)
            if row is not None:
                reg = (row["register_name"] or "").upper()
                if reg and (reg in explicit_regs or reg in q_upper):
                    score += 0.025
            scored.append((score, cid))

        scored.sort(key=lambda item: item[0], reverse=True)
        top_ids = [cid for _, cid in scored[:top_k]]
        score_map = {cid: score for score, cid in scored}

        hits: list[SearchHit] = []
        for cid in top_ids:
            r = rows_by_id.get(cid)
            if r is None:
                continue
            hits.append(
                SearchHit(
                    chunk_id=r["chunk_id"],
                    chip_id=r["chip_id"],
                    document_id=r["document_id"],
                    chapter=r["chapter"],
                    section=r["section"],
                    peripheral=r["peripheral"],
                    register_name=r["register_name"],
                    chunk_type=r["chunk_type"],
                    page_start=r["page_start"],
                    page_end=r["page_end"],
                    offset_hex=r["offset_hex"],
                    reset_value=r["reset_value"],
                    content_markdown=r["content_markdown"],
                    rrf_score=round(score_map[cid], 6),
                    bm25_rank=bm25_ranks.get(cid),
                    vector_rank=vec_ranks.get(cid),
                )
            )
        return hits

    def render_page_png(self, chip_id: str, page_num: int, zoom: float = 1.6) -> bytes:
        """Render a 1-based PDF manual page to crisp PNG bytes for instant UI jump."""
        manual = self.get_manual(chip_id)
        if manual is None:
            raise FileNotFoundError(f"No manual indexed for chip '{chip_id}'")
        pdf_path = Path(manual.pdf_path)
        if not pdf_path.exists():
            raise FileNotFoundError(f"Manual PDF file missing: {pdf_path}")

        with pymupdf.open(pdf_path) as doc:
            if page_num < 1 or page_num > len(doc):
                raise ValueError(f"Page {page_num} out of range (1..{len(doc)})")
            page = doc[page_num - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            return pix.tobytes("png")

    def _search_bm25(
        self,
        chip_id: str,
        query: str,
        peripheral: str | None,
        limit: int,
    ) -> list[str]:
        fts_query = build_fts_match_query(query)
        if not fts_query:
            return []

        sql = (
            "SELECT chunk_id, register_name, peripheral, bm25(chunks_fts) AS score "
            "FROM chunks_fts WHERE chunks_fts MATCH ? AND chip_id = ?"
        )
        params: list[object] = [fts_query, chip_id]
        if peripheral is not None:
            sql += " AND peripheral = ?"
            params.append(peripheral)
        sql += " ORDER BY score LIMIT ?"
        params.append(max(limit * 3, 60))

        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        if not rows:
            return []

        # Exact register/section title match prior prevents peripheral cross-references
        # from outranking the register's own definition section.
        q_upper = query.upper()
        explicit_regs = {m.group(1).upper() for m in _QUERY_REG_RE.finditer(query)}
        short_regs = {m.group(1).upper() for m in _QUERY_SHORT_REG_RE.finditer(query)}

        def rank_key(row: sqlite3.Row) -> tuple[int, float]:
            reg = (row["register_name"] or "").upper()
            title_bonus = 0
            if reg:
                if reg in explicit_regs or reg in q_upper:
                    title_bonus = 3
                elif any(reg.endswith(f"_{sr}") or reg == sr for sr in short_regs):
                    title_bonus = 2
                elif any(part in q_upper for part in reg.split("_") if len(part) >= 3):
                    title_bonus = 1
            return (-title_bonus, float(row["score"]))

        sorted_rows = sorted(rows, key=rank_key)
        return [r["chunk_id"] for r in sorted_rows[:limit]]

    def _search_vector(
        self,
        chip_id: str,
        query: str,
        peripheral: str | None,
        limit: int,
    ) -> list[str]:
        idx = self._load_vector_index(chip_id)
        if idx is None or len(idx.chunk_ids) == 0:
            return []

        q_vec = idx.embedder.embed_query(query)
        if q_vec.shape[0] != idx.matrix.shape[1]:
            return []

        sims = idx.matrix @ q_vec
        if peripheral is not None:
            mask = np.array([p == peripheral for p in idx.peripherals], dtype=bool)
            if not np.any(mask):
                return []
            sims = np.where(mask, sims, -1e9)

        k = min(limit, len(idx.chunk_ids))
        top_indices = np.argpartition(sims, -k)[-k:]
        top_indices = top_indices[np.argsort(sims[top_indices])[::-1]]
        return [idx.chunk_ids[i] for i in top_indices if sims[i] > -1e8]

    def _load_vector_index(self, chip_id: str) -> _ChipVectorIndex | None:
        with self._lock:
            cached = self._vector_cache.get(chip_id)
            if cached is not None:
                return cached

            model_path = self._models_dir / f"{chip_id}_lsa.pkl"
            if not model_path.exists():
                return None

            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT chunk_id, peripheral, register_name, section, embedding_blob "
                    "FROM chunks WHERE chip_id = ?",
                    (chip_id,),
                ).fetchall()
            if not rows:
                return None

            embedder = LocalLsaEmbedder.load(model_path)
            vectors = [np.frombuffer(r["embedding_blob"], dtype=np.float32) for r in rows]
            matrix = np.vstack(vectors)
            idx = _ChipVectorIndex(
                chunk_ids=[r["chunk_id"] for r in rows],
                peripherals=[r["peripheral"] for r in rows],
                registers=[r["register_name"] for r in rows],
                sections=[r["section"] for r in rows],
                matrix=matrix,
                embedder=embedder,
            )
            self._vector_cache[chip_id] = idx
            return idx

    def _fetch_chunks_by_ids(self, chunk_ids: list[str]) -> dict[str, sqlite3.Row]:
        if not chunk_ids:
            return {}
        placeholders = ",".join("?" for _ in chunk_ids)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM chunks WHERE chunk_id IN ({placeholders})",
                chunk_ids,
            ).fetchall()
        return {r["chunk_id"]: r for r in rows}
