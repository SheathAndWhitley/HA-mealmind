"""Pantry score: rank recipes by how much of them you can cook from what's in stock.

The score is a plain number in 0..1 per recipe (`pantry_scores()`), so other signals such as the
rating-based taste score can be blended in by the caller (see `ranking_scores()` for ranking.py), e.g.

    final = PANTRY_WEIGHT * pantry.score + (1 - PANTRY_WEIGHT) * taste_score

How a recipe is scored:
- Every recipe ingredient and pantry item name goes through `normalize()` (lowercase, accents and
  punctuation removed, prep/size words dropped, words singularised, a few synonyms merged).
- Staples (salt, pepper, water…) are assumed to be in the house and don't count either way.
- An ingredient is "had" if a pantry item matches it: same normalised name, or the pantry item is
  more specific ("red onion" covers "onion") -> weight 1. If the pantry item is less specific
  ("onion" for "red onion", "broccoli" for "purple sprouting broccoli") it is a partial
  match -> 0.6. The last word must agree, so "tomato" never covers "tomato paste" (and "chicken"
  doesn't cover "chicken thigh" either; add the specific cut to the pantry).
- coverage = sum(match weights) / number of non-staple ingredients.
- use_soon = how much the recipe uses up items whose best-before is within USE_SOON_DAYS
  (each item 0..1, sooner = more, past dates count fully), capped at 1.
- score = (1 - USE_SOON_WEIGHT) * coverage + USE_SOON_WEIGHT * use_soon

Amounts are ignored on purpose: recipe units and pantry units rarely line up, and "do I have it at
all" is what matters when picking dinner.
"""

import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date

USE_SOON_DAYS = 7          # same window as the "Use soon" list on the pantry page
USE_SOON_WEIGHT = 0.25     # share of the score that comes from using up "use soon" items
PARTIAL_WEIGHT = 0.6       # pantry item is less specific than the recipe ingredient

STAPLES = {"water", "salt", "pepper", "black pepper", "sea salt", "salt and pepper",
           "salt pepper", "ice", "boiling water", "cold water", "ice cube"}

# Words that describe state, prep or size but not *what* the ingredient is.
DROP_WORDS = {
    "fresh", "freshly", "chopped", "finely", "roughly", "diced", "sliced", "minced", "grated",
    "crushed", "large", "small", "medium", "big", "ripe", "whole", "raw", "peeled", "trimmed",
    "boneless", "skinless", "skinned", "lean", "extra", "virgin", "organic", "frozen", "cooked",
    "uncooked", "dried", "ground", "unsalted", "salted", "low", "salt", "reduced", "fat", "free",
    "of", "a", "the", "handful", "bunch", "pinch", "few", "some", "good", "quality", "quantity",
    "heaped", "level", "range", "outdoor", "bred", "tbsp", "tsp", "g", "kg", "ml", "l", "clove", "cloves", "sprig", "sprigs",
    "stick", "fillet", "tin", "tinned", "can", "canned", "jar", "pack", "packet", "nest",
}
# "salt" is a drop word so "low-salt soy sauce" -> "soy sauce"; the staple check runs before this.

SYNONYMS = {
    "scallion": "spring onion", "green onion": "spring onion",
    "cilantro": "coriander", "zucchini": "courgette", "eggplant": "aubergine",
    "chili": "chilli", "chile": "chilli", "garbanzo": "chickpea", "garbanzo bean": "chickpea",
    "shrimp": "prawn", "king prawn": "prawn", "tiger prawn": "prawn",
    "bell pepper": "pepper", "capsicum": "pepper", "red bell pepper": "red pepper",
    "minced beef": "beef mince", "ground beef": "beef mince", "minced pork": "pork mince",
    "plain flour": "flour", "all purpose flour": "flour", "caster sugar": "sugar",
    "granulated sugar": "sugar", "tomato puree": "tomato paste", "passata": "tomato passata",
    "parmigiano reggiano": "parmesan", "parmesan cheese": "parmesan", "feta cheese": "feta",
    "mozzarella cheese": "mozzarella", "rapeseed oil": "vegetable oil", "sunflower oil": "vegetable oil",
    "yellow onion": "onion", "brown onion": "onion", "white onion": "onion",
    "chorizo sausage": "chorizo", "noodle nest": "noodle", "egg noodle": "noodle",
    "stock cube": "stock", "beansprout": "bean sprout",
}

# Plural endings that aren't "word + s".
_IRREGULAR = {"leaves": "leaf", "loaves": "loaf", "halves": "half", "tomatoes": "tomato",
              "potatoes": "potato", "chillies": "chilli", "anchovies": "anchovy",
              "cherries": "cherry", "berries": "berry", "radishes": "radish", "peaches": "peach",
              "mangoes": "mango", "knives": "knife"}
_NO_SINGULAR = {"couscous", "hummus", "asparagus", "molasses", "swiss", "bass", "grass",
                "lemongrass", "harissa", "quinoa", "peas", "oats", "noodles"}


def _singular(word: str) -> str:
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if word in ("peas", "oats"):          # keep the common plural-only foods readable
        return word[:-1]
    if word in _NO_SINGULAR or len(word) <= 3 or word.endswith(("ss", "us", "is")):
        return word
    if word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    if word.endswith("s"):
        return word[:-1]
    return word


def normalize(name: str) -> str:
    """Canonical form used to compare pantry items with recipe ingredients."""
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\(.*?\)", " ", text)              # "(optional)", "(about 200g)"
    text = re.sub(r"[^a-z ]+", " ", text)             # hyphens, digits, commas
    text = " ".join(_singular(w) for w in text.split())
    if text in STAPLES:
        return text
    text = SYNONYMS.get(text, text)
    if text in _COMPOUNDS:            # "low salt soy sauce" -> keep the compound as is
        return text
    words = [w for w in text.split() if w not in DROP_WORDS] or text.split()
    text = " ".join(words)
    return SYNONYMS.get(text, text)


def is_staple(key: str) -> bool:
    return key in STAPLES


def match_weight(pantry_key: str, recipe_key: str) -> float:
    """1 = pantry item covers the ingredient, PARTIAL_WEIGHT = it probably does, 0 = no."""
    if pantry_key == recipe_key:
        return 1.0
    p, r = pantry_key.split(), recipe_key.split()
    # Same head noun (last word) is required ("tomato" never matches "tomato paste"). Compounds
    # that share a head with something different ("peanut butter") only match exactly.
    if not p or not r or p[-1] != r[-1] or recipe_key in _COMPOUNDS or pantry_key in _COMPOUNDS:
        return 0.0
    if set(r) <= set(p):
        return 1.0            # pantry "red onion" covers recipe "onion"
    if set(p) <= set(r):
        return PARTIAL_WEIGHT  # pantry "onion" for recipe "red onion"
    return 0.0


# Names whose head noun is shared with something quite different; only exact matches count.
_COMPOUNDS = {"peanut butter", "almond butter", "cocoa butter", "coconut milk", "almond milk",
              "oat milk", "soy milk", "coconut cream", "ice cream", "cream cheese", "goat cheese",
              "sweet potato", "spring onion", "egg noodle", "fish sauce", "soy sauce",
              "oyster sauce", "hoisin sauce", "sesame oil", "chilli oil", "anchovy oil",
              "ginger syrup", "maple syrup", "golden syrup"}


@dataclass
class PantryScore:
    recipe_id: int
    score: float = 0.0           # 0..1, blend this with other signals
    coverage: float = 0.0        # share of non-staple ingredients in stock (partial matches weighted)
    use_soon: float = 0.0        # 0..1, how much it uses up items close to best-before
    have: list = field(default_factory=list)       # ingredient names in stock
    partial: list = field(default_factory=list)    # ingredient names we probably have
    missing: list = field(default_factory=list)    # ingredient names to buy
    uses_soon: list = field(default_factory=list)  # pantry item names that are close to date


def _urgency(best_before: str | None, today: date) -> float:
    if not best_before:
        return 0.0
    try:
        days = (date.fromisoformat(best_before) - today).days
    except ValueError:
        return 0.0
    if days > USE_SOON_DAYS:
        return 0.0
    return 1.0 if days <= 0 else 1.0 - days / (USE_SOON_DAYS + 1)


def _load_pantry(conn):
    """[(normalized key, item name, urgency)] for every item that isn't used up."""
    today = date.today()
    try:
        rows = conn.execute("SELECT name, best_before FROM pantry_items "
                            "WHERE quantity IS NULL OR quantity > 0").fetchall()
    except sqlite3.OperationalError:   # no pantry table yet (bot-only DB): empty pantry
        return []
    return [(normalize(name), name, _urgency(bb, today)) for name, bb in rows]


def pantry_scores(conn, recipe_ids=None) -> dict[int, PantryScore]:
    """Score every recipe (or just `recipe_ids`) against the current pantry.

    Returns {recipe_id: PantryScore}. Recipes with no ingredients get score 0.
    """
    stock = _load_pantry(conn)
    sql = """SELECT ri.recipe_id, i.name FROM recipe_ingredients ri
             JOIN ingredients i ON i.ingredient_id = ri.ingredient_id"""
    params = []
    if recipe_ids is not None:
        recipe_ids = list(recipe_ids)
        if not recipe_ids:
            return {}
        sql += f" WHERE ri.recipe_id IN ({','.join('?' * len(recipe_ids))})"
        params = recipe_ids
    sql += " ORDER BY ri.recipe_id, ri.recipe_ingredient_id"

    ingredients: dict[int, list[str]] = {rid: [] for rid in (recipe_ids or [])}
    for rid, name in conn.execute(sql, params):
        ingredients.setdefault(rid, []).append(name)

    match_cache: dict[str, tuple[float, list]] = {}

    def best_match(key: str):
        """(weight, [(pantry name, urgency)] of the pantry items giving that weight)."""
        if key not in match_cache:
            best, items = 0.0, []
            for p_key, p_name, urg in stock:
                w = match_weight(p_key, key)
                if w > best:
                    best, items = w, [(p_name, urg)]
                elif w and w == best:
                    items.append((p_name, urg))
            match_cache[key] = (best, items)
        return match_cache[key]

    results = {}
    for rid, names in ingredients.items():
        s = PantryScore(recipe_id=rid)
        seen, counted, total, soon = set(), 0, 0.0, {}
        for name in names:
            key = normalize(name)
            if is_staple(key) or key in seen:
                continue
            seen.add(key)
            counted += 1
            weight, items = best_match(key)
            if weight >= 1.0:
                s.have.append(name)
            elif weight > 0:
                s.partial.append(name)
            else:
                s.missing.append(name)
            total += weight
            for p_name, urg in items:
                if urg > 0:
                    soon[p_name] = max(soon.get(p_name, 0.0), urg * weight)
        if counted:
            s.coverage = round(total / counted, 3)
            s.use_soon = round(min(1.0, sum(soon.values())), 3)
            s.uses_soon = sorted(soon, key=lambda n: -soon[n])
            s.score = round((1 - USE_SOON_WEIGHT) * s.coverage + USE_SOON_WEIGHT * s.use_soon, 3)
        results[rid] = s
    return results


def suggest(conn, limit: int = 20, max_missing: int | None = None) -> list[dict]:
    """Best recipes for the current pantry, highest score first, with title/image for display."""
    scores = pantry_scores(conn)
    ranked = [s for s in scores.values()
              if s.score > 0 and (max_missing is None or len(s.missing) <= max_missing)]
    ranked.sort(key=lambda s: (-s.score, len(s.missing)))
    # Recipe versions (recipe_meta.parent_id, from the editing feature): show only the best one
    # of each family so the list isn't full of near-duplicates.
    if any(row[1] == "parent_id" for row in conn.execute("PRAGMA table_info(recipe_meta)")):
        family = dict(conn.execute("SELECT recipe_id, coalesce(parent_id, recipe_id) FROM recipe_meta"))
        seen, unique = set(), []
        for s in ranked:
            root = family.get(s.recipe_id, s.recipe_id)
            if root not in seen:
                seen.add(root)
                unique.append(s)
        ranked = unique
    ranked = ranked[:limit]
    cols = ("recipe_id", "title", "image_url", "preptime_minutes", "cooktime_minutes", "servings")
    ids = [s.recipe_id for s in ranked]
    meta = {row[0]: dict(zip(cols, row)) for row in conn.execute(
        f"SELECT {', '.join(cols)} FROM recipe_meta WHERE recipe_id IN ({','.join('?' * len(ids))})",
        ids)} if ids else {}
    return [{**meta[s.recipe_id], **asdict(s)} for s in ranked if s.recipe_id in meta]


def ranking_scores(conn, user, recipe_ids) -> dict[int, float]:
    """Scorer for ranking.py: fn(conn, user, recipe_ids) -> {recipe_id: score}. Pantry is
    shared by the household, so `user` is ignored."""
    return {rid: s.score for rid, s in pantry_scores(conn, recipe_ids).items()}
