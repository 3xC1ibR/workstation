"""Validate catalog and history using local fixtures without a TV or credentials."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cast_history
from roku_playback import launch_path
from streaming_catalog import CatalogError, destination, lookup, next_episode


def offer(link="https://www.netflix.com/watch/12345", kind="subscription", service="netflix"):
    return {"type": kind, "link": link, "service": {"id": service, "name": service}}


class CatalogTests(unittest.TestCase):
    def test_exact_episode_launch(self):
        self.assertEqual(launch_path("netflix", "12345", "episode"),
                         "/launch/12?contentId=12345&mediaType=episode")
        uuid = "00000000-0000-0000-0000-000000000001"
        target = destination(offer("https://play.hbomax.com/video/watch/" + uuid, service="hbo"), True)
        self.assertEqual(target, {"content_id": uuid, "app": "max", "media_type": "episode"})

    def test_rejects_purchases_foreign_hosts_and_series_ids(self):
        for kind in ("rent", "buy", "addon", "free"):
            self.assertIsNone(destination(offer(kind=kind), False))
        for link in ("https://www.netflix.com/title/123", "https://example.com/watch/123",
                     "http://www.netflix.com/watch/123", "https://www.netflix.com/watch/123/other"):
            self.assertIsNone(destination(offer(link), True))

    @patch("streaming_catalog.request")
    def test_episode_number_cross_check_and_expiration(self, request):
        item = {"title": "Pilot", "streamingOptions": {"us": [offer(), dict(offer(), expiresOn=1)]}}
        series = {"title": "Series", "tmdbId": "tv/10", "seasons": [{"episodes": [item]}]}
        request.side_effect = [series, {"episodes": [{"episode_number": 1, "name": "Another episode"}]},
                               series, {"episodes": [{"episode_number": 1, "name": "Pilot"}]}]
        with self.assertRaises(CatalogError):
            lookup("tv/10", season=1, episode=1)
        result = lookup("tv/10", season=1, episode=1)
        self.assertEqual(len(result["targets"]), 1)
        self.assertEqual(result["targets"][0]["content_id"], "12345")

    @patch("streaming_catalog.request")
    def test_substitute_episode_names_require_independent_anchors(self, request):
        entries = [{"episode_number": i, "name": name, "air_date": "1999-01-01"}
                   for i, name in enumerate(["Series", "Second", "Third"], 1)]
        request.return_value = {"episodes": entries}
        from streaming_catalog import episode_name
        item = {"title": "Series", "airYear": 1999}
        season = {"title": "Season 1", "episodes": [item, item, {"title": "Third"}]}
        show = {"title": "Series", "tmdbId": "tv/5", "seasons": [season]}
        self.assertEqual(episode_name(show, 1, 2, item), "Second")
        season["episodes"][-1]["title"] = "Different title"
        with self.assertRaises(CatalogError):
            episode_name(show, 1, 2, item)

    @patch("streaming_catalog.request")
    def test_next_follows_confirmed_starts_and_crosses_seasons(self, request):
        request.return_value = {"seasons": [{"season_number": 1, "episode_count": 2}, {"season_number": 2}]}
        item = dict(tmdb="tv/1", season=1, episode=1, outcome="playing")
        self.assertEqual(next_episode("tv/1", [item]), (1, 2))
        self.assertEqual(next_episode("tv/1", [dict(item, episode=2)]), (2, 1))
        with self.assertRaises(CatalogError):
            next_episode("tv/1", [dict(item, outcome="unverified")])

    @patch("streaming_catalog.request")
    def test_history_is_shared_across_services_and_omits_urls(self, request):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cast_history.record(root, app="max", title="Example", tmdb="movie/5")
            cast_history.record(root, app="airplay", title="https://example.org/media")
            history = cast_history.recent(root)
            self.assertNotIn("title", history[0])
            self.assertEqual(len(cast_history.recent(root, 1)), 1)
            request.return_value = {"tmdbId": "movie/5", "title": "Example",
                                    "streamingOptions": {"us": [offer()]}}
            self.assertEqual(lookup("movie/5", history=history)["last_cast"], history[1]["timestamp"])
            with self.assertRaises(CatalogError):
                lookup("movie/6")
