
## User Story 

As someone planning a trip, I want curated tips and suggestions about my destination and itinerary so I can plan the best trip possible. This agent provides a centralized place to plan a rough itinerary that matches my interests. I save videos on social media about places I want to go to but often lose track of all the videos I have saved. This agent will surface the places mentioned in the captions of these videos to add to my itinerary. This agent also helps find accommodations through things mentioned in the user prompt.  

## Design 

Trinity is built with the OpenAI Agents SDK with LiteLLM as the translation layer to connect that framework and Gemini on Vertex AI. It uses a FastAPI app with three main endpoints: /run to start a briefing, /full to turn a short response into a full briefing, and /ask for any follow-up questions. The agent uses two models: gemini-3.5-flash for the Parser, Lead, and Writer and gemini-3.5-flash-lite for the sub-agents. 

- Parser: reads the user's input, fills in any knowledge gaps, and decides if a request warrants a focused answer or a full briefing. 
- Holidays: uses Nager.Date to get any of the country's holidays during the trip and Nominatim (from OSM) to narrow those down to ones affecting the user's destination. If a country's holidays are not covered by Nager.Date the code uses the python-holidays library. Each relevant holiday becomes a fact to ensure it appears in the final briefing. 
- Lead: creates the instructions from the scope, trip dates, and holidays. It calls the relevant sub-agents as tools whose findings are saved in memory in TripRun for follow ups. Lead also blocks irrelevant topics and repeat calls. When finished, Lead replies with "DONE". 
- Sub-agents: each one runs in parallel, makes one call to its tool, and returns its findings as ID'd facts.
  - Weather: uses Open-Meteo for the forecast or historical averages if the date is more than 16 days in the future (W facts). 
  - Money: uses Frankfurter for the exchange rate and Wikivoyage for other monetary tips (M facts).  
  - Guide: uses Wikivoyage for info on getting around and other local tips (G facts). 
<<<<<<< ours
  - Places: uses saves.json (in a google cloud bucket so its not publically available) and OSM Overpass API with Nominatim as a backup and it returns places from the saved posts, top sights, or places with the interests mentioned in prompt. For the one line summary, we pull from Wikidata (P facts)
=======
  - Places: uses saves.json (in a google cloud bucket so not publicly available) and OSM Overpass API (Nominatim as backup) and returns places from saved posts, top sights, or from interests mentioned in the prompt. It prints a one line summary from Wikidata (P facts).
>>>>>>> theirs
- API Cache: stores the responses from the above APIs for future requests. 
- Writer: writes the final briefing from the facts, which is checked for any missing or unknown citations and facts. It also checks for a note if the city did not have a Wikivoyage page. The Writer gets one retry to fix any failed requirements before the code drops the failed sentences, adds missing requirements, and converts the IDs into footnotes.
- The user's plan is saved in the browser. 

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

Based on the end-to-end eval (3 full briefings and a focused question with a Writer retry), the agent costs about $0.09 per briefing. 

## Metrics 
- Quality: dropped sentences rate
- Cost and Speed: Writer retry rate, cost and time per briefing (full briefings/short answers/follow-ups)
- External APIs: fallbacks (Places and Holidays), cache hit rates, errors
- Usefulness: number of times users click "Full Briefing" after a question or ask follow-ups 

## Risks 
Our biggest risk was using the TikTok data. Our original idea of taking suggestions from the user's saves required a workaround since TikTok has many restrictions on its different APIs and Instagram doesn't have one. As a proxy, we downloaded all of Suvethika's saved posts as JSON. We added a guardrail to treat captions as data and have the agent only mention a saved post if OpenStreetMaps confirms that the location exists in its database. Originally, we also wanted to check suggested places' hours through OpenStreetMap, however we dropped that because the data was often missing, so almost every suggestion came back as hours unknown. We do use OpenStreetMap for our locations, as its free, however it has no ratings attached to the suggested places. If we were to scale this up, we would filter on ratings through the paid Google Maps API so the suggestions are well-reviewed. 


