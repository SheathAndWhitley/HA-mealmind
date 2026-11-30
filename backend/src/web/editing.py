"""Edit a recipe in place, or duplicate it into named versions ("lasagne – veggie").

A version is a full copy of a recipe (its own steps, ingredients and tags) with
`recipe_meta.parent_id` pointing at the original and a short `version_name`. Versions are kept
flat: a copy of a version also points at the original, so a family is always one original plus
its versions. Each version has its own `variant://<uuid>` source_url, so the scraper's "skip URLs
already in the DB" logic is unaffected.

In the edit form, ingredients and steps are one per line; a line starting with "#" starts an
ingredient group / step section ("# For the sauce").
"""

import uuid

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

import recipe_scraper

bp = Blueprint("editing", __name__)

# Set by app.py so this module doesn't import app (avoids a circular import).
get_db = None

MAX_VERSION_NAME = 60


# --------------------------------------------------------------------------- #
# Reading a recipe family
# --------------------------------------------------------------------------- #

def family(conn, meta) -> list:
    """The original plus all its versions, original first, for the recipe page's version bar."""
    root_id = meta["parent_id"] or meta["recipe_id"]
    return conn.execute("""
        SELECT recipe_id, title, version_name, parent_id FROM recipe_meta
        WHERE recipe_id = ? OR parent_id = ?
        ORDER BY parent_id IS NOT NULL, created_at, recipe_id
    """, (root_id, root_id)).fetchall()


def before_delete(conn, recipe_id: int) -> None:
    """Deleting an original promotes its oldest version to be the new original."""
    versions = conn.execute(
        "SELECT recipe_id FROM recipe_meta WHERE parent_id = ? ORDER BY created_at, recipe_id",
        (recipe_id,)).fetchall()
    if not versions:
        return
    new_root = versions[0][0]
    conn.execute("UPDATE recipe_meta SET parent_id = NULL WHERE recipe_id = ?", (new_root,))
    conn.execute("UPDATE recipe_meta SET parent_id = ? WHERE parent_id = ?", (new_root, recipe_id))


# --------------------------------------------------------------------------- #
# Recipe <-> edit form
# --------------------------------------------------------------------------- #

def _ingredient_line(row) -> str:
    if row["original_text"]:
        return row["original_text"].strip()
    parts = []
    if row["amount"] is not None:
        amount = round(float(row["amount"]), 2)
        parts.append(str(int(amount)) if amount.is_integer() else f"{amount:g}")
    if row["unit"] and row["unit"] != "whole":
        parts.append(row["unit"])
    parts.append(row["name"])
    line = " ".join(parts)
    return f"{line}, {row['prep_method']}" if row["prep_method"] else line


def recipe_form(conn, recipe_id: int) -> dict | None:
    """Current recipe as the edit form's field values."""
    meta = conn.execute("SELECT * FROM recipe_meta WHERE recipe_id = ?", (recipe_id,)).fetchone()
    if meta is None:
        return None
    ingredients = conn.execute("""
        SELECT i.name, ri.amount, ri.unit, ri.prep_method, ri.original_text, ri.group_name
        FROM recipe_ingredients ri JOIN ingredients i ON i.ingredient_id = ri.ingredient_id
        WHERE ri.recipe_id = ? ORDER BY ri.recipe_ingredient_id
    """, (recipe_id,)).fetchall()
    steps = conn.execute("""
        SELECT instruction, section FROM recipe_steps WHERE recipe_id = ? ORDER BY step_number
    """, (recipe_id,)).fetchall()
    tags = conn.execute("""
        SELECT t.name FROM recipe_tags rt JOIN tags t ON t.tag_id = rt.tag_id
        WHERE rt.recipe_id = ? ORDER BY t.category, t.name
    """, (recipe_id,)).fetchall()

    ing_lines, group, last_line = [], None, None
    for row in ingredients:
        if row["group_name"] != group:
            group = row["group_name"]
            if group:
                ing_lines.append(f"# {group}")
            last_line = None
        line = _ingredient_line(row)
        # "soy sauce and honey" was stored as two rows from one line: show the line once
        if row["original_text"] and line == last_line:
            continue
        ing_lines.append(line)
        last_line = line

    step_lines, section = [], None
    for row in steps:
        if row["section"] != section:
            section = row["section"]
            if section:
                step_lines.append(f"# {section}")
        step_lines.append(row["instruction"].replace("\n", " ").strip())

    return {
        "title": meta["title"], "description": meta["description"] or "",
        "prep": meta["preptime_minutes"], "cook": meta["cooktime_minutes"],
        "servings": meta["servings"], "image": meta["image_url"] or "",
        "tags": ", ".join(t["name"] for t in tags),
        "ingredients": "\n".join(ing_lines), "steps": "\n".join(step_lines),
        "version_name": meta["version_name"] or "",
    }


def _lines(text: str) -> list[str]:
    return [l.strip() for l in (text or "").splitlines() if l.strip()]


def _grouped(lines: list[str]) -> list[tuple[str | None, list[str]]]:
    """["# Sauce", "1 onion", ...] -> [("sauce", ["1 onion", ...])]."""
    groups, name = [], None
    for line in lines:
        if line.startswith("#"):
            name = line.lstrip("#").strip().lower() or None
            groups.append((name, []))
        else:
            if not groups:
                groups.append((None, []))
            groups[-1][1].append(line)
    return [(n, ls) for n, ls in groups if ls]


def _int(value) -> int:
    try:
        return max(int(value or 0), 0)
    except (TypeError, ValueError):
        return 0


def _tag_category(name: str) -> str | None:
    if name in recipe_scraper.DIETARY_TAGS:
        return "dietary"
    if name in recipe_scraper.EQUIPMENT_TAGS:
        return "equipment"
    return None


# --------------------------------------------------------------------------- #
# Saving
# --------------------------------------------------------------------------- #

def save_edit(conn, recipe_id: int, form, original: dict) -> None:
    """Write the edit form back. Steps / ingredients are only rewritten when their text changed,
    so an edit to e.g. the title keeps the step graph and parsed amounts as they are."""
    clean = recipe_scraper.clean
    ing_lines, step_lines = _lines(form.get("ingredients")), _lines(form.get("steps"))
    steps_changed = step_lines != _lines(original["steps"])
    ings_changed = ing_lines != _lines(original["ingredients"])

    with conn:
        cur = conn.cursor()
        cur.execute("""
            UPDATE recipe_meta SET title = ?, description = ?, servings = ?, preptime_minutes = ?,
                   cooktime_minutes = ?, image_url = ?, version_name = ?,
                   updated_at = CURRENT_TIMESTAMP
            WHERE recipe_id = ?
        """, (form["title"].strip().lower(), form.get("description", "").strip() or None,
              _int(form.get("servings")), _int(form.get("prep")), _int(form.get("cook")),
              clean.image_url(form.get("image", "")),
              (form.get("version_name", "").strip()[:MAX_VERSION_NAME] or None)
              if original.get("is_version") else None,
              recipe_id))

        if steps_changed:
            # FK ON: deleting steps sets recipe_ingredients.step_id / next_step_id to NULL
            cur.execute("DELETE FROM recipe_steps WHERE recipe_id = ?", (recipe_id,))
            raw_steps = [{"text": line, "section": section}
                         for section, lines in _grouped(step_lines) for line in lines]
            data = recipe_scraper.to_recipe_data({
                "title": "x", "steps": raw_steps, "ingredient_groups": [],
                "cuisines": [], "categories": [], "keywords": [], "diets": []})
            for step in data["recipe_steps"]:
                cur.execute("""
                    INSERT INTO recipe_steps (recipe_id, step_number, instruction, duration_text,
                                              section)
                    VALUES (?, ?, ?, ?, ?)
                """, (recipe_id, step["step_number"], step["instruction"], step["duration_text"],
                      step["section"]))

        steps = [dict(r) for r in cur.execute(
            "SELECT step_id, step_number, instruction FROM recipe_steps WHERE recipe_id = ?"
            " ORDER BY step_number", (recipe_id,))]
        step_id_by_number = {s["step_number"]: s["step_id"] for s in steps}

        def step_for(name):
            return step_id_by_number.get(recipe_scraper.first_step_using(name, steps))

        if ings_changed:
            cur.execute("DELETE FROM recipe_ingredients WHERE recipe_id = ?", (recipe_id,))
            for group, lines in _grouped(ing_lines):
                for line in lines:
                    for ing in recipe_scraper.parse_ingredient_line(line):
                        ingredient_id = recipe_scraper._get_or_create(
                            cur, "ingredients", "ingredient_id", ing["name"])
                        cur.execute("""
                            INSERT INTO recipe_ingredients (recipe_id, ingredient_id, amount, unit,
                                prep_method, step_id, original_text, group_name)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """, (recipe_id, ingredient_id, ing["amount"], ing["unit"],
                              ing["prep_method"], step_for(ing["name"]), ing["original_text"],
                              group))
        elif steps_changed:
            # same ingredients, new steps: just relink each ingredient to its first step
            for row in cur.execute("""
                    SELECT ri.recipe_ingredient_id, i.name FROM recipe_ingredients ri
                    JOIN ingredients i ON i.ingredient_id = ri.ingredient_id
                    WHERE ri.recipe_id = ?""", (recipe_id,)).fetchall():
                cur.execute("UPDATE recipe_ingredients SET step_id = ? WHERE recipe_ingredient_id = ?",
                            (step_for(row[1]), row[0]))

        cur.execute("DELETE FROM recipe_tags WHERE recipe_id = ?", (recipe_id,))
        for name in clean.keyword_list(form.get("tags", "")):
            tag_id = recipe_scraper._get_or_create(cur, "tags", "tag_id", name, _tag_category(name))
            cur.execute("INSERT OR IGNORE INTO recipe_tags (recipe_id, tag_id) VALUES (?, ?)",
                        (recipe_id, tag_id))


def duplicate(conn, recipe_id: int, version_name: str) -> int | None:
    """Copy a recipe (meta, steps incl. step graph, ingredients, tags) as a new version."""
    meta = conn.execute("SELECT recipe_id, parent_id FROM recipe_meta WHERE recipe_id = ?",
                        (recipe_id,)).fetchone()
    if meta is None:
        return None
    root_id = meta["parent_id"] or meta["recipe_id"]
    with conn:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO recipe_meta (title, description, servings, preptime_minutes,
                cooktime_minutes, continent, source, source_url, image_url, parent_id, version_name)
            SELECT title, description, servings, preptime_minutes, cooktime_minutes, continent,
                   source, ?, image_url, ?, ?
            FROM recipe_meta WHERE recipe_id = ?
        """, (f"variant://{uuid.uuid4()}", root_id, version_name, recipe_id))
        new_id = cur.lastrowid

        step_map = {}
        for s in cur.execute("SELECT * FROM recipe_steps WHERE recipe_id = ? ORDER BY step_number",
                             (recipe_id,)).fetchall():
            cur.execute("""
                INSERT INTO recipe_steps (recipe_id, step_number, instruction, duration_text, section)
                VALUES (?, ?, ?, ?, ?)
            """, (new_id, s["step_number"], s["instruction"], s["duration_text"], s["section"]))
            step_map[s["step_id"]] = (cur.lastrowid, s["next_step_id"])
        for new_step, old_next in step_map.values():
            if old_next in step_map:
                cur.execute("UPDATE recipe_steps SET next_step_id = ? WHERE step_id = ?",
                            (step_map[old_next][0], new_step))

        for i in cur.execute("SELECT * FROM recipe_ingredients WHERE recipe_id = ?"
                             " ORDER BY recipe_ingredient_id", (recipe_id,)).fetchall():
            cur.execute("""
                INSERT INTO recipe_ingredients (recipe_id, ingredient_id, amount, unit, prep_method,
                                                step_id, original_text, group_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (new_id, i["ingredient_id"], i["amount"], i["unit"], i["prep_method"],
                  step_map.get(i["step_id"], (None,))[0], i["original_text"], i["group_name"]))

        cur.execute("INSERT INTO recipe_tags (recipe_id, tag_id)"
                    " SELECT ?, tag_id FROM recipe_tags WHERE recipe_id = ?", (new_id, recipe_id))
    return new_id


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #

@bp.route("/recipe/<int:recipe_id>/edit", methods=["GET", "POST"])
def edit(recipe_id: int):
    with get_db() as conn:
        original = recipe_form(conn, recipe_id)
        if original is None:
            abort(404)
        parent_id = conn.execute("SELECT parent_id FROM recipe_meta WHERE recipe_id = ?",
                                 (recipe_id,)).fetchone()[0]
        original["is_version"] = parent_id is not None

        if request.method == "POST":
            form = request.form
            if not form.get("title", "").strip() or not _lines(form.get("ingredients")) \
                    or not _lines(form.get("steps")):
                flash("Title, ingredients and steps are required.", "error")
                return render_template("edit.html", form=form, recipe_id=recipe_id,
                                       is_version=original["is_version"])
            save_edit(conn, recipe_id, form, original)
            flash("Saved.", "ok")
            return redirect(url_for("recipe", recipe_id=recipe_id))

    return render_template("edit.html", form=original, recipe_id=recipe_id,
                           is_version=original["is_version"])


@bp.post("/recipe/<int:recipe_id>/version")
def new_version(recipe_id: int):
    name = request.form.get("version_name", "").strip()[:MAX_VERSION_NAME]
    if not name:
        flash("Give the new version a name, e.g. “veggie”.", "error")
        return redirect(url_for("recipe", recipe_id=recipe_id))
    with get_db() as conn:
        new_id = duplicate(conn, recipe_id, name)
    if new_id is None:
        abort(404)
    flash(f"Created version “{name}”. Change what you like and save.", "ok")
    return redirect(url_for("editing.edit", recipe_id=new_id))
