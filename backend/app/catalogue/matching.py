"""Deterministic matching of spoken product references to catalogue SKUs.

Steps, each explainable:
1. Normalise: lower-case, split into tokens, map aliases (Hinglish, Devanagari,
   misspellings) to canonical brands and catalogue words, e.g. "nariyal tel" -> coconut oil.
2. Filter by any brand named, and by container words ("bottle" -> liquids, "sachet").
3. Score the rest by catalogue words heard: 2 per product-name word, 1 per category word.
   Keep only the best-scoring products.
4. Apply an explicit pack size ("500 ml", "1 litre", "500 wala"), or else a size word
   ("chhoti" -> smallest, "badi" -> largest).
5. Several products left means ambiguous: the agent asks. Nothing is ever picked
   silently (CS12).
"""

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.catalogue.packs import (
    Dimension,
    PackSize,
    SpokenPack,
    find_spoken_pack,
    pack_matches,
    parse_pack_size,
)
from app.catalogue.schemas import ProductCandidate, ProductInfo, ProductSearchResult

LEXICON_PATH = Path(__file__).with_name("lexicon.json")
MAX_CANDIDATES = 5  # more than this is too many to read out on a call
NAME_WEIGHT = 2
CATEGORY_WEIGHT = 1

_SPLIT = re.compile(r"[\s,.;:!?/()\[\]\"'\-]+")


def tokenize(text: str) -> list[str]:
    return [t for t in _SPLIT.split(text.lower()) if t]


@dataclass(frozen=True)
class Lexicon:
    brand_aliases: dict[tuple[str, ...], str]
    word_aliases: dict[tuple[str, ...], str]
    small_words: frozenset[str]
    large_words: frozenset[str]
    liquid_container_words: frozenset[str]
    sachet_words: frozenset[str]

    @property
    def longest_alias(self) -> int:
        return max(len(k) for k in [*self.brand_aliases, *self.word_aliases])


@lru_cache
def load_lexicon(path: Path = LEXICON_PATH) -> Lexicon:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Lexicon(
        brand_aliases={tuple(tokenize(k)): v for k, v in raw["brand_aliases"].items()},
        word_aliases={tuple(tokenize(k)): v for k, v in raw["word_aliases"].items()},
        small_words=frozenset(raw["small_words"]),
        large_words=frozenset(raw["large_words"]),
        liquid_container_words=frozenset(raw["liquid_container_words"]),
        sachet_words=frozenset(raw["sachet_words"]),
    )


@dataclass(frozen=True)
class Normalised:
    brands: frozenset[str]
    words: frozenset[str]


def normalise(text: str, lexicon: Lexicon) -> Normalised:
    """Map aliases (longest phrase first) to canonical brands and words."""
    tokens = tokenize(text)
    brands: set[str] = set()
    words: set[str] = set()
    i = 0
    while i < len(tokens):
        for length in range(min(lexicon.longest_alias, len(tokens) - i), 0, -1):
            phrase = tuple(tokens[i : i + length])
            if phrase in lexicon.brand_aliases:
                brands.add(lexicon.brand_aliases[phrase])
                break
            if phrase in lexicon.word_aliases:
                words.add(lexicon.word_aliases[phrase])
                break
        else:
            words.add(tokens[i])
            length = 1
        i += length
    return Normalised(frozenset(brands), frozenset(words))


@dataclass(frozen=True)
class _Indexed:
    product: ProductInfo
    pack: PackSize
    name_words: frozenset[str]
    category_words: frozenset[str]

    def score(self, words: frozenset[str]) -> int:
        return NAME_WEIGHT * len(self.name_words & words) + CATEGORY_WEIGHT * len(
            self.category_words & words
        )


def _index(product: ProductInfo) -> _Indexed:
    brand_words = set(tokenize(product.brand))
    name_words = frozenset(set(tokenize(product.product_name)) - brand_words)
    category_words = frozenset(set(tokenize(product.category)) - name_words)
    return _Indexed(product, parse_pack_size(product.pack_size), name_words, category_words)


def _by_extreme_pack(pool: list[_Indexed], *, smallest: bool) -> list[_Indexed]:
    """Keep the smallest (or largest) pack within each dimension (volume, mass)."""
    kept: list[_Indexed] = []
    for dimension in Dimension:
        same = [p for p in pool if p.product.pack_dimension == dimension]
        if same:
            sizes = [p.product.pack_base_quantity for p in same]
            target = min(sizes) if smallest else max(sizes)
            kept += [p for p in same if p.product.pack_base_quantity == target]
    return kept


def match_products(
    products: list[ProductInfo], text: str, lexicon: Lexicon | None = None
) -> ProductSearchResult:
    lexicon = lexicon or load_lexicon()
    heard = normalise(text, lexicon)
    spoken: SpokenPack | None = find_spoken_pack(text)
    pool = [_index(p) for p in products]

    # 2. Hard filters: brand and container.
    if heard.brands:
        pool = [p for p in pool if p.product.brand in heard.brands]
    if heard.words & lexicon.liquid_container_words:
        pool = [p for p in pool if p.product.pack_dimension == Dimension.VOLUME]
    if heard.words & lexicon.sachet_words:
        pool = [p for p in pool if p.product.selling_unit == "sachet"]

    # 3. Best catalogue-word score. With no brand and no catalogue word, only an
    #    explicit pack can still narrow things down ("500 ml wala").
    best = max((p.score(heard.words) for p in pool), default=0)
    if best > 0:
        pool = [p for p in pool if p.score(heard.words) == best]
    elif not heard.brands and not spoken:
        pool = []

    # 4. Pack size, explicit or by size word.
    requested_pack_available: bool | None = None
    if spoken:
        sized = [p for p in pool if pack_matches(p.pack, spoken)]
        requested_pack_available = bool(sized)
        if sized:
            pool = sized
    elif heard.words & lexicon.small_words:
        pool = _by_extreme_pack(pool, smallest=True)
    elif heard.words & lexicon.large_words:
        pool = _by_extreme_pack(pool, smallest=False)

    ordered = sorted(pool, key=lambda p: p.product.sku_id)
    return ProductSearchResult(
        query=text,
        candidates=[
            ProductCandidate(
                sku_id=p.product.sku_id,
                brand=p.product.brand,
                product_name=p.product.product_name,
                pack_size=p.product.pack_size,
                selling_unit=p.product.selling_unit,
            )
            for p in ordered[:MAX_CANDIDATES]
        ],
        ambiguous=len(ordered) > 1,
        total_matches=len(ordered),
        requested_pack=spoken.text if spoken else None,
        requested_pack_available=requested_pack_available,
    )
