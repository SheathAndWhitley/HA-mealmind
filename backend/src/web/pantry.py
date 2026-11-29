"""Pantry: a 3D model of the kitchen with cupboards, shelves and the items stored in them.

The page itself is client-side Three.js (`templates/pantry.html`, `static/pantry.js`); this module
owns the DB tables, the default kitchen layout and a small JSON API.

Coordinates are millimetres, measured from the inside corner of the kitchen:
    x = along the long (window-less) back wall, from the corner
    z = out from the back wall into the room (also: along the short side wall)
    y = up from the floor
Every cupboard is an axis-aligned box (x, y, z, size_x, size_y, size_z). `facing` says where its
doors are: '+z' for the back-wall run, '+x' for the side-wall run.

Layout source: Sigdal drawing "Tegninger_Kjokken_F-404" (03.12.2025). Values marked GUESS in
DEFAULT_LAYOUT are read off the drawing by eye or are standard sizes, not printed measurements.
"""

import json
import re
import sqlite3
from datetime import date

from flask import Blueprint, abort, jsonify, render_template, request

bp = Blueprint("pantry", __name__)

# Set by app.py so this module doesn't import app (avoids a circular import).
get_db = None


# --------------------------------------------------------------------------- #
# Schema
# --------------------------------------------------------------------------- #

def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript('''
        CREATE TABLE IF NOT EXISTS pantry_cupboards (
            cupboard_id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL UNIQUE,          -- label from the drawing ("9", "OM")
            name TEXT NOT NULL,
            kind TEXT NOT NULL,                 -- cupboard | drawers | tall | appliance
            is_storage INTEGER NOT NULL DEFAULT 1,
            facing TEXT NOT NULL,               -- '+z' (back wall run) or '+x' (side wall run)
            x_mm REAL NOT NULL, y_mm REAL NOT NULL, z_mm REAL NOT NULL,
            size_x_mm REAL NOT NULL, size_y_mm REAL NOT NULL, size_z_mm REAL NOT NULL,
            front_json TEXT,                    -- doors: {"doors", "layout", "from", "to", "hinge", "split"}
            notes TEXT
        );
        CREATE TABLE IF NOT EXISTS pantry_shelves (
            shelf_id INTEGER PRIMARY KEY AUTOINCREMENT,
            cupboard_id INTEGER NOT NULL REFERENCES pantry_cupboards(cupboard_id) ON DELETE CASCADE,
            position INTEGER NOT NULL,          -- 0 = lowest
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'shelf', -- shelf | drawer
            level_mm REAL NOT NULL,             -- bottom of the space, from the cupboard bottom
            height_mm REAL NOT NULL,
            UNIQUE (cupboard_id, position)
        );
        CREATE TABLE IF NOT EXISTS pantry_items (
            item_id INTEGER PRIMARY KEY AUTOINCREMENT,
            shelf_id INTEGER NOT NULL REFERENCES pantry_shelves(shelf_id) ON DELETE RESTRICT,
            name TEXT NOT NULL,
            -- Lowercased name used to match recipe ingredients later; ingredient_id is filled
            -- when the name matches a known ingredient exactly.
            ingredient_key TEXT NOT NULL,
            ingredient_id INTEGER REFERENCES ingredients(ingredient_id) ON DELETE SET NULL,
            quantity REAL,
            unit TEXT,
            best_before DATE,
            notes TEXT,
            added_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_pantry_items_shelf ON pantry_items(shelf_id);
        CREATE INDEX IF NOT EXISTS idx_pantry_items_key ON pantry_items(ingredient_key);
    ''')
    sync_layout(conn)


# --------------------------------------------------------------------------- #
# Default layout (Kristian's kitchen, from the Sigdal drawings)
# --------------------------------------------------------------------------- #

BASE_Y, BASE_H = 166, 704          # plinth height, base cabinet front height (drawing)
UPPER_Y, UPPER_H = 1414, 704       # upper cabinets: bottom 1414 above floor, 704 high (drawing)
BASE_D = 580                       # GUESS: carcass + door; worktop is 600 deep
UPPER_D = 330                      # drawing (side elevation)
TALL_D = 600                       # GUESS
MICRO_H = 352                      # GUESS: microwave takes half of wall-cupboard 11


def _shelves(height, names):
    """Evenly spaced shelves (bottom first)."""
    step = height / len(names)
    return [{"name": n, "level": round(i * step), "height": round(step)} for i, n in enumerate(names)]


UPPER_SHELVES = _shelves(UPPER_H, ["Bottom shelf", "Middle shelf", "Top shelf"])   # GUESS: 2 shelves
BASE_SHELVES = _shelves(BASE_H, ["Bottom", "Shelf"])                              # GUESS: 1 shelf

DEFAULT_LAYOUT = [
    # --- Side wall run (doors face +x) ------------------------------------------------------
    {"code": "1", "name": "Corner base cupboard", "kind": "cupboard", "facing": "+x",
     "box": (0, BASE_Y, 0, 565, BASE_H, 1219),
     # Blind corner: only the part sticking out past the back run has a door (619 wide).
     "front": {"doors": 1, "from": 0, "to": 619, "hinge": "right"},
     "shelves": BASE_SHELVES, "notes": "Blind corner; back part reaches behind cupboard 4."},
    {"code": "3", "name": "Fridge / freezer", "kind": "fridge", "facing": "+x",
     "box": (0, BASE_Y, 1235, TALL_D, 2118 - BASE_Y, 600),
     # Integrated fridge (upper door) over freezer (lower door). Split read off the side
     # elevation (GUESS ~705 above plinth); compartment counts are GUESSES.
     "front": {"doors": 2, "layout": "stack", "split": 705, "hinge": "left"},
     "shelves": _shelves(705, ["Freezer bottom drawer", "Freezer middle drawer", "Freezer top drawer"])
                + [{"name": n, "level": 705 + s["level"], "height": s["height"]}
                   for n, s in zip(["Fridge crisper", "Fridge shelf 1", "Fridge shelf 2", "Fridge top shelf"],
                                   _shelves(1247, ["a", "b", "c", "d"]))]},
    {"code": "8", "name": "Side wall-cupboard", "kind": "cupboard", "facing": "+x",
     "box": (0, UPPER_Y, 400, UPPER_D, UPPER_H, 800),
     "front": {"doors": 2}, "shelves": UPPER_SHELVES},

    # --- Back wall run, base (doors face +z) ------------------------------------------------
    {"code": "4", "name": "Sink cupboard (bins)", "kind": "cupboard", "facing": "+z", "storage": False,
     "box": (635, BASE_Y, 0, 600, BASE_H, BASE_D),
     "front": {"doors": 1, "hinge": "left"}, "shelves": []},
    {"code": "OM", "name": "Dishwasher", "kind": "appliance", "facing": "+z", "storage": False,
     "box": (1235, BASE_Y, 0, 600, BASE_H, BASE_D), "front": {"doors": 0}, "shelves": []},
    {"code": "5", "name": "Oven", "kind": "appliance", "facing": "+z", "storage": False,
     "box": (1835, BASE_Y, 0, 600, BASE_H, BASE_D), "front": {"doors": 0}, "shelves": []},
    {"code": "6", "name": "Drawer unit", "kind": "drawers", "facing": "+z",
     "box": (2435, BASE_Y, 0, 600, BASE_H, BASE_D), "front": {"doors": 0},
     # Drawer front heights measured off the elevation (GUESS: ~304 / 260 / 140).
     "shelves": [{"name": "Bottom drawer", "kind": "drawer", "level": 0, "height": 304},
                 {"name": "Middle drawer", "kind": "drawer", "level": 304, "height": 260},
                 {"name": "Top drawer", "kind": "drawer", "level": 564, "height": 140}]},

    # --- Back wall run, upper ---------------------------------------------------------------
    {"code": "7", "name": "Corner wall-cupboard", "kind": "cupboard", "facing": "+z",
     "box": (0, UPPER_Y, 0, 935, UPPER_H, UPPER_D),
     # Blind corner behind cupboard 8; door from 400 mm (330 depth + 54 filler + 16 panel).
     "front": {"doors": 1, "from": 400, "to": 935, "hinge": "right"},
     "shelves": UPPER_SHELVES},
    {"code": "9", "name": "Wall-cupboard over sink", "kind": "cupboard", "facing": "+z",
     "box": (935, UPPER_Y, 0, 900, UPPER_H, UPPER_D), "front": {"doors": 2},
     "shelves": UPPER_SHELVES},
    {"code": "10", "name": "Wall-cupboard over hob", "kind": "cupboard", "facing": "+z",
     "box": (1835, UPPER_Y, 0, 600, UPPER_H, UPPER_D), "front": {"doors": 1, "hinge": "left"},
     "shelves": UPPER_SHELVES},
    # Cupboard 11 is half microwave. GUESS: microwave in the lower half, small cupboard above.
    {"code": "11", "name": "End wall-cupboard", "kind": "cupboard", "facing": "+z",
     "box": (2435, UPPER_Y + MICRO_H, 0, 600, UPPER_H - MICRO_H, UPPER_D),
     "front": {"doors": 1, "hinge": "right"},
     "shelves": [{"name": "Inside", "level": 0, "height": UPPER_H - MICRO_H}]},
    {"code": "MW", "name": "Microwave", "kind": "appliance", "facing": "+z", "storage": False,
     "box": (2435, UPPER_Y, 0, 600, MICRO_H, UPPER_D), "front": {"doors": 0}, "shelves": []},
]

# Non-storage geometry, only drawn by the client: (kind, x, y, z, size_x, size_y, size_z).
DECOR = [
    ("worktop", 0, 870, 0, 3051, 20, 600),
    ("worktop", 0, 870, 600, 600, 20, 619),
    ("plinth", 0, 0, 0, 3035, BASE_Y, BASE_D - 60),
    ("plinth", 0, 0, 600, 505, BASE_Y, 1235),
    ("soffit", 0, 2118, 0, 3051, 482, UPPER_D),          # boxing above wall-cupboards (482)
    ("soffit", 0, 2118, UPPER_D, UPPER_D, 482, 1235 - UPPER_D),
    ("soffit", 0, 2118, 1235, TALL_D, 482, 600),
    ("panel", 3035, BASE_Y, 0, 16, BASE_H, BASE_D),       # 16 mm end panels
    ("panel", 3035, UPPER_Y, 0, 16, UPPER_H, UPPER_D),
    ("panel", 0, BASE_Y, 1219, TALL_D, 2118 - BASE_Y, 16),
    ("panel", 0, BASE_Y, 1835, TALL_D, 2118 - BASE_Y, 16),
    ("sink", 700, 889, 70, 470, 4, 420),
    ("hob", 1880, 890, 50, 520, 6, 500),
]
ROOM = {"back_wall_mm": 3451, "side_wall_mm": 2150, "ceiling_mm": 2600}


def sync_layout(conn: sqlite3.Connection, layout=DEFAULT_LAYOUT) -> None:
    """Make the DB match the layout in code: upsert cupboards by code and shelves by position.

    Runs on every start, so layout fixes here reach existing DBs. Shelf ids are kept (items stay
    where they are). A shelf that's no longer in the layout is only removed when it's empty;
    cupboards that disappear from the layout are left alone.
    """
    with conn:
        for unit in layout:
            x, y, z, sx, sy, sz = unit["box"]
            values = (unit["name"], unit["kind"], int(unit.get("storage", True)), unit["facing"],
                      x, y, z, sx, sy, sz, json.dumps(unit.get("front") or {}), unit.get("notes"))
            row = conn.execute("SELECT cupboard_id FROM pantry_cupboards WHERE code = ?",
                               (unit["code"],)).fetchone()
            if row:
                cupboard_id = row[0]
                conn.execute("""
                    UPDATE pantry_cupboards SET name = ?, kind = ?, is_storage = ?, facing = ?,
                        x_mm = ?, y_mm = ?, z_mm = ?, size_x_mm = ?, size_y_mm = ?, size_z_mm = ?,
                        front_json = ?, notes = ?
                    WHERE cupboard_id = ?
                """, (*values, cupboard_id))
            else:
                cupboard_id = conn.execute("""
                    INSERT INTO pantry_cupboards (name, kind, is_storage, facing, x_mm, y_mm, z_mm,
                        size_x_mm, size_y_mm, size_z_mm, front_json, notes, code)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (*values, unit["code"])).lastrowid
            for pos, shelf in enumerate(unit["shelves"]):
                conn.execute("""
                    INSERT INTO pantry_shelves (cupboard_id, position, name, kind, level_mm, height_mm)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT (cupboard_id, position) DO UPDATE SET
                        name = excluded.name, kind = excluded.kind,
                        level_mm = excluded.level_mm, height_mm = excluded.height_mm
                """, (cupboard_id, pos, shelf["name"], shelf.get("kind", "shelf"),
                      shelf["level"], shelf["height"]))
            conn.execute("""
                DELETE FROM pantry_shelves WHERE cupboard_id = ? AND position >= ?
                  AND NOT EXISTS (SELECT 1 FROM pantry_items i WHERE i.shelf_id = pantry_shelves.shelf_id)
            """, (cupboard_id, len(unit["shelves"])))


# --------------------------------------------------------------------------- #
# Queries
# --------------------------------------------------------------------------- #

ITEM_COLUMNS = "item_id, shelf_id, name, ingredient_key, ingredient_id, quantity, unit, best_before, notes"


def load_pantry(conn: sqlite3.Connection) -> dict:
    cupboards = [dict(r) for r in conn.execute("SELECT * FROM pantry_cupboards ORDER BY cupboard_id")]
    shelves = [dict(r) for r in conn.execute(
        "SELECT * FROM pantry_shelves ORDER BY cupboard_id, position")]
    items = [dict(r) for r in conn.execute(
        f"SELECT {ITEM_COLUMNS} FROM pantry_items ORDER BY lower(name)")]

    by_shelf: dict[int, list] = {}
    for item in items:
        by_shelf.setdefault(item["shelf_id"], []).append(item)
    by_cupboard: dict[int, list] = {}
    for shelf in shelves:
        shelf["items"] = by_shelf.get(shelf["shelf_id"], [])
        by_cupboard.setdefault(shelf["cupboard_id"], []).append(shelf)
    for c in cupboards:
        c["front"] = json.loads(c.pop("front_json") or "{}")
        c["shelves"] = by_cupboard.get(c["cupboard_id"], [])
    return {"room": ROOM, "decor": [dict(zip(("kind", "x", "y", "z", "sx", "sy", "sz"), d))
                                    for d in DECOR],
            "cupboards": cupboards}


def ingredient_key(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().lower()


def match_ingredient(conn: sqlite3.Connection, key: str) -> int | None:
    """Exact match on the recipe ingredient name, also trying a naive singular ('eggs' -> 'egg')."""
    candidates = [key] + ([key[:-1]] if key.endswith("s") else [])
    for candidate in candidates:
        row = conn.execute("SELECT ingredient_id FROM ingredients WHERE name = ?",
                           (candidate,)).fetchone()
        if row:
            return row[0]
    return None


def _clean_item(data: dict, partial: bool) -> dict:
    """Validate the JSON body of an add/update. Raises ValueError with a user-facing message."""
    out = {}
    if "name" in data or not partial:
        name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()
        if not name or len(name) > 100:
            raise ValueError("Name is required (max 100 characters).")
        out["name"] = name
    if "shelf_id" in data or not partial:
        try:
            out["shelf_id"] = int(data.get("shelf_id"))
        except (TypeError, ValueError):
            raise ValueError("Choose a shelf.")
    if "quantity" in data:
        q = data.get("quantity")
        if q in (None, ""):
            out["quantity"] = None
        else:
            try:
                out["quantity"] = float(q)
            except (TypeError, ValueError):
                raise ValueError("Quantity must be a number.")
            if out["quantity"] < 0:
                raise ValueError("Quantity can't be negative.")
    if "unit" in data:
        unit = str(data.get("unit") or "").strip().lower()
        if len(unit) > 20:
            raise ValueError("Unit is too long.")
        out["unit"] = unit or None
    if "best_before" in data:
        bb = str(data.get("best_before") or "").strip()
        if bb:
            try:
                date.fromisoformat(bb)
            except ValueError:
                raise ValueError("Best-before must be a date (YYYY-MM-DD).")
        out["best_before"] = bb or None
    if "notes" in data:
        notes = str(data.get("notes") or "").strip()
        out["notes"] = notes[:500] or None
    return out


def _check_shelf(conn, shelf_id: int) -> None:
    row = conn.execute("""SELECT 1 FROM pantry_shelves s JOIN pantry_cupboards c USING (cupboard_id)
                          WHERE s.shelf_id = ? AND c.is_storage = 1""", (shelf_id,)).fetchone()
    if row is None:
        raise ValueError("That shelf doesn't exist.")


def _get_item(conn, item_id: int) -> dict:
    row = conn.execute(f"SELECT {ITEM_COLUMNS} FROM pantry_items WHERE item_id = ?",
                       (item_id,)).fetchone()
    if row is None:
        abort(404)
    return dict(row)


def _json_body() -> dict:
    # JSON only: a cross-site <form> can't send application/json without a CORS preflight.
    if not request.is_json:
        abort(415)
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        abort(400)
    return data


def _error(message: str, status: int = 400):
    return jsonify({"error": message}), status


# --------------------------------------------------------------------------- #
# Routes
# --------------------------------------------------------------------------- #

@bp.get("/pantry")
def pantry_page():
    return render_template("pantry.html")


@bp.get("/api/pantry")
def api_pantry():
    with get_db() as conn:
        return jsonify(load_pantry(conn))


@bp.get("/api/pantry/items")
def api_items():
    """Flat stock list (for search and, later, recipe suggestions). ?q= filters by name."""
    q = ingredient_key(request.args.get("q", ""))
    sql = f"""SELECT {', '.join('i.' + c.strip() for c in ITEM_COLUMNS.split(','))},
                     s.name AS shelf_name, c.cupboard_id, c.code AS cupboard_code,
                     c.name AS cupboard_name
              FROM pantry_items i JOIN pantry_shelves s USING (shelf_id)
              JOIN pantry_cupboards c USING (cupboard_id)"""
    params = []
    if q:
        sql += " WHERE i.ingredient_key LIKE ?"
        params.append(f"%{q}%")
    sql += " ORDER BY i.ingredient_key"
    with get_db() as conn:
        return jsonify([dict(r) for r in conn.execute(sql, params)])


@bp.post("/api/pantry/items")
def api_add_item():
    try:
        fields = _clean_item(_json_body(), partial=False)
        with get_db() as conn:
            _check_shelf(conn, fields["shelf_id"])
            fields["ingredient_key"] = ingredient_key(fields["name"])
            fields["ingredient_id"] = match_ingredient(conn, fields["ingredient_key"])
            cols = ", ".join(fields)
            cur = conn.execute(f"INSERT INTO pantry_items ({cols}) VALUES ({', '.join('?' * len(fields))})",
                               list(fields.values()))
            return jsonify(_get_item(conn, cur.lastrowid)), 201
    except ValueError as e:
        return _error(str(e))


@bp.patch("/api/pantry/items/<int:item_id>")
def api_update_item(item_id: int):
    """Edit or move an item (move = send a new shelf_id)."""
    try:
        fields = _clean_item(_json_body(), partial=True)
        with get_db() as conn:
            _get_item(conn, item_id)
            if "shelf_id" in fields:
                _check_shelf(conn, fields["shelf_id"])
            if "name" in fields:
                fields["ingredient_key"] = ingredient_key(fields["name"])
                fields["ingredient_id"] = match_ingredient(conn, fields["ingredient_key"])
            if fields:
                # Column names come from _clean_item's fixed set, never from the request.
                sets = ", ".join(f"{col} = ?" for col in fields)
                conn.execute(f"UPDATE pantry_items SET {sets}, updated_at = CURRENT_TIMESTAMP "
                             "WHERE item_id = ?", [*fields.values(), item_id])
            return jsonify(_get_item(conn, item_id))
    except ValueError as e:
        return _error(str(e))


@bp.delete("/api/pantry/items/<int:item_id>")
def api_delete_item(item_id: int):
    with get_db() as conn:
        _get_item(conn, item_id)
        conn.execute("DELETE FROM pantry_items WHERE item_id = ?", (item_id,))
    return "", 204
