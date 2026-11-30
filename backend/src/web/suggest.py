"""Pantry suggestions page and JSON API. The scoring lives in backend/src/pantry_score.py so the
bot can use it without Flask."""

import sys
from dataclasses import asdict
from pathlib import Path

from flask import Blueprint, jsonify, render_template, request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pantry_score import pantry_scores, suggest  # noqa: E402

bp = Blueprint("suggest", __name__)

get_db = None  # set by app.py (same pattern as pantry.py)


def _int_arg(name: str, default, lo: int, hi: int):
    raw = request.args.get(name, "")
    if raw == "":
        return default
    try:
        return max(lo, min(hi, int(raw)))
    except ValueError:
        return default


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #

@bp.get("/suggest")
def suggest_page():
    max_missing = _int_arg("max_missing", None, 0, 50)
    with get_db() as conn:
        results = suggest(conn, limit=30, max_missing=max_missing)
        n_items = conn.execute("SELECT count(*) FROM pantry_items").fetchone()[0]
    return render_template("suggest.html", results=results, n_items=n_items,
                           max_missing=max_missing)


@bp.get("/api/suggest")
def api_suggest():
    """?limit= (1..100, default 20), ?max_missing= (only recipes missing at most N ingredients)."""
    with get_db() as conn:
        return jsonify(suggest(conn, limit=_int_arg("limit", 20, 1, 100),
                               max_missing=_int_arg("max_missing", None, 0, 50)))


@bp.get("/api/recipes/<int:recipe_id>/pantry")
def api_recipe_pantry(recipe_id: int):
    """Pantry score for one recipe (what you have / what to buy)."""
    with get_db() as conn:
        return jsonify(asdict(pantry_scores(conn, [recipe_id])[recipe_id]))
