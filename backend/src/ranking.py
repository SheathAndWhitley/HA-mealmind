"""Combine recipe scorers (taste, pantry, ...) into one ranking.

A scorer is fn(conn, user, recipe_ids) -> {recipe_id: score}, scores roughly -1..1 and
0 = no opinion; ids it leaves out count as 0. Add one with register() or by extending SCORERS.
Hard rules (diet, allergies, time limits) are NOT a scorer's job: filter before ranking.
"""

import logging
import random
import sqlite3

import ratings

# (name, weight, fn)
SCORERS = [
    ("taste", 1.0, ratings.taste_scores),
]

try:  # pantry-aware ranking (pantry_score.py, scores 0..1); optional until it's merged
    import pantry_score
    SCORERS.append(("pantry", 1.0, pantry_score.ranking_scores))
except ImportError:
    pass

# Std-dev of the random noise added to each total, so suggestions vary and new recipes get
# a chance. With no ratings every score is 0 and ranking is simply random (old behaviour).
EXPLORE = 0.25


def register(name: str, weight: float, fn) -> None:
    """Add or replace a scorer."""
    SCORERS[:] = [s for s in SCORERS if s[0] != name] + [(name, weight, fn)]


def combined_scores(conn: sqlite3.Connection, user, recipe_ids) -> dict[int, dict]:
    """{recipe_id: {"score": total, "<scorer>": score, ...}}. A failing scorer counts as 0."""
    recipe_ids = list(recipe_ids)
    out = {rid: {"score": 0.0} for rid in recipe_ids}
    for name, weight, fn in SCORERS:
        try:
            scores = fn(conn, user, recipe_ids) or {}
        except Exception:
            logging.exception("scorer %s failed", name)
            scores = {}
        for rid in recipe_ids:
            s = float(scores.get(rid, 0.0))
            out[rid][name] = s
            out[rid]["score"] += weight * s
    return out


def rank(conn: sqlite3.Connection, user, recipes: list[dict], explore: float = EXPLORE) -> list[dict]:
    """Return copies of `recipes` (dicts with recipe_id) best first, each with "score" added."""
    scores = combined_scores(conn, user, [r["recipe_id"] for r in recipes])
    ranked = []
    for r in recipes:
        r = {**r, **scores[r["recipe_id"]]}
        r["_key"] = r["score"] + (random.gauss(0, explore) if explore else 0)
        ranked.append(r)
    ranked.sort(key=lambda r: r["_key"], reverse=True)
    for r in ranked:
        del r["_key"]
    return ranked


def suggest(conn: sqlite3.Connection, user=None, n: int = 3, exclude_ids=(),
            candidates=None, explore: float = EXPLORE) -> list[dict]:
    """Top n recipes for `user`. `candidates`: optional recipe_ids to choose from."""
    conn_rows = conn.execute("SELECT * FROM recipe_meta")  # works before/after column migrations
    cols = [d[0] for d in conn_rows.description]
    keep = ("recipe_id", "title", "description", "preptime_minutes", "cooktime_minutes",
            "continent", "image_url")
    rows = [{k: v for k, v in zip(cols, row) if k in keep} for row in conn_rows]
    allowed = set(candidates) if candidates is not None else None
    exclude = set(exclude_ids)
    recipes = [r for r in rows
               if r["recipe_id"] not in exclude and (allowed is None or r["recipe_id"] in allowed)]
    return rank(conn, user, recipes, explore)[:n]
