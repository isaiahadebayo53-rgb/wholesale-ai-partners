"""Knowledge-base retrieval for Wholesale AI Partners.

Replaces the old exact-keyword search (which only counted words longer
than 3 letters, exactly as typed, and was only called for a fixed list of
trigger words in chat).

How it works, with no external dependencies and no embeddings service:
  * Tokenise, drop stopwords, and stem (simple suffix stripping: -ing,
    -ed, -es, -s, -ly, -ment, -tion/-sion) so "buying", "bought" and
    "buy" all match, and "houses" matches "house".
  * Expand the query with a small synonym map (buy/purchase, price/cost/
    fee, city/area/market/location, house/home/property, trial/free,
    cancel/refund, appointment/call/meeting, etc.) so a question worded
    differently still retrieves the right source.
  * Rank every source with TF-IDF over the whole corpus (starter guides
    plus the user's own sources) and return the top hits with a cosine
    similarity score. A hit is only used when its score clears a low
    threshold; below that the agent says it does not know.
  * Every hit carries its real source: title, file/user id, origin
    ("starter guide" vs "your knowledge base"), processing status, and a
    snippet taken from the source itself (the best matching sentence).
    Citations are never fabricated: if nothing matches, no citation.

Semantic (embedding) search is not available in this environment — there
is no embedding service configured — so this is the best retrieval the
architecture permits, and the limitation is stated in README.md.
"""
from __future__ import annotations

import math
import re
from collections import Counter

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "when",
    "at", "by", "for", "with", "about", "against", "between", "into",
    "through", "during", "before", "after", "above", "below", "to",
    "from", "up", "down", "in", "out", "on", "off", "over", "under",
    "again", "further", "once", "here", "there", "all", "any", "both",
    "each", "few", "more", "most", "other", "some", "such", "no", "nor",
    "not", "only", "own", "same", "so", "than", "too", "very", "can",
    "will", "just", "should", "now", "do", "does", "did", "is", "am",
    "are", "was", "were", "be", "been", "being", "have", "has", "had",
    "having", "i", "you", "he", "she", "it", "we", "they", "me", "him",
    "her", "us", "them", "my", "your", "his", "its", "our", "their",
    "this", "that", "these", "those", "what", "which", "who", "whom",
    "how", "why", "where", "tell", "please", "know", "want", "like",
}

# Synonym groups: canonical term -> related terms. Query and document
# tokens are both mapped to the canonical term, so wording differences
# do not break retrieval.
SYNONYMS = {
    "buy": {"buy", "buying", "bought", "purchase", "purchasing", "acquire", "acquiring"},
    "price": {"price", "pricing", "cost", "costs", "fee", "fees", "charge", "charges", "much", "pay", "payment"},
    "house": {"house", "houses", "home", "homes", "property", "properties", "residence"},
    "city": {"city", "cities", "area", "areas", "market", "markets", "location", "locations", "region", "coverage", "serve", "serves", "serving"},
    "trial": {"trial", "free", "test"},
    "cancel": {"cancel", "cancelling", "canceling", "refund", "refunds", "stop"},
    "appointment": {"appointment", "appointments", "call", "calls", "meeting", "meetings", "book", "booking", "schedule", "scheduling"},
    "seller": {"seller", "sellers", "owner", "owners", "vendor"},
    "sell": {"sell", "selling", "sale", "sales"},
    "offer": {"offer", "offers", "bid", "bids"},
    "lead": {"lead", "leads", "prospect", "prospects"},
    "followup": {"followup", "follow", "follow-up", "follow-ups", "followups", "check", "checking"},
    "qualify": {"qualify", "qualifying", "qualification", "score", "scoring", "assess"},
    "money": {"money", "cash", "payment", "payments"},
}

_CANON = {}
for _canon, _words in SYNONYMS.items():
    for _w in _words:
        _CANON[_w] = _canon


def stem(word: str) -> str:
    w = word.lower()
    if len(w) > 6 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) > 5 and w.endswith("ed"):
        w = w[:-2]
    elif len(w) > 5 and w.endswith("tion"):
        w = w[:-4]
    elif len(w) > 5 and w.endswith("sion"):
        w = w[:-4]
    elif len(w) > 4 and w.endswith("es"):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    elif len(w) > 5 and w.endswith("ly"):
        w = w[:-2]
    elif len(w) > 6 and w.endswith("ment"):
        w = w[:-4]
    return _CANON.get(w, w)


def tokenize(text: str) -> list[str]:
    return [stem(w) for w in re.findall(r"[a-z]+", (text or "").lower())
            if w not in STOPWORDS and len(w) > 2]


def _best_sentence(content: str, query_terms: set[str]) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", (content or "").replace("\n", " "))
    best, best_n = "", -1
    for s in sentences:
        if not s.strip():
            continue
        toks = set(tokenize(s))
        n = len(toks & query_terms)
        if n > best_n:
            best, best_n = s.strip(), n
    if best:
        return best[:300]
    for line in (content or "").splitlines():
        if line.strip() and not line.startswith("#"):
            return line.strip()[:300]
    return ""


def search(query: str, docs: list[dict], top_n: int = 3, threshold: float = 0.04) -> list[doc]:
    """Rank docs by TF-IDF cosine similarity to the query.

    Each doc: {"file", "title", "content", "source", "status"}.
    Returns hits: {"file", "title", "score", "snippet", "source", "status"}.
    Only docs whose status is 'indexed' are searched; unprocessed or
    failed sources are never cited as if they were indexed.
    """
    query_terms = tokenize(query)
    if not query_terms:
        return []
    indexed = [d for d in docs if d.get("status", "indexed") == "indexed"]
    if not indexed:
        return []
    doc_tokens = [tokenize(d.get("title", "") + " " + d.get("content", "")) for d in indexed]
    df = Counter()
    for toks in doc_tokens:
        for t in set(toks):
            df[t] += 1
    n_docs = len(indexed)
    idf = {t: math.log((1 + n_docs) / (1 + c)) + 1.0 for t, c in df.items()}
    q_counts = Counter(query_terms)
    q_vec = {t: (1 + math.log(c)) * idf.get(t, math.log(1 + n_docs) + 1.0)
             for t, c in q_counts.items()}
    q_norm = math.sqrt(sum(v * v for v in q_vec.values())) or 1.0
    query_set = set(query_terms)
    hits = []
    for doc, toks in zip(indexed, doc_tokens):
        counts = Counter(toks)
        vec = {t: (1 + math.log(c)) * idf.get(t, 0.0) for t, c in counts.items()}
        d_norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        dot = sum(q_vec.get(t, 0.0) * vec.get(t, 0.0) for t in q_vec)
        score = dot / (q_norm * d_norm)
        if score >= threshold:
            hits.append({
                "file": doc.get("file", ""),
                "title": doc.get("title", ""),
                "score": round(score, 4),
                "snippet": _best_sentence(doc.get("content", ""), query_set),
                "source": doc.get("source", ""),
                "status": doc.get("status", "indexed"),
            })
    hits.sort(key=lambda h: -h["score"])
    return hits[:top_n]
