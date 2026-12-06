"""Caption -> place extraction: one structured-output call for all of a trip's matching saved posts.

Code first keeps only captions that mention the destination (saved_posts.matching), so this is one
call per trip, not one per saved post. The model names places only when a caption names them; a
vague caption ("you HAVE to try this") yields no place.
"""

import json
from typing import Literal

from agents import Agent, Runner
from pydantic import BaseModel, Field

from llm import SETTINGS, SUBAGENT_MODEL
from saved_posts import SavedPost


class CaptionPlace(BaseModel):
    post_id: str = Field(description="The post_id of the caption the place came from, exactly as given")
    name: str = Field(description="The place as it would be signposted, e.g. 'Fushimi Inari Taisha'")
    type: str = Field(description="e.g. 'restaurant', 'museum', 'temple', 'cafe'")
    confidence: Literal["high", "medium", "low"] = Field(
        description="high: the caption names the place outright; medium: clearly implied; low: a guess"
    )


class CaptionPlaces(BaseModel):
    places: list[CaptionPlace] = Field(description="Every specific place in the captions, empty if none")


extractor = Agent(
    name="Caption places",
    instructions="""\
You read captions of social media posts a traveler saved and list the specific places they name in
or near the destination: restaurants, cafes, shops, museums, temples, parks, viewpoints, markets.

- Only places the caption names. A caption may name several; list each with its post_id.
- Skip the city or country itself, neighborhoods, dishes, hotels, and generic phrases like "this cafe".
- Skip places outside the destination.
- Write each name as it would be signposted, without "the" or descriptions.
- Never guess a name the caption doesn't contain. If no caption names a place, return an empty list.""",
    model=SUBAGENT_MODEL,
    model_settings=SETTINGS,
    output_type=CaptionPlaces,
)


async def extract(posts: list[SavedPost], destination: str, hooks=None) -> list[CaptionPlace]:
    """Places named in the posts' captions, high and medium confidence only, each tied to a real post."""
    if not posts:
        return []
    captions = [{"post_id": p.post_id, "caption": p.caption} for p in posts if p.caption]
    prompt = f"Destination: {destination}\nCaptions:\n{json.dumps(captions, ensure_ascii=False)}"
    result = await Runner.run(extractor, prompt, hooks=hooks, max_turns=1)
    ids = {p.post_id for p in posts}
    seen, places = set(), []
    for place in result.final_output.places:
        key = (place.post_id, place.name.strip().casefold())
        if place.post_id in ids and place.name.strip() and place.confidence != "low" and key not in seen:
            seen.add(key)
            places.append(place)
    return places
