"""Recipe ratings and taste learning.

Ratings are 1-5 stars per (recipe, user). Every rating is kept as a row (history); taste uses only
the latest rating per (recipe, user). `user` is a free string: the bot uses the Telegram user_id,
the web UI uses whichever profile you picked (same id, so both feed the same taste), and anything
without a person is stored as "household".

Taste model (no ML deps, ~150 recipes is tiny):
  1. Each recipe has features: its tags (except equipment), its region (continent) and its distinctive ingredients
     (ingredients used by more than COMMON_INGREDIENT_SHARE of all recipes, like salt or oil,
     say nothing about taste and are skipped).
  2. A rating becomes a value v = (stars - 3) / 2 in -1..1, faded by age (half-life
     HALF_LIFE_DAYS). Each feature's weight is the shrunk mean of the values of recipes that
     have it: sum(v) / (PRIOR + count), so one 5-star rating doesn't make "cumin" a top like.
  3. A recipe's taste score is a weighted mean of its feature weights per group, blended with
     its own rating if it has one. Scores are roughly -1..1; 0 means "no opinion yet".
"""

import sqlite3
from collections import defaultdict
from datetime import datetime, timezone

HOUSEHOLD = "household"
HALF_LIFE_DAYS = 180
PRIOR = 1.5                     # pseudo-count pulling feature weights towards 0
COMMON_INGREDIENT_SHARE = 0.25  # ingredients in more recipes than this are ignored
HOUSEHOLD_WEIGHT = 0.5          # how much household ratings count for a specific person
OWN_RATING_WEIGHT = 0.6         # blend of a recipe's own rating vs. its features
GROUP_WEIGHTS = {"tag": 0.4, "region": 0.25, "ing": 0.35}


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS recipe_ratings (
            rating_id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipe_id INTEGER NOT NULL REFERENCES recipe_meta(recipe_id) ON DELETE CASCADE,
            user_key TEXT NOT NULL,
            stars INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
            comment TEXT,
            source TEXT,                      -- telegram | web | ha | ...
            rated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_ratings_user ON recipe_ratings(user_key, recipe_id);
    ''')


def user_key(user) -> str:
    user = str(user).strip() if user is not None else ""
    return user or HOUSEHOLD


def add_rating(conn: sqlite3.Connection, recipe_id: int, rating: int, user=None,
               comment: str | None = None, source: str | None = None) -> int:
    """Store a 1-5 star rating and return its id. Raises ValueError for bad input."""
    if isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 5:
        raise ValueError("rating must be an integer from 1 to 5")
    if conn.execute("SELECT 1 FROM recipe_meta WHERE recipe_id = ?", (recipe_id,)).fetchone() is None:
        raise ValueError(f"unknown recipe {recipe_id}")
    comment = (comment or "").strip()[:1000] or None
    with conn:
        cur = conn.execute(
            "INSERT INTO recipe_ratings (recipe_id, user_key, stars, comment, source) VALUES (?, ?, ?, ?, ?)",
            (recipe_id, user_key(user), rating, comment, source))
    return cur.lastrowid


def latest_rating(conn: sqlite3.Connection, recipe_id: int, user=None) -> int | None:
    row = conn.execute(
        """SELECT stars FROM recipe_ratings WHERE recipe_id = ? AND user_key = ?
           ORDER BY rating_id DESC LIMIT 1""", (recipe_id, user_key(user))).fetchone()
    return row[0] if row else None


def rated_recipes(conn: sqlite3.Connection, user=None) -> list[dict]:
    """Latest rating per recipe for this user, newest first."""
    rows = conn.execute(
        """SELECT r.recipe_id, m.title, r.stars, r.rated_at FROM recipe_ratings r
           JOIN recipe_meta m ON m.recipe_id = r.recipe_id
           WHERE r.rating_id IN (SELECT max(rating_id) FROM recipe_ratings
                                 WHERE user_key = ? GROUP BY recipe_id)
           ORDER BY r.rating_id DESC""", (user_key(user),)).fetchall()
    return [dict(zip(("recipe_id", "title", "stars", "rated_at"), r)) for r in rows]


# --------------------------------------------------------------------------- #
# Taste
# --------------------------------------------------------------------------- #

def _age_factor(rated_at: str | None, now: datetime) -> float:
    try:
        then = datetime.fromisoformat(rated_at).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 1.0
    days = max((now - then).total_seconds() / 86400, 0)
    return 0.5 ** (days / HALF_LIFE_DAYS)


def _rating_values(conn: sqlite3.Connection, user=None) -> dict[int, tuple[float, float]]:
    """{recipe_id: (value -1..1, weight)} from the latest rating per (recipe, user).

    For a person: their own ratings (weight 1) plus household ratings (HOUSEHOLD_WEIGHT).
    For the household: everyone's ratings, averaged per recipe.
    """
    key = user_key(user)
    rows = conn.execute(
        """SELECT recipe_id, user_key, stars, rated_at FROM recipe_ratings
           WHERE rating_id IN (SELECT max(rating_id) FROM recipe_ratings
                               GROUP BY recipe_id, user_key)""").fetchall()
    now = datetime.now(timezone.utc)
    acc = defaultdict(lambda: [0.0, 0.0])  # recipe_id -> [sum(v*w), sum(w)]
    for recipe_id, who, stars, rated_at in rows:
        if key == HOUSEHOLD:
            w = 1.0
        elif who == key:
            w = 1.0
        elif who == HOUSEHOLD:
            w = HOUSEHOLD_WEIGHT
        else:
            continue
        w *= _age_factor(rated_at, now)
        acc[recipe_id][0] += (stars - 3) / 2 * w
        acc[recipe_id][1] += w
    return {rid: (s / w, w) for rid, (s, w) in acc.items() if w > 0}


def recipe_features(conn: sqlite3.Connection) -> dict[int, set[str]]:
    """{recipe_id: {"tag:vegetarian", "region:asia", "ing:chickpea", ...}} for every recipe."""
    feats = defaultdict(set)
    total = conn.execute("SELECT count(*) FROM recipe_meta").fetchone()[0] or 1
    for rid, continent in conn.execute("SELECT recipe_id, continent FROM recipe_meta"):
        feats[rid]  # every recipe gets an entry, even without features
        if continent:
            feats[rid].add(f"region:{continent.lower()}")
    for rid, name in conn.execute(
            """SELECT rt.recipe_id, t.name FROM recipe_tags rt JOIN tags t ON t.tag_id = rt.tag_id
               WHERE coalesce(t.category, '') NOT IN ('equipment')"""):  # pans and forks aren't taste
        feats[rid].add(f"tag:{name.lower()}")
    common = {r[0] for r in conn.execute(
        """SELECT ingredient_id FROM recipe_ingredients GROUP BY ingredient_id
           HAVING count(DISTINCT recipe_id) > ?""", (total * COMMON_INGREDIENT_SHARE,))}
    for rid, iid, name in conn.execute(
            """SELECT DISTINCT ri.recipe_id, i.ingredient_id, i.name FROM recipe_ingredients ri
               JOIN ingredients i ON i.ingredient_id = ri.ingredient_id"""):
        if iid not in common:
            feats[rid].add(f"ing:{name.lower()}")
    return dict(feats)


def taste_profile(conn: sqlite3.Connection, user=None, features=None) -> dict[str, float]:
    """{feature: weight -1..1}. Empty when the user hasn't rated anything."""
    values = _rating_values(conn, user)
    if not values:
        return {}
    features = features if features is not None else recipe_features(conn)
    sums = defaultdict(float)
    counts = defaultdict(float)
    for rid, (v, w) in values.items():
        for f in features.get(rid, ()):
            sums[f] += v * w
            counts[f] += w
    return {f: sums[f] / (PRIOR + counts[f]) for f in sums}


def taste_scores(conn: sqlite3.Connection, user=None, recipe_ids=None) -> dict[int, float]:
    """{recipe_id: score ~-1..1} for the given recipes (all when None). Scorer for ranking.py."""
    values = _rating_values(conn, user)
    if not values:
        return {}
    features = recipe_features(conn)
    profile = taste_profile(conn, user, features)
    ids = features.keys() if recipe_ids is None else recipe_ids
    scores = {}
    for rid in ids:
        by_group = defaultdict(list)
        for f in features.get(rid, ()):
            if f in profile:
                by_group[f.split(":", 1)[0]].append(profile[f])
        total = weight = 0.0
        for group, ws in by_group.items():
            total += GROUP_WEIGHTS.get(group, 0.2) * sum(ws) / len(ws)
            weight += GROUP_WEIGHTS.get(group, 0.2)
        score = total / weight if weight else 0.0
        if rid in values:  # the recipe's own rating says the most
            own = values[rid][0]
            score = OWN_RATING_WEIGHT * own + (1 - OWN_RATING_WEIGHT) * score
        scores[rid] = max(-1.0, min(1.0, score))
    return scores


def top_features(conn: sqlite3.Connection, user=None, n: int = 5) -> tuple[list, list]:
    """(likes, dislikes): lists of (group, name, weight), strongest first, for display."""
    profile = taste_profile(conn, user)
    ranked = sorted(profile.items(), key=lambda kv: kv[1], reverse=True)

    def fmt(items):
        return [(f.split(":", 1)[0], f.split(":", 1)[1], round(w, 2)) for f, w in items]

    likes = fmt([kv for kv in ranked if kv[1] > 0.05][:n])
    dislikes = fmt([kv for kv in reversed(ranked) if kv[1] < -0.05][:n])
    return likes, dislikes
