User story: A user storyLinks describing who your target user is and why they’re using the application. For example, a statement: "As a [type of user], I want [a goal] so that [a benefit]."
Design: How the agent works. How does it connect (READ/WRITE) to its data and environment? If there are multiple agents, how do they interact? A diagram is welcome.
Evaluation: How you show the agent delivers on the user story. Describe how you would source example tests and judge the behavior of the agent (creating the actual eval dataset and evals is optional).
Token cost: Include an estimate of how much the agent costs to run per-task.
Metrics: If you were to scale this up to many users, what would you track?
Risks: What you were least sure would work, and how it turned out.

### User Story 

As someone planning a trip, I want curated tips and suggestions about my destination and itinerary so that I can plan the best trip possible. 

### Design 
## Model Set up 

Trinity is built with the OpenAI Agents SDK with LiteLLM as the translation layer to connect that framework and Gemini on Vertex AI. It uses a FastAPI app with three main endpoints: /run to start a briefing, /full to turn a short response into a full briefing, and /ask for any follow-up questions. The agent uses two models: gemini-3.5-flash for the Parser, Lead, and Writer and gemini-3.5-flash-lite for the sub-agents. DEV_MODE=1 makes everything use flash-lite. 
Data shapes are stored in schemas.py. Each run's state (the request, which sub-agents ran, their findings, raw tool data) is stored in a TripRun object shared as context between the agent and tool, but not the model. HTTP responses from external APIs are cached in .cache/ for use in future requests, unit tests are stored in /tests, and the eval suite for each component is stored in /evals. 

## Request Flow

- Parser: reads the user's input, fills in any knowledge gaps, and decides if a request warrants a focused answer or a full briefing. 
- Holidays: public_holidays.py uses Nager.Date to get any of the country's holidays occuring during the trip and Nominatim (from OSM) to narrow those down to ones affecting the the user's destination. Each relevant holiday becomes a fact to ensure it appears in the final briefing. 
- Lead: creates the instructions from the scope, trip dates, and holidays. It calls the relevant sub-agents as tools. The tool runs the sub-agent by calling send() and saves its findings in TripRun. Additionally, Lead blocks irrelevant topics and repeat calls. When finished, Lead replies with "DONE". 
- Sub-agents: each one runs in parallel, makes one call to its tool, and returns its findings as ID'd facts.
  - Weather: uses Open-Meteo for the forecast or historical averages if the date is more than 16 days in the future (W facts). 
  - Money: uses Frankfurter for the exchange rate and Wikivoyage for other monetary tips (M facts).  
  - Guide: uses Wikivoyage for info on getting around and other local tips (G facts). 
  - Places: ....
  - send() calls a finish_ function for each of the sub-agents (CONFIRM ONCE PLACES IS DONE) to build the structured findings from the model's answer and the tool's raw data. 
- Writer: after the sub-agents are done, the Writer writes the final briefing using the facts from the structured findings. The briefings is checked for any non-cited numbers, unknown or repeated fact IDs, and that a full briefing has every weather, holiday, and places fact, the exchange rate (or lack of one available), and at least one guide fact. If there is no Wikivoyage page for that specific destination so the guide used the country's page or if Wikivoyage is down, the code also checks that the guide includes that note. The Writer gets one retry to fix any failed requirements before the code drops the failed sentences, adds in any missing requirements, and converts the IDs into footnotes. 
### Cards 
** put diagram here once finished** 

