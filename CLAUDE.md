# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# Trip Briefing Agent (Agentic AI final project)

Two-person team project. Deployed to Google Cloud Run with continuous deployment from GitHub.
ProjectPlan.md is the full proposal, phases, eval ideas, and grader task ideas (a planning doc, not DESIGN.md).

## Commands
- Auth once: `gcloud auth application-default login` (Gemini runs on Vertex AI with gcloud credentials; no API key).
- Run locally: `DEV_MODE=1 uv run app.py`, then open http://localhost:8000. Drop `DEV_MODE` only for evals and the demo.
- `VERTEXAI_PROJECT` overrides the billed GCP project (default set in llm.py).
- Tests (stdlib unittest, no network, no model calls): `uv run python -m unittest discover tests`
- One test: `uv run python -m unittest tests.test_tiktok.OEmbedTest.test_statuses_and_cache`
- HTTP code is tested with `httpx.MockTransport` patched over `httpx.AsyncClient`, and cache paths patched to a temp dir (see tests/test_tiktok.py). Follow that pattern for Overpass.
- Evals: one runner per suite in evals/ (`run_<suite>_evals.py`, cases in `<suite>_cases.json`); `--limit N`, `--match TEXT` (case-name filter), `--save` appends to evals/results/<suite>.jsonl. Each runner's docstring says how many model calls it makes.

## Architecture
Flat layout at the repo root; each sub-agent lives in its own file under subagents/.

Request flow (`trip_briefing` in app.py), streamed to the page as Server-Sent Events from `GET /run`:
1. Parser agent: form + free text -> `TripRequest` (structured output), including `scope` and `topics`: a specific question ("Any holidays?") is "focused" on its topics (weather, holidays, money, guide); anything else is "full" with all four, and so is any request that names interests, or places outside a holidays question, even with a question in it ("Will Fushimi Inari be open on New Year's Day?" stays focused on holidays) (`scope_of` in request_parser.py checks it).
2. Holidays: `fetch_holidays` in holidays.py, in code, plus `holiday_facts` (H1, H2, ...).
3. Lead agent: calls only the sub-agent tools the topics need (`wanted()` in app.py: all four for full, Places for holidays), in one turn. Each tool goes through `send()`, which runs the sub-agent in a fresh context, stores its findings on the run, refuses sub-agents the topics don't need, and enforces one call per sub-agent (`MAX_SUBAGENTS`). Code runs any needed sub-agent the Lead skipped.
4. Writer agent: one call outside the Lead's loop; it sees only the request text and the findings of the asked topics (`groups_of`). Focused: a short answer with no headings; full: the sectioned briefing. Same fact-ID check either way.
5. "Full briefing" button under a short answer: `GET /full?run_id=` (`full_briefing` in app.py) reuses the kept `TripRun` (in-memory `trips`), runs only the sub-agents that have not run, and rewrites as a full briefing.
6. Follow-up box under any finished briefing: `GET /ask?run_id=&question=` (`follow_up` in app.py) reuses the kept `TripRun` (every finished run is kept, newest `MAX_TRIPS`). The Parser reads the question for its topics (trip fields stay), code runs only the needed sub-agents that have not run, and the Writer gives a short answer from those topics' facts: 2 model calls when nothing new is needed (plus a Writer retry if the check fails), plus about 2 per new sub-agent (its tool call and its answer).

Key pieces:
- llm.py: the one place models are set (`MODEL` for Parser/Lead/Writer, `SUBAGENT_MODEL`, `DEV_MODE` switch, shared `SETTINGS` with timeout and retries).
- schemas.py: the agreed data shapes between Person A and Person B. Change only after both agree. Every finding carries `Fact`s with source-prefixed ids (W, M, G, P, H) for the Writer to cite.
- `TripRun` (app.py): per-run state passed as the Agents SDK run context; sub-agent tools read `ctx.context.request` and `ctx.context.holidays` from it. The model never sees it.
- context_panel.py + context-panel.js: the class example's live context panel. `PanelHooks` records every agent's message list; the page polls `GET /context`. Run state lives in the in-memory `sessions` dict (single process).
- index.html: the trip form and briefing view; opens the `/run` EventSource.

TikTok pipeline (Person B, branch `tiktok-export-portion`, not yet wired into app.py or the UI):
- tiktok_export.py: `parse_official` (export JSON or .zip) and `parse_myfavett` (archive folder) -> `FavoriteVideo` (video_id, link, favorited_at). Nothing else from an export leaves this module.
- oembed.py: `fetch_captions` -> `SavedVideo` (status ok/unavailable/error, caption, author). Disk cache at `$CACHE_DIR/oembed.json` (default: system temp dir), deliberately outside the repo because it derives from private favorites. Errors are not cached.
- Known issue: TikTok oEmbed currently returns no title/author, so every video comes back "unavailable". The caption source is undecided.

Instagram saves (agreed with Person A, not built yet): a second saved-posts source next to TikTok, with the same rules: keep only each saved post's link and date from the export, cache caption lookups outside the repo, extract places from captions. `Place.source` in schemas.py is still `Literal["request", "tiktok"]` and needs "instagram" added (with a link field alongside `tiktok_url`). How to get captions without an API key is undecided.

Places sub-agent (subagents/places.py, still a stub; agreed with Person A) works hand in hand with the TikTok and Instagram saves, in two modes:
1. Saved places: find in OSM the places mentioned in saved TikTok/Instagram captions that match the destination.
2. Request places: find in OSM the places the traveler named (`TripRequest.places`), plus places matching their interests (`TripRequest.interests`, e.g. "museums", "bakeries") by mapping each interest to OSM tags and querying Overpass around the destination. This replaces the plan's stretch goal of picking interest places from Wikivoyage in the Guide sub-agent.
- Places runs only when the question touches holidays or closures (topic "holidays") or for a full briefing; a focused weather or money question skips it.
- For every place, read `opening_hours` and produce one `ClosureStatus` per place per holiday (match regional holidays via `Place.region`). Facts use the P prefix.
- To do (from Person A's app testing): when the traveler asks about holiday closures but names no places or interests, Places currently has nothing to check, so the briefing just says hours are unknown. Plan: pick a few top attractions near the destination (OSM `tourism=museum`/`tourism=attraction` with a `wikipedia`/`wikidata` tag, or the Wikivoyage "See" section) and check their `opening_hours`. Many OSM places lack PH info, so expect many "unknown" results; say so plainly (e.g. "many museums close on Christmas Day; check these before you go"), never guess.

Current state: holidays (Nager.Date), Weather, Money, Guide, the Parser, the Lead, and the Writer (fact-ID check with one retry) are built, with unit tests in tests/ and eval runners in evals/. Places is still a stub that returns no places (an earlier stub invented "Fake Museum", which reached a briefing); replace it keeping the PlacesFindings output shape.

## Assignment requirements to respect
- At least 4 class concepts from at least 2 concept groups; each named concept must be really used.
- Repo root must have README.md, DESIGN.md, and submission.json (deploy_url + authors).
- README: project description + deployed link, three grader tasks with exact steps and expected results, and each concept with the file it lives in.
- Graders wait up to 5 minutes per task.

## Rules
- NEVER write or edit DESIGN.md. It must be written by hand without AI.
- Never commit secrets, API keys, .env files, or real TikTok or Instagram exports.
- Real TikTok and Instagram exports contain private data. Only the favorites/saved list (link + date) may be kept; discard everything else immediately and never log it.
- Ask before adding new dependencies or changing project structure.

## Cost rules (Gemini calls spend our GCP credits)
- Unit tests never call Gemini: mock or stub the model.
- One app run to check a change is fine. Ask me before running the eval suite or more than 3 app runs in a row, and say roughly how many model calls it will make.
- When I ask for a live eval run, start with at most 5 cases; run the full set only when I say so.
- Final models: gemini-3.5-flash for the Parser, Lead, and Writer; gemini-3.5-flash-lite for the four sub-agents (the same split as the class example and Person A's MLB project). Set models in one place in the code.
- A single dev switch (e.g. a DEV_MODE environment variable) puts every agent on gemini-3.5-flash-lite while developing. Don't change the final models without asking.
- Turn the dev switch off before evals and the demo: eval results reported in DESIGN.md must come from the final models.
- During development, cache external API results (weather, rates, holidays, Wikivoyage, oEmbed, Overpass, Instagram captions), not model outputs.
- If a command or run fails, stop and report instead of re-running it repeatedly. (The app's own built-in retries, like the Writer's one retry, are fine.)

## Sessions
- One task per session (for example: scaffolding, then the Weather sub-agent). When a task is finished and committed, remind me to start a fresh session (/clear) and give me a 2 to 3 line summary of what's done and what's next.
- If a session has run long (many files read, long debugging), suggest /compact or a fresh session before starting another task.

## Stack
Python, FastAPI, OpenAI Agents SDK (class starter) with Gemini via LiteLLM, Cloud Run.

## Data sources (no API keys)
- Open-Meteo: forecast for trip days within the next 16 days, historical averages for later days. Attribution required.
- Frankfurter (api.frankfurter.dev): exchange rates.
- Nager.Date API v4: public holidays (handle regional holidays).
- Wikivoyage MediaWiki API: guide text and the country's "Buy > Money" section for the Money sub-agent, fixed sections looked up by heading (no semantic RAG). Attribution required (CC BY-SA 4.0).
- OpenStreetMap Overpass API: named places, places matching interests (by OSM tag), and opening_hours. "PH off" = closed on public holidays; missing PH info = unknown, never guess.
- TikTok oEmbed (https://www.tiktok.com/oembed?url=...): caption and author for favorited links. Cache results.
- OSM Nominatim (holidays.lookup_region): the destination's ISO 3166-2 region, so a regional holiday says whether it reaches the destination. Follow the usage policy (https://operations.osmfoundation.org/policies/nominatim/): at most 1 request/s for the whole app, identifying User-Agent, cache results, light use, show "© OpenStreetMap contributors". Places can reuse it for `Place.region`.

## Agents
- Lead (Person A): fans out in one parallel turn to the sub-agents the question needs: all four for a full briefing, only the asked topics for a focused question (the Parser sets `scope` and `topics`).
- Sub-agents: Weather, Money, Guide (Person A); Places with TikTok and Instagram saves, interest search, and the closure check (Person B).
- Writer (Person A): sees only findings, cites facts by ID; code checks the result with one retry. A focused question gets a short answer with no headings; a full request gets the sectioned briefing.
- Holidays are fetched in code before the fan-out.
- Base: the class's wikipedia-deep-research example.
- The Writer's fact-ID check and retry are adapted from Person A's MLB project.

## Ownership
- Person A: Lead, Weather, Money, Guide, holidays, Writer.
- Person B: repo and Cloud Run deploy, TikTok and Instagram export parsers, caption fetch, place extraction, Places sub-agent, OSM lookup, closure check.
- Shared: data shapes between parts, web UI, README, evals, DESIGN.md (written by hand).
