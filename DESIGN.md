
Evaluation: How you show the agent delivers on the user story. Describe how you would source example tests and judge the behavior of the agent (creating the actual eval dataset and evals is optional).
Token cost: Include an estimate of how much the agent costs to run per-task.
Metrics: If you were to scale this up to many users, what would you track?
Risks: What you were least sure would work, and how it turned out.

### User Story 

As someone planning a trip, I want curated tips and suggestions about my destination and itinerary so that I can plan the best trip possible. 
-   NEED TO MAKE THIS MORE SPECIFIC

### Design 
## Model Set up 

Trinity is built with the OpenAI Agents SDK with LiteLLM as the translation layer to connect that framework and Gemini on Vertex AI. It uses a FastAPI app with three main endpoints: /run to start a briefing, /full to turn a short response into a full briefing, and /ask for any follow-up questions. The agent uses two models: gemini-3.5-flash for the Parser, Lead, and Writer and gemini-3.5-flash-lite for the sub-agents. DEV_MODE=1 makes everything use flash-lite. 

## Request Flow

- Parser: reads the user's input, fills in any knowledge gaps, and decides if a request warrants a focused answer or a full briefing. 
- Holidays: uses Nager.Date to get any of the country's holidays occuring during the trip and Nominatim (from OSM) to narrow those down to ones affecting the the user's destination. If a country's holidays are not covered by Nager.Date the code uses the python-holidays library. Each relevant holiday becomes a fact to ensure it appears in the final briefing. 
- Lead: creates the instructions from the scope, trip dates, and holidays. It calls the relevant sub-agents as tools. The tool runs the sub-agent by calling send() and saves its findings in TripRun. Additionally, Lead blocks irrelevant topics and repeat calls. When finished, Lead replies with "DONE". 
- Sub-agents: each one runs in parallel, makes one call to its tool, and returns its findings as ID'd facts.
  - Weather: uses Open-Meteo for the forecast or historical averages if the date is more than 16 days in the future (W facts). 
  - Money: uses Frankfurter for the exchange rate and Wikivoyage for other monetary tips (M facts).  
  - Guide: uses Wikivoyage for info on getting around and other local tips (G facts). 
  - Places: ....
  - send() calls a finish_ function for each of the sub-agents (CONFIRM ONCE PLACES IS DONE) to build the structured findings from the model's answer and the tool's raw data. 
- Writer: writes the final briefing from the facts, which is checked for any missing or unknown citations and facts. It also checks for a note if the city did not have a specific Wikivoyage page. The Writer gets one retry to fix any failed requirements before the code drops the failed sentences, adds missing requirements, and converts the IDs into footnotes. 

### Cards 
** put diagram here once finished** 

### Evaluation 

### Token Cost 

### Metrics 

### Risks 


