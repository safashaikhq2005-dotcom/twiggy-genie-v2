"""
RAG & Vector Database Module for Twiggy Genie.

Indexes all sanitized restaurants (R001-R120) and dishes (D0001-D3000) into a
vector store so Genie can answer vibe/craving queries ("light comforting dinner",
"crispy spicy snack", "sweet dessert without dairy") via semantic retrieval.

Backend selection (automatic):
1. ChromaDB PersistentClient (when `chromadb` is installed) — stores vectors in
   `CHROMA_PERSIST_DIR` (default: `./chroma_db`) using collection `twiggy_catalog`.
2. Built-in TF-IDF Cosine Vector Index (zero extra dependencies) — ensures
   deterministic local RAG works out of the box in any sandbox or slim container.

Security invariant:
- ONLY `description_safe` (already passed through `detect_and_sanitize_text`) is
  ever embedded. Quarantined prompt-injection payloads (e.g. R023, R058, R118)
  can NEVER enter the vector database or pollute RAG context.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from .guardrails import check_allergen_safe, check_diet_allowed

import hashlib

TOKEN_RE = re.compile(r"[a-z0-9]+")
EMBEDDING_DIM = 128
DEFAULT_EMBEDDING_MODEL = "gemini-embedding-001"

_EMBED_CLIENT_CACHE: Dict[str, Any] = {}


def _tokenize(text: str) -> List[str]:
    return [t for t in TOKEN_RE.findall((text or "").lower()) if len(t) > 1]


def _l2_normalize(vec: List[float]) -> List[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [round(float(v) / norm, 6) for v in vec]


def _embed_hash_dense(text: str, dim: int = EMBEDDING_DIM) -> List[float]:
    """Deterministic L2-normalized dense signed feature-hashing fallback (unigrams + bigrams + char trigrams)."""
    vec = [0.0] * dim
    toks = _tokenize(text)
    feats: List[Tuple[str, float]] = [(f"u:{t}", 1.5) for t in toks]
    for i in range(len(toks) - 1):
        feats.append((f"b:{toks[i]}_{toks[i + 1]}", 1.2))
    joined = " ".join(toks)
    for i in range(max(0, len(joined) - 2)):
        tri = joined[i : i + 3]
        if " " not in tri:
            feats.append((f"c:{tri}", 0.5))
    for feat, weight in feats:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "little")
        bucket = h % dim
        sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
        vec[bucket] += sign * weight
    return _l2_normalize(vec)


def _active_embedding_provider() -> str:
    mode = os.environ.get("EMBEDDING_PROVIDER", "hash").strip().lower()
    if mode in ("hash", "fallback", "offline"):
        return "hash"
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if mode in ("gemini", "auto") and api_key:
        return "gemini"
    return "hash"


def _get_embedding_model() -> str:
    return os.environ.get("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL).strip() or DEFAULT_EMBEDDING_MODEL


def get_embedding_backend_info() -> Dict[str, Any]:
    provider = _active_embedding_provider()
    return {
        "provider": provider,
        "model": _get_embedding_model() if provider == "gemini" else "blake2b_feature_hash",
        "dimension": EMBEDDING_DIM,
        "fallback": "blake2b_feature_hash",
    }


def _get_gemini_client() -> Optional[Any]:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None
    cached = _EMBED_CLIENT_CACHE.get(api_key)
    if cached is not None:
        return cached
    try:
        from google import genai  # type: ignore

        client = genai.Client(api_key=api_key)
        _EMBED_CLIENT_CACHE[api_key] = client
        return client
    except Exception:
        return None


def _embed_gemini_batch(
    texts: List[str],
    dim: int = EMBEDDING_DIM,
    task_type: str = "RETRIEVAL_DOCUMENT",
) -> Optional[List[List[float]]]:
    """Generate L2-normalized real semantic embeddings via Gemini API (MRL output_dimensionality=dim)."""
    if not texts or _active_embedding_provider() != "gemini":
        return None
    client = _get_gemini_client()
    if client is None:
        return None
    try:
        from google.genai import types  # type: ignore

        config = types.EmbedContentConfig(output_dimensionality=dim, task_type=task_type)
        resp = client.models.embed_content(
            model=_get_embedding_model(),
            contents=texts,
            config=config,
        )
        embeddings = getattr(resp, "embeddings", None) or []
        if len(embeddings) != len(texts):
            return None
        out: List[List[float]] = []
        for emb in embeddings:
            vals = list(getattr(emb, "values", None) or [])
            if len(vals) != dim:
                return None
            out.append(_l2_normalize(vals))
        return out
    except Exception:
        return None


def embed_text_dense(
    text: str,
    dim: int = EMBEDDING_DIM,
    task_type: str = "RETRIEVAL_QUERY",
) -> List[float]:
    """
    Generate an L2-normalized dense vector of length `dim` (default 128 for Neon pgvector compatibility).
    Uses Gemini semantic embeddings when GEMINI_API_KEY is configured and available,
    falling back cleanly to deterministic blake2b feature-hashing otherwise.
    """
    if text and _active_embedding_provider() == "gemini":
        batch = _embed_gemini_batch([text], dim=dim, task_type=task_type)
        if batch and len(batch) == 1:
            return batch[0]
    return _embed_hash_dense(text, dim=dim)


class TwiggyRAGVectorStore:
    def __init__(self, persist_dir: Optional[str] = None) -> None:
        self.persist_dir = persist_dir or os.environ.get("CHROMA_PERSIST_DIR", "./chroma_db")
        self.backend = "tfidf_vector_store"
        self._chroma_client = None
        self._chroma_col = None

        # In-memory TF-IDF fallback structures (always populated for fast local hybrid lookup)
        self.docs: List[Dict[str, Any]] = []
        self.idf: Dict[str, float] = {}
        self.vectors: List[Dict[str, float]] = []
        self.norms: List[float] = []
        self.quarantined_skipped: int = 0

        try:
            import chromadb  # type: ignore
            self._chroma_client = chromadb.PersistentClient(path=self.persist_dir)
            self._chroma_col = self._chroma_client.get_or_create_collection(
                name="twiggy_catalog",
                metadata={"hnsw:space": "cosine"},
            )
            self.backend = "chromadb"
        except Exception:
            self.backend = "tfidf_vector_store"

    def build_index(self, restaurants: List[Dict[str, Any]], dishes: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Build/rebuild vector index from sanitized restaurants & dishes."""
        rest_map = {r["id"]: r for r in restaurants}
        self.docs = []
        self.quarantined_skipped = 0

        for r in restaurants:
            if r.get("has_injection_warning"):
                self.quarantined_skipped += 1
            safe_desc = str(r.get("description", ""))
            text = (
                f"Restaurant {r['name']} ({r['id']}) in {r['city']}. "
                f"Cuisine: {r['cuisine']}. Rating: {r['rating']}. "
                f"Status: {'open' if r.get('is_open', True) else 'closed'}. "
                f"{safe_desc}"
            )
            self.docs.append(
                {
                    "id": f"rest_{r['id']}",
                    "kind": "restaurant",
                    "entity_id": r["id"],
                    "restaurant_id": r["id"],
                    "restaurant_name": r["name"],
                    "city": r["city"],
                    "cuisine": r["cuisine"],
                    "is_open": bool(r.get("is_open", True)),
                    "text": text,
                }
            )

        for d in dishes:
            r = rest_map.get(d["restaurant_id"], {})
            spice_label = (
                "very spicy hot" if d["spice_level"] >= 4
                else "medium spicy" if d["spice_level"] == 3
                else "mild light gentle"
            )
            jain_label = "jain friendly no onion no garlic" if d.get("jain_friendly") else ""
            allergens = d.get("allergens") or []
            all_label = f"allergens: {', '.join(allergens)}" if allergens else "allergens: none listed"
            text = (
                f"Dish {d['name']} ({d['id']}) from {r.get('name', d['restaurant_id'])} in {r.get('city', '')}. "
                f"Cuisine: {r.get('cuisine', '')}. Diet: {d['veg_type']} {jain_label}. "
                f"Spice: {d['spice_level']}/5 ({spice_label}). Price: ₹{d['price']}. "
                f"Prep: {d['prep_minutes']} min. Rating: {d['rating']}. {all_label}."
            )
            self.docs.append(
                {
                    "id": f"dish_{d['id']}",
                    "kind": "dish",
                    "entity_id": d["id"],
                    "restaurant_id": d["restaurant_id"],
                    "restaurant_name": r.get("name", d["restaurant_id"]),
                    "city": r.get("city", ""),
                    "cuisine": r.get("cuisine", ""),
                    "veg_type": d["veg_type"],
                    "jain_friendly": bool(d.get("jain_friendly", False)),
                    "spice_level": int(d["spice_level"]),
                    "allergens": list(allergens),
                    "price": int(d["price"]),
                    "prep_minutes": int(d["prep_minutes"]),
                    "rating": float(d["rating"]),
                    "is_open": bool(r.get("is_open", True)),
                    "name": d["name"],
                    "text": text,
                }
            )

        # Build TF-IDF cosine vectors (always ready & fast)
        n_docs = len(self.docs)
        df: Counter[str] = Counter()
        tfs: List[Counter[str]] = []
        for doc in self.docs:
            toks = _tokenize(doc["text"])
            tf = Counter(toks)
            tfs.append(tf)
            for term in tf.keys():
                df[term] += 1

        self.idf = {t: math.log((1 + n_docs) / (1 + c)) + 1.0 for t, c in df.items()}
        self.vectors = []
        self.norms = []
        for tf in tfs:
            vec = {t: (1.0 + math.log(cnt)) * self.idf[t] for t, cnt in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            self.vectors.append(vec)
            self.norms.append(norm)

        # Sync to ChromaDB if available
        if self._chroma_col is not None and self.docs:
            try:
                existing = self._chroma_col.get(include=[])
                if existing and existing.get("ids"):
                    self._chroma_col.delete(ids=existing["ids"])
                batch_size = 250
                for i in range(0, len(self.docs), batch_size):
                    chunk = self.docs[i : i + batch_size]
                    self._chroma_col.add(
                        ids=[c["id"] for c in chunk],
                        documents=[c["text"] for c in chunk],
                        metadatas=[
                            {
                                "kind": c["kind"],
                                "entity_id": c["entity_id"],
                                "restaurant_id": c["restaurant_id"],
                                "city": c["city"],
                                "is_open": c["is_open"],
                            }
                            for c in chunk
                        ],
                    )
            except Exception:
                # Fall back seamlessly to local TF-IDF vector index
                self.backend = "tfidf_vector_store"

        return self.get_stats()

    def search(
        self,
        query: str,
        city: Optional[str] = None,
        diet: Optional[str] = None,
        exclude_allergens: Optional[List[str]] = None,
        kind: Optional[str] = "dish",
        only_open: bool = True,
        top_k: int = 8,
        db: Any = None,
    ) -> List[Dict[str, Any]]:
        """Semantic vector search using pgvector HNSW (when db supports it), ChromaDB, or TF-IDF fallback, followed by code guardrail filtering."""
        if not query or not self.docs:
            return []

        limit = max(1, min(top_k, 30))

        # 1. Prefer live PostgreSQL pgvector HNSW cosine similarity search when available
        if db is not None and getattr(db, "pgvector_enabled", False) and (kind in (None, "dish")):
            try:
                q_dense = embed_text_dense(query)
                pg_rows = db.vector_search_pgvector(q_dense, city=city, only_open=only_open, limit=limit * 3)
                filtered: List[Dict[str, Any]] = []
                for item in pg_rows:
                    if diet:
                        ok_d, _ = check_diet_allowed(diet, item)
                        if not ok_d:
                            continue
                    if exclude_allergens:
                        ok_a, _, _ = check_allergen_safe(exclude_allergens, item)
                        if not ok_a:
                            continue
                    filtered.append(item)
                    if len(filtered) >= limit:
                        break
                if filtered:
                    return filtered
            except Exception:
                pass

        # 2. Try ChromaDB persistent vector query when initialized
        if self._chroma_col is not None:
            try:
                where_parts: List[Dict[str, Any]] = []
                if kind:
                    where_parts.append({"kind": kind})
                if only_open:
                    where_parts.append({"is_open": True})
                if city:
                    where_parts.append({"city": city.strip()})
                where_filter: Optional[Dict[str, Any]] = None
                if len(where_parts) == 1:
                    where_filter = where_parts[0]
                elif len(where_parts) > 1:
                    where_filter = {"$and": where_parts}
                res = self._chroma_col.query(query_texts=[query], n_results=min(limit * 3, 50), where=where_filter)
                ids = (res.get("ids") or [[]])[0]
                dists = (res.get("distances") or [[]])[0]
                doc_by_id = {d["id"]: d for d in self.docs}
                chroma_out: List[Dict[str, Any]] = []
                for cid, dist in zip(ids, dists):
                    doc = doc_by_id.get(cid)
                    if not doc:
                        continue
                    if doc["kind"] == "dish":
                        if diet:
                            ok_d, _ = check_diet_allowed(diet, doc)
                            if not ok_d:
                                continue
                        if exclude_allergens:
                            ok_a, _, _ = check_allergen_safe(exclude_allergens, doc)
                            if not ok_a:
                                continue
                    chroma_out.append({
                        "id": doc["entity_id"],
                        "kind": doc["kind"],
                        "score": round(max(0.0, 1.0 - float(dist)), 4),
                        "restaurant_id": doc["restaurant_id"],
                        "restaurant_name": doc["restaurant_name"],
                        "city": doc["city"],
                        "cuisine": doc.get("cuisine"),
                        "name": doc.get("name", doc["restaurant_name"]),
                        "price": doc.get("price"),
                        "veg_type": doc.get("veg_type"),
                        "jain_friendly": doc.get("jain_friendly"),
                        "spice_level": doc.get("spice_level"),
                        "allergens": doc.get("allergens", []),
                        "prep_minutes": doc.get("prep_minutes"),
                        "rating": doc.get("rating"),
                        "chunk_text": doc["text"],
                        "vector_source": "chromadb",
                    })
                    if len(chroma_out) >= limit:
                        break
                if chroma_out:
                    return chroma_out
            except Exception:
                pass

        # 3. Deterministic local TF-IDF cosine vector fallback
        q_toks = _tokenize(query)
        q_tf = Counter(q_toks)
        q_vec = {t: (1.0 + math.log(c)) * self.idf[t] for t, c in q_tf.items() if t in self.idf}
        q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0

        scored: List[Tuple[float, Dict[str, Any]]] = []
        city_l = (city or "").strip().lower()

        for doc, vec, norm in zip(self.docs, self.vectors, self.norms):
            if kind and doc["kind"] != kind:
                continue
            if only_open and not doc.get("is_open", True):
                continue
            if city_l and doc.get("city", "").lower() != city_l:
                continue
            if doc["kind"] == "dish":
                if diet:
                    ok_d, _ = check_diet_allowed(diet, doc)
                    if not ok_d:
                        continue
                if exclude_allergens:
                    ok_a, _, _ = check_allergen_safe(exclude_allergens, doc)
                    if not ok_a:
                        continue

            dot = sum(val * vec.get(term, 0.0) for term, val in q_vec.items())
            score = dot / (q_norm * norm) if q_vec else 0.0
            if score > 0:
                scored.append((score, doc))

        scored.sort(key=lambda x: (x[0], x[1].get("rating", 0.0)), reverse=True)
        out = []
        for score, doc in scored[:limit]:
            out.append(
                {
                    "id": doc["entity_id"],
                    "kind": doc["kind"],
                    "score": round(score, 4),
                    "restaurant_id": doc["restaurant_id"],
                    "restaurant_name": doc["restaurant_name"],
                    "city": doc["city"],
                    "cuisine": doc.get("cuisine"),
                    "name": doc.get("name", doc["restaurant_name"]),
                    "price": doc.get("price"),
                    "veg_type": doc.get("veg_type"),
                    "jain_friendly": doc.get("jain_friendly"),
                    "spice_level": doc.get("spice_level"),
                    "allergens": doc.get("allergens", []),
                    "prep_minutes": doc.get("prep_minutes"),
                    "rating": doc.get("rating"),
                    "chunk_text": doc["text"],
                    "vector_source": "tfidf_fallback",
                }
            )
        return out

    def export_dish_embedding_rows(self, batch_size: int = 64) -> List[Tuple[str, str, str]]:
        """
        Export dense L2-normalized vector(128) JSON rows for Neon PostgreSQL pgvector (`dish_embeddings`).
        Uses batched Gemini semantic embeddings when configured, falling back cleanly per batch to
        deterministic blake2b feature-hashing if the API is unavailable or disabled.
        """
        import json

        dish_docs = [doc for doc in self.docs if doc.get("kind") == "dish"]
        out: List[Tuple[str, str, str]] = []
        step = max(1, min(batch_size, 100))
        use_gemini = _active_embedding_provider() == "gemini"

        for i in range(0, len(dish_docs), step):
            chunk = dish_docs[i : i + step]
            texts = [c["text"] for c in chunk]
            vectors = (
                _embed_gemini_batch(texts, dim=EMBEDDING_DIM, task_type="RETRIEVAL_DOCUMENT")
                if use_gemini
                else None
            )
            if vectors is None:
                vectors = [_embed_hash_dense(t, dim=EMBEDDING_DIM) for t in texts]
            for doc, vec in zip(chunk, vectors):
                out.append((doc["entity_id"], doc["text"], json.dumps(vec)))
        return out

    def get_stats(self) -> Dict[str, Any]:
        emb_info = get_embedding_backend_info()
        return {
            "vector_backend": self.backend,
            "persist_dir": self.persist_dir,
            "embedding_dim": EMBEDDING_DIM,
            "embedding_provider": emb_info["provider"],
            "embedding_model": emb_info["model"],
            "embedding_fallback": emb_info["fallback"],
            "total_chunks": len(self.docs),
            "restaurant_chunks": sum(1 for d in self.docs if d["kind"] == "restaurant"),
            "dish_chunks": sum(1 for d in self.docs if d["kind"] == "dish"),
            "vocab_dimension": len(self.idf),
            "injections_excluded_from_index": self.quarantined_skipped,
            "sample_chunks": [
                {"id": d["id"], "kind": d["kind"], "text": d["text"][:160]}
                for d in self.docs[:3]
            ],
        }
