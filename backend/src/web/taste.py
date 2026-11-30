"""Web side of ratings/taste: star ratings on recipe pages, "who's rating" picker, /taste page.

Logic lives in backend/src/ratings.py and ranking.py (shared with the bot). The web UI has no
login, so you pick who you are from users/*.json (cookie `rater`); the key is the profile's
Telegram user_id, so web and bot ratings feed the same taste. Default: "household".
"""

import json
from pathlib import Path

from flask import Blueprint, abort, flash, make_response, redirect, render_template, request, url_for

import ranking
import ratings

bp = Blueprint("taste", __name__)

# Set by app.py so this module doesn't import app (avoids a circular import).
get_db = None

USERS_DIR = Path("users")
ensure_schema = ratings.ensure_schema


def raters() -> list[tuple[str, str]]:
    """[(key, label)]: household first, then every profile with a user_id."""
    out = [(ratings.HOUSEHOLD, "Household")]
    for path in sorted(USERS_DIR.glob("*.json")):
        try:
            profile = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if profile.get("user_id") is not None:
            out.append((str(profile["user_id"]), str(profile.get("name") or path.stem).title()))
    return out


def current_rater() -> str:
    key = request.cookies.get("rater", ratings.HOUSEHOLD)
    return key if key in dict(raters()) else ratings.HOUSEHOLD


@bp.app_context_processor
def inject_rater():
    def my_rating(recipe_id):
        with get_db() as conn:
            return ratings.latest_rating(conn, recipe_id, current_rater())
    return {"rater": current_rater(), "raters": raters(), "my_rating": my_rating}


def _back(default: str) -> str:
    target = request.values.get("next") or default
    return target if target.startswith("/") and not target.startswith("//") else default


@bp.get("/rater")
def set_rater():
    response = make_response(redirect(_back(url_for("taste.taste_page"))))
    key = request.args.get("u", "")
    if key in dict(raters()):
        response.set_cookie("rater", key, max_age=365 * 24 * 3600, samesite="Lax")
    return response


@bp.post("/recipe/<int:recipe_id>/rate")
def rate(recipe_id: int):
    try:
        stars = int(request.form.get("stars", ""))
        with get_db() as conn:
            ratings.add_rating(conn, recipe_id, stars, user=current_rater(), source="web")
    except ValueError:
        abort(400)
    flash(f"Rated {stars}★. Suggestions will take it into account.", "ok")
    return redirect(_back(url_for("recipe", recipe_id=recipe_id)))


@bp.get("/taste")
def taste_page():
    who = current_rater()
    with get_db() as conn:
        likes, dislikes = ratings.top_features(conn, who, n=8)
        rated = ratings.rated_recipes(conn, who)
        suggestions = ranking.suggest(conn, who, n=9, explore=0.1,
                                      exclude_ids={r["recipe_id"] for r in rated})
    return render_template("taste.html", likes=likes, dislikes=dislikes, rated=rated,
                           suggestions=suggestions)
