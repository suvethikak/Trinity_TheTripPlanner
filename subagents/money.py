"""Money sub-agent: exchange rate and trend (Frankfurter), plus cash, cards, and tipping from the
country's Wikivoyage "Buy > Money" section. Stub: its tool returns fake data."""

import json
from datetime import date

from agents import Agent, RunContextWrapper, function_tool

from llm import SETTINGS, SUBAGENT_MODEL
from schemas import MoneyFindings


@function_tool
def get_exchange_rate(ctx: RunContextWrapper) -> str:
    """Get today's exchange rate and its 90-day trend, and the country's money advice: cash, cards, tipping."""
    request = ctx.context.request
    return json.dumps(
        {
            "rate": {
                "source": "Frankfurter (stub)",
                "base": request.home_currency,
                "quote": request.local_currency,
                "rate": 150.0,
                "date": date.today().isoformat(),
                "change_90_days_percent": 2.1,
            },
            "money_section": {
                "source": f"Wikivoyage: {request.country_code} Buy > Money (stub), CC BY-SA 4.0",
                "text": "Fake advice: small shops take cash only. Fake advice: tipping is not expected.",
            },
        }
    )


money_agent = Agent(
    name="Money",
    instructions="""\
You report on money for a trip. Call get_exchange_rate once, then return the rate and its date.
Add 2 to 4 facts with ids M1, M2, ..., each citing the source it came from: the rate and its trend,
then cash, cards, and tipping from the money section. State only facts in the tool's data. If the
money section is missing, say so in a fact; never fill it in from general knowledge.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    tools=[get_exchange_rate],
    output_type=MoneyFindings,
)
