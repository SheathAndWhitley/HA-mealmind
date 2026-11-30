# DEVLOG, HA-Mealmind

## 02.10.26

### TODO

- Put scope of project into writing for our own reference, in dedicated VISION.md file.
  Should include everything from features, hardware and diagrams.
- Create a .TeX file to "pitch" the idea.



08.10.26

* Add tables to SQL database
  * Ingredients, steps and tags

## 09.10.26

### Done
- Finished the recipe scraper, and have begun populating db
- See recipe_scraper.py
- Also made a notebooks folder for testing code. populated with query_db.ipynb, for querying recipes.db



## 25.11.26

### Done
- Rewrote `recipe_scraper.py` without the LLM (branch `thinkcentre_dev`), modelled on Mealie:
  `curl_cffi` fetch instead of Playwright, `recipe-scrapers` for the schema.org data,
  `ingredient-parser-nlp` for amount/unit/name/prep. Pages are fetched in parallel and
  already-scraped URLs are skipped.
- Tags, continent and ingredient -> step links are now rule-based. Tag categories normalised
  to lowercase. Step graph (`next_step_id`) is no longer filled.
- URL list moved to `backend/src/recipe_urls.txt`; the scraper only runs when called directly.
- Added a simple web UI (`backend/src/web/`, Flask + waitress): browse/search/filter recipes,
  recipe detail page, add recipes by URL (via the scraper) or by hand, delete.
- Added Docker setup for this branch: one image, `bot` and `web` services, port 8099.
- Made the scraper more thorough (Mealie-style, own implementation since Mealie is AGPL):
  - `scraper_fetch.py`: blocks private/local addresses incl. redirects, rotates browser
    fingerprints on bot blocks, backoff on rate limits, timeouts and size cap.
  - `scraper_clean.py`: HTML/entity cleanup, HowToSections, ISO durations, yields, keywords.
  - New columns: recipe image, step sections, ingredient groups, original ingredient line.
    Added automatically to existing DBs. Web UI shows images, sections and groups.
- Added `recipe_lists/bbc_good_food_dinners.md` (225 dinner URLs in 10 categories; 67 from the
  original list, the rest unverified) and URL-list import: `--file` on the CLI and
  "Import from file" in the web UI (background job with progress page).
- Web UI: Normal/Engineering toggle in the top bar. Engineering view shows the recipe as a
  "Cooking for Engineers" table (ingredients left, each step spanning what it combines),
  built from the step graph, or from step sections/order when there is no graph.

## 29.11.26

### Done
- Pantry prototype (`/pantry` in the web UI): 3D model of the kitchen in Three.js (client-side,
  vendored in `web/static/vendor/three`, no build step), built from the Sigdal drawings F-404.
  Click a cupboard to open it (doors swing, drawers slide out), see items per shelf, add / move /
  remove items, search "where is…", "use soon" list from best-before dates.
- New tables `pantry_cupboards`, `pantry_shelves`, `pantry_items` (`web/pantry.py`, created and
  seeded with the kitchen layout on first start). Items keep a lowercase `ingredient_key` and an
  `ingredient_id` when the name matches a recipe ingredient, ready for "cook from what I have".
- JSON API: `GET /api/pantry`, `GET /api/pantry/items?q=`, `POST /api/pantry/items`,
  `PATCH|DELETE /api/pantry/items/<id>`.

- Layout fixes from Kristian: unit 3 is the fridge (top) / freezer (bottom), sink cupboard 4
  holds bins (not storage), wall-cupboard 11 is half microwave. Dishwasher now looks like one.
  The layout in `pantry.py` is now synced into the DB on every start (items keep their shelf).

### Open
- Some measurements are guesses (marked GUESS in `pantry.py`): shelf counts, drawer heights,
  carcass depths, which half of 11 is the microwave. Photos as textures later.

## 30.11.26

### Done
- Recipe editing and versions in the web UI (`web/editing.py`, `templates/edit.html`).
  "Edit" on a recipe page edits it in place: ingredients and steps are one per line, `#` lines
  start an ingredient group / step section. Steps and ingredients are only rewritten (and
  re-parsed) when their text changed, so a title edit keeps the step graph and amounts.
- "New version" duplicates a recipe (steps incl. step graph, ingredients, tags) under a name,
  e.g. "veggie", then opens the copy in the editor. Versions show as chips on the recipe page.
  The recipe list shows originals only (with a version count); search and tag filters show
  versions too.
- New columns `recipe_meta.parent_id` and `recipe_meta.version_name`, added by `_migrate()` on
  start (nullable, existing rows untouched). Versions are flat (a copy of a version points at
  the original) and get a `variant://<uuid>` source_url. Deleting an original promotes its
  oldest version to be the new original.
- Home Assistant integration skeleton in `custom_components/mealmind`: config flow (backend URL
  + optional user), "Tonight's suggestion" sensor (title as state, recipe details as
  attributes, image as entity picture), services `mealmind.rate_meal` (defaults to tonight's
  recipe) and `mealmind.reroll_suggestion`. Local polling every 15 min, no cloud.
- JSON API for it in `backend/src/web/api.py` (Flask blueprint under `/api`): health,
  tonight's suggestion (stable per day and user, uses `ranking.suggest()` when present, else a
  date-seeded pick), reroll, recipe summary, rate (stores via `ratings.add_rating()`, 501 until
  that module exists). Tests: `pytest -c tests/ha/pytest.ini tests/ha`.

### Open
- The bot picks from all recipes, so versions can be suggested too.
- Old rows have no `original_text`, so the editor rebuilds those lines from amount/unit/name.

### Done (Claude Code)
- `backend/src/llm.py`: one `complete_json()` for LLM calls. `LLM_BACKEND=ollama|claude|claude_bridge`,
  `LLM_FALLBACK=ollama` by default. The bot's fit check uses it; Ollama is still the default.
- `tools/claude_bridge.py` + `claude-bridge.service`: stdlib HTTP bridge on the host (127.0.0.1:8765)
  so the containers can use the host's Claude Code login (`claude -p`, no tools, no MCP, no session).
- `backend/src/mcp_server.py`: stdlib MCP server for Claude Code (search, recipe, pantry, cook now,
  tonight's suggestion, rate). Runs via `docker exec -i mealmind-web`. Setup in `docs/CLAUDE_CODE.md`.
- Vegetarian hard filter: added steak, veal, duck, venison, pancetta, lard, mutton ("lean fillet
  steak" in the beef chow mein got through before).

### Open
- Fit checks run one `claude -p` per recipe; batching the 15 candidates into one call would be
  much faster with Claude.

### Done (taste learning)
- Taste learning from ratings (`backend/src/ratings.py`, `backend/src/ranking.py`):
  - New `recipe_ratings` table (1-5 stars, optional comment, history kept; latest per user counts).
  - Taste = shrunk average of ratings per feature (tags except equipment, region, distinctive
    ingredients), faded with a 180-day half-life. No ML deps.
  - `ranking.py` combines pluggable scorers (taste now, pantry via `pantry_score.py` when present)
    plus a little randomness. The bot ranks candidates before the capped LLM checks.
- Bot: star buttons under each picked recipe, `/taste` shows learned likes/dislikes.
- Web: stars on the recipe page, "For you" page (who's rating, likes/dislikes, suggestions,
  your ratings). Web container now mounts `users/` read-only for the "rating as" picker.
