# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

# Trip Briefing Agent (Agentic AI final project)

Two-person team project. Deployed to Google Cloud Run with continuous deployment from GitHub.
ProjectPlan.md is the full proposal, phases, eval ideas, and grader task ideas (a planning doc, not DESIGN.md).

## Commands
- Auth once: `gcloud auth application-default login` (Gemini runs on Vertex AI with gcloud credentials; no API key).
- Run locally: `DEV_MODE=1 uv run app.py`, then open http://localhost:8000. Drop `DEV_MODE` only for evals and the demo.
- `VERTEXAI_PROJECT` overrides the billed GCP project (default set in llm.py).
- No tests or eval suite exist yet. When added, unit tests must stub the model (see Cost rules).

## Architecture
Flat layout at the repo root; each sub-agent lives in its own file under subagents/.

Request flow (`trip_briefing` in app.py), streamed to the page as Server-Sent Events from `GET /run`:
1. Parser agent: form + free text -> `TripRequest` (structured output).
2. Holidays: `fetch_holidays` in holidays.py, in code, plus `holiday_facts` (H1, H2, ...).
3. Lead agent: calls the four sub-agent tools (`weather`, `money`, `guide`, `places`) in one turn. Each tool goes through `send()`, which runs the sub-agent in a fresh context, stores its findings on the run, and enforces one call per sub-agent (`MAX_SUBAGENTS`).
4. Writer agent: one call outside the Lead's loop; it sees only the request text and the findings.

Key pieces:
- llm.py: the one place models are set (`MODEL` for Parser/Lead/Writer, `SUBAGENT_MODEL`, `DEV_MODE` switch, shared `SETTINGS` with timeout and retries).
- schemas.py: the agreed data shapes between Person A and Person B. Change only after both agree. Every finding carries `Fact`s with source-prefixed ids (W, M, G, P, H) for the Writer to cite.
- `TripRun` (app.py): per-run state passed as the Agents SDK run context; sub-agent tools read `ctx.context.request` and `ctx.context.holidays` from it. The model never sees it.
- context_panel.py + context-panel.js: the class example's live context panel. `PanelHooks` records every agent's message list; the page polls `GET /context`. Run state lives in the in-memory `sessions` dict (single process).
- index.html: the trip form and briefing view; opens the `/run` EventSource.

Current state: scaffolding only. holidays.py and every sub-agent tool return stub data shaped like the real APIs; replace one stub at a time, keeping the output shape. The Writer still has the class example's link-citing prompt: the fact-ID check and one retry are not built yet.

## Assignment requirements to respect
- At least 4 class concepts from at least 2 concept groups; each named concept must be really used.
- Repo root must have README.md, DESIGN.md, and submission.json (deploy_url + authors).
- README: project description + deployed link, three grader tasks with exact steps and expected results, and each concept with the file it lives in.
- Graders wait up to 5 minutes per task.

## Rules
- NEVER write or edit DESIGN.md. It must be written by hand without AI.
- Never commit secrets, API keys, .env files, or real TikTok exports.
- Real TikTok exports contain private data. Only the favorites list (link + date) may be kept; discard everything else immediately and never log it.
- Ask before adding new dependencies or changing project structure.
- The first git commit is the unmodified class example. CLAUDE.md and every change come in later commits.

## Cost rules (Gemini calls spend our GCP credits)
- Unit tests never call Gemini: mock or stub the model.
- One app run to check a change is fine. Ask me before running the eval suite or more than 3 app runs in a row, and say roughly how many model calls it will make.
- When I ask for a live eval run, start with at most 5 cases; run the full set only when I say so.
- Final models: gemini-3.5-flash for the Parser, Lead, and Writer; gemini-3.5-flash-lite for the four sub-agents (the same split as the class example and Person A's MLB project). Set models in one place in the code.
- A single dev switch (e.g. a DEV_MODE environment variable) puts every agent on gemini-3.5-flash-lite while developing. Don't change the final models without asking.
- Turn the dev switch off before evals and the demo: eval results reported in DESIGN.md must come from the final models.
- During development, cache external API results (weather, rates, holidays, Wikivoyage, oEmbed, Overpass), not model outputs.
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
- OpenStreetMap Overpass API: places and opening_hours. "PH off" = closed on public holidays; missing PH info = unknown, never guess.
- TikTok oEmbed (https://www.tiktok.com/oembed?url=...): caption and author for favorited links. Cache results.

## Agents
- Lead (Person A): parses the trip request, fans out to sub-agents in one parallel turn.
- Sub-agents: Weather, Money, Guide (Person A); Places with TikTok saves and the closure check (Person B).
- Writer (Person A): sees only findings, cites facts by ID; code checks the result with one retry.
- Holidays are fetched in code before the fan-out.
- Base: the class's wikipedia-deep-research example; the first commit is the unmodified example.
- The Writer's fact-ID check and retry are adapted from Person A's MLB project.

## Ownership
- Person A: Lead, Weather, Money, Guide, holidays, Writer.
- Person B: repo and Cloud Run deploy, TikTok export parser, oEmbed, place extraction, Places sub-agent, OSM lookup, closure check.
- Shared: data shapes between parts, web UI, README, evals, DESIGN.md (written by hand).
