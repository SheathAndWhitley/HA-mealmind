import json
import re
import sqlite3
import html
import logging
import os
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import llm  # noqa: E402  (backend/src/llm.py: Ollama or Claude Code, see LLM_BACKEND)
import ranking  # noqa: E402
import ratings  # noqa: E402

DB_PATH = "backend/src/db/recipes.db"
USERS_DIR = Path("users")
MAX_LLM_CHECKS = 15   # cap on LLM calls per request, to bound latency


# Always banned for vegetarians.
MEAT_WORDS = ["chicken", "beef", "pork", "bacon", "ham", "lamb", "turkey", "sausage",
              "salami", "prosciutto", "chorizo", "mince", "fish", "salmon", "tuna",
              "cod", "shrimp", "prawn", "anchovy", "anchovie", "worcestershire", "gelatin",
              "steak", "veal", "duck", "venison", "pancetta", "lard", "mutton"]
# Banned for vegetarians unless the ingredient says "vegetable".
STOCK_WORDS = ["stock", "broth", "bouillon"]

def random_dinners(user_id=None, exclude_ids=(), want=3):
    """Dinners for someone without a profile: no filtering, ranked by taste (random if no ratings)."""
    conn = sqlite3.connect(DB_PATH)
    try:
        return ranking.suggest(conn, user_id, n=want, exclude_ids=exclude_ids)
    finally:
        conn.close()


def init_ratings():
    conn = sqlite3.connect(DB_PATH)
    try:
        ratings.ensure_schema(conn)
    finally:
        conn.close()


def rate_recipe(recipe_id, stars, user_id):
    """Store a rating from Telegram. Returns False for an unknown recipe or bad value."""
    conn = sqlite3.connect(DB_PATH)
    try:
        ratings.add_rating(conn, recipe_id, stars, user=user_id, source="telegram")
        return True
    except ValueError:
        return False
    finally:
        conn.close()


def taste_summary_html(user_id):
    conn = sqlite3.connect(DB_PATH)
    try:
        likes, dislikes = ratings.top_features(conn, user_id)
        count = len(ratings.rated_recipes(conn, user_id))
    finally:
        conn.close()
    if not count:
        return "You haven't rated anything yet. Open a recipe with /pick and tap the stars."

    def lines(items):
        return "\n".join(f"• {html.escape(name)} <i>({group})</i>" for group, name, _ in items) or "• nothing yet"

    return (f"Based on your <b>{count}</b> rated recipes:\n\n"
            f"<b>You seem to like</b>\n{lines(likes)}\n\n"
            f"<b>Less keen on</b>\n{lines(dislikes)}")


def load_user_profile(telegram_id):
    for path in USERS_DIR.glob("*.json"):
        try:
            profile = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if profile.get("user_id") == telegram_id:
            return profile
    return None

def bot_options_message(random_dinners_dict):

    if not random_dinners_dict:
        return [], "I couldn't find any recipes that fit you right now. Try /dinner again later."

    option_message = "Good morning! Here are your dinner options:\n\n"
    db_recipe_index = [recipe['recipe_id'] for recipe in random_dinners_dict]

    for index, recipe in enumerate(random_dinners_dict, start=1):
        recipe_message = f"<b>Option {index}</b>,\n<i>{recipe['title'].title()}</i>\n{recipe['description']}\nPrep time: {recipe['preptime_minutes']} minutes\nCook time: {recipe['cooktime_minutes']} minutes\nContinent: {recipe['continent']}\n\n"
        option_message += recipe_message

    return db_recipe_index, option_message

def has_banned_ingredients(profile, ingredient_names):
    banned = [w.lower() for w in profile.get("allergies", []) + profile.get("dislikes", [])]
    stock_banned = []
    if profile.get("diet") == "vegetarian":
        banned += MEAT_WORDS
        stock_banned = STOCK_WORDS

    for name in ingredient_names:
        name = name.lower()
        words = banned + ([] if "vegetable" in name else stock_banned)
        for word in words:
            if re.search(rf"\b{re.escape(word)}s?\b", name):
                return True
    return False

def llm_fits(profile, recipe, ingredient_names, tag_names):
    profile_for_llm = {
        k: profile.get(k) for k in 
        ("diet", "allergies", "dislikes", "likes", "cuisines", "spice_tolerance", "goals", "notes")
        }

    prompt = (
        " You decide whether a recipe suits a person. Respond with JSON only:"
        '{"fits": true or false, "reason": "<one short sentence>"}. \n'
        "Respect the person's notes strictly. If unsure, answer false. \n\n"
        f"PERSON:\n{json.dumps(profile_for_llm)}\n\n"
        f"RECIPE:\nTitle: {recipe['title']}\nDescription: {recipe['description']}\n"
        f"Continent: {recipe['continent']}\nTags: {', '.join(tag_names)}\n"
        f"Ingredients: {', '.join(ingredient_names)}\n"
    )

    try:
        verdict = llm.complete_json(
            prompt,
            ollama_options={"temperature": 0.1, "num_ctx": 4096},
            keep_alive="10m",  # stay loaded between checks, unlike the scraper's keep_alive=0
        )
        return verdict.get("fits") is True
    except Exception:
        logging.exception("LLM check failed for recipe %s", recipe["recipe_id"])
        return False 

def get_recipe_html(recipe_id):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row 
    cursor = conn.cursor()

    # metadata
    cursor.execute(
        "SELECT title, description FROM recipe_meta WHERE recipe_id = ?",
        (recipe_id,),
    )
    meta = cursor.fetchone()
    if meta is None:
        return None
    title, description = meta

    # ingredients
    cursor.execute(
        """
        SELECT ingredients.name,
                recipe_ingredients.amount,
                recipe_ingredients.unit,
                recipe_ingredients.prep_method
        FROM recipe_ingredients
        JOIN ingredients
        ON ingredients.ingredient_id = recipe_ingredients.ingredient_id
        WHERE recipe_ingredients.recipe_id = ?
        ORDER BY recipe_ingredients.recipe_ingredient_id
        """,
        (recipe_id,),
    )
    ingredients = cursor.fetchall()

    # instructions
    cursor.execute(
        """
        SELECT step_number, instruction
        FROM recipe_steps
        WHERE recipe_id = ?
        ORDER BY step_number
        """,
        (recipe_id,),
    )
    steps = cursor.fetchall()

    # putting the message together
    message = f"<b>{html.escape(title).title()}</b>\n"
    message += f"<i>{html.escape(description)}</i>\n\n"

    message += "<b>Ingredients</b>\n"
    for name, amount, unit, prep_method in ingredients:
        message += f"• {amount} {unit} {name}\n"

    message += "\n<b>Instructions</b>\n"
    for step_number, instruction in steps:
        message += f"{step_number}. {html.escape(instruction)}\n"

    return message

def personal_dinners(profile, exclude_ids = (), want = 3):
    cooking = profile.get("cooking", {})
    key = "max_total_minutes_weeknight" if date.today().weekday() < 5 else "max_total_minutes_weekend"
    max_minutes = cooking.get(key, 120)  # default to 2 hours if not specified

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    accepted = []

    try:
        rows = conn.execute(
            """SELECT recipe_id, title, description, preptime_minutes, cooktime_minutes, continent
               FROM recipe_meta
               WHERE preptime_minutes IS NOT NULL AND cooktime_minutes IS NOT NULL
               AND preptime_minutes + cooktime_minutes <= ?""",
            (max_minutes,),
        ).fetchall()
        # Best taste/pantry match first (with some randomness), so the capped LLM checks
        # are spent on the most promising recipes.
        candidates = ranking.rank(conn, profile.get("user_id"), [dict(r) for r in rows])

        llm_checks = 0
        for recipe in candidates:
            if recipe["recipe_id"] in exclude_ids:
                continue

            ingredient_names = [r[0] for r in conn.execute(
                """ SELECT ingredients.name FROM recipe_ingredients
                    JOIN ingredients
                    ON ingredients.ingredient_id = recipe_ingredients.ingredient_id
                    WHERE recipe_ingredients.recipe_id = ?""", (recipe["recipe_id"],))]
            if has_banned_ingredients(profile, ingredient_names):
                continue

            if llm_checks >= MAX_LLM_CHECKS:
                break
            llm_checks += 1

            tag_names = [r[0] for r in conn.execute(
                """SELECT tags.name FROM recipe_tags
                   JOIN tags ON tags.tag_id = recipe_tags.tag_id
                   WHERE recipe_tags.recipe_id = ?""", (recipe["recipe_id"],))]
            if llm_fits(profile, recipe, ingredient_names, tag_names):
                accepted.append(recipe)
                if len(accepted) == want:
                    break
    finally:
        conn.close()
    return accepted
