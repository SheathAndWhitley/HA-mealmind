"""Small JSON API for the Home Assistant integration (custom_components/mealmind).

Registered on the web app under /api. Same rules as the web UI: no login, LAN/Tailscale only.

    GET  /api/health                  -> {"status": "ok", "recipes": 150}
    GET  /api/suggestion/tonight      -> recipe summary for tonight (stable for the whole day)
    POST /api/suggestion/tonight/reroll -> pick a different recipe for tonight
    GET  /api/recipes/<id>            -> recipe summary
    POST /api/recipes/<id>/rate       -> {"rating": 1-5, "user": str?, "comment": str?}
"""

import datetime as dt
import hashlib
import sqlite3
import threading

from flask import Blueprint, current_app, jsonify, request, url_for

import recipe_scraper  # backend/src is on sys.path (app.py adds it)

api = Blueprint("api", __name__, url_prefix="/api")

RATING_MIN, RATING_MAX = 1, 5
MAX_TEXT = 500


def _db() -> sqlite3.Connection:
    # Same settings as app.get_db(). Not imported from app: app.py usually runs as __main__,
    # so importing it would build a second Flask app.
    conn = sqlite3.connect(recipe_scraper.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def _summary(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    tags = [r[0] for r in conn.execute("""
        SELECT t.name FROM recipe_tags rt JOIN tags t ON t.tag_id = rt.tag_id
        WHERE rt.recipe_id = ? ORDER BY t.name""", (row["recipe_id"],))]
    prep, cook = row["preptime_minutes"] or 0, row["cooktime_minutes"] or 0
    return {
        "recipe_id": row["recipe_id"],
        "title": row["title"],
        "description": row["description"],
        "servings": row["servings"],
        "prep_minutes": prep,
        "cook_minutes": cook,
        "total_minutes": prep + cook,
        "continent": row["continent"],
        "image_url": row["image_url"],
        "source_url": row["source_url"],
        "web_url": url_for("recipe", recipe_id=row["recipe_id"], _external=True),
        "tags": tags,
    }


def _error(message: str, status: int):
    return jsonify({"error": message}), status


@api.get("/health")
def health():
    with _db() as conn:
        total = conn.execute("SELECT count(*) FROM recipe_meta").fetchone()[0]
    return jsonify({"status": "ok", "recipes": total})


# Tonight's pick per (date, user), so HA polling doesn't reshuffle it. In memory: a restart
# may pick again, which is fine for a suggestion.
_tonight: dict[tuple[str, str], int] = {}
_tonight_lock = threading.Lock()


def _pick_recipe_id(conn: sqlite3.Connection, user: str, today: str, exclude: set[int]) -> int | None:
    """Ask the ranking (taste/pantry) if it exists, else a date-seeded pick over all recipes."""
    try:
        import ranking  # backend/src/ranking.py, added by the taste-learning work
        import ratings
        ratings.ensure_schema(conn)
        picks = ranking.suggest(conn, user=user or None, n=1, exclude_ids=tuple(exclude))
        if picks:
            return int(picks[0]["recipe_id"])
    except ImportError:
        pass
    except Exception:
        current_app.logger.exception("ranking.suggest failed, using fallback pick")
    ids = [r[0] for r in conn.execute("SELECT recipe_id FROM recipe_meta ORDER BY recipe_id")
           if r[0] not in exclude]
    if not ids:
        return None
    seed = f"{today}|{user}|{len(exclude)}".encode()
    return ids[int(hashlib.sha256(seed).hexdigest(), 16) % len(ids)]


def _tonight_response(user: str, reroll: bool):
    today = dt.date.today().isoformat()
    key = (today, user)
    with _tonight_lock, _db() as conn:
        for old in [k for k in _tonight if k[0] != today]:
            del _tonight[old]
        recipe_id = _tonight.get(key)
        row = None
        if recipe_id is not None and not reroll:
            row = conn.execute("SELECT * FROM recipe_meta WHERE recipe_id = ?",
                               (recipe_id,)).fetchone()
        if row is None:  # first call today, reroll, or the recipe was deleted
            exclude = {recipe_id} if reroll and recipe_id is not None else set()
            recipe_id = _pick_recipe_id(conn, user, today, exclude)
            if recipe_id is None:
                return _error("no recipes in the database", 404)
            _tonight[key] = recipe_id
            row = conn.execute("SELECT * FROM recipe_meta WHERE recipe_id = ?",
                               (recipe_id,)).fetchone()
        data = _summary(conn, row)
    data["date"] = today
    return jsonify(data)


def _user_arg() -> str:
    return (request.args.get("user") or "").strip()[:MAX_TEXT]


@api.get("/suggestion/tonight")
def tonight():
    """Tonight's suggestion: stable for the day (per `?user=`), changes at midnight."""
    return _tonight_response(_user_arg(), reroll=False)


@api.post("/suggestion/tonight/reroll")
def tonight_reroll():
    """Replace tonight's suggestion with a different recipe."""
    return _tonight_response(_user_arg(), reroll=True)


@api.get("/recipes/<int:recipe_id>")
def recipe_summary(recipe_id: int):
    with _db() as conn:
        row = conn.execute("SELECT * FROM recipe_meta WHERE recipe_id = ?", (recipe_id,)).fetchone()
        if row is None:
            return _error("recipe not found", 404)
        return jsonify(_summary(conn, row))


@api.post("/recipes/<int:recipe_id>/rate")
def rate(recipe_id: int):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return _error("expected a JSON object", 400)
    rating = body.get("rating")
    if isinstance(rating, bool) or not isinstance(rating, int) \
            or not RATING_MIN <= rating <= RATING_MAX:
        return _error(f"rating must be an integer {RATING_MIN}-{RATING_MAX}", 400)
    user = body.get("user")
    comment = body.get("comment")
    if user is not None and not isinstance(user, str) \
            or comment is not None and not isinstance(comment, str):
        return _error("user and comment must be strings", 400)
    user = (user or "").strip()[:MAX_TEXT] or None
    comment = (comment or "").strip()[:MAX_TEXT] or None

    try:
        import ratings  # backend/src/ratings.py, added by the taste-learning work
        add_rating = ratings.add_rating
    except (ImportError, AttributeError):
        return _error("rating storage is not available yet", 501)

    with _db() as conn:
        if conn.execute("SELECT 1 FROM recipe_meta WHERE recipe_id = ?",
                        (recipe_id,)).fetchone() is None:
            return _error("recipe not found", 404)
        try:
            ratings.ensure_schema(conn)
            rating_id = add_rating(conn, recipe_id, rating, user=user, comment=comment,
                                   source="ha")
        except ValueError as e:
            return _error(str(e), 400)
        except Exception:
            current_app.logger.exception("storing rating failed")
            return _error("could not store rating", 500)
    return jsonify({"ok": True, "rating_id": rating_id, "recipe_id": recipe_id,
                    "rating": rating}), 201
