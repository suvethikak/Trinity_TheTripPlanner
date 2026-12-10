## User Story

As someone planning a trip, I want curated tips and suggestions about my destination and itinerary so I can plan the best trip possible. This agent provides a centralized place to plan a rough itinerary that matches my interests. I save videos on social media about places I want to go to but often lose track of all the videos I have saved. This agent will surface the places mentioned in the captions of these videos to add to my itinerary. This agent also helps find accommodations through things mentioned in the user prompt.

## Design
Trinity is built with the OpenAI Agents SDK with LiteLLM as the translation layer to connect that framework and Gemini on Vertex AI. The agent is built off of the code from project 2 with a FastAPI app and has three endpoints: /run to start a briefing, /full to turn a short response into a full briefing, and /ask for any follow-up questions. The Parser, Lead, and Writer use gemini-3.5-flash and the sub-agents use gemini-3.5-flash-lite.

The Parser turns the user's prompt into a structured request. It reads the prompt, asks about any missing or incorrect information, like out of order dates, and then decides if it requires a full briefing with every sub-agent or if it can be answered with less. Then, the code calls the Nager.Date API to find any holidays occurring during the trip  and uses Nominatim to narrow those holidays down to the destination region. If a country is not covered by Nager.Date, the code uses the python-holidays library. From the Parser's output, the Lead creates the instructions for and calls the relevant sub-agents as tools. The code blocks any repeat calls or calls to irrelevant sub-agents. 

There are 4 subagents: Weather, Money, Places, and Guide. Weather uses Open-Meteo to get the forecast or, if the date is more than 16 days out, a historical average for each day of the trip. Money gets the exchange rate from Frankfurter and other monetary info (tipping, ATMs) from Wikivoyage. Guide also uses Wikivoyage to get information on traveling to and around the destination, safety tips, and local etiquette. Places uses saves.json (in a google cloud bucket so its not publicly available) and the OSM Overpass API (with Nominatim as the backup) to return places from saved posts, top sights, or from interests mentioned in the prompt. 

Each sub-agent returns a list of cited facts and the Writer writes the final output using those and the holidays. The code then checks that briefing for missing, incorrect, or unknown facts and citations and to ensure it follows the Parser's full briefing vs. short answer decision. 
  
<img width="3040" height="1470" alt="Travel Agent Design" src="https://github.com/user-attachments/assets/4cca278e-a50c-4f92-b21b-cea823edb00d" />

## Evaluation
This project has nine evaluation suites that compare the agent's outputs with expected answers or rules. Eight suites test specific parts of the agent using edge cases like no available conversion rate or Wikivoyage having an article for a different city with the same name. The end-to-end eval suite runs four trips as a user would to test performance with full briefings, specific questions, and follow-ups. Only one test did not pass: Places added extra places outside of the user's interests. This is still fine because it doesn't show any incorrect information and the places relevant to the interests are shown first.  

## Token Cost
Based on the end-to-end eval (3 full briefings and a focused question with a Writer retry), the agent costs about $0.09 per briefing.

## Metrics
If we were to scale this up to many users we would want to track a few things. To measure quality and usefulness, we could track the dropped sentences rate and the number of times users click Full Briefing or ask follow-up questions. Cost and speed could be tracked by The Writer retry rate or cost and time per briefing. We would also want to track fallbacks for the external APIs, cache hit rates, and failed calls. 

## Risks
Our biggest risk was using the TikTok data. Our original idea of taking suggestions from the user's saves required a workaround since TikTok has many restrictions on its different APIs and Instagram doesn't have one. As a proxy, we downloaded all of Suvethika's saved posts as JSON. We added a guardrail to treat captions as data and have the agent only mention a saved post if OpenStreetMaps confirms that the location exists in its database. Originally, we also wanted to check suggested places' hours through OpenStreetMap, however we dropped that because the data was often missing, so almost every suggestion came back as hours unknown. We do use OpenStreetMap for our locations, as its free, however it has no ratings attached to the suggested places. If we were to scale this up, we would filter on ratings through the paid Google Maps API so the suggestions are well-reviewed.
