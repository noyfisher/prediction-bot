import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Optional

from src.models import Market


@dataclass
class MatchResult:
    manifold_market: Market
    external_market: Market
    confidence: float
    method: str  # 'fuzzy_title' | 'manual'
    is_inverse: bool = False
    score_breakdown: dict = field(default_factory=dict)


# Words that add noise to matching
FILLER_WORDS = {
    "will", "the", "a", "an", "be", "by", "in", "on", "of", "to",
    "before", "after", "this", "that", "is", "are", "was", "were",
    "does", "do", "did", "has", "have", "had", "can", "could",
    "would", "should", "shall", "may", "might", "must",
}

# Common abbreviations in prediction markets
ABBREVIATIONS = {
    "btc": "bitcoin",
    "eth": "ethereum",
    "xrp": "ripple",
    "us": "united states",
    "uk": "united kingdom",
    "eu": "european union",
    "ai": "artificial intelligence",
    "gop": "republican",
    "dem": "democrat",
    "dems": "democrats",
    "potus": "president",
    "scotus": "supreme court",
    "fed": "federal reserve",
    "gdp": "gross domestic product",
    "cpi": "consumer price index",
    "nyc": "new york city",
    "sf": "san francisco",
    "la": "los angeles",
    "nfl": "national football league",
    "nba": "national basketball association",
    "mlb": "major league baseball",
    "gpt": "gpt",
    "agi": "artificial general intelligence",
    "rba": "reserve bank australia",
    "ecb": "european central bank",
    "nato": "nato",
    "who": "world health organization",
    "sec": "securities exchange commission",
}

# Month name to number mapping
MONTHS = {
    "january": "01", "february": "02", "march": "03", "april": "04",
    "may": "05", "june": "06", "july": "07", "august": "08",
    "september": "09", "october": "10", "november": "11", "december": "12",
    "jan": "01", "feb": "02", "mar": "03", "apr": "04",
    "jun": "06", "jul": "07", "aug": "08",
    "sep": "09", "oct": "10", "nov": "11", "dec": "12",
}

# Quarter end dates
QUARTER_ENDS = {"q1": "03-31", "q2": "06-30", "q3": "09-30", "q4": "12-31"}

# Negation patterns (order matters: longer patterns first)
NEGATION_PATTERNS = [
    r"\bwill\s+not\b",
    r"\bwon'?t\b",
    r"\bfail\s+to\b",
    r"\bunable\s+to\b",
    r"\bno\s+longer\b",
    r"\bnot\s+be\b",
    r"\bdoes\s+not\b",
    r"\bdoesn'?t\b",
]


def normalize_dates(text: str) -> str:
    """Normalize date expressions to YYYY-MM-DD format."""
    # "end of YYYY" / "by end of YYYY" -> YYYY-12-31
    text = re.sub(
        r"\b(?:by\s+)?(?:the\s+)?end\s+of\s+(\d{4})\b",
        r"\1-12-31", text
    )

    # "Q1/Q2/Q3/Q4 YYYY" -> YYYY-MM-DD
    def replace_quarter(m):
        q = m.group(1).lower()
        year = m.group(2)
        return f"{year}-{QUARTER_ENDS.get(q, '12-31')}"

    text = re.sub(r"\b(q[1-4])\s+(\d{4})\b", replace_quarter, text, flags=re.IGNORECASE)

    # "Month DD, YYYY" or "Month YYYY"
    month_pattern = "|".join(MONTHS.keys())

    def replace_month_date(m):
        month = MONTHS[m.group(1).lower()]
        day = m.group(2)
        year = m.group(3)
        return f"{year}-{month}-{day.zfill(2)}"

    text = re.sub(
        rf"\b({month_pattern})\s+(\d{{1,2}}),?\s+(\d{{4}})\b",
        replace_month_date, text, flags=re.IGNORECASE,
    )

    def replace_month_year(m):
        month = MONTHS[m.group(1).lower()]
        year = m.group(2)
        return f"{year}-{month}"

    text = re.sub(
        rf"\b({month_pattern})\s+(\d{{4}})\b",
        replace_month_year, text, flags=re.IGNORECASE,
    )

    return text


def extract_dates(text: str) -> list[str]:
    """Extract YYYY-MM-DD or YYYY-MM date tokens from normalized text."""
    return re.findall(r"\b(\d{4}-\d{2}(?:-\d{2})?)\b", text)


def detect_negation(text: str) -> tuple[str, bool]:
    """Detect and strip negation patterns. Returns (cleaned_text, has_negation)."""
    has_negation = False
    cleaned = text
    for pattern in NEGATION_PATTERNS:
        if re.search(pattern, cleaned, re.IGNORECASE):
            has_negation = True
            cleaned = re.sub(pattern, " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, has_negation


def normalize_question(question: str, use_abbreviations: bool = True,
                       use_dates: bool = True) -> str:
    """Normalize a market question for fuzzy matching."""
    text = question.lower()
    # Remove content in brackets like [READ DESCRIPTION]
    text = re.sub(r"\[.*?\]", "", text)
    # Remove punctuation (but keep hyphens in dates temporarily)
    text = re.sub(r"[^\w\s\-]", " ", text)

    if use_dates:
        text = normalize_dates(text)

    # Remove remaining punctuation (hyphens not in dates)
    text = re.sub(r"(?<!\d)-(?!\d)", " ", text)

    # Remove filler words
    words = [w for w in text.split() if w not in FILLER_WORDS]

    # Expand abbreviations
    if use_abbreviations:
        words = [ABBREVIATIONS.get(w, w) for w in words]

    return " ".join(words)


def title_similarity(q1: str, q2: str) -> float:
    """Compute similarity between two normalized questions."""
    return SequenceMatcher(None, q1, q2).ratio()


def date_score(dates1: list[str], dates2: list[str]) -> float | None:
    """Compare extracted dates. Returns bonus/penalty or None if no dates."""
    if not dates1 or not dates2:
        return None  # No dates to compare

    # Check if any dates match (prefix match for YYYY-MM vs YYYY-MM-DD).
    # Use a length-stable sort, NOT min/max-by-len: when two tokens are the
    # SAME length (e.g. "2025-12-31" vs "2026-12-31"), min/max both return the
    # first arg, so `d.startswith(d)` is trivially true and different-year dates
    # falsely "match". sorted() keeps both tokens distinct, so for equal length
    # `longer.startswith(shorter)` is true only when they are actually equal.
    for d1 in dates1:
        for d2 in dates2:
            shorter, longer = sorted((d1, d2), key=len)
            if longer.startswith(shorter):
                return 1.0  # Dates match (or one is a prefix of the other)

    # Dates present but don't match -> penalty
    return 0.0


def dates_conflict(q1_norm: str, q2_norm: str) -> bool:
    """True iff BOTH normalized questions contain date tokens AND none align.

    Reuses extract_dates() + date_score() prefix-match semantics.
    Returns False when either side has no date tokens — a dateless question
    is never a conflict, only an absence of date information.
    """
    d1 = extract_dates(q1_norm)
    d2 = extract_dates(q2_norm)
    if not d1 or not d2:
        return False  # one side dateless -> not a conflict, no veto
    return date_score(d1, d2) == 0.0


def adaptive_similarity(q1: str, q2: str, date_weight: float = 0.2) -> tuple[float, dict]:
    """Compute adaptive similarity with date bonus/penalty.

    When dates are absent from both questions, the date weight is redistributed
    to title similarity.

    Returns (score, breakdown_dict).
    """
    # Extract dates before further processing
    dates1 = extract_dates(q1)
    dates2 = extract_dates(q2)

    title_score = title_similarity(q1, q2)
    d_score = date_score(dates1, dates2)

    breakdown = {"title": title_score, "dates_found": bool(dates1 or dates2)}

    if d_score is not None:
        # Dates present in at least one question
        title_weight = 1.0 - date_weight
        score = title_weight * title_score + date_weight * d_score
        breakdown["date"] = d_score
    else:
        # No dates -> all weight on title
        score = title_score

    breakdown["composite"] = score
    return score, breakdown


# Keep old name as alias for backwards compatibility
def similarity(q1: str, q2: str) -> float:
    """Compute similarity between two normalized questions."""
    return SequenceMatcher(None, q1, q2).ratio()


def find_matches(
    manifold_markets: list[Market],
    external_markets: list[Market],
    threshold: float = 0.75,
    manual_overrides: list[dict] = None,
) -> list[MatchResult]:
    """Find matching markets between Manifold and external platforms."""
    matches = []
    used_external = set()

    # Apply manual overrides first
    if manual_overrides:
        manifold_by_slug = {m.slug: m for m in manifold_markets if m.slug}
        external_by_id = {m.id: m for m in external_markets}
        for override in manual_overrides:
            m_market = manifold_by_slug.get(override.get("manifold_slug"))
            e_market = external_by_id.get(override.get("external_id"))
            if m_market and e_market:
                matches.append(MatchResult(
                    manifold_market=m_market,
                    external_market=e_market,
                    confidence=1.0,
                    method="manual",
                ))
                used_external.add(e_market.id)

    # Normalize all questions once
    m_normalized = [(m, normalize_question(m.question)) for m in manifold_markets]
    e_normalized = [(m, normalize_question(m.question)) for m in external_markets
                    if m.id not in used_external]

    # Detect negation for all questions
    m_negation = {}
    for m, norm in m_normalized:
        cleaned, has_neg = detect_negation(norm)
        m_negation[m.id] = (cleaned, has_neg)

    e_negation = {}
    for m, norm in e_normalized:
        cleaned, has_neg = detect_negation(norm)
        e_negation[m.id] = (cleaned, has_neg)

    # Find best match for each Manifold market
    matched_manifold = {m.manifold_market.id for m in matches}
    for m_market, m_norm in m_normalized:
        if m_market.id in matched_manifold:
            continue
        if not m_norm.strip():
            continue

        best_score = 0.0
        best_external: Optional[Market] = None
        best_breakdown = {}
        best_is_inverse = False

        m_cleaned, m_has_neg = m_negation[m_market.id]

        for e_market, e_norm in e_normalized:
            if e_market.id in used_external:
                continue
            if not e_norm.strip():
                continue

            e_cleaned, e_has_neg = e_negation[e_market.id]

            # Primary: compare normalized questions
            score, breakdown = adaptive_similarity(m_norm, e_norm)

            # Check for inverse match (negation mismatch)
            is_inverse = False
            if m_has_neg != e_has_neg:
                # Compare cleaned (negation-stripped) versions
                inv_score, inv_breakdown = adaptive_similarity(m_cleaned, e_cleaned)
                if inv_score > 0.90 and inv_score > score:
                    score = inv_score * 0.95  # Slight penalty for inverse
                    breakdown = inv_breakdown
                    breakdown["inverse_detected"] = True
                    is_inverse = True

            # Hard veto: dated questions about different dates never match.
            # Gate on original normalized strings (dates live there; negation
            # stripping does not remove date tokens).
            if dates_conflict(m_norm, e_norm):
                continue

            if score > best_score:
                best_score = score
                best_external = e_market
                best_breakdown = breakdown
                best_is_inverse = is_inverse

        if best_score >= threshold and best_external is not None:
            matches.append(MatchResult(
                manifold_market=m_market,
                external_market=best_external,
                confidence=best_score,
                method="fuzzy_title",
                is_inverse=best_is_inverse,
                score_breakdown=best_breakdown,
            ))
            used_external.add(best_external.id)

    return sorted(matches, key=lambda m: m.confidence, reverse=True)


def find_matches_grouped(
    manifold_markets: list[Market],
    external_markets_by_platform: dict[str, list[Market]],
    threshold: float = 0.75,
    manual_overrides: list[dict] = None,
) -> dict[str, list[MatchResult]]:
    """Find matches grouped by Manifold market ID, allowing multi-source.

    Runs matching per platform so one Manifold market can match both
    a Polymarket and a Kalshi market. Includes cross-source consistency check.

    Returns {manifold_market_id: [MatchResult, ...]}.
    """
    grouped: dict[str, list[MatchResult]] = {}

    for platform, external_markets in external_markets_by_platform.items():
        if not external_markets:
            continue
        matches = find_matches(
            manifold_markets, external_markets,
            threshold=threshold,
            manual_overrides=manual_overrides,
        )
        for match in matches:
            mid = match.manifold_market.id
            if mid not in grouped:
                grouped[mid] = []
            grouped[mid].append(match)

    # Cross-source consistency check: if a Manifold market matched multiple
    # external markets, verify those external markets are about the same thing.
    for mid, matches in list(grouped.items()):
        if len(matches) <= 1:
            continue

        # Compare each pair of external markets
        norms = [normalize_question(m.external_market.question) for m in matches]
        consistent = True
        for i in range(len(norms)):
            for j in range(i + 1, len(norms)):
                cross_sim = title_similarity(norms[i], norms[j])
                if cross_sim < 0.6:
                    consistent = False
                    break
            if not consistent:
                break

        if not consistent:
            # Keep only the highest-confidence match
            best = max(matches, key=lambda m: m.confidence)
            grouped[mid] = [best]

    return grouped
