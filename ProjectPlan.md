# Trip Briefing Agent: Proposal and Plan

Dec 3, 2026 · @Mary Virginia Nye

Planning doc only. This is not DESIGN.md: DESIGN.md must be written by hand without AI (checked with Pangram, max 1,000 words). Do not copy text from this doc into DESIGN.md.

## Assignment requirements

Submit the repo URL on Courseworks. Full text is in final-project-assignment.md in the project files.

**What we build**

- [ ] An agent for a specific user and problem that uses class concepts
- [ ] New work, not built on Project 1 or 2
- [ ] Deployed to GCP Cloud Run with continuous deployment from GitHub (class guide: Deploying to Cloud Run from GitHub)
- [ ] Creativity and risk: take a real risk and report what happened

**Concepts**

- [ ] Two-person team: at least 4 concepts, from at least 2 concept groups
- [ ] Every concept we name is actually used (graded)

**DESIGN.md**

- [ ] At the repo root, started before building, updated as the design changes
- [ ] Written by hand without AI (Pangram check), max 1,000 words (`wc -w DESIGN.md`)
- [ ] Six sections:
  1. User story: "As a \[type of user\], I want \[a goal\] so that \[a benefit\]."
  2. Design: how the agent works, how it connects (READ/WRITE) to data and environment, how agents interact; a diagram is welcome
  3. Evaluation: how we show it delivers on the user story; how we would source tests and judge behavior
  4. Token cost: estimated cost per task
  5. Metrics: what we would track at scale
  6. Risks: what we were least sure would work, and how it turned out

**README.md**

- [ ] Project description and link to the deployed agent
- [ ] Three grader tasks, each with exact steps and what the grader should see
- [ ] Each concept used and the file where it lives

**Repo and submission**

- [ ] README.md, DESIGN.md, and submission.json at the repo root
- [ ] submission.json lists every member's Columbia UNI or email: `{"deploy_url": "https://your-agent.example.run.app", "authors": ["abc1234", "xyz9876"]}`
- [ ] Add collaborators (Settings > Collaborators > Add people): codeboi07, bhuvighosh3, nniishhh, x
- [ ] One person submits the repo URL for the group

**Deployment**

- [ ] Each grader task finishes within 5 minutes
- [ ] Keep it running until grades are released

**Grading (40 points)**

| Section | Points | What is assessed |
| --- | --- | --- |
| Basics | 2 | README and a valid submission.json |
| Design doc | 8 | Meets all DESIGN.md criteria |
| Functionality | 8 | Deployed, usable, accomplishes the user story |
| Concepts | 8 | Each named concept is employed |
| Creativity and risk | 8 | Interesting; took a real risk and reported what happened |
| Presentation | 6 | Working demo; good use of time |

## Proposal

The agent takes a destination, trip dates, and optionally a TikTok data export, and returns a practical pre-trip briefing.

What the briefing covers:

- Weather: real forecast for trip days within the next 16 days, historical averages for days further out; the briefing labels which each day uses
- Money: exchange rate from the user's home currency with its 90-day trend, plus cash, cards, and tipping from the country's Wikivoyage "Buy > Money" section (says so when the section is missing)
- Holidays: public holidays during the trip, national or regional
- Closures: for each place from the user's TikTok saves or the places and interests in their trip request ("the Louvre" or "museums"), open, closed, or unknown on those holidays
- Destination guide: relevant Wikivoyage sections (get around, stay safe)
- TikTok saves: the user's favorited TikToks that match this destination, turned into named places

Why it is interesting: people save travel TikToks but never connect them to an actual trip. The agent turns saves into a checked list of places, cross-referenced with holidays and closures.

TikTok framing: the official API does not expose saved or favorited videos (the Display API only reads a user's own posted videos; the Research API is academic only), so users upload their TikTok data export instead.

## Stack

| Piece | What it does here |
| --- | --- |
| Python | The language for everything |
| FastAPI | Web server: takes trip details and the export upload, runs the agent, returns the briefing, serves the web page |
| Gemini | The LLM: extracts places from captions, picks guide sections, writes the briefing |
| LiteLLM | One standard way to call the LLM, including tool calling; swapping models means changing the model name |
| OpenAI Agents SDK | Agent framework, starting from the class's wikipedia-deep-research example (Lead, parallel researchers, Writer, run context, live context panel): defines the agents, their tools, hooks, and run context, and runs Gemini through LiteLLM |
| Cloud Run | Hosting, with continuous deployment from GitHub |

Weather, currency, holidays, and closure checks come from the APIs and plain Python, not the LLM.

## Data sources

All free, none needs an API key. The UI must credit Open-Meteo, Wikivoyage, and OpenStreetMap.

| Source | Used for | Limits and notes |
| --- | --- | --- |
| [Open-Meteo](https://open-meteo.com/) | Forecast up to 16 days; historical weather back to 1940 | Non-commercial, under 10,000 calls/day; CC BY 4.0, attribution required |
| [Frankfurter](https://frankfurter.dev/) | Exchange rates, current and historical | No key; rates update daily |
| [Nager.Date](https://github.com/nager/Nager.Date) | Public holidays by country, with regional flags | Use API v4; a third-party package reports v3 ends 2027-01-31 (confirm on Nager.Date's site) |
| Wikivoyage (MediaWiki API) | Destination guide text | CC BY-SA 4.0, attribution required |
| OpenStreetMap via Overpass API | Place lookup and opening\_hours | "PH off" = closed on public holidays; check Overpass usage limits before building |
| TikTok data export (user upload) | Favorited videos, link and date only | In app: Settings and privacy > Account > Download your data > JSON; takes up to a few days |
| [TikTok oEmbed](https://developers.tiktok.com/doc/embed-videos) | Caption (title) and creator for each favorited link | Public, no login; cache results; test from Cloud Run early |

## How it works

&#91;embedded content: agent flow · Lead, 4 sub-agents, closure check, Writer\]

Inputs: destination, start date, end date, home currency, an optional TikTok export file, and a free-text trip request naming specific places or general interests ("the Louvre, good bakeries" or "museums").

1. Resolve the destination to coordinates, country code, and currency.
2. Pick the weather mode: forecast for trip days within the next 16 days, historical averages for later days.
3. Fetch holidays in code, then run the Weather, Money, Guide, and Places sub-agents in parallel.
4. TikTok: keep favorites only, fetch captions through oEmbed, extract places with the LLM, keep saves that match the destination.
5. Closure check: look up each place's OSM opening\_hours for each trip holiday.
6. The Writer turns the findings into the structured briefing (fact-ID check, one retry), shown in the web UI.

**Agents**:

- Lead: parses the free-text trip request into structured fields (destination, dates, home currency, specific places), then sends all sub-agents out in one turn so they run in parallel
- Code fetches holidays before the fan-out, since the Places sub-agent and the Writer both need them
- Sub-agents, each in a fresh context with only its own tools: Weather, Money, Guide (Wikivoyage sections), and Places (specific places from the request plus TikTok saves, with the closure check)
- Writer: sees only the request and the sub-agents' findings, never the raw tools; code computes the facts, the Writer cites them by fact ID, and code checks the briefing, with one retry if a check fails

| opening\_hours says | Status in the briefing |
| --- | --- |
| PH off | Closed |
| Holiday hours listed | Open, with those hours |
| No holiday info | Unknown, flagged |

Caveats: a place marked "PH off" may still open on minor holidays, and regional holidays only apply where the place is.

**Stretch goal: interests.** If time allows, the request can also name general interests ("museums", "good bakeries"). The Guide sub-agent reads the Wikivoyage listings under See, Do, and Eat (each usually has a name and often hours), picks the ones that match the interest, and hands them to the Places sub-agent for the closure check. Measure how often the picks actually fit the interest; check a few articles' listing format before building.

## Concept candidates

Suggested core four: parallel fan-out, structured output, dynamic instructions, and offline eval suite. Guardrails and named entity matching will be semi-part of the project either way, but we only have to fully flesh them out and claim them if we have time.&#32;

| Concept | Group | Where it shows up |
| --- | --- | --- |
| Parallel fan-out | Multi-Agent | Separate sub-agents for weather, money, guide, and TikTok saves run at once; the Writer agent assembles the briefing |
| Structured output | Tools and Harnesses | Briefing schema; place extraction from captions |
| Dynamic instructions | Tools and Harnesses | Forecast vs. historical mode changes the prompt and data |
| Offline eval suite | Evaluation | Deterministic checks against API ground truth |
| Guardrails | Tools and Harnesses | Strip private data from the export; flag unknown closures instead of guessing; code checks the Writer's cited facts, with one retry |
| Named entity matching | Text2SQL | Caption text to real places to OSM entries |

## Evaluation ideas

Most checks have exact right answers because the APIs supply the ground truth.

Offline eval suite (deterministic checks):

- Correct holidays for a set of (country, date range) cases, compared with Nager.Date
- Correct currency for each destination
- Weather mode correct: trips starting within 16 days use forecast, later trips use historical
- Closure status correct for hand-checked places with known opening\_hours
- Private export fields never appear in stored data or logs

TikTok extraction:

- Hand-label a set of captions with the correct place, or "no place"
- Measure the share of saves that produce a usable place, and the precision of matched places

Optional: a model-as-a-judge rubric for briefing usefulness and clarity.

## Risks to track

These feed the DESIGN.md Risks section once we see how they turn out.

- Vague TikTok captions ("you HAVE to try this") produce no place; measure the hit rate
- oEmbed may be rate-limited or blocked from Cloud Run
- Missing or ambiguous opening\_hours data makes many closures "unknown"
- "PH off" does not separate major from minor holidays
- Forecast days 8 to 16 are less reliable than the first week
- A caption's place name may match the wrong OSM entry (same name in another city)

## Work split

Person A owns the Lead agent, the trip data sub-agents, and the Writer (adapted from Person A's MLB project), Person B owns places, TikTok, and the closure check, and the web UI and docs are shared. Agree first on the data shapes passed between parts (places, holidays, findings) so each side can build against them. Fill in names and edit the owner column as you go.

| Area | Owner | Work |
| --- | --- | --- |
| Trip data and Writer | Person A | Destination resolution (coordinates, country, currency); Lead agent (parses the request, fans out to sub-agents, hands findings to the Writer); Weather and Money sub-agents (per-day forecast vs. historical switch, currency); holidays (Nager.Date v4, regional handling); Guide sub-agent (Wikivoyage section lookup; stretch: listings for interests); Writer with fact-ID citations, a code check, and one retry, adapted from the MLB project; eval cases for these and the Writer check |
| Places, TikTok, and closures | Person B | Export parser (favorites only, discard the rest); oEmbed caption fetch with caching; LLM place extraction (structured output); Places sub-agent (specific places from the request plus TikTok saves); Overpass lookup and closure check (closed, open, unknown); fake sample export plus a "try the sample" button for graders; eval cases for extraction and closures; repo setup and CLAUDE.md; Cloud Run continuous deployment |
| Shared | Both | agreed data shapes passed between parts; web UI; README and submission.json; DESIGN.md (each writes agreed sections by hand); presentation and demo |

## How we work in parallel

Neither of us waits on the other: we agree on the data shapes, build against stand-ins, and swap in real parts as they land.

- Shared data shapes: schemas.py holds the formats passed between parts; change it only after both agree.
- Stubs: each sub-agent and the holidays fetch start as fake versions that return sample data in those shapes, each in its own file, so the app runs end to end from the start.
- Test alone: run each piece by itself with sample inputs; the Writer runs on saved fake findings, the Lead on stubbed sub-agents.
- Test locally first: `gcloud auth application-default login`, then `uv run app.py` and open http://localhost:8000. GitHub and Cloud Run are not needed to test.
- Git: each of us works on a branch and merges small changes into main every day or two; main deploys to Cloud Run once that is set up.

## Phases

Deploy early, build the two feature areas in parallel, and leave room at the end for evals and docs.

1. Setup
   - [ ] (Person A) Start a local git repo and commit the unmodified wikipedia-deep-research example first
   - [ ] (Person A) Scaffolding commit: remove the Wikimedia Enterprise code, draft schemas.py, rewire the Lead to four stub sub-agents and a stub holidays fetch, swap in the trip form, and test locally on fake data
   - [ ] (Both) Agree on schemas.py: parsed request, places, holidays, closure statuses, sub-agent findings
   - [ ] (Person B) Create an empty GitHub repo (no README); add both teammates and the graders (codeboi07, bhuvighosh3, nniishhh, x); Person A pushes both commits
   - [ ] (Person A) Add CLAUDE.md before running the scaffolding prompt; it is committed after the unmodified example, so both of us get it
   - [ ] (Person B) Request your TikTok data export
   - [ ] (Both) Start DESIGN.md by hand before building
2. Deploy (Person B)
   - [ ] Connect Cloud Run continuous deployment from GitHub
   - [ ] Give the Cloud Run service account Vertex AI access, then confirm the stub app works deployed
3. Build in parallel (replace one stub at a time)
   - [ ] (Person A) Lead agent: parse the trip request into structured fields and fan out to sub-agents
   - [ ] (Person A) Weather, Money, and Guide sub-agents, plus the holidays fetch
   - [ ] (Person B) TikTok pipeline and Places sub-agent
   - [ ] (Person B) OpenStreetMap lookup and closure check
   - [ ] (Both) Tests and a few eval cases for each part you own
4. Connect and write
   - [ ] (Person A) Writer: fact-ID citations, code check, one retry
   - [ ] (Person A) Connect the Lead to all sub-agents and the Writer, with the per-day weather mode
   - [ ] (Person B) Deploy each working version and check it on Cloud Run
5. UI (Both)
   - [ ] Web form (destination, dates, home currency, optional export upload) and rendered briefing with the attribution line
6. Evaluation
   - [ ] (Both) Run the offline eval suite for your parts; record results and failures for DESIGN.md
   - [ ] (Person B) Measure the TikTok extraction hit rate
   - [ ] (Person A) Estimate token cost per task
   - [ ] (Both) Log simple metrics per run (latency, share of saves matched to a place, share of closures unknown) for the DESIGN.md Metrics section
7. Polish and docs (Both)
   - [ ] README: deployed link, three grader tasks, concept-to-file list
   - [ ] submission.json with deploy\_url and both authors
   - [ ] Finish DESIGN.md by hand (six sections, 1,000 words or fewer)
   - [ ] (Person B) Confirm each grader task finishes within 5 minutes on the deployed app
   - [ ] Run through the requirements checklist
8. Presentation

## Grader task ideas

Three tasks for the README, each with exact steps and what the grader should see.

1. Trip starting within 16 days: briefing uses the real forecast, lists holidays, and shows the exchange rate.
2. Trip more than 16 days away: briefing uses historical averages and says so.
3. Click "try the sample export" (no TikTok account needed) for a destination: briefing lists matched saved places with open, closed, or unknown status on holidays.

## Claude Code setup

Put the CLAUDE.md block at the repo root so Claude Code follows the same rules for both of us; then Person A runs the scaffolding prompt first, and each runs their own feature prompt.

**CLAUDE.md**

```
# Trip Briefing Agent (Agentic AI final project)

Two-person team project. Deployed to Google Cloud Run with continuous deployment from GitHub.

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
```

**Scaffolding prompt (Person A, once)**

```
I'm starting our final project from the class example wikipedia-deep-research (in this folder). Read CLAUDE.md first. Do NOT write or edit DESIGN.md.

1. If this folder isn't a git repo yet, run git init and commit the unmodified example first (leave CLAUDE.md out of that commit), with the message "Class example: wikipedia-deep-research (unmodified)". Make the changes below as a second commit.
2. Remove the Wikimedia Enterprise code (wikipedia.py, the login, python-dotenv) and .env.example. Our data sources need no keys; Gemini uses my gcloud login.
3. Rename the project (pyproject.toml, page title). Leave README.md blank.
4. Add schemas.py with Pydantic models for: the parsed trip request (destination, start date, end date, home currency, specific places), a holiday (date, name, national or regional, regions), a place (name, city, country, type, source: request or TikTok), a closure status per place and holiday (closed, open with hours, unknown), and each sub-agent's findings. Show me the draft before using it.
5. Replace the Research dataclass with a TripRun run-context dataclass holding the parsed request, holidays, and each sub-agent's findings.
6. Rewire the Lead: replace the research tool and the gap loop with four tools, one per sub-agent (Weather, Money, Guide, Places), each called once in the same turn. Keep the cap and the context panel.
7. Make each sub-agent a stub in its own file under agents/ that returns hardcoded fake data in the schemas.py shapes. Add a stub holidays fetch that returns one or two fake holidays.
8. Keep the Writer as it is for now, reading the stub findings.
9. In index.html, replace the question and article form with: destination, start date, end date, home currency, and a free-text trip request. The TikTok upload comes later.
10. Run it locally (uv run app.py), submit a sample trip, and confirm the page streams each agent's work and shows a briefing built from the fake data. Fix anything that breaks, then commit.
```

**Person A prompt**

```
Read CLAUDE.md. Build my parts with the OpenAI Agents SDK (Gemini via LiteLLM), each as a separate, testable module:
1. Work from the agreed schemas.py and replace one stub at a time, keeping the app running end to end.
2. Lead agent: parse the free-text trip request into structured fields (destination, dates, home currency, specific places), resolve the destination to coordinates, country code, and currency, then send all sub-agents out in one turn so they run in parallel.
3. Holidays: fetch Nager.Date v4 holidays for the trip dates in code before the fan-out, including whether each is national or regional.
4. Weather sub-agent: Open-Meteo forecast for trip days within the next 16 days, historical averages for later days; label which each day uses.
5. Money sub-agent: current rate and 90-day trend from Frankfurter, from the user's home currency, plus cash, cards, and tipping from the country's Wikivoyage "Buy > Money" section; say so when the section is missing.
6. Guide sub-agent: fetch the destination's Wikivoyage article and return fixed sections by heading (e.g. Get around, Stay safe). Plain section lookup only, no embeddings or vector search.
7. Writer agent: sees only the request and the sub-agents' findings, never the raw tools. Code computes the facts and gives each an ID, the Writer cites facts by ID, and code checks the briefing and retries once if a check fails. I'll share my MLB project's Writer as a reference: adapt the pattern, don't copy it.
Write unit tests and 10+ eval cases with known correct answers. Start with the Weather sub-agent, and show me results before continuing.
```

**Person B prompt**

```
Read CLAUDE.md. Build the places, TikTok, and closures part with the OpenAI Agents SDK (Gemini via LiteLLM):
1. Export parser: read a TikTok data export JSON, keep ONLY the favorite videos list (link + date), discard everything else immediately. Inspect the structure and confirm field names with me first.
2. oEmbed: fetch caption ("title") and author for each link. Cache results, add a delay between requests, handle deleted or private videos.
3. Place extraction: LLM structured output per caption: place name, city, country, type, confidence. Use "no place found" instead of guessing.
4. Places sub-agent (replacing the stub in its own file): combine specific places from the parsed trip request with TikTok saves that match the destination, using the data shapes agreed with my teammate.
5. OSM lookup: find each place via Overpass and read opening_hours.
6. Closure check: for each trip holiday, return closed ("PH off"), open with hours (holiday hours listed), or unknown (no holiday info). Match regional holidays to the place's region.
7. Fake sample export with the same structure using public travel TikTok links, plus a "try the sample export" option in the web UI so graders don't need a TikTok account.
8. Report the % of saves that produced a usable place.
Start with steps 1 and 2 on about 10 links and show me results before continuing.
```
