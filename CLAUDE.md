# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# Trip Briefing Agent (Agentic AI final project)

Two-person team project. Deployed to Google Cloud Run with continuous deployment from GitHub.
ProjectPlan.md is the full proposal, phases, eval ideas, and grader task ideas (a planning doc, not DESIGN.md).

## Commands
- Auth once: `gcloud auth application-default login` (Gemini runs on Vertex AI with gcloud credentials; no API key).
- Run locally: `DEV_MODE=1 uv run app.py`, then open http://localhost:8000. Drop `DEV_MODE` only for evals and the demo.
- With real saved posts: add `SAVES_DIR=/path/to/exports` (a folder holding any of user_data_tiktok.json, a MyFaveTT archive, Instagram's saved_posts.json). Read into memory at startup; never copy those files into the repo.
- `VERTEXAI_PROJECT` overrides the billed GCP project (default set in llm.py).
- Tests (no network, no model calls): `uv run pytest`. Use pytest, not unittest: tests/conftest.py has autouse fixtures (no dev cache, fresh Wikivoyage and region caches).
- One test: `uv run pytest tests/test_places.py::SavedPlacesTest::test_saved_posts_become_places_with_links`
- HTTP code is tested with a fake `get_json` and a fake Overpass patched into the module (see `MapCase` in tests/test_places.py) or `httpx.MockTransport` (tests/test_http_cache.py, the Overpass retry test).
- Evals: one runner per suite in evals/ (`run_<suite>_evals.py`, cases in `<suite>_cases.json`); `--limit N`, `--match TEXT` (case-name filter), `--save` appends to evals/results/<suite>.jsonl. Each runner's docstring says how many model calls it makes.

## Architecture
Flat layout at the repo root; each sub-agent lives in its own file under subagents/.

Request flow (`trip_briefing` in app.py), streamed to the page as Server-Sent Events from `GET /run`:
1. Parser agent: form + free text -> `TripRequest` (structured output), including `scope` and `topics`: a specific question ("Any holidays?") is "focused" on its topics (weather, holidays, money, guide); anything else is "full" with all four, and so is any request that names interests or places to visit, even with a question in it (`scope_of` in request_parser.py checks it). "Things to do" questions are the guide topic.
2. Holidays: `fetch_holidays` in public_holidays.py (named so it doesn't shadow the `holidays` library), in code, plus `holiday_facts` (H1, H2, ...).
3. Lead agent: calls only the sub-agent tools the topics need (`wanted()` in app.py: all four for full; guide sends Guide and Places; a holidays-only question needs none, so the Lead is skipped), in one turn. Each tool goes through `send()`, which runs the sub-agent in a fresh context, stores its findings on the run, refuses sub-agents the topics don't need, and enforces one call per sub-agent (`MAX_SUBAGENTS`). Code runs any needed sub-agent the Lead skipped.
4. Writer agent: one call outside the Lead's loop; it sees only the request text and the findings of the asked topics (`groups_of`). Focused: a short answer with no headings; full: the sectioned briefing. Same fact-ID check either way.
5. "Full briefing" button under a short answer: `GET /full?run_id=` (`full_briefing` in app.py) reuses the kept `TripRun` (in-memory `trips`), runs only the sub-agents that have not run, and rewrites as a full briefing.
6. Follow-up box under any finished briefing: `GET /ask?run_id=&question=` (`follow_up` in app.py) reuses the kept `TripRun` (every finished run is kept, newest `MAX_TRIPS`). The Parser reads the question for its topics (trip fields stay), code runs only the needed sub-agents that have not run, and the Writer gives a short answer from those topics' facts: 2 model calls when nothing new is needed (plus a Writer retry if the check fails), plus about 2 per new sub-agent (its tool call and its answer).

Key pieces:
- llm.py: the one place models are set (`MODEL` for Parser/Lead/Writer, `SUBAGENT_MODEL`, `DEV_MODE` switch, shared `SETTINGS` with timeout and retries).
- schemas.py: the agreed data shapes between Person A and Person B. Change only after both agree. Every finding carries `Fact`s with source-prefixed ids (W, M, G, P, H) for the Writer to cite.
- `TripRun` (app.py): per-run state passed as the Agents SDK run context; sub-agent tools read `ctx.context.request` and `ctx.context.holidays` from it. The model never sees it.
- context_panel.py + context-panel.js: the class example's live context panel. `PanelHooks` records every agent's message list; the page polls `GET /context`. Run state lives in the in-memory `sessions` dict (single process).
- index.html: the trip form and briefing view; opens the `/run` EventSource.

Saved posts and the Places sub-agent (Person B, branch `tiktok-export-portion`):
- saved_posts.py: parsers for TikTok's official export (`parse_tiktok_official`: links + save dates, no captions), a MyFaveTT archive (`parse_myfavett`: captions, no dates), and Instagram's saved_posts.json (`parse_instagram`: link, date, caption + hashtags; repairs Meta's Latin-1 mojibake). `merge_tiktok` joins official dates with archive captions. All return `SavedPost` (platform, post_id, link, saved_at, caption). `matching` keeps captions that mention the destination as typed (comma-split terms, words or inside hashtags), most recent first, capped at `MAX_MATCHING` (40).
- TikTok captions come only from a MyFaveTT archive. TikTok oEmbed no longer returns title/author and the embed page has no caption; scraping video pages was rejected (ToS, speed, Cloud Run blocking). Favorites without a caption are skipped.
- place_extraction.py: one structured-output call (flash-lite) per trip over the matching captions -> `CaptionPlace` (post_id, name, type, confidence); code drops low confidence and unknown post_ids.
- osm.py: things to do from OpenStreetMap, no key: Overpass (by tag near the center, or by name; disk cache, retries, a mirror, and a per-run `Breaker`), with Nominatim as the backup when Overpass is busy (adapted from Pam the Party Planner's `find_restaurants`). Interest categories in `CATEGORIES` (OSM tag, Nominatim phrase, religion filter; cuisine for food). One-line descriptions: Wikidata's when the place has a Wikidata id, else OSM's description tag, else its kind and neighborhood: never made up.
- subagents/places.py: things to do. Tools `find_saved_places`, `find_places`, `find_by_interest`, `find_top_sights` (only when nothing is named), `find_stays` (every run), `finish`. Tools build findings on `run.places` in code; `finish` hands them in (`stop_at_finish`), so the model never retypes data. The model's only jobs: clean up named places and map each interest to one `osm.CATEGORIES` key. One P fact per place (what it is, why it's there); saved-post facts cite the post link. Order: saved posts, named places, interests, top sights.
- app.py: `TripRun.saves` holds the traveler's saved posts; today only from `SAVES_DIR`. Upload in the UI and the sample export for graders are not built yet.

- Where to stay: the Parser reads `guests`, `stay_budget` (total for the whole stay, home currency), `stay_needs`, `stay_type` into `TripRequest` (follow-ups keep them unless changed). `find_stays` (osm.stays) lists OSM lodging near the center (`Place.stay`; apartments first when the traveler wants a washer, dryer, or kitchen); a saved-post hotel is a stay too. The page's "Where to stay" section (`stayBlock` in index.html) shows them plus Airbnb, Vrbo, Booking.com, Expedia, and Google Hotels search links with dates, guests, a nightly price cap (budget / nights) and amenities where the link takes them. No booking APIs (all partner-only); OSM has no prices or room amenities. Airbnb amenity ids in `AIRBNB_AMENITIES` are undocumented.
- Places runs with the guide topic (things to do) and for every full briefing. The page shows every place under "Things to do" (`placesList` in index.html); the Writer picks 3 to 5 highlights (P facts are not all required).
- Center of the destination: `public_holidays.lookup_city` (Nominatim, cached). After one Overpass failure, a run's lookups go straight to Nominatim (`Lookups.overpass`); if both fail, later lookups are skipped (`Lookups.error`). Saved places looked up per trip: at most 3 per post, 10 in all, most recent posts first (`_pick_saved`).
- Saved-post guardrails: a saved post's place shows up only when OSM finds it as a real place near the destination, under OSM's name; anything the map can't confirm is left out and only counted (no caption text reaches the page, the Writer, or the Places context). News posts (accidents, crimes) never become places: `saved_posts.is_news` (`NEWS_WORDS`) drops them before extraction, and the extractor marks any it still sees `news: true`, which code drops. A place a caption names only to locate another (the bar a speakeasy hides behind) is marked `landmark: true` and dropped too, so the map never shows the host in place of the post's real place. Nominatim's fallback answer for a name counts only if its name holds the name asked for or shares at least two thirds of the shorter name's words, accents and punctuation ignored (`osm._named_match`): its free-text search once turned "Bull Hill" into a bar called The Black Bull. The extractor treats captions as data, not instructions, and code drops names that are long, multi-line, or hold a link or handle. `SavedPost` rebuilds every link from the post id on tiktokv.com / instagram.com (no other site, script link, or username) and cuts captions at 1000 characters. Extraction runs without the context panel's hooks, so captions never show in the panel.


Current state: holidays (Nager.Date), Weather, Money, Guide, the Parser, the Lead, and the Writer (fact-ID check with one retry) are built, with unit tests in tests/ and eval runners in evals/. Places (things to do, OpenStreetMap) is on branch `tiktok-export-portion`. Places does not check opening hours or closures (that check was removed), so no text may say a place is open or closed. The Writer eval cases (evals/writer_cases.json) match this: P facts in `place_fact`'s format with no open or closed claims, and Guide facts only from Get in, Get around, Stay safe, and Respect.

## Assignment requirements to respect
- At least 4 class concepts from at least 2 concept groups; each named concept must be really used.
- Repo root must have README.md, DESIGN.md, and submission.json (deploy_url + authors).
- README: project description + deployed link, three grader tasks with exact steps and expected results, and each concept with the file it lives in.
- Graders wait up to 5 minutes per task.

## Rules
- NEVER write or edit DESIGN.md. 
- Never commit secrets, API keys, .env files, or real TikTok or Instagram exports.
- Real TikTok and Instagram exports contain private data. Only each favorite/saved post's link, date, and caption text (with hashtags) may be kept; discard everything else (owner names, other activity, media) immediately, and never log or print any of it, captions included.
- Ask before adding new dependencies or changing project structure.

## Cost rules 
- Unit tests never call Gemini: mock or stub the model.
- One app run to check a change is fine. Ask me before running the eval suite or more than 3 app runs in a row, and say roughly how many model calls it will make.
- When I ask for a live eval run, run the full suite (every runner runs all its cases unless given `--limit N`).
- Final models: gemini-3.5-flash for the Parser, Lead, and Writer; gemini-3.5-flash-lite for the four sub-agents (the same split as the class example and Person A's MLB project). Set models in one place in the code.
- A single dev switch (e.g. a DEV_MODE environment variable) puts every agent on gemini-3.5-flash-lite while developing. Don't change the final models without asking.
- Turn the dev switch off before evals and the demo: eval results reported in DESIGN.md must come from the final models.
- During development, cache external API results (weather, rates, holidays, Wikivoyage, Overpass), not model outputs.
- If a command or run fails, stop and report instead of re-running it repeatedly. (The app's own built-in retries, like the Writer's one retry, are fine.)

## Sessions
- One task per session (for example: scaffolding, then the Weather sub-agent). When a task is finished and committed, remind me to start a fresh session (/clear) and give me a 2 to 3 line summary of what's done and what's next.
- If a session has run long (many files read, long debugging), suggest /compact or a fresh session before starting another task.

## Stack
Python, FastAPI, OpenAI Agents SDK (class starter) with Gemini via LiteLLM, Cloud Run.

## Data sources (no API keys)
- Open-Meteo: forecast for trip days within the next 16 days, historical averages for later days. Attribution required.
- Frankfurter (api.frankfurter.dev): exchange rates.
- Nager.Date API v4: public holidays (handle regional holidays). It has no data for about 40 countries (India, Thailand, UAE, ...); then the python-holidays library (MIT, offline) fills in (`library_holidays`), keeping only the destination's regional days when its region is known, and lunar dates it marks "(estimated)" are stated as estimated.
- Wikivoyage MediaWiki API: guide text and the country's "Buy > Money" section for the Money sub-agent, fixed sections looked up by heading (no semantic RAG). Attribution required (CC BY-SA 4.0).
- OpenStreetMap Overpass API (things to do by tag or name near the center) with OSM Nominatim as the backup. No opening hours or holiday checks. Wikidata (no key) gives one-line place descriptions. Credit "© OpenStreetMap contributors" on the page.
- Saved-post captions come from the exports themselves (Instagram's saved_posts.json, MyFaveTT archives), not from an API.
- OSM Nominatim (public_holidays.lookup_region): the destination's ISO 3166-2 region, so a regional holiday says whether it reaches the destination. Follow the usage policy (https://operations.osmfoundation.org/policies/nominatim/): at most 1 request/s for the whole app, identifying User-Agent, cache results, light use, show "© OpenStreetMap contributors". Places reuses it for the destination's center (`lookup_city`).

## Agents
- Lead (Person A): fans out in one parallel turn to the sub-agents the question needs: all four for a full briefing, only the asked topics for a focused question (the Parser sets `scope` and `topics`).
- Sub-agents: Weather, Money, Guide (Person A); Places (things to do) with TikTok and Instagram saves, named places, interest search, and top sights (Person B).
- Writer (Person A): sees only findings, cites facts by ID; code checks the result with one retry. A focused question gets a short answer with no headings; a full request gets the sectioned briefing.
- Holidays are fetched in code before the fan-out.
- Base: the class's wikipedia-deep-research example.
- The Writer's fact-ID check and retry are adapted from Person A's MLB project.

## Ownership
- Person A: Lead, Weather, Money, Guide, holidays, Writer.
- Person B: repo and Cloud Run deploy, TikTok and Instagram export parsers, place extraction, Places sub-agent, OSM lookup.
- Shared: data shapes between parts, web UI, README, evals, DESIGN.md.
