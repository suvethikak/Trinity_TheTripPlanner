"""Places sub-agent (Person B): finds the traveler's places in OpenStreetMap and checks each one's
opening_hours against the trip's public holidays.

The model decides what to look up: it cleans up the place names the traveler wrote, and maps each
interest ("good bakeries", "ramen") to one of the fixed OSM categories in osm.INTEREST_TAGS. Code does
everything else: the Overpass lookups, the closure check, and the P facts. The tools collect places
and closures on the run (`run.places`), and calling `finish` makes them the agent's final output, so
the model never retypes data it could get wrong.

Saved places: find_saved_places takes the traveler's saved TikTok and Instagram posts (run.saves),
keeps those whose captions mention the destination (code), extracts the places they name (one
structured-output call), and looks those up in OSM like named places. When the map can't be
reached, those places are still kept, with their post links, marked as not checked.

Top sights: when the trip names no places and no interests, find_top_sights picks a few well-known
sights near the center (museums, castles, temples and churches, attractions) as things to do.
Without holidays in the trip, every place still gets a fact: what it is and its listed hours.

The destination's center and region come from Nominatim (holidays.lookup_city, which the holiday
check may already have asked), with Overpass as the fallback. A run's map lookups stop after the
first Overpass failure (osm.Breaker on the run), so one outage costs one set of retries, not one per tool.
Interests and top sights then fall back to a Nominatim search near the center (osm.find_nearby,
adapted from Pam the Party Planner's find_restaurants).
"""

import json
from dataclasses import dataclass, field

from agents import Agent, FunctionToolResult, ModelSettings, RunContextWrapper, ToolsToFinalOutputResult, function_tool

import holidays
import osm
import place_extraction
import saved_posts
from llm import SETTINGS, SUBAGENT_MODEL
from schemas import Fact, Place, PlacesFindings

PLATFORM_NAMES = {"tiktok": "TikTok", "instagram": "Instagram"}
# Saved places checked per trip: the Writer must cite every P fact, and one "best parks" post can name 30.
MAX_SAVED_PLACES = 10
MAX_PLACES_PER_POST = 3


def _pick_saved(extracted: list, posts: list[saved_posts.SavedPost]) -> list:
    """The saved places to check: most recent posts first, each name once, at most
    MAX_PLACES_PER_POST from one post and MAX_SAVED_PLACES in all."""
    order = {p.post_id: i for i, p in enumerate(posts)}  # matching() lists the most recent first
    names, per_post, picked = set(), {}, []
    for place in sorted(extracted, key=lambda p: order[p.post_id]):  # stable: a caption's own order stays
        key = osm.clean_name(place.name).casefold()
        if key in names or per_post.get(place.post_id, 0) >= MAX_PLACES_PER_POST:
            continue
        names.add(key)
        per_post[place.post_id] = per_post.get(place.post_id, 0) + 1
        picked.append(place)
    return picked[:MAX_SAVED_PLACES]


@dataclass
class Lookups(osm.Breaker):
    """A run's Places state the model never sees: the first map failure (osm.Breaker), whether a
    lookup came back with nothing because of it, and per OSM id why a place was picked and its hours."""

    top_sights: set[str] = field(default_factory=set)  # OSM ids picked by find_top_sights
    interests: dict[str, str] = field(default_factory=dict)  # OSM id -> the traveler's interest it matches
    hours: dict[str, str | None] = field(default_factory=dict)  # OSM id -> its opening_hours tag
    missed: bool = False  # a lookup failed with no backup: some places are missing


def _findings(run) -> PlacesFindings:
    """The findings collected so far this run, created on first use."""
    if run.places is None:
        run.places = PlacesFindings(places=[], closures=[], facts=[])
    return run.places


async def _destination(run) -> osm.Destination | None:
    """The destination's center and regions: Nominatim first (cached for the process), else Overpass."""
    name = run.request.destination.split(",")[0].strip()
    try:
        city = await holidays.lookup_city(run.request.destination, run.request.country_code)
    except Exception:  # noqa: BLE001 - any Nominatim failure falls back to Overpass
        city = None
    if city and city["lat"] is not None:
        codes = city["region"]["codes"] if city["region"] else []
        return osm.Destination(name=name, country=run.request.country_code.upper(), lat=city["lat"], lon=city["lon"], regions=codes)
    return await osm.find_destination(run.request.destination, run.request.country_code, run.lookups)


def _keep_unchecked(run, name: str, kind: str, post: saved_posts.SavedPost) -> None:
    """A saved post's place the map could not check: kept with its link, no hours (osm_id None)."""
    link = {"tiktok_url": post.link} if post.platform == "tiktok" else {"instagram_url": post.link}
    found = _findings(run)
    if all((p.name, p.tiktok_url, p.instagram_url) != (name, link.get("tiktok_url"), link.get("instagram_url")) for p in found.places):
        found.places.append(Place(name=name, city=run.request.destination, country=run.request.country,
                                  type=kind, source=post.platform, **link))


def _add(run, element: dict, dest: osm.Destination, post: saved_posts.SavedPost | None = None) -> dict:
    """Add one OSM element as a place with its closures (once per OSM id). Returns a short summary.
    With a saved post, the place is credited to that post's platform and link."""
    found = _findings(run)
    if post:
        place = osm.to_place(element, dest, source=post.platform, link=post.link)
    else:
        place = osm.to_place(element, dest)
    hours = element.get("tags", {}).get("opening_hours")
    run.lookups.hours[place.osm_id] = hours
    if all(p.osm_id != place.osm_id for p in found.places):
        found.places.append(place)
        found.closures.extend(osm.closures(place, hours, run.holidays, dest.regions))
    status, _ = osm.holiday_hours(hours)
    return {"name": place.name, "type": place.type, "opening_hours": hours, "on_holidays": status}


@function_tool
async def find_places(ctx: RunContextWrapper, names: list[str]) -> str:
    """Find places the traveler named in OpenStreetMap, near the destination, and check them against the trip's holidays.

    Args:
        names: Each place's name as it would be signposted, e.g. "Louvre" or "Fushimi Inari Taisha". No articles or descriptions.
    """
    run = ctx.context
    try:
        dest = await _destination(run)
        if dest is None:
            return f"Could not find {run.request.destination} in OpenStreetMap."
        matches = await osm.find_named(names, dest, run.lookups)
    except osm.OverpassError as e:
        run.lookups.missed = True
        return f"{e}. Don't retry; call finish."
    found, missing = [], []
    for name, element in matches.items():
        if element is None:
            missing.append(name)
            _findings(run).facts.append(
                Fact(id="", text=f"{name} was not found in OpenStreetMap near {dest.name}.", source=osm.SOURCE)
            )
        else:
            found.append(_add(run, element, dest))
    return json.dumps({"found": found, "not_found": missing})


@function_tool
async def find_by_interest(ctx: RunContextWrapper, interest: str, category: str, cuisine: str | None = None) -> str:
    """Find a few places matching one of the traveler's interests near the destination's center, and check them against the trip's holidays.

    Args:
        interest: The interest as the traveler wrote it, e.g. "good bakeries".
        category: The closest category, exactly one of: museum, gallery, attraction, viewpoint, zoo, aquarium, theme_park, restaurant, fast_food, cafe, bar, pub, ice_cream, bakery, marketplace, mall, bookshop, place_of_worship, theatre, cinema, library, park, garden, castle, monument, beach.
        cuisine: Only for restaurant, fast_food, or cafe: an OSM cuisine value such as "ramen", "sushi", "pizza", "coffee_shop". Leave out otherwise.
    """
    run = ctx.context
    if category not in osm.INTEREST_TAGS:
        return f"Unknown category {category!r}. Use one of: {', '.join(osm.INTEREST_TAGS)}."
    try:
        dest = await _destination(run)
        if dest is None:
            return f"Could not find {run.request.destination} in OpenStreetMap."
        elements = await osm.find_interest(category, dest, cuisine, run.lookups)
    except osm.OverpassError as e:
        try:  # Nominatim can still list places of this kind nearby, with their hours
            elements = await osm.find_nearby(category, dest, cuisine)
        except Exception:  # noqa: BLE001 - Nominatim busy too
            elements = []
        if not elements:  # a smaller search than Overpass's: "none here" would overstate it
            run.lookups.missed = True
            return f"{e}. The backup search found no {category.replace('_', ' ')} places. Don't retry; call finish."
    for el in elements:
        run.lookups.interests.setdefault(f"{el['type']}/{el['id']}", interest)
    if not elements:
        _findings(run).facts.append(
            Fact(id="", text=f"OpenStreetMap lists no named {category.replace('_', ' ')} places near the center of {dest.name} for \"{interest}\".", source=osm.SOURCE)
        )
    return json.dumps({"interest": interest, "found": [_add(run, el, dest) for el in elements]})


@function_tool
async def find_saved_places(ctx: RunContextWrapper) -> str:
    """Find the places named in the traveler's saved TikTok and Instagram posts about the destination, look them up in OpenStreetMap, and check them against the trip's holidays."""
    run = ctx.context
    saves = getattr(run, "saves", None) or []
    if not saves:
        return "The traveler has no saved posts."
    posts = saved_posts.matching(saves, run.request.destination)
    stats = {"saved_posts": len(saves), "with_caption": sum(1 for p in saves if p.caption), "mention_destination": len(posts)}
    if not posts:
        return json.dumps({**stats, "found": []})
    extracted = await place_extraction.extract(posts, run.request.destination, hooks=getattr(run, "hooks", None))
    stats["places_in_captions"] = len(extracted)
    extracted = _pick_saved(extracted, posts)
    stats["places_checked"] = len(extracted)
    if not extracted:
        return json.dumps({**stats, "found": []})
    by_id = {p.post_id: p for p in posts}
    try:
        dest = await _destination(run)
        if dest is None:
            raise osm.OverpassError(f"Could not find {run.request.destination} in OpenStreetMap")
        matches = await osm.find_named([p.name for p in extracted], dest, run.lookups)
    except osm.OverpassError as e:  # keep the places with their links, unchecked
        for place in extracted:
            _keep_unchecked(run, place.name, place.type, by_id[place.post_id])
        return json.dumps({**stats, "error": str(e), "kept_unchecked": [p.name for p in extracted]}) + " Don't retry; call finish."
    found, missing = [], []
    for place in extracted:
        post = by_id[place.post_id]
        where = f"a saved {PLATFORM_NAMES[post.platform]} post"
        element = matches.get(osm.clean_name(place.name))
        if element is None:
            missing.append(place.name)
            _findings(run).facts.append(
                Fact(id="", text=f"{place.name}, from {where}, was not found in OpenStreetMap near {dest.name}.", source=post.link)
            )
            continue
        found.append({**_add(run, element, dest, post), "from": where})
    stats["found_in_osm"] = len(found)
    return json.dumps({**stats, "found": found, "not_found": missing})


@function_tool
async def find_top_sights(ctx: RunContextWrapper) -> str:
    """Find a few well-known sights near the destination's center (museums, castles, temples and churches, attractions) as things to do, and check them against the trip's holidays. Only for a trip that names no places and no interests."""
    run = ctx.context
    try:
        dest = await _destination(run)
        if dest is None:
            return f"Could not find {run.request.destination} in OpenStreetMap."
        elements = await osm.find_top_sights(dest, run.lookups)
    except osm.OverpassError as e:
        try:  # Nominatim can still list them
            elements = await osm.find_top_sights_nearby(dest)
        except Exception:  # noqa: BLE001 - Nominatim busy too
            elements = []
        if not elements:
            run.lookups.missed = True
            return f"{e}. Don't retry; call finish."
    run.lookups.top_sights |= {f"{el['type']}/{el['id']}" for el in elements}
    return json.dumps({"found": [_add(run, el, dest) for el in elements]})


@function_tool
def finish(ctx: RunContextWrapper) -> str:
    """Hand in the places found. Call this alone, once, after every lookup has returned."""
    return "Handed in."


def _idea_text(place: Place, note: str | None, hours: str | None) -> str:
    """A place as a thing to do, when no holiday falls in the trip: what it is and its listed hours."""
    name = f"{place.name} ({place.type}), {note}" if note else f"{place.name} ({place.type}) in {place.city}"
    if hours:
        return f'{name}: its OpenStreetMap hours are "{hours}".'
    return f"{name}: OpenStreetMap lists no opening hours for it."


def _number_facts(run) -> PlacesFindings:
    """Numbered P1, P2, ...: a note when a map lookup failed with no backup, the not-found notes, then
    one fact per place (the Writer must use every P fact, so a place gets one fact over all its
    holidays, not one per holiday). With holidays in the trip, the fact says whether the place is
    open on them; without, it is a thing to do with its listed hours. A place from a saved post
    cites the post's link."""
    found = _findings(run)
    names = osm.holidays_by_date(run.holidays)
    facts = [f for f in found.facts if f.id == ""]
    if run.lookups.missed:
        facts.insert(0, Fact(id="", text="OpenStreetMap's map search could not be reached, so some places could not be looked up.",
                             source=osm.SOURCE))
    for place in found.places:
        link = place.tiktok_url or place.instagram_url
        if link:
            note = f"from a saved {PLATFORM_NAMES[place.source]} post"
        elif place.osm_id in run.lookups.top_sights:
            note = f"a well-known sight near the center of {place.city}"
        elif place.osm_id in run.lookups.interests:
            note = f'a match for "{run.lookups.interests[place.osm_id]}"'
        else:
            note = None
        rows = [c for c in found.closures if c.place == place.name]
        if rows:
            text = osm.place_text(rows, names, note)
        elif place.osm_id is None:  # a saved place the map could not look up
            text = f"{place.name}, {note}, could not be looked up: OpenStreetMap could not be reached."
        else:
            text = _idea_text(place, note, run.lookups.hours.get(place.osm_id))
        facts.append(Fact(id="", text=text, source=link or osm.SOURCE))
    found.facts = [f.model_copy(update={"id": f"P{i}"}) for i, f in enumerate(facts, 1)]
    return found


def stop_at_finish(ctx: RunContextWrapper, results: list[FunctionToolResult]) -> ToolsToFinalOutputResult:
    """Once finish is called, the findings the tools built on the run become the agent's final output.
    This runs after every tool call of the turn has returned, so a lookup called alongside finish
    still counts. (The SDK turns a tool's return value into text, so finish can't return them itself.)"""
    if any(r.tool.name == "finish" for r in results):
        return ToolsToFinalOutputResult(is_final_output=True, final_output=_number_facts(ctx.context))
    return ToolsToFinalOutputResult(is_final_output=False)


places_agent = Agent(
    name="Places",
    instructions="""\
You look up the traveler's places in OpenStreetMap. The tools check each place against the trip's
public holidays and write the findings; you choose what to look up.

1. Call find_saved_places once: it finds places from the traveler's saved TikTok and Instagram posts.
2. If the trip names places, call find_places once with all of them. Give each name as it would be
   signposted: "the Louvre" -> "Louvre", "that famous fox shrine" -> "Fushimi Inari Taisha".
3. For each interest the trip names, call find_by_interest once, with the closest category (and a
   cuisine for food, e.g. "ramen"). Skip interests no category fits, like "nightlife" or "history".
4. If the trip names no places and no interests, call find_top_sights once.
Make all of these calls in the same turn.
5. When every lookup has returned, call finish, alone.""",
    model=SUBAGENT_MODEL,
    # "required": the model can only end by calling finish, which hands in the code-built findings.
    model_settings=SETTINGS.resolve(ModelSettings(tool_choice="required")),
    reset_tool_choice=False,
    tool_use_behavior=stop_at_finish,
    # No output_type: Gemini rejects forced tool calls (tool_choice="required") together with a JSON
    # response format. The findings come from code through finish, so the model never writes them.
    tools=[find_saved_places, find_places, find_by_interest, find_top_sights, finish],
)
