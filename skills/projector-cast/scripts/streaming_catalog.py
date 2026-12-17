"""Resolve a specific film or episode against live US subscription offers."""

import json
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from roku_playback import APPLICATIONS

SECRETS = Path("/opt/projects/secrets")


class CatalogError(Exception):
    pass


def request(service, path, **parameters):
    try:
        if service == "tmdb":
            base = "https://api.themoviedb.org/3/"
            headers = {"Authorization": "Bearer " + (SECRETS / "themoviedb_api_read_access_token").read_text().strip()}
        else:
            base = "https://api.movieofthenight.com/v4/shows/"
            headers = {"X-API-Key": (SECRETS / "movieofthenight_api_key").read_text().strip()}
        with urlopen(Request(base + path + "?" + urlencode(parameters), headers=headers), timeout=10) as response:
            return json.load(response)
    except HTTPError as error:
        raise CatalogError(f"{service} returned HTTP {error.code}.") from None
    except (OSError, ValueError):
        raise CatalogError(f"Could not read {service} data or credentials.") from None


def identity(title, year, series):
    kind = "tv" if series else "movie"
    if re.fullmatch(r"(movie|tv)/[1-9][0-9]*", title):
        if not title.startswith(kind + "/"):
            raise CatalogError("Check the title type and episode selection.")
        return title
    parameters = {"query": title}
    if year:
        parameters["first_air_date_year" if series else "year"] = year
    results = request("tmdb", f"search/{kind}", **parameters)["results"]
    names = ("name", "original_name") if series else ("title", "original_title")
    date = "first_air_date" if series else "release_date"
    matches = [row for row in results if any(row.get(key, "").casefold() == title.casefold() for key in names)
               and (not year or row.get(date, "").startswith(f"{year}-"))]
    if len(matches) != 1:
        raise CatalogError("No unique exact title. Specify the release year or TMDB movie/ID or tv/ID.")
    return f"{kind}/{matches[0]['id']}"


def destination(offer, episode):
    service = offer["service"]["id"]
    if offer["type"] != "subscription" or service not in {"netflix", "hbo"}:
        return None
    app = "max" if service == "hbo" else service
    link = urlsplit(offer.get("link") or "")
    if link.scheme != "https":
        return None
    if app == "netflix" and link.netloc == "www.netflix.com":
        prefix = r"/watch/" if episode else r"/(?:title|watch)/"
    elif app == "max" and link.netloc in {"play.hbomax.com", "play.max.com", "www.hbomax.com"}:
        prefix = "/(?:video/watch|episode)/" if episode else "/movie/"
    else:
        return None
    match = re.fullmatch(prefix + "(" + APPLICATIONS[app][1] + ")/?", link.path)
    if match:
        return {"app": app, "content_id": match[1], "media_type": "episode" if episode else "movie"}


def next_episode(key, history):
    last = next((row for row in history if row.get("tmdb") == key and row.get("episode")
                 and row.get("outcome") == "playing"), None)
    if not last:
        raise CatalogError("No previous episode start in cast history. Specify the season and episode.")
    season, episode = last["season"], last["episode"]
    seasons = request("tmdb", key)["seasons"]
    count = next((s["episode_count"] for s in seasons if s["season_number"] == season), None)
    if count and episode < count:
        return season, episode + 1
    if count == episode and any(s["season_number"] == season + 1 for s in seasons):
        return season + 1, 1
    raise CatalogError("No next episode found.")


def episode_name(show, season, episode, item):
    # Validate the array position against TMDB. Some providers substitute the
    # show name for the episode title or censor words with an ellipsis.
    reference = request("tmdb", f"{show['tmdbId']}/season/{season}")
    entries = reference["episodes"]
    if not 1 <= episode <= len(entries) or entries[episode-1]["episode_number"] != episode:
        raise CatalogError("Episode number not found.")
    expected = entries[episode-1]["name"]
    supplied = item.get("title") or ""
    if supplied and supplied.casefold() == expected.casefold():
        return expected
    season_data = show["seasons"][season-1]
    # Only accept incomplete labels in an otherwise aligned full season.
    placeholder = supplied == show["title"] or not supplied
    censored = supplied.count("...") == 1 and re.fullmatch(
        r".+?".join(re.escape(part) for part in supplied.casefold().split("...")),
        expected.casefold().replace("-", " "))
    if ((placeholder or censored) and season_data.get("title") == f"Season {season}"
            and len(entries) == len(season_data["episodes"])
            and str(item.get("airYear")) == (entries[episode-1].get("air_date") or "")[:4]):
        matches = [index for index, (source, row) in enumerate(zip(season_data["episodes"], entries), 1)
                   if source.get("title") and (source["title"] != show["title"] or index == 1)
                   and source["title"].casefold() == row["name"].casefold()]
        if any(i < episode for i in matches) and any(i > episode for i in matches):
            return expected
    raise CatalogError("Episode titles disagree. Check the episode before launching.")


def lookup(title, year=None, season=None, episode=None, series=False, advance=False, history=()):
    if bool(season) != bool(episode):
        raise CatalogError("Provide both season and episode.")
    if advance and episode:
        raise CatalogError("Choose next or an explicit episode.")
    key = identity(title, year, series or bool(episode) or advance)
    if advance:
        season, episode = next_episode(key, history)
    parameters = {"country": "us"}
    if episode:
        parameters["series_granularity"] = "episode"
    show = request("availability", key, **parameters)
    if show.get("tmdbId") != key:
        raise CatalogError("Catalog identifiers disagree.")
    name = show["title"]
    item = show
    if episode:
        try:
            item = show["seasons"][season-1]["episodes"][episode-1]
        except (KeyError, IndexError):
            raise CatalogError("Episode is missing from the catalog.") from None
        name += f" S{season:02d}E{episode:02d} — {episode_name(show, season, episode, item)}"
    elif show.get("releaseYear"):
        name += f" ({show['releaseYear']})"
    offers = [offer for offer in item.get("streamingOptions", {}).get("us", [])
              if not offer.get("expiresOn") or offer["expiresOn"] > time.time()]
    subscriptions = sorted({o["service"]["name"] for o in offers if o["type"] == "subscription"})
    targets = [] if key.startswith("tv/") and not episode else [
        target for offer in offers if (target := destination(offer, episode))]
    previous = next((entry["timestamp"] for entry in history if entry["outcome"] == "playing" and (
        (entry.get("tmdb") == key and entry.get("season") == season and entry.get("episode") == episode)
        or any(entry.get("app") == t["app"] and entry.get("content_id") == t["content_id"] for t in targets)
    )), None)
    return dict(title=name, tmdb=key, minutes=item.get("runtime"), region="US",
                season=season, episode=episode, last_cast=previous,
                subscriptions=subscriptions, targets=targets)
