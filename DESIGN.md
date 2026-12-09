
## User Story 

As someone planning a trip, I want curated tips and suggestions about my destination and itinerary so that I can plan the best trip possible. This agent provides a centralized place to plan out a rough itinerary and find places to go that match my interests. I find myself saving videos on social media about places I want to go to but often lose track of all the videos I have saved, and this agent will surface the places mentioned in the captions of these videos to add to my itinerary. Another big aspect of planning trip is finding accomodation and this agent also uses things you mention in the user prompt to find accommodations. 


## Design 
### Model Set up 

Trinity is built with the OpenAI Agents SDK with LiteLLM as the translation layer to connect that framework and Gemini on Vertex AI. It uses a FastAPI app with three main endpoints: /run to start a briefing, /full to turn a short response into a full briefing, and /ask for any follow-up questions. The agent uses two models: gemini-3.5-flash for the Parser, Lead, and Writer and gemini-3.5-flash-lite for the sub-agents. DEV_MODE=1 makes everything use flash-lite. 

### Request Flow

- Parser: reads the user's input, fills in any knowledge gaps, and decides if a request warrants a focused answer or a full briefing. 
- Holidays: uses Nager.Date to get any of the country's holidays during the trip and Nominatim (from OSM) to narrow those down to ones affecting the user's destination. If a country's holidays are not covered by Nager.Date the code uses the python-holidays library. Each relevant holiday becomes a fact to ensure it appears in the final briefing. 
- Lead: creates the instructions from the scope, trip dates, and holidays. It calls the relevant sub-agents as tools whose findings are saved in memory in TripRun for follow ups. Lead also blocks irrelevant topics and repeat calls. When finished, Lead replies with "DONE". 
- Sub-agents: each one runs in parallel, makes one call to its tool, and returns its findings as ID'd facts.
  - Weather: uses Open-Meteo for the forecast or historical averages if the date is more than 16 days in the future (W facts). 
  - Money: uses Frankfurter for the exchange rate and Wikivoyage for other monetary tips (M facts).  
  - Guide: uses Wikivoyage for info on getting around and other local tips (G facts). 
  - Places: (what is reads, returns, P facts, when it runs)
- API Cache: stores the responses from the above APIs for future requests. 
- Writer: writes the final briefing from the facts, which is checked for any missing or unknown citations and facts. It also checks for a note if the city did not have a Wikivoyage page. The Writer gets one retry to fix any failed requirements before the code drops the failed sentences, adds missing requirements, and converts the IDs into footnotes.
- The user's plan is saved in the browser. 

## Project Workflow 
<img width="3040" height="1470" alt="Travel Agent Design" src="https://github.com/user-attachments/assets/4cca278e-a50c-4f92-b21b-cea823edb00d" />


## Evaluation 
The eval suites for this project compare the outputs with known rules and/or answers in code. The sub-agent suites use trips we picked specifically to check the edge-cases (no conversion rate, Wikivoyage article being for a different city with the same name, etc.) of that agents job. The Lead suite uses fake sub-agents and the Writer suite uses set findings instead of API results. The end-to-end suite is how we check that the agent delivers on user story by running example trips as the user would. 
  
| Suite | Checks | Pass |
|---|---|---|
| Parser | dates and city match prompt or stopped and asked when missing, home currency, focused or full briefing | 9/9 |
| Holidays | names, dates, regional vs. national, fact IDs | 4/4 |
| Lead | correct sub-agents called once in first response | 4/4 |
| Weather | forecasts vs. historical for each day, every number is in the Open-Meteo data | 4/4 |
| Money | tipping, conversion rate within 0.5% of Frankfurter's, missing section(s) noted | 4/4 |
| Guide | used article for the correct city, or country with a note | 4/4 |
| Places |looks through saves and accomodations only once, defaults to top sights when no interest is specified  | 5/6 |
| Writer | ID check with single retry, includes requirements, no repeated sections or raw IDs, lists sources and citations | 7/7 |
| end-to-end | checks that four example prompts run as expected start to finish under 5 minutes | 7/7 |

## Token Cost 

- gemini-3.5-flash: $1.50 for input and $9.00 for output
- gemini 3.5-flash-lite: $0.30 for input and $2.50 for output

- Based on the end-to-end eval (3 full briefings and a focused question with a Writer retry), the agent costs about $0.09 per briefing. 

## Metrics 
- Quality: dropped sentences rate
- Cost and Speed: Writer retry rate, cost and time per briefing (full briefings/short answers/follow-ups)
- External APIs: fallbacks (Places and Holidays), cache hit rates, errors
- Usefulness: number of times users click "Full Briefing" after a question or ask follow-ups 

## Risks 
Our biggest risks were using the TikTok and instagram data, API issues, and the work arounds we had to come up with. Our original idea of taking suggestions from the user's TikTok and Instagram required a workaround since TikTok has many restrictions on its different APIs doesn' have one. As a proxy for this project's scope, we downloaded all of Suvethika's saved posts as JSON to extract that information from. We added a guardrail to treat captions as data and have the agent only mention a saved post if OpenStreetMaps confirms that the location exists in its database. Originally, we also wanted to add closure and holiday hours checks for suggested places through OpenStreetMap, however we decided to drop that because the data was often missing so almost every suggested location came back as hours unknown. We do use OpenStreetMap for our locations, as its a free API, however it means 
we can't have ratings attached to the suggested places. If we were to scale this up, we would filter on ratings through the Google Maps API to ensure that the user's suggestions are well-reviewed. 


