"""Read-only Federated Query Engine over UPKB indexes (FRA-252 MVP).

Implements three deterministic local retrieval adapters (`sql_fts`,
`vector_tfidf`, `graph_links`), project access-control enforcement before
scoring, Reciprocal Rank Fusion (RRF), source SHA-256 provenance, and
graceful degradation when individual adapters fail.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Iterable

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_SUPPORTED_ADAPTERS = ("sql_fts", "vector_tfidf", "graph_links")
_RRF_K = 60.0

_INDEX_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("INDEX/PROJECT_INDEX.json", "projects", "project_id", "project"),
    ("INDEX/DOCUMENT_INDEX.json", "records", "document_id", "document"),
    ("INDEX/TASK_INDEX.json", "records", "task_id", "task"),
    ("INDEX/RESEARCH_INDEX.json", "records", "research_id", "research"),
    ("INDEX/CHECKPOINT_INDEX.json", "records", "checkpoint_id", "checkpoint"),
)


@dataclass(frozen=True)
class QueryRequest:
    query: str
    allowed_projects: frozenset[str]
    top_k: int = 10
    enabled_adapters: tuple[str, ...] = _SUPPORTED_ADAPTERS
    fail_adapters: frozenset[str] = frozenset()


@dataclass(frozen=True)
class QueryHit:
    record_id: str
    record_kind: str
    project_id: str
    title: str
    source_path: str
    source_sha256: str
    verification_status: str | None
    updated_at: str | None
    matched_adapters: tuple[str, ...]
    rrf_score: float
    snippet: str


@dataclass(frozen=True)
class QueryResponse:
    query: str
    hits: tuple[QueryHit, ...]
    degraded: bool
    degraded_adapters: tuple[tuple[str, str], ...]
    adapters_used: tuple[str, ...]
    policy_notice: str | None
    provenance_files: dict[str, str]


@dataclass(frozen=True)
class _CorpusRecord:
    record_id: str
    record_kind: str
    project_id: str
    title: str
    text: str
    source_path: str
    source_sha256: str
    verification_status: str | None
    updated_at: str | None
    links: tuple[str, ...]


def _tokenize(text: str) -> list[str]:
    return [tok for tok in _TOKEN_RE.findall(text.lower()) if len(tok) >= 2]


def _flatten_strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        out: list[str] = []
        for item in value:
            out.extend(_flatten_strings(item))
        return out
    if isinstance(value, dict):
        out = []
        for item in value.values():
            out.extend(_flatten_strings(item))
        return out
    return []


def _extract_links(raw: dict[str, Any], project_id: str) -> tuple[str, ...]:
    links: set[str] = {project_id}
    for key in ("task_id", "research_id", "checkpoint_id"):
        val = raw.get(key)
        if isinstance(val, str) and val:
            links.add(val)
    for key in ("dependencies", "evidence", "primary_sources", "project_scope", "tags"):
        val = raw.get(key)
        if isinstance(val, list):
            for entry in val:
                if isinstance(entry, str) and entry:
                    links.add(entry)
    return tuple(sorted(links))


def _record_title_and_text(raw: dict[str, Any], record_id: str, kind: str) -> tuple[str, str]:
    title = (
        raw.get("title")
        or raw.get("name")
        or raw.get("checkpoint_id")
        or raw.get("document_id")
        or record_id
    )
    parts: list[str] = [record_id, kind, str(title)]
    for field in (
        "summary",
        "description",
        "status_note",
        "next_action",
        "continuation_point",
        "status",
        "owner",
        "repository",
        "tags",
        "affected_area",
        "evidence",
        "path",
    ):
        if field in raw and raw[field] is not None:
            parts.extend(_flatten_strings(raw[field]))
    return str(title), " ".join(part for part in parts if part)


class FederatedQueryEngine:
    """Deterministic multi-backend read-only query engine over local UPKB indexes."""

    def __init__(self, upkb_root: str | Path, sql_database_path: str | Path | None = None) -> None:
        self._root = Path(upkb_root).resolve()
        self._sql_database_path = Path(sql_database_path).resolve() if sql_database_path is not None else None
        self._provenance: dict[str, str] = {}
        self._corpus: tuple[_CorpusRecord, ...] = self._load_corpus()

    @property
    def upkb_root(self) -> Path:
        return self._root

    def _load_corpus(self) -> tuple[_CorpusRecord, ...]:
        records: list[_CorpusRecord] = []
        root_label = self._root.name or "UPKB"
        for rel_path, container_key, id_key, kind in _INDEX_SPECS:
            file_path = (self._root / rel_path).resolve()
            if self._root not in file_path.parents or not file_path.is_file():
                continue
            raw_bytes = file_path.read_bytes()
            digest = hashlib.sha256(raw_bytes).hexdigest()
            prov_key = f"{root_label}/{rel_path}"
            self._provenance[prov_key] = digest
            data = json.loads(raw_bytes.decode("utf-8"))
            items = data.get(container_key, []) if isinstance(data, dict) else []
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                rec_id = entry.get(id_key)
                project_id = entry.get("project_id")
                if not isinstance(rec_id, str) or not rec_id:
                    continue
                if not isinstance(project_id, str) or not project_id:
                    continue
                title, text = _record_title_and_text(entry, rec_id, kind)
                verif = entry.get("verification_status") or entry.get("status")
                updated = entry.get("updated_at") or entry.get("source_date")
                records.append(
                    _CorpusRecord(
                        record_id=rec_id,
                        record_kind=kind,
                        project_id=project_id,
                        title=title,
                        text=text,
                        source_path=prov_key,
                        source_sha256=digest,
                        verification_status=str(verif) if verif is not None else None,
                        updated_at=str(updated) if updated is not None else None,
                        links=_extract_links(entry, project_id),
                    )
                )
        return tuple(records)

    def _search_sql_fts(
        self, query_tokens: list[str], scoped: list[_CorpusRecord]
    ) -> list[str]:
        if not query_tokens or not scoped:
            return []
        unique_tokens = list(dict.fromkeys(query_tokens))
        conn = sqlite3.connect(":memory:")
        try:
            by_key = {f"{rec.record_kind}:{rec.record_id}": rec for rec in scoped}
            use_fts5 = True
            try:
                conn.execute(
                    "CREATE VIRTUAL TABLE docs USING fts5(rec_key UNINDEXED, body, tokenize='unicode61')"
                )
            except sqlite3.OperationalError:
                use_fts5 = False
                conn.execute("CREATE TABLE docs (rec_key TEXT PRIMARY KEY, body TEXT)")
            conn.executemany(
                "INSERT INTO docs(rec_key, body) VALUES (?, ?)",
                [(key, rec.text.lower()) for key, rec in by_key.items()],
            )
            if use_fts5:
                safe_terms = [t.replace('"', "") for t in unique_tokens]
                match_expr = " OR ".join(f'"{term}"' for term in safe_terms if term)
                if not match_expr:
                    return []
                try:
                    rows = conn.execute(
                        "SELECT rec_key FROM docs WHERE docs MATCH ? ORDER BY bm25(docs), rec_key",
                        (match_expr,),
                    ).fetchall()
                    if rows:
                        return [row[0] for row in rows]
                except sqlite3.OperationalError:
                    pass
            # Deterministic LIKE fallback (or substring supplement for partial tokens)
            where = " OR ".join("body LIKE ?" for _ in unique_tokens)
            params = [f"%{tok}%" for tok in unique_tokens]
            rows = conn.execute(
                f"SELECT rec_key, body FROM docs WHERE {where}", params
            ).fetchall()
            scored: list[tuple[int, str]] = []
            for rec_key, body in rows:
                hits = sum(1 for tok in unique_tokens if tok in body)
                scored.append((-hits, rec_key))
            scored.sort()
            return [item[1] for item in scored]
        finally:
            conn.close()

    def _search_vector_tfidf(
        self, query_tokens: list[str], scoped: list[_CorpusRecord]
    ) -> list[str]:
        if not query_tokens or not scoped:
            return []
        docs_tokens: dict[str, list[str]] = {
            f"{rec.record_kind}:{rec.record_id}": _tokenize(rec.text) for rec in scoped
        }
        num_docs = len(docs_tokens)
        df: dict[str, int] = {}
        for tokens in docs_tokens.values():
            for tok in set(tokens):
                df[tok] = df.get(tok, 0) + 1

        def idf(term: str) -> float:
            return math.log((1.0 + num_docs) / (1.0 + df.get(term, 0))) + 1.0

        q_vec: dict[str, float] = {}
        for tok in query_tokens:
            q_vec[tok] = q_vec.get(tok, 0.0) + idf(tok)
        q_norm = math.sqrt(sum(v * v for v in q_vec.values()))
        if q_norm == 0.0:
            return []

        scored: list[tuple[float, str]] = []
        for rec_key, tokens in docs_tokens.items():
            if not tokens:
                continue
            tf: dict[str, float] = {}
            for tok in tokens:
                tf[tok] = tf.get(tok, 0.0) + 1.0
            d_vec = {tok: count * idf(tok) for tok, count in tf.items()}
            dot = sum(q_vec[tok] * d_vec.get(tok, 0.0) for tok in q_vec)
            if dot <= 0.0:
                continue
            d_norm = math.sqrt(sum(v * v for v in d_vec.values()))
            if d_norm == 0.0:
                continue
            scored.append((-(dot / (q_norm * d_norm)), rec_key))
        scored.sort()
        return [item[1] for item in scored]

    def _search_graph_links(
        self, query_tokens: list[str], scoped: list[_CorpusRecord]
    ) -> list[str]:
        if not query_tokens or not scoped:
            return []
        token_set = set(query_tokens)
        by_key = {f"{rec.record_kind}:{rec.record_id}": rec for rec in scoped}
        seeds: set[str] = set()
        link_to_keys: dict[str, list[str]] = {}
        for key, rec in by_key.items():
            rec_tokens = set(_tokenize(rec.record_id + " " + rec.title + " " + " ".join(rec.links)))
            if token_set & rec_tokens:
                seeds.add(key)
            for link in rec.links:
                link_to_keys.setdefault(link, []).append(key)

        if not seeds:
            return []
        scores: dict[str, int] = {}
        for seed_key in seeds:
            scores[seed_key] = scores.get(seed_key, 0) + 3
            for link in by_key[seed_key].links:
                for neighbor in link_to_keys.get(link, ()):
                    if neighbor != seed_key:
                        scores[neighbor] = scores.get(neighbor, 0) + 1
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [item[0] for item in ranked]

    def search(self, request: QueryRequest) -> QueryResponse:
        """Execute federated search with access control, RRF, and degradation."""
        if request.top_k <= 0:
            raise ValueError("top_k must be positive")
        unknown = [name for name in request.enabled_adapters if name not in _SUPPORTED_ADAPTERS]
        if unknown:
            raise ValueError(f"unsupported adapters requested: {', '.join(unknown)}")
        if not request.allowed_projects:
            return QueryResponse(
                query=request.query,
                hits=(),
                degraded=False,
                degraded_adapters=(),
                adapters_used=(),
                policy_notice="access_denied: empty allowed_projects",
                provenance_files=dict(self._provenance),
            )

        scoped = [rec for rec in self._corpus if rec.project_id in request.allowed_projects]
        scoped_by_key = {f"{rec.record_kind}:{rec.record_id}": rec for rec in scoped}
        query_tokens = _tokenize(request.query)

        runners: dict[str, Callable[[list[str], list[_CorpusRecord]], list[str]]] = {
            "sql_fts": self._search_sql_fts,
            "vector_tfidf": self._search_vector_tfidf,
            "graph_links": self._search_graph_links,
        }
        degraded_adapters: list[tuple[str, str]] = []
        adapters_used: list[str] = []
        fused_scores: dict[str, float] = {}
        matched_by: dict[str, list[str]] = {}

        for adapter in request.enabled_adapters:
            try:
                if adapter in request.fail_adapters:
                    raise RuntimeError(f"injected adapter failure for {adapter}")
                ranking = runners[adapter](query_tokens, scoped)
            except Exception as exc:
                degraded_adapters.append((adapter, type(exc).__name__))
                continue
            adapters_used.append(adapter)
            for rank, key in enumerate(ranking, start=1):
                if key not in scoped_by_key:
                    continue
                fused_scores[key] = fused_scores.get(key, 0.0) + 1.0 / (_RRF_K + rank)
                matched_by.setdefault(key, []).append(adapter)

        ranked_keys = sorted(
            fused_scores,
            key=lambda k: (-fused_scores[k], scoped_by_key[k].record_id, k),
        )[: request.top_k]

        hits: list[QueryHit] = []
        for key in ranked_keys:
            rec = scoped_by_key[key]
            # Defense-in-depth project isolation check before result construction
            if rec.project_id not in request.allowed_projects:
                continue
            snippet = rec.text[:220].strip()
            hits.append(
                QueryHit(
                    record_id=rec.record_id,
                    record_kind=rec.record_kind,
                    project_id=rec.project_id,
                    title=rec.title,
                    source_path=rec.source_path,
                    source_sha256=rec.source_sha256,
                    verification_status=rec.verification_status,
                    updated_at=rec.updated_at,
                    matched_adapters=tuple(matched_by[key]),
                    rrf_score=round(fused_scores[key], 8),
                    snippet=snippet,
                )
            )

        # Optional SQL source: enabled only by explicit constructor configuration.
        # The existing JSON adapters remain the default and are never replaced.
        if self._sql_database_path is not None:
            adapter = "upkb_sql"
            try:
                from UPKB.SQL.query import ProjectKnowledgeReader

                reader = ProjectKnowledgeReader(
                    self._sql_database_path,
                    allowed_projects=set(request.allowed_projects),
                )
                sql_hits: list[tuple[str, dict[str, Any]]] = []
                for project_id in sorted(request.allowed_projects):
                    for item in reader.search_project(project_id, request.query, limit=request.top_k):
                        sql_hits.append((project_id, item))
                adapters_used.append(adapter)
                for rank, (project_id, item) in enumerate(sql_hits, start=1):
                    record_id = str(item.get("record_id") or "")
                    if not record_id:
                        continue
                    kind = str(item.get("kind") or "sql_record")
                    base_key = f"{kind}:{record_id}"
                    if base_key in scoped_by_key and scoped_by_key[base_key].project_id == project_id:
                        key = base_key
                    else:
                        key = f"{project_id}:{kind}:{record_id}"
                    snapshot = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                    digest = hashlib.sha256(snapshot.encode("utf-8")).hexdigest()
                    sql_record = _CorpusRecord(
                        record_id=record_id,
                        record_kind=kind,
                        project_id=project_id,
                        title=str(item.get("title") or record_id),
                        text=str(item.get("snippet") or "")[:220],
                        source_path=f"sqlite-readonly:{self._sql_database_path.name}",
                        source_sha256=digest,
                        verification_status=None,
                        updated_at=None,
                        links=(project_id,),
                    )
                    scoped_by_key.setdefault(key, sql_record)
                    fused_scores[key] = fused_scores.get(key, 0.0) + 1.0 / (_RRF_K + rank)
                    matched_by.setdefault(key, []).append(adapter)
            except Exception as exc:
                degraded_adapters.append((adapter, type(exc).__name__))

        ranked_keys = sorted(
            fused_scores,
            key=lambda k: (-fused_scores[k], scoped_by_key[k].record_id, k),
        )[: request.top_k]

        hits: list[QueryHit] = []
        for key in ranked_keys:
            rec = scoped_by_key[key]
            if rec.project_id not in request.allowed_projects:
                continue
            hits.append(
                QueryHit(
                    record_id=rec.record_id,
                    record_kind=rec.record_kind,
                    project_id=rec.project_id,
                    title=rec.title,
                    source_path=rec.source_path,
                    source_sha256=rec.source_sha256,
                    verification_status=rec.verification_status,
                    updated_at=rec.updated_at,
                    matched_adapters=tuple(matched_by[key]),
                    rrf_score=round(fused_scores[key], 8),
                    snippet=rec.text[:220].strip(),
                )
            )

        notice: str | None = None
        if not adapters_used and request.enabled_adapters:
            notice = "all_enabled_adapters_degraded"
        return QueryResponse(
            query=request.query,
            hits=tuple(hits),
            degraded=bool(degraded_adapters),
            degraded_adapters=tuple(degraded_adapters),
            adapters_used=tuple(adapters_used),
            policy_notice=notice,
            provenance_files=dict(self._provenance),
        )
