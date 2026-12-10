"""Deterministic text utilities shared by the mock embedder, reranker and mock LLM."""

import re
from functools import lru_cache

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
# Split after . ! ? unless it is the "p." of a citation label like "[Title, p. 2]".
_SENTENCE_RE = re.compile(r"(?<=[.!?])(?<!\bp\.)\s+(?=[A-Z0-9\"'(\[])")

STOPWORDS = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "further",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "herself",
        "him",
        "himself",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "itself",
        "just",
        "me",
        "more",
        "most",
        "my",
        "myself",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "ours",
        "ourselves",
        "out",
        "over",
        "own",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "theirs",
        "them",
        "themselves",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "yours",
        "yourself",
        "yourselves",
        "also",
        "per",
        "via",
        "may",
        "must",
        "shall",
        "within",
        "without",
        "upon",
        "across",
        "tell",
        "describe",
        "explain",
        "please",
        "according",
        "document",
        "documents",
        "say",
        "says",
        "said",
        "list",
        "give",
        "mentioned",
        "mention",
        "state",
        "states",
        "stated",
        "provide",
        "provides",
        "find",
    ]
)


@lru_cache(maxsize=20000)
def stem(token: str) -> str:
    """A tiny, deterministic suffix stripper (good enough for lexical matching)."""
    if len(token) <= 3 or token.isdigit():
        return token
    for suffix, repl in (
        ("ational", "ate"),
        ("ization", "ize"),
        ("iveness", "ive"),
        ("fulness", "ful"),
        ("ousness", "ous"),
        ("ments", ""),
        ("ment", ""),
        ("ies", "y"),
        ("ied", "y"),
        ("ing", ""),
        ("edly", ""),
        ("ed", ""),
        ("es", ""),
        ("s", ""),
    ):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)] + repl
            break
    if token.endswith("e") and len(token) > 4:
        token = token[:-1]
    return token


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def content_terms(text: str) -> list[str]:
    """Lower-cased, stop-word-free, stemmed tokens (order preserved)."""
    return [stem(t) for t in tokenize(text) if t not in STOPWORDS and len(t) > 1]


def bigrams(terms: list[str]) -> set[tuple[str, str]]:
    return {(terms[i], terms[i + 1]) for i in range(len(terms) - 1)}


def split_sentences(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text).strip()
    if not flat:
        return []
    return [s.strip() for s in _SENTENCE_RE.split(flat) if s.strip()]


def lexical_relevance(query: str, passage: str) -> float:
    """Query-passage relevance in [0, 1]: term coverage (80%) + bigram coverage (20%).

    Acts as a deterministic, dependency-free cross-encoder: it scores the query and
    passage *jointly* rather than comparing independent embeddings.
    """
    q_terms = list(dict.fromkeys(content_terms(query)))
    if not q_terms:
        return 0.0
    p_terms = content_terms(passage)
    p_set = set(p_terms)
    weights = {t: 1.0 + min(len(t), 10) / 10.0 for t in q_terms}
    total = sum(weights.values())
    covered = sum(w for t, w in weights.items() if t in p_set)
    coverage = covered / total
    q_bi = bigrams(q_terms)
    bi_cov = len(q_bi & bigrams(p_terms)) / len(q_bi) if q_bi else coverage
    return round(0.8 * coverage + 0.2 * bi_cov, 6)
