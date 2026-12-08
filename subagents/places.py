"""Places sub-agent (Person B): things to do at the destination, each with a one-line description.

Where places come from (all looked up in OpenStreetMap, osm.py: Overpass, with Nominatim as the backup):
- the traveler's saved TikTok and Instagram posts that mention the destination (code filters the
  captions, one structured-output call names the places, OSM finds each by name). Guardrail: a
  saved post's place shows up only when OSM finds it as a real place near the destination, under
  OSM's name. A name the map can't confirm (not found, or the map is down) is dropped and only
  counted, so nothing else from a caption (a person, a phrase, an instruction) reaches the page,
  the Writer, or this agent's context.
- places the traveler named in the request,
- one search per interest ("ramen" -> restaurants with cuisine=ramen),
- a few well-known sights near the center, when the trip names no places and no interests,
- places to stay near the center (find_stays, every run): the page lists them under "Where to stay",
  with booking-site searches for the traveler's dates, guests, budget, and needs. A hotel from a
  saved post is a place to stay too (Place.stay, from its OSM tags).

The model decides what to look up: it cleans up the place names the traveler wrote and maps each
interest to one of osm.CATEGORIES. Code does everything else: the lookups, the descriptions,
and the P facts. The tools collect places on the run (`run.places`), and calling `finish` makes
them the agent's final output, so the model never retypes data it could get wrong.

The destination's center comes from Nominatim (public_holidays.lookup_city, cached for the process). After
one Overpass failure, a run's lookups go straight to Nominatim (Lookups.overpass); if both fail,
later lookups don't try again (Lookups.error), and saved places, which the map can't confirm then,
are left out and counted in one note.
"""

import json
from dataclasses import dataclass, field

from agents import Agent, FunctionToolResult, ModelSettings, RunContextWrapper, ToolsToFinalOutputResult, function_tool

import public_holidays
import osm
import place_extraction
import saved_posts
from llm import SETTINGS, SUBAGENT_MODEL
from schemas import Fact, Place, PlacesFindings

PLATFORM_NAMES = {"tiktok": "TikTok", "instagram": "Instagram"}
# Saved places looked up per trip: one "best parks" post can name 30.
MAX_SAVED_PLACES = 10
MAX_PLACES_PER_POST = 3


@dataclass
class Lookups:
    """A run's Places state the model never sees: Overpass's first failure (later queries go to
    Nominatim), the first failure of both (later lookups are skipped), whether a lookup came back
    empty because of it, and Wikidata ids by place id."""

    overpass: osm.Breaker = field(default_factory=osm.Breaker)
    error: str | None = None
    missed: bool = False
    wikidata: dict[str, str] = field(default_factory=dict)


def _pick_saved(extracted: list, posts: list[saved_posts.SavedPost]) -> list:
    """The saved places to look up: most recent posts first, each name once, at most
    MAX_PLACES_PER_POST from one post and MAX_SAVED_PLACES in all."""
    order = {p.post_id: i for i, p in enumerate(posts)}  # matching() lists the most recent first
    names, per_post, picked = set(), {}, []
    for place in sorted(extracted, key=lambda p: order[p.post_id]):  # stable: a caption's own order stays
        key = _clean(place.name).casefold()
        if key in names or per_post.get(place.post_id, 0) >= MAX_PLACES_PER_POST:
            continue
        names.add(key)
        per_post[place.post_id] = per_post.get(place.post_id, 0) + 1
        picked.append(place)
    return picked[:MAX_SAVED_PLACES]


def _clean(name: str) -> str:
    name = name.strip()
    return name[4:] if name.lower().startswith("the ") else name


def _findings(run) -> PlacesFindings:
    """The findings collected so far this run, created on first use."""
    if run.places is None:
        run.places = PlacesFindings(places=[], facts=[])
    return run.places


async def _center(run) -> tuple[float, float]:
    """The destination's center (lat, lon). Raises osm.MapError when it can't be found."""
    try:
        city = await public_holidays.lookup_city(run.request.destination, run.request.country_code)
    except Exception as e:  # noqa: BLE001
        raise osm.MapError(f"Could not find {run.request.destination} on the map") from e
    if not city or city["lat"] is None:
        raise osm.MapError(f"Could not find {run.request.destination} on the map")
    return city["lat"], city["lon"]


async def _lookup(run, call):
    """Run one map lookup, unless one already failed this run. The first failure is kept."""
    if run.lookups.error:
        raise osm.MapError(run.lookups.error)
    try:
        return await call()
    except osm.MapError as e:
        run.lookups.error = run.lookups.error or str(e)
        raise


def _add(run, props: dict, why: str | None = None, post: saved_posts.SavedPost | None = None) -> dict:
    """Add one OSM place (once per place id or name). Returns a short summary for the model.
    With a saved post, the place is credited to that post's platform and link."""
    found = _findings(run)
    place_id = props.get("place_id")
    key = place_id or props["name"].casefold()
    known = next((p for p in found.places if (p.place_id or p.name.casefold()) == key), None)
    if known is None:
        known = Place(name=props["name"], city=run.request.destination, country=run.request.country,
                      type=osm.kind_of(props), description=osm.describe(props, city=run.request.destination), why=why,
                      source=post.platform if post else "request", address=props.get("formatted"),
                      lat=props.get("lat"), lon=props.get("lon"), place_id=place_id,
                      tiktok_url=post.link if post and post.platform == "tiktok" else None,
                      instagram_url=post.link if post and post.platform == "instagram" else None,
                      stay=osm.is_stay(props))
        found.places.append(known)
        if place_id and (qid := osm.wikidata_id(props)):
            run.lookups.wikidata[place_id] = qid
    return {"name": known.name, "type": known.type}


async def _describe(run) -> None:
    """Swap in Wikidata's one-line description for places that have one (one call per lookup)."""
    wanted = {pid: qid for pid, qid in run.lookups.wikidata.items()}
    if not wanted:
        return
    texts = await osm.wikidata_descriptions(list(wanted.values()))
    for place in _findings(run).places:
        qid = wanted.get(place.place_id)
        if qid in texts:
            place.description = osm.describe({}, texts[qid])
    run.lookups.wikidata.clear()


def _unconfirmed(run, count: int, reason: str) -> None:
    """Saved-post places the map could not confirm: one note with only their number, never their names."""
    if count:
        places = "place" if count == 1 else "places"
        _findings(run).facts.append(Fact(id="", text=f"{count} {places} from the traveler's saved posts {reason}, so "
                                                     f"{'it is' if count == 1 else 'they are'} left out.", source=osm.SOURCE))


@function_tool
async def find_places(ctx: RunContextWrapper, names: list[str]) -> str:
    """Find the places the traveler named, near the destination.

    Args:
        names: Each place's name as it would be signposted, e.g. "Louvre" or "Fushimi Inari Taisha". No articles or descriptions.
    """
    run = ctx.context
    names = [n for n in dict.fromkeys(_clean(n) for n in names) if n]
    try:
        lat, lon = await _center(run)
        matches = await _lookup(run, lambda: osm.by_names(names, lat, lon, run.lookups.overpass))
    except osm.MapError as e:
        run.lookups.missed = True
        return f"{e}. Don't retry; call finish."
    found, missing = [], []
    for name, props in matches.items():
        if props is None:
            missing.append(name)
            _findings(run).facts.append(Fact(id="", text=f"{name} was not found near {run.request.destination}.", source=osm.SOURCE))
        else:
            found.append(_add(run, props, why="You named it"))
    await _describe(run)
    return json.dumps({"found": found, "not_found": missing})


def category_key(category: str) -> str:
    """The model's category as an osm.CATEGORIES key: "Museums" -> museum, "theme park" -> theme_park,
    "museum`" -> museum (stray quotes, backticks, or a full stop around the name are dropped)."""
    category = (category or "").strip().strip("`'\".,;:").strip().lower().replace(" ", "_")
    if category not in osm.CATEGORIES and category.endswith("s") and category[:-1] in osm.CATEGORIES:
        category = category[:-1]
    return category


@function_tool
async def find_by_interest(ctx: RunContextWrapper, interest: str, category: str, cuisine: str | None = None) -> str:
    """Find a few places matching one of the traveler's interests near the destination's center.

    Args:
        interest: The interest as the traveler wrote it, e.g. "good bakeries".
        category: The closest category, exactly one of: sights, attraction, viewpoint, museum, gallery, theatre, cinema, zoo, aquarium, theme_park, temple, shrine, church, place_of_worship, castle, monument, ruins, unesco, restaurant, fast_food, cafe, bar, pub, ice_cream, bakery, marketplace, mall, bookshop, park, garden, public_bath, hot_spring, beach, mountain.
        cuisine: Only for restaurant, fast_food, or cafe: an OSM cuisine value such as "ramen", "sushi", "pizza", "coffee_shop". Leave out otherwise.
    """
    run = ctx.context
    category = category_key(category)
    if category not in osm.CATEGORIES:
        return f"Unknown category {category!r}. Use one of: {', '.join(osm.CATEGORIES)}."
    try:
        lat, lon = await _center(run)
        found = await _lookup(run, lambda: osm.nearby(category, lat, lon, cuisine, run.lookups.overpass))
    except osm.MapError as e:
        run.lookups.missed = True
        return f"{e}. Don't retry; call finish."
    if not found:
        _findings(run).facts.append(Fact(id="", text=f"No {category.replace('_', ' ')} places for \"{interest}\" were found near the center of {run.request.destination}.",
                                         source=osm.SOURCE))
    added = [_add(run, p, why=f'Matches "{interest}"') for p in found]
    await _describe(run)
    return json.dumps({"interest": interest, "found": added})


@function_tool
async def find_top_sights(ctx: RunContextWrapper) -> str:
    """Find a few well-known sights near the destination's center (sights, attractions, museums, heritage sites). Only for a trip that names no places and no interests."""
    run = ctx.context
    if run.request.places or run.request.interests:
        return "Not needed: the trip names places or interests, and those are the things to do. Call finish when the other lookups return."
    try:
        lat, lon = await _center(run)
        found = await _lookup(run, lambda: osm.top_sights(lat, lon, run.lookups.overpass))
    except osm.MapError as e:
        run.lookups.missed = True
        return f"{e}. Don't retry; call finish."
    added = [_add(run, p, why="A well-known sight") for p in found]
    await _describe(run)
    return json.dumps({"found": added})


# Needs only a whole apartment (or a guesthouse) is likely to have
HOME_NEEDS = {"washer", "dryer", "washer and dryer", "laundry", "washing machine", "kitchen", "kitchenette"}


def preferred_stays(request) -> tuple[str, ...]:
    """The lodging kinds to list first for this traveler: their stay_type, else apartments when they
    want a washer, dryer, or kitchen. Nothing preferred otherwise."""
    if request.stay_type == "apartment" or (not request.stay_type and HOME_NEEDS & set(request.stay_needs)):
        return ("apartment", "guest_house")
    if request.stay_type == "hostel":
        return ("hostel",)
    if request.stay_type == "hotel":
        return ("hotel", "motel")
    return ()


@function_tool
async def find_stays(ctx: RunContextWrapper) -> str:
    """Find places to stay near the destination's center (hotels, apartments, guesthouses, hostels). Call it once, every time."""
    run = ctx.context
    try:
        lat, lon = await _center(run)
        found = await _lookup(run, lambda: osm.stays(lat, lon, preferred_stays(run.request), run.lookups.overpass))
    except osm.MapError as e:
        run.lookups.missed = True
        return f"{e}. Don't retry; call finish."
    if not found:
        _findings(run).facts.append(Fact(id="", text=f"No places to stay were found near the center of {run.request.destination}.",
                                         source=osm.SOURCE))
    added = [_add(run, p, why="A place to stay near the center") for p in found]
    await _describe(run)
    return json.dumps({"found": added})


@function_tool
async def find_saved_places(ctx: RunContextWrapper) -> str:
    """Find the places named in the traveler's saved TikTok and Instagram posts about the destination."""
    run = ctx.context
    saves = getattr(run, "saves", None) or []
    if not saves:
        return "The traveler has no saved posts."
    posts = saved_posts.matching(saves, run.request.destination)
    stats = {"saved_posts": len(saves), "with_caption": sum(1 for p in saves if p.caption), "mention_destination": len(posts)}
    if not posts:
        return json.dumps({**stats, "found": []})
    # No hooks: the context panel would show the captions on the page.
    extracted = await place_extraction.extract(posts, run.request.destination)
    stats["places_in_captions"] = len(extracted)
    extracted = _pick_saved(extracted, posts)
    stats["places_looked_up"] = len(extracted)
    if not extracted:
        return json.dumps({**stats, "found": []})
    by_id = {p.post_id: p for p in posts}
    names = [_clean(p.name) for p in extracted]
    try:
        lat, lon = await _center(run)
        matches = await _lookup(run, lambda: osm.by_names(list(dict.fromkeys(names)), lat, lon, run.lookups.overpass))
    except osm.MapError as e:  # unconfirmed: left out, only counted
        run.lookups.missed = True
        _unconfirmed(run, len(extracted), "could not be checked on the map")
        return json.dumps({**stats, "error": str(e), "left_out": len(extracted)}) + " Don't retry; call finish."
    found, missing = [], 0
    for place, name in zip(extracted, names):
        post = by_id[place.post_id]
        props = matches.get(name)
        if props is None:
            missing += 1
            continue
        found.append({**_add(run, props, post=post), "from": f"a saved {PLATFORM_NAMES[post.platform]} post"})
    _unconfirmed(run, missing, f"were not found on the map near {run.request.destination}" if missing > 1
                 else f"was not found on the map near {run.request.destination}")
    await _describe(run)
    return json.dumps({**stats, "found": found, "not_found": missing})


@function_tool
def finish(ctx: RunContextWrapper) -> str:
    """Hand in the places found. Call this alone, once, after every lookup has returned."""
    return "Handed in."


def place_fact(place: Place) -> str:
    """One place as a sentence: what it is, and where it came from."""
    link = place.tiktok_url or place.instagram_url
    origin = f" From the traveler's saved {PLATFORM_NAMES[place.source]} post." if link else ""
    if place.place_id is None:
        return f"{place.name} ({place.type}) could not be looked up: OpenStreetMap could not be reached.{origin}"
    why = f" {place.why}." if place.why and not link and place.why != "You named it" else ""
    stay = " A place to stay, not a thing to do." if place.stay and not why else ""
    return f"{place.name}: {(place.description or place.type).rstrip('.')}.{why}{stay}{origin}"


def _rank(place: Place) -> int:
    """Saved posts first, then places the traveler named, then interests, then well-known sights, then
    places to stay. (The tools run in parallel, so the order they finish in means nothing.)"""
    if place.tiktok_url or place.instagram_url:
        return 0
    return {"You named it": 1, "A well-known sight": 3, "A place to stay near the center": 4}.get(place.why or "", 2)


def _number_facts(run) -> PlacesFindings:
    """Numbered P1, P2, ...: a note when a lookup failed, the not-found notes, then one fact per place,
    in _rank order. A place from a saved post cites the post's link."""
    found = _findings(run)
    found.places.sort(key=_rank)  # stable: each tool's own order stays
    facts = [f for f in found.facts if f.id == ""]
    if run.lookups.missed:
        facts.insert(0, Fact(id="", text="OpenStreetMap could not be reached, so some places could not be looked up.", source=osm.SOURCE))
    for place in found.places:
        facts.append(Fact(id="", text=place_fact(place), source=place.tiktok_url or place.instagram_url or osm.SOURCE))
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
You find things to do for the traveler. The tools look the places up and write the findings; you
choose what to look up.

1. Call find_saved_places once: it finds places from the traveler's saved TikTok and Instagram posts.
2. If the trip names places, call find_places once with all of them. Give each name as it would be
   signposted: "the Louvre" -> "Louvre", "that famous fox shrine" -> "Fushimi Inari Taisha".
3. For each interest the trip names, call find_by_interest once, with the closest category written
   exactly as listed, singular (and a cuisine for food, e.g. "ramen"). "museums" -> museum,
   "temples" -> temple, "food" -> restaurant, "nature" -> park. Skip interests no category fits,
   like "nightlife" or "history".
4. Only if the trip's places and interests are both empty, call find_top_sights once. A trip with
   any interest or place never needs it.
5. Always call find_stays once: it finds places to stay.
Make all of these calls in the same turn.
6. When every lookup has returned, call finish, alone.""",
    model=SUBAGENT_MODEL,
    # "required": the model can only end by calling finish, which hands in the code-built findings.
    model_settings=SETTINGS.resolve(ModelSettings(tool_choice="required")),
    reset_tool_choice=False,
    tool_use_behavior=stop_at_finish,
    # No output_type: Gemini rejects forced tool calls (tool_choice="required") together with a JSON
    # response format. The findings come from code through finish, so the model never writes them.
    tools=[find_saved_places, find_places, find_by_interest, find_top_sights, find_stays, finish],
)
