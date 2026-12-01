"""Deterministic retrieval evaluation utilities (Hit@5, MRR, and exact cosine ranking)."""

import json
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from flutterfix.rag.embed import cosine_similarity


@dataclass(frozen=True)
class IndexedChunk:
    """In-memory vector record representing one corpus chunk for exact retrieval."""

    chunk_id: int
    external_id: str
    doc_name: str
    page_no: int | None
    text: str
    vector: Sequence[float]


@dataclass(frozen=True)
class RetrievedHit:
    """Single ranked retrieval hit."""

    rank: int
    score: float
    chunk_id: int
    external_id: str
    doc_name: str
    page_no: int | None
    preview: str


@dataclass
class QuestionEvalResult:
    """Evaluation breakdown for one question."""

    question_id: str
    question: str
    answerable: bool
    hits: list[RetrievedHit]
    hit_at_k: float | None
    reciprocal_rank: float | None
    best_score: float


@dataclass
class RetrievalEvalSummary:
    """Aggregate metrics across all evaluated questions."""

    model: str
    dims: int
    k: int
    total_questions: int
    answerable_count: int
    unanswerable_count: int
    hit_at_k: float
    mrr: float
    median_answerable_best_score: float
    max_unanswerable_score: float | None
    per_question: list[QuestionEvalResult] = field(default_factory=list)


def load_retrieval_set(path: Path = Path("eval/retrieval_set.jsonl")) -> list[dict[str, Any]]:
    """Load retrieval evaluation rows from JSONL."""
    if not path.is_file():
        raise FileNotFoundError(f"Retrieval evaluation dataset not found: {path}")
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def retrieve_top_k(
    query_vector: Sequence[float],
    corpus: Sequence[IndexedChunk],
    *,
    k: int = 5,
) -> list[RetrievedHit]:
    """Rank corpus chunks by exact cosine similarity and return top-k hits."""
    if k < 1:
        raise ValueError("k must be >= 1")
    if not corpus:
        return []

    scored: list[tuple[float, IndexedChunk]] = []
    for item in corpus:
        score = cosine_similarity(query_vector, item.vector)
        scored.append((score, item))

    # Deterministic tie-breaking on external_id, page_no, and chunk_id
    scored.sort(
        key=lambda pair: (
            -pair[0],
            pair[1].external_id,
            pair[1].page_no or 0,
            pair[1].chunk_id,
        )
    )

    top = scored[:k]
    return [
        RetrievedHit(
            rank=idx,
            score=round(score, 6),
            chunk_id=item.chunk_id,
            external_id=item.external_id,
            doc_name=item.doc_name,
            page_no=item.page_no,
            preview=item.text.replace("\n", " ")[:120],
        )
        for idx, (score, item) in enumerate(top, start=1)
    ]


def _hit_matches_target(hit: RetrievedHit, target: dict[str, Any]) -> bool:
    ext_id = target.get("external_id")
    doc_name = target.get("doc")
    doc_match = bool(
        (ext_id and hit.external_id == ext_id) or (doc_name and hit.doc_name == doc_name)
    )
    if not doc_match:
        return False
    expected_pages = target.get("pages")
    if expected_pages and hit.page_no is not None:
        return hit.page_no in expected_pages
    return True


def _doc_only_match(hit: RetrievedHit, target: dict[str, Any]) -> bool:
    ext_id = target.get("external_id")
    doc_name = target.get("doc")
    return bool((ext_id and hit.external_id == ext_id) or (doc_name and hit.doc_name == doc_name))


def compute_hit_at_k(
    hits: Sequence[RetrievedHit],
    expected: Sequence[dict[str, Any]],
    *,
    k: int = 5,
    strict_pages: bool = False,
) -> float:
    """Return 1.0 if at least one expected document appears in top-k hits; else 0.0."""
    if not expected:
        return 0.0
    matcher = _hit_matches_target if strict_pages else _doc_only_match
    for hit in hits[:k]:
        if any(matcher(hit, target) for target in expected):
            return 1.0
    return 0.0


def compute_reciprocal_rank(
    hits: Sequence[RetrievedHit],
    expected: Sequence[dict[str, Any]],
    *,
    strict_pages: bool = False,
) -> float:
    """Return 1 / rank of the first relevant result, or 0.0 if none match."""
    if not expected:
        return 0.0
    matcher = _hit_matches_target if strict_pages else _doc_only_match
    for hit in hits:
        if any(matcher(hit, target) for target in expected):
            return 1.0 / hit.rank
    return 0.0


def evaluate_retrieval(
    eval_rows: Sequence[dict[str, Any]],
    query_vectors: dict[str, Sequence[float]],
    corpus: Sequence[IndexedChunk],
    *,
    model: str = "",
    dims: int = 0,
    k: int = 5,
    strict_pages: bool = False,
) -> RetrievalEvalSummary:
    """Evaluate answerable (Hit@k, MRR, median score) and unanswerable (max score) questions."""
    per_question: list[QuestionEvalResult] = []
    answerable_hits: list[float] = []
    answerable_rrs: list[float] = []
    answerable_best_scores: list[float] = []
    unanswerable_best_scores: list[float] = []

    for row in eval_rows:
        qid = row["question_id"]
        question = row["question"]
        expect = list(row.get("expect") or [])
        answerable = bool(row.get("answerable", bool(expect)))

        q_vec = query_vectors[qid]
        hits = retrieve_top_k(q_vec, corpus, k=k)
        best_score = hits[0].score if hits else 0.0

        if answerable and expect:
            h = compute_hit_at_k(hits, expect, k=k, strict_pages=strict_pages)
            rr = compute_reciprocal_rank(hits, expect, strict_pages=strict_pages)
            answerable_hits.append(h)
            answerable_rrs.append(rr)
            answerable_best_scores.append(best_score)
        else:
            h = None
            rr = None
            unanswerable_best_scores.append(best_score)

        per_question.append(
            QuestionEvalResult(
                question_id=qid,
                question=question,
                answerable=answerable and bool(expect),
                hits=hits,
                hit_at_k=h,
                reciprocal_rank=rr,
                best_score=best_score,
            )
        )

    hit_rate = (sum(answerable_hits) / len(answerable_hits)) if answerable_hits else 0.0
    mrr = (sum(answerable_rrs) / len(answerable_rrs)) if answerable_rrs else 0.0
    median_best = (
        float(statistics.median(answerable_best_scores)) if answerable_best_scores else 0.0
    )
    max_unans = max(unanswerable_best_scores) if unanswerable_best_scores else None

    return RetrievalEvalSummary(
        model=model,
        dims=dims,
        k=k,
        total_questions=len(eval_rows),
        answerable_count=len(answerable_hits),
        unanswerable_count=len(unanswerable_best_scores),
        hit_at_k=round(hit_rate, 4),
        mrr=round(mrr, 4),
        median_answerable_best_score=round(median_best, 6),
        max_unanswerable_score=round(max_unans, 6) if max_unans is not None else None,
        per_question=per_question,
    )
