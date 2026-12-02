"""
FixMyCampus - Local AI Duplicate Complaint Detector
---------------------------------------------------
Detects potential duplicate campus complaints locally without external APIs or keys.

Method:
- Normalizes casing, punctuation, spelling typos, and common campus expressions
- Builds local unigram + bigram TF-IDF vectors with numpy and computes cosine similarity
- Incorporates category alignment, campus location overlap, and recency/open-ticket priority
- Avoids self-matching and handles empty/error inputs safely
"""

import math
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
import numpy as np


DEFAULT_SIMILARITY_THRESHOLD = 0.56

SPELLING_NORMALIZATIONS: Dict[str, str] = {
    "electricty": "electricity",
    "eletricity": "electricity",
    "eletric": "electric",
    "tubelight": "light",
    "tubelights": "light",
    "bulb": "light",
    "bulbs": "light",
    "flickering": "flicker",
    "blinking": "flicker",
    "leeking": "leak",
    "leakege": "leak",
    "leaking": "leak",
    "leakage": "leak",
    "leaks": "leak",
    "dripping": "drip",
    "drips": "drip",
    "faucet": "tap",
    "faucets": "tap",
    "taps": "tap",
    "pipes": "pipe",
    "wifii": "wifi",
    "wi-fi": "wifi",
    "wi fi": "wifi",
    "netwrok": "network",
    "intenet": "internet",
    "projecor": "projector",
    "projecter": "projector",
    "computr": "computer",
    "tiolet": "toilet",
    "washrom": "washroom",
    "restroom": "washroom",
    "bathroom": "washroom",
    "garbge": "garbage",
    "trash": "garbage",
    "rubbish": "garbage",
    "dustbn": "dustbin",
    "diry": "dirty",
    "unhygenic": "unhygienic",
    "ceilling": "ceiling",
    "furnture": "furniture",
    "securty": "security",
    "broken": "break",
    "damaged": "break",
    "stopped working": "break",
    "not working": "break",
    "fans": "fan",
    "lights": "light",
    "wires": "wire",
    "chairs": "chair",
    "desks": "desk",
    "benches": "bench",
    "classrooms": "classroom",
    "rooms": "room",
    "overflowing": "overflow",
    "clogged": "clog",
    "blocked": "clog",
    "second": "2nd",
    "first": "1st",
    "third": "3rd",
    "continuously": "continuous",
    "constantly": "continuous",
}

STOP_WORDS = {
    "the", "a", "an", "and", "or", "is", "are", "was", "were", "be", "been",
    "in", "on", "at", "to", "for", "of", "with", "from", "by", "this", "that",
    "it", "there", "here", "please", "kindly", "very", "much", "has", "have",
    "not", "no", "need", "needs", "getting", "issue", "problem", "complaint",
}


def normalize_complaint_text(text: str) -> str:
    """Normalizes case, punctuation, common typos, and word variants."""
    if not text or not isinstance(text, str):
        return ""
    cleaned = re.sub(r"[^a-z0-9\s-]", " ", text.lower()).replace("-", " ")
    # Multi-word replacements first
    for phrase, repl in SPELLING_NORMALIZATIONS.items():
        if " " in phrase and phrase in cleaned:
            cleaned = cleaned.replace(phrase, repl)
    tokens = []
    for tok in cleaned.split():
        mapped = SPELLING_NORMALIZATIONS.get(tok, tok)
        tokens.extend(mapped.split())
    return " ".join(tokens)


def tokenize_with_bigrams(text: str) -> List[str]:
    """Generates normalized unigrams and bigrams excluding stop words."""
    norm = normalize_complaint_text(text)
    if not norm:
        return []
    words = [w for w in norm.split() if len(w) > 1 and w not in STOP_WORDS]
    if not words:
        return []
    bigrams = [f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1)]
    return words + bigrams


def compute_tfidf_cosine_similarities(query_tokens: List[str], docs_tokens: List[List[str]]) -> List[float]:
    """
    Computes cosine similarity between query_tokens and each document in docs_tokens
    using local TF-IDF vectors and numpy.
    """
    if not query_tokens or not docs_tokens:
        return [0.0] * len(docs_tokens)

    all_docs = [query_tokens] + docs_tokens
    vocab: Dict[str, int] = {}
    for doc in all_docs:
        for tok in doc:
            if tok not in vocab:
                vocab[tok] = len(vocab)

    if not vocab:
        return [0.0] * len(docs_tokens)

    num_docs = len(all_docs)
    num_terms = len(vocab)
    tf_matrix = np.zeros((num_docs, num_terms), dtype=np.float64)
    df = np.zeros(num_terms, dtype=np.float64)

    for row_idx, doc in enumerate(all_docs):
        if not doc:
            continue
        counts: Dict[int, int] = {}
        for tok in doc:
            idx = vocab[tok]
            counts[idx] = counts.get(idx, 0) + 1
        doc_len = float(len(doc))
        for idx, cnt in counts.items():
            tf_matrix[row_idx, idx] = cnt / doc_len
            df[idx] += 1.0

    idf = np.log((1.0 + num_docs) / (1.0 + df)) + 1.0
    tfidf = tf_matrix * idf

    norms = np.linalg.norm(tfidf, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    normalized = tfidf / norms

    query_vec = normalized[0]
    doc_vecs = normalized[1:]
    sims = doc_vecs @ query_vec
    return [float(max(0.0, min(1.0, s))) for s in sims]


def _location_overlap(loc_a: str, loc_b: str) -> float:
    toks_a = {t for t in normalize_complaint_text(loc_a).split() if t not in STOP_WORDS}
    toks_b = {t for t in normalize_complaint_text(loc_b).split() if t not in STOP_WORDS}
    if not toks_a or not toks_b:
        return 0.0
    inter = len(toks_a & toks_b)
    union = len(toks_a | toks_b)
    return inter / union if union > 0 else 0.0


def _parse_age_days(submitted_at: str) -> Optional[float]:
    if not submitted_at:
        return None
    for fmt in ("%B %d, %Y at %I:%M %p", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(submitted_at.strip(), fmt)
            diff = (datetime.now() - dt).total_seconds() / 86400.0
            return max(0.0, diff)
        except Exception:
            continue
    return None


def find_duplicate_complaints(
    title: str,
    description: str,
    existing_complaints: List[Dict[str, Any]],
    category: str = "",
    location: str = "",
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    exclude_id: Optional[int] = None,
    exclude_tracking_id: str = "",
    max_results: int = 3,
) -> Dict[str, Any]:
    """
    Compares a complaint against existing complaints and returns ranked duplicate candidates
    above similarity_threshold.

    Returns:
      {
        "is_potential_duplicate": bool,
        "matches": [...],
        "best_match": dict or None,
        "similarity_threshold": float,
        "reason": str
      }
    """
    try:
        desc_clean = (description or "").strip()
        title_clean = (title or "").strip()
        if not desc_clean:
            return {
                "is_potential_duplicate": False,
                "matches": [],
                "best_match": None,
                "similarity_threshold": similarity_threshold,
                "reason": "Empty description provided; duplicate check skipped.",
            }

        query_text = f"{title_clean} {title_clean} {desc_clean}".strip()
        query_tokens = tokenize_with_bigrams(query_text)
        if not query_tokens or not existing_complaints:
            return {
                "is_potential_duplicate": False,
                "matches": [],
                "best_match": None,
                "similarity_threshold": similarity_threshold,
                "reason": "No comparable candidate tokens or existing complaints.",
            }

        filtered_candidates: List[Dict[str, Any]] = []
        docs_tokens: List[List[str]] = []

        for comp in existing_complaints:
            cid = comp.get("id")
            tid = (comp.get("tracking_id") or "").strip()
            if exclude_id is not None and cid == exclude_id:
                continue
            if exclude_tracking_id and tid == exclude_tracking_id.strip():
                continue

            c_title = comp.get("issue_title") or comp.get("title") or ""
            c_desc = comp.get("issue_description") or comp.get("description") or ""
            if not c_desc.strip() and not c_title.strip():
                continue

            c_tokens = tokenize_with_bigrams(f"{c_title} {c_title} {c_desc}")
            if not c_tokens:
                continue
            filtered_candidates.append(comp)
            docs_tokens.append(c_tokens)

        if not filtered_candidates:
            return {
                "is_potential_duplicate": False,
                "matches": [],
                "best_match": None,
                "similarity_threshold": similarity_threshold,
                "reason": "No eligible existing complaints to compare against.",
            }

        text_sims = compute_tfidf_cosine_similarities(query_tokens, docs_tokens)

        norm_cat = (category or "").strip().lower()
        scored_matches: List[Dict[str, Any]] = []

        for comp, text_sim in zip(filtered_candidates, text_sims):
            c_cat = (comp.get("issue_category") or comp.get("predicted_category") or "").strip()
            c_cat_lower = c_cat.lower()
            c_loc = comp.get("campus_location") or ""
            c_status = (comp.get("status") or "Pending").strip()

            # Start from text TF-IDF cosine similarity (primary signal)
            score = text_sim * 0.92

            # Category alignment vs conflict
            if norm_cat and c_cat_lower:
                if norm_cat == c_cat_lower:
                    score += 0.14 if text_sim >= 0.22 else 0.04
                else:
                    # Different categories should reduce duplicate likelihood cleanly below threshold
                    score -= 0.38

            # Campus location similarity
            loc_sim = _location_overlap(location, c_loc)
            if loc_sim > 0 and text_sim >= 0.20:
                score += 0.12 * loc_sim

            # Weight recent, unresolved complaints higher than older or already-resolved ones
            if c_status == "Resolved":
                score *= 0.65
            else:
                age_days = _parse_age_days(comp.get("submitted_at") or "")
                if age_days is not None:
                    if age_days <= 3.0:
                        score += 0.05 if text_sim >= 0.30 else 0.0
                    elif age_days > 30.0:
                        score *= 0.85

            final_score = round(max(0.0, min(0.99, score)), 2)

            if final_score >= similarity_threshold:
                scored_matches.append({
                    "complaint_id": comp.get("id"),
                    "tracking_id": comp.get("tracking_id"),
                    "title": comp.get("issue_title") or "",
                    "category": c_cat,
                    "description": comp.get("issue_description") or "",
                    "location": c_loc,
                    "status": c_status,
                    "submitted_at": comp.get("submitted_at") or "",
                    "similarity_score": final_score,
                    "similarity_pct": round(final_score * 100, 1),
                    "text_similarity": round(text_sim, 2),
                })

        scored_matches.sort(key=lambda m: (m["similarity_score"], m["status"] != "Resolved"), reverse=True)
        top_matches = scored_matches[:max_results]
        best = top_matches[0] if top_matches else None

        return {
            "is_potential_duplicate": bool(best),
            "matches": top_matches,
            "best_match": best,
            "similarity_threshold": similarity_threshold,
            "reason": (
                f"Matched existing complaint {best['tracking_id']} at {best['similarity_pct']}% similarity."
                if best else "No existing complaint exceeded the duplicate similarity threshold."
            ),
        }
    except Exception as exc:
        return {
            "is_potential_duplicate": False,
            "matches": [],
            "best_match": None,
            "similarity_threshold": similarity_threshold,
            "reason": f"Duplicate detection safely bypassed due to error: {exc}",
        }
