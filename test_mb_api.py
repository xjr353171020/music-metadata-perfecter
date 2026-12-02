import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from mb_api import (
    parse_artist_credit,
    search_mb,
    select_recording_artist_credit,
    select_release_track_title,
)
from search_cancellation import SearchCancelled


class MusicBrainzNormalizationTests(unittest.TestCase):
    def test_artist_credit_uses_application_separator_for_all_joinphrases(self):
        self.assertEqual(
            parse_artist_credit([
                {"name": "HyuN", "joinphrase": " feat. "},
                {"name": "YURI", "joinphrase": ""},
            ]),
            "HyuN\\\\YURI",
        )
        self.assertEqual(
            parse_artist_credit([
                {"name": "HΔG", "joinphrase": " Remixed by "},
                {"name": "Mili", "joinphrase": ""},
            ]),
            "HΔG\\\\Mili",
        )
        self.assertEqual(
            parse_artist_credit([
                {"name": "Artist A", "joinphrase": ""},
                {"name": "Artist B", "joinphrase": ""},
            ]),
            "Artist A\\\\Artist B",
        )

    def test_release_track_title_precedes_shared_recording_title(self):
        self.assertEqual(
            select_release_track_title("Lady Lady Lady", "Lady, Lady, Lady"),
            "Lady Lady Lady",
        )
        self.assertEqual(select_release_track_title("", "Recording"), "Recording")


    def test_recording_artist_credit_precedes_release_track_credit(self):
        track = {
            "artist-credit": [{"name": "Johann Sebastian Bach"}],
            "recording": {"artist-credit": [{"name": "鷺巣詩郎"}]},
        }

        self.assertEqual(
            parse_artist_credit(select_recording_artist_credit(track)),
            "鷺巣詩郎",
        )

    def test_release_track_credit_falls_back_when_recording_credit_is_missing(self):
        track = {"artist-credit": [{"name": "Release Artist"}], "recording": {}}

        self.assertEqual(
            parse_artist_credit(select_recording_artist_credit(track)),
            "Release Artist",
        )

class MusicBrainzDirectLookupTests(unittest.TestCase):
    MBID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"

    def test_bare_recording_mbid_retries_only_after_release_404(self):
        mbid = self.MBID
        release_id = "7bef2c32-bd2b-420c-b97f-c7e1c20a55e9"
        recording = Mock(status_code=200, **{"json.return_value": {
            "title": "Exact recording", "releases": [{"id": release_id}],
        }})
        with (
            patch("mb_api.cancellable_wait"),
            patch("mb_api.requests.get", side_effect=[Mock(status_code=404), recording]) as lookup,
        ):
            success, data, _, message = search_mb("", "", "", "", "", mbid.upper(), no_cache=True)

        self.assertEqual([urlsplit(call.args[0]).path for call in lookup.call_args_list], [
            f"/ws/2/release/{mbid}", f"/ws/2/recording/{mbid}",
        ])
        self.assertTrue(success, message)
        self.assertTrue(data["is_direct_mbid"])
        self.assertEqual(data["title"], "Exact recording")
        self.assertEqual(data["release_id"], release_id)

    def test_release_lookup_does_not_guess_entity_on_other_errors_or_typed_url(self):
        mbid = self.MBID
        for value, status in ((mbid, 500), (f"https://musicbrainz.org/release/{mbid}", 404)):
            with (
                self.subTest(value=value, status=status),
                patch("mb_api.cancellable_wait"),
                patch("mb_api.requests.get", return_value=Mock(status_code=status)) as lookup,
            ):
                success, _, _, message = search_mb("", "", "", "", "", value, no_cache=True)

                lookup.assert_called_once()
                self.assertEqual(urlsplit(lookup.call_args.args[0]).path, f"/ws/2/release/{mbid}")
                self.assertFalse(success)
                self.assertIn(str(status), message)

    def test_direct_release_retries_same_mbid_after_503(self):
        mbid = self.MBID
        release = Mock(status_code=200, **{"json.return_value": {
            "title": "Exact album",
            "media": [{"tracks": [{"title": "Exact track", "number": "1"}]}],
        }})
        with (
            patch("mb_api._release_tracklist_cache", {}),
            patch("mb_api.cancellable_wait"),
            patch("mb_api.requests.get", side_effect=[Mock(status_code=503), release]) as lookup,
        ):
            success, data, _, message = search_mb("", "", "", "1", "", mbid, no_cache=True)

        self.assertTrue(success, message)
        self.assertEqual(data["title"], "Exact track")
        self.assertEqual(data["release_id"], mbid)
        self.assertEqual([urlsplit(call.args[0]).path for call in lookup.call_args_list], [
            f"/ws/2/release/{mbid}", f"/ws/2/release/{mbid}",
        ])

    def test_cancel_during_direct_lookup_backoff_prevents_retry(self):
        with (
            patch("mb_api.cancellable_wait", side_effect=[None, SearchCancelled()]),
            patch("mb_api.requests.get", return_value=Mock(status_code=503)) as lookup,
        ):
            with self.assertRaises(SearchCancelled):
                search_mb("", "", "", "1", "", self.MBID, no_cache=True)

        lookup.assert_called_once()


    def test_release_track_uses_embedded_recording_artist_when_detail_is_unavailable(self):
        release_id = self.MBID
        release = Mock(status_code=200, **{"json.return_value": {
            "title": "Evangelion soundtrack",
            "artist-credit": [{"name": "鷺巣詩郎"}],
            "media": [{
                "position": 3,
                "tracks": [{
                    "title": "CHILDHOOD MEMORIES, SHUT AWAY",
                    "number": "5",
                    "recording": {
                        "id": "recording-id",
                        "artist-credit": [{"name": "鷺巣詩郎"}],
                    },
                    "artist-credit": [{"name": "Johann Sebastian Bach"}],
                }],
            }],
        }})
        recording_detail_unavailable = Mock(status_code=503)
        with (
            patch("mb_api._release_tracklist_cache", {}),
            patch("mb_api._recording_detail_cache", {}),
            patch("mb_api.cancellable_wait"),
            patch("mb_api.get_artist_identities", return_value=[]),
            patch(
                "mb_api.requests.get",
                side_effect=[release, recording_detail_unavailable],
            ),
        ):
            success, data, _, message = search_mb(
                "CHILDHOOD MEMORIES, SHUT AWAY",
                "Johann Sebastian Bach",
                "Evangelion soundtrack",
                "5",
                "3",
                release_id,
                no_cache=True,
            )

        self.assertTrue(success, message)
        self.assertEqual(data["artist"], "鷺巣詩郎")


if __name__ == "__main__":
    unittest.main()
