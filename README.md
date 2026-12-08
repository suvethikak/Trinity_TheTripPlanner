# Trinity the Trip Planner

Trinity is a trip briefing agent. You give it a destination, your trip dates, and what you care about (interests, places you want to see, a budget for where to stay, or just a question), and it returns a practical pre-trip briefing: the weather for each day, public holidays that fall during the trip, money tips with live exchange rates, local tips for getting around, things to do that match your interests, and places to stay. Every statement in the briefing is backed by a cited fact from a real data source, and nothing is made up.

**Deployed agent:** https://trinity-thetripplanner-git-810551183401.europe-west1.run.app

## How it works

1. A **Parser** agent turns the form and free text into a structured trip request and decides whether you asked a focused question (a short answer) or want a full briefing.
2. **Holidays** are fetched in code (Nager.Date, with the python-holidays library for countries Nager.Date does not cover).
3. A **Lead** agent sends the sub-agents the question needs, all in one turn, so they run in parallel:
   - **Weather**: Open-Meteo forecast for days within 16 days, historical averages for later days.
   - **Money**: Frankfurter exchange rates plus Wikivoyage's money section (cash, cards, tipping).
   - **Guide**: Wikivoyage tips on getting in, getting around, staying safe, and local customs.
   - **Places**: things to do and places to stay from OpenStreetMap, matched to your interests and the places you name.
4. A **Writer** agent writes the answer from the sub-agents' facts only and cites each one. Code checks every citation, gives the Writer one retry, and repairs anything still wrong.

After a briefing you can click **Full briefing** (under a short answer) or ask a follow-up question; only the sub-agents that have not run yet are called.

## Grader tasks

Each task starts on the deployed page. Click the example chip, then **Check in and plan**. The example chips fill in dates relative to today, so they work on any day. The "Agent terminal" panel shows each agent as it runs, and the "Control tower" link at the top shows every message each agent saw.

### Task 1: Full briefing with interests (Tokyo, about 1 to 2 minutes)

Steps:
1. Click **Tokyo: ramen, temples, and gardens** (Tokyo, Japan, 7 to 13 days from today, "I want to eat ramen and sushi, visit temples, and walk in gardens.").
2. Click **Check in and plan** and wait for the briefing.

Expected result:
- A full briefing with sections for Weather, Holidays, Things to do, Money, and Getting around and local tips.
- Weather day cards marked **Forecast** (the trip is within 16 days).
- Holidays lists any Japanese public holidays during the trip, or says there are none.
- Things to do lists places for ramen and sushi, temples, and gardens in Tokyo from OpenStreetMap, each with a short description.
- Money shows the yen exchange rate, a converter, and cash, card, and tipping tips.
- Sentences carry numbered footnotes that link to their sources.

### Task 2: Short answer, then the full briefing and a follow-up (Mexico City, about 2 minutes)

Steps:
1. Click **Mexico City: cash and rain** (Mexico City, Mexico, 5 to 9 days from today, "Do I need cash, and will it rain?").
2. Click **Check in and plan** and wait for the answer.
3. Click **Full briefing** under the answer.
4. In **Ask a follow-up about this trip**, type `How much is $75 in local money?` and click **Ask**.

Expected result:
- Step 2: a short cited answer with no section headings, covering only cash and rain. The Agent terminal shows that only the Weather and Money sub-agents ran.
- Step 3: the page becomes a full briefing. Only Guide and Places run; the weather and money findings are reused.
- Step 4: a short answer giving $75 in Mexican pesos at the current Frankfurter rate, with no new sub-agent calls.

### Task 3: Long trip over the holidays with a place to stay (Rome, about 3 minutes)

Steps:
1. Click **Rome: sights, bakeries, and a place to stay** (Rome, Italy, December 22 to January 4, "I want to see the Colosseum and the Vatican Museums, and I like bakeries and coffee shops. 2 guests, $1,500 total budget for where to stay.").
2. Click **Check in and plan** and wait for the briefing.

Expected result:
- Weather cards mix **Forecast** days (the first days of the trip) and **Historical** days (the rest), with a note that historical days show averages, not a forecast. This mix shows when the task is run by December 19; after that, every day is Historical.
- Holidays lists Christmas Day (December 25), St. Stephen's Day (December 26), and New Year's Day (January 1).
- Things to do includes the Colosseum and the Vatican Museums, plus bakeries and coffee shops near the center of Rome.
- **Where to stay** lists lodging from OpenStreetMap and search links (Airbnb, Vrbo, Booking.com, Expedia, Google Hotels) filled in with the dates, 2 guests, and a nightly price cap from the $1,500 budget.
- Getting around and local tips come from Wikivoyage's Rome article.

## Class concepts

| Concept | Group | Where it lives |
|---|---|---|
| Parallel fan-out | Multi-Agent | `app.py`: the Lead agent calls the Weather, Money, Guide, and Places sub-agents as tools in one turn (`send`, `wanted`, `MAX_SUBAGENTS`); `send_all` runs any skipped ones with `asyncio.gather`. Sub-agents are in `subagents/`. |
| Structured output | Tools and Harnesses | `request_parser.py` (`ParsedRequest`), `subagents/weather.py` (`WeatherAnswer`), `subagents/money.py` (`MoneyAnswer`), `subagents/guide.py` (`GuideFindings`), and `place_extraction.py` (`CaptionPlaces`); shapes in `schemas.py`. |
| Dynamic instructions | Tools and Harnesses | `app.py`: `lead_instructions` rebuilds the Lead's prompt for each run from the question's scope, the trip dates (forecast or historical weather), and the holidays. |
| Offline eval suite | Evaluation | `evals/`: one runner per suite (`run_<suite>_evals.py`) with cases in `<suite>_cases.json` and saved results in `evals/results/`. Suites: Parser, Holidays, Lead, Weather, Money, Guide, Places, Writer, and end to end. |
| Guardrails | Tools and Harnesses | `writer.py`: code checks that every cited fact ID exists and every required fact is cited, gives one retry, then drops failing sentences. `saved_posts.py`, `place_extraction.py`, and `subagents/places.py`: saved-post captions are treated as data, private export fields are discarded, and a saved place is shown only if OpenStreetMap confirms it near the destination. |

## Run locally

Requires Python 3.11+, [uv](https://docs.astral.sh/uv/), and Google Cloud credentials with Vertex AI access.

```bash
gcloud auth application-default login
DEV_MODE=1 uv run app.py          # all agents on gemini-3.5-flash-lite while developing
# open http://localhost:8000
```

- Drop `DEV_MODE` to use the final models (gemini-3.5-flash for the Parser, Lead, and Writer; gemini-3.5-flash-lite for the sub-agents).
- `VERTEXAI_PROJECT` sets the billed GCP project.
- Tests (no network, no model calls): `uv run pytest`.
- Evals (these call Gemini): `uv run evals/run_<suite>_evals.py`, with `--limit N`, `--match TEXT`, and `--save`.

**Saved posts (local only):** set `SAVES_DIR=/path/to/exports` to a folder holding a TikTok export (`user_data_tiktok.json`), a MyFaveTT archive, or Instagram's `saved_posts.json`. Places then adds saved places that mention the destination, each linked to its post. Files are read into memory at startup, and only each post's link, date, and caption are kept. The deployed app has no upload, so graders will not see saved posts.

## Data sources

Open-Meteo (weather), Frankfurter (exchange rates), Nager.Date and python-holidays (public holidays), Wikivoyage (guide and money text, CC BY-SA 4.0), OpenStreetMap Overpass and Nominatim (places, lodging, and regions, © OpenStreetMap contributors), and Wikidata (place descriptions). None needs an API key.
