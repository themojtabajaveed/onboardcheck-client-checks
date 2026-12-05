"""Fuzzy name scoring.

combined = mean(token-set ratio, Jaro-Winkler), both on a 0-100 scale, computed on
normalised names. Two guards keep the token-set ratio honest:

* If the shorter name has a single token, a subset match ("ali" inside
  "ali hassan ...") would score 100. We use the token-sort ratio instead.
* Jaro-Winkler is order-sensitive, so it is taken as the better of natural
  order and alphabetically sorted tokens.

The combined score can never exceed the raw token-set ratio's contribution
plus 50, which is what lets screen.py prefilter with rapidfuzz's C scorer.
"""

from dataclasses import dataclass

from rapidfuzz import fuzz
from rapidfuzz.distance import JaroWinkler


@dataclass(frozen=True)
class NameScore:
    combined: float
    token_set: float
    jaro_winkler: float


def score(query: str, candidate: str) -> NameScore:
    """Both arguments must already be normalised."""
    if not query or not candidate:
        return NameScore(0.0, 0.0, 0.0)
    q_tokens, c_tokens = query.split(), candidate.split()
    if min(len(q_tokens), len(c_tokens)) == 1:
        ts = fuzz.token_sort_ratio(query, candidate)
    else:
        ts = fuzz.token_set_ratio(query, candidate)
    jw = 100 * max(
        JaroWinkler.similarity(query, candidate),
        JaroWinkler.similarity(" ".join(sorted(q_tokens)), " ".join(sorted(c_tokens))),
    )
    return NameScore(round((ts + jw) / 2, 1), round(ts, 1), round(jw, 1))


def prefilter_cutoff(threshold: float) -> float:
    """Lowest raw token-set ratio that could still reach `threshold` combined."""
    return max(0.0, 2 * threshold - 100)
