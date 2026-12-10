# Trinity the Trip Planner

Trinity is a trip briefing agent. You give it a destination, your trip dates, and what you care about (interests, places you want to see, a budget for where to stay, or just a question), and it returns a practical pre-trip briefing that includes the weather for each day, public holidays that fall during the trip, money tips with exchange rates, local tips for getting around, things to do that match your interests, and places to stay. 

**Deployed agent:** https://trinity-thetripplanner-git-810551183401.europe-west1.run.app

## Steps

1. A **Parser** agent turns the form and free text into a structured trip request and decides whether you asked a focused question (a short answer) or want a full briefing.
2. **Holidays** are fetched in code (Nager.Date, with the python-holidays library for countries Nager.Date does not cover).
3. A **Lead** agent sends the sub-agents the question needs, all in one turn, so they run in parallel:
   - **Weather**: Open-Meteo forecast for days within 16 days, historical averages for later days.
   - **Money**: Frankfurter exchange rates plus Wikivoyage's money section (cash, cards, tipping).
   - **Guide**: Wikivoyage tips on getting in, getting around, staying safe, and local customs.
   - **Places**: things to do and places to stay from OpenStreetMap that match the interests and places you name, plus places from saved TikTok posts about the destination (see [Saved Posts](#saved-posts)).
4. A **Writer** agent writes the answer from the sub-agents' facts and cites each one. Code checks every citation, gives the Writer one retry, and repairs anything still wrong.

After a briefing you can click **Full briefing** (under a short answer) or ask a follow-up question; only the sub-agents that have not run yet are called.

## Grader Tasks

Each task starts on the deployed page. Click the example chip, then **Check in and plan**. The "Agent terminal" panel shows each agent as it runs, and the "Control tower" link at the top shows every message each agent saw.

### Task 1: Full briefing with interests (Tokyo)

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

### Task 2: Short answer, then the full briefing and a follow-up (Mexico City)

Steps:
1. Click **Mexico City: cash and rain** (Mexico City, Mexico, 5 to 9 days from today, "Do I need cash, and will it rain?").
2. Click **Check in and plan** and wait for the answer.
3. Click **Full briefing** under the answer.
4. In **Ask a follow-up about this trip**, type `How much is $75 in local money?` and click **Ask**.

Expected result:
- Step 2: a short cited answer with no section headings, covering only cash and rain. The Agent terminal shows that only the Weather and Money sub-agents ran.
- Step 3: the page becomes a full briefing. Only Guide and Places run; the weather and money findings are reused.
- Step 4: a short answer giving $75 in Mexican pesos at the current Frankfurter rate, with no new sub-agent calls.

### Task 3: Long trip over the holidays with a place to stay (Rome)

Steps:
1. Click **Rome: sights, bakeries, and a place to stay** (Rome, Italy, December 22 to January 4, "I want to see the Colosseum and the Vatican Museums, and I like bakeries and coffee shops. 2 guests, $1,500 total budget for where to stay.").
2. Click **Check in and plan** and wait for the briefing.

Expected result:
- Weather cards mix **Forecast** days (the first days of the trip) and **Historical** days (the rest), with a note that historical days show averages, not a forecast. This mix shows when the task is run by December 19; after that, every day is Historical.
- Holidays lists Christmas Day (December 25), St. Stephen's Day (December 26), and New Year's Day (January 1).
- Things to do includes the Colosseum and the Vatican Museums, plus bakeries and coffee shops near the center of Rome. Rome has saved posts, so places from saved TikTok posts come first, each marked as from a saved post and linked to it (see [Saved Posts](#saved-posts)).
- **Where to stay** lists lodging from OpenStreetMap and search links (Airbnb, Vrbo, Booking.com, Expedia, Google Hotels) filled in with the dates, 2 guests, and a nightly price cap from the $1,500 budget.
- Getting around and local tips come from Wikivoyage's Rome article.

### Task 4: Things to do from saved TikTok posts (Chicago)

Steps:
1. Click **Chicago: pizza, architecture, and museums** (Chicago, Illinois, 10 to 14 days from today, "First time in Chicago. I want deep-dish pizza, an architecture walk, and museums.").
2. Click **Check in and plan** and wait for the briefing.

Expected result:
- **Things to do** starts with a few places from saved TikTok posts, each marked as from a saved post and linked to it, followed by places for pizza, architecture, and museums.
- The saved places show up whether or not they match the interests in the request (for example, a cocktail bar on a pizza and museums trip). See [Saved Posts](#saved-posts).
- No saved place comes from a news post (an accident or a crime), and none is a bar or restaurant a caption named only to say where another place is.
- A note may say that some places from saved posts were not found on the map near Chicago and were left out.

## Saved Posts

Trinity can turn a traveler's saved TikTok and Instagram posts into places on the trip. The deployed app doesn't take uploads yet, so it uses one team member's own saved TikTok posts as a stand-in for "your saves": a trimmed `saves.json` in a private Cloud Storage bucket that keeps only each post's link, save date, and caption. Every visitor to the deployed app sees these same saves.

How saved posts become places:
1. Code keeps the saved posts whose caption mentions the destination as typed: "Chicago, Illinois" matches posts that say "Chicago" (or "#chicagofood"). Posts that name the city come before posts that only name the state or country.
2. Code drops posts that read as news, crime, or an accident (a word list in `saved_posts.py`), so news about a place never becomes a recommendation.
3. One model call reads the remaining captions and lists the places they name. It skips places named in news, and places named only to say where another place is (the bar a speakeasy hides behind).
4. OpenStreetMap must find each place near the destination. A place the map can't confirm is left out and only counted, so no caption text reaches the page.

Saves are not filtered by interests: if the destination has saved posts whose places pass these checks, they appear first under **Things to do**, whatever the request asks for. This is on purpose, so the feature always shows up in a demo.

Other destinations with saved posts: Rome (Task 3), New York (type "New York, NYC" as the destination, since most of these posts say "NYC"), and San Francisco. Destinations with no matching saves, such as Tokyo, show interest places only.

## Class Concepts

| Concept | Group | Application |
|---|---|---|
| Parallel fan-out | Multi-Agent | `app.py`: the Lead agent calls the Weather, Money, Guide, and Places sub-agents as tools in one turn (`send`, `wanted`, `MAX_SUBAGENTS`); `send_all` runs any skipped ones with `asyncio.gather`. Sub-agents are in `subagents/`. |
| Structured output | Tools and Harnesses | `request_parser.py` (`ParsedRequest`), `subagents/weather.py` (`WeatherAnswer`), `subagents/money.py` (`MoneyAnswer`), `subagents/guide.py` (`GuideFindings`), and `place_extraction.py` (`CaptionPlaces`); shapes in `schemas.py`. |
| Dynamic instructions | Tools and Harnesses | `app.py`: `lead_instructions` rebuilds the Lead's prompt for each run from the question's scope, the trip dates (forecast or historical weather), and the holidays. |
| Offline eval suite | Evaluation | `evals/`: one runner per suite (`run_<suite>_evals.py`) with cases in `<suite>_cases.json` and saved results in `evals/results/`. Suites: Parser, Holidays, Lead, Weather, Money, Guide, Places, Writer, and end to end. |
| Guardrails | Tools and Harnesses | `writer.py`: code checks that every cited fact ID exists and every required fact is cited, gives one retry, then drops failing sentences. `saved_posts.py`, `place_extraction.py`, and `subagents/places.py`: saved-post captions are treated as data, private export fields are discarded, news posts (accidents, crimes) are dropped by a word list in code and by the extractor's `news` flag, places named only as landmarks are dropped, and a saved place is shown only if OpenStreetMap confirms it near the destination. `subagents/guide.py`: a keyword blocklist in code removes violent-crime sentences from the Wikivoyage sections before the Guide model reads them, then drops any Guide fact that still matches, so none reaches the Writer or the page. |

## Run Locally

Requires Python 3.11+, [uv](https://docs.astral.sh/uv/), and Google Cloud credentials with Vertex AI access.

```bash
gcloud auth application-default login
uv run app.py          
# open http://localhost:8000
```

- `VERTEXAI_PROJECT` sets the billed GCP project.
- Tests (no network, no model calls): `uv run pytest`.
- Evals (these call Gemini): `uv run evals/run_<suite>_evals.py`, with `--limit N`, `--match TEXT`, and `--save`.

**Saved posts:** the deployed app reads a trimmed `saves.json` (each post's link, date, and caption only) from a private Cloud Storage bucket, so Places adds saved places for destinations those posts mention, each linked to its post and shown only if OpenStreetMap confirms it near the destination. To run locally with your own saves, set `SAVES_DIR=/path/to/exports` to a folder holding a TikTok export (`user_data_tiktok.json`), a MyFaveTT archive, or Instagram's `saved_posts.json`. Files are read into memory at startup, and only each post's link, date, and caption are kept.

## Data Sources

Open-Meteo (weather), Frankfurter (exchange rates), Nager.Date and python-holidays (public holidays), Wikivoyage (guide and money text, CC BY-SA 4.0), OpenStreetMap Overpass and Nominatim (places, lodging, and regions, © OpenStreetMap contributors), and Wikidata (place descriptions). None need an API key.
