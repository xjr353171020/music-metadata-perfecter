# -*- coding: utf-8 -*-
import json
import unittest
from unittest.mock import Mock, patch

import requests

from apple_music_api import _resolve_artist_localization, search_apple_music
from mb_api import get_artist_identities


class AppleMusicSearchTests(unittest.TestCase):
    def test_cn_search_relocalizes_hk_track_without_us_tracklist_sweep(self):
        collection_id = 1763742878
        us_collection = {
            "wrapperType": "collection", "collectionId": collection_id,
            "collectionName": "八方来财", "artistName": "SKAI ISYOURGOD",
        }
        cn_collection = {
            "wrapperType": "collection", "collectionId": collection_id,
            "collectionName": "八方来财", "artistName": "揽佬SKAI ISYOURGOD",
            "releaseDate": "2024-08-20T07:00:00Z",
        }
        hk_collection = {
            **cn_collection,
            "collectionName": "八方來財", "artistName": "攬佬SKAI ISYOURGOD",
        }
        hk_song = {
            "wrapperType": "track", "kind": "song",
            "collectionId": collection_id, "trackId": 1763742879,
            "trackName": "八方來財", "collectionName": "八方來財",
            "artistName": "攬佬SKAI ISYOURGOD", "trackNumber": 1,
            "discNumber": 1,
        }
        cn_song = {
            **hk_song,
            "trackName": "八方来财", "collectionName": "八方来财",
            "artistName": "揽佬SKAI ISYOURGOD",
        }

        def search_side_effect(query, country, *args, **kwargs):
            collection = cn_collection if country == "cn" else us_collection
            return {"resultCount": 1, "results": [collection]}

        def collection_lookup_side_effect(collection_id_arg, country, *args, **kwargs):
            self.assertEqual(collection_id_arg, collection_id)
            if country == "cn":
                return {"resultCount": 1, "results": [cn_collection]}
            if country == "hk":
                return {"resultCount": 2, "results": [hk_collection, hk_song]}
            self.fail("A decisive CN result must not trigger a US track-list lookup")

        def track_lookup_side_effect(track_id, country, *args, **kwargs):
            self.assertEqual((track_id, country), (1763742879, "cn"))
            return {"resultCount": 1, "results": [cn_song]}

        identities = [{"name": "攬佬SKAI ISYOURGOD", "country": "CN", "aliases": []}]
        with patch("apple_music_api._search_collections", side_effect=search_side_effect) as search, patch(
            "apple_music_api._lookup_collection", side_effect=collection_lookup_side_effect
        ) as collection_lookup, patch(
            "apple_music_api._lookup_track", side_effect=track_lookup_side_effect
        ) as track_lookup:
            success, data, _, _ = search_apple_music(
                "八方来财", "揽佬SKAI ISYOURGOD", "八方来财", "1", "",
                no_cache=True, artist_identities=identities,
            )

        self.assertTrue(success)
        self.assertEqual(data["title"], "八方来财")
        self.assertEqual(data["artist"], "揽佬SKAI ISYOURGOD")
        self.assertEqual(data["album"], "八方来财")
        self.assertEqual(data["apple_storefront"], "cn")
        self.assertEqual([call.args[1] for call in search.call_args_list], ["cn"])
        self.assertEqual([call.args[1] for call in collection_lookup.call_args_list], ["cn", "hk"])
        self.assertEqual(track_lookup.call_count, 1)

    def test_artist_localization_includes_matched_and_home_storefront(self):
        song = {"trackId": 892687724, "artistName": "劉德華"}
        collection = {"artistName": "劉德華", "_search_country": "hk"}
        identities = [{
            "name": "劉德華",
            "country": "HK",
            "aliases": [
                {"name": "Andy Lau", "locale": "en", "primary": True},
                {"name": "刘德华", "locale": "zh_Hans_CN", "primary": True},
            ],
        }]
        names = {"us": "Andy Lau", "cn": "刘德华", "hk": "劉德華"}

        def lookup_side_effect(track_id, country, *args, **kwargs):
            artist = names.get(country)
            if not artist:
                return {"resultCount": 0, "results": []}
            return {"resultCount": 1, "results": [{
                "wrapperType": "track", "kind": "song",
                "artistName": artist, "collectionArtistName": artist,
            }]}

        with patch("apple_music_api._lookup_track", side_effect=lookup_side_effect) as lookup:
            artist, album_artist = _resolve_artist_localization(
                song, collection, True, [], identities, "Andy Lau"
            )

        self.assertEqual((artist, album_artist), ("劉德華", "劉德華"))
        lookup.assert_not_called()

    def test_japanese_character_credit_can_have_unknown_musicbrainz_country(self):
        local_artist = "久保ユリカ\\\\水瀬いのり"
        storefront_artist = "チト(CV:水瀬いのり)、ユーリ(CV:久保ユリカ)"
        song = {"trackId": 1305695852, "artistName": storefront_artist}
        collection = {"_search_country": "jp", "artistName": storefront_artist}

        for credit_fields, artist_fields in (({}, {"country": None}), ({"country": None}, {})):
            with self.subTest(credit=credit_fields, detail=artist_fields):
                credits = [{"artist": {"id": "chito", "name": "チト", **credit_fields}}]
                response = Mock(status_code=200, **{"json.return_value": {"name": "チト", **artist_fields}})
                with patch("mb_api._artist_identity_cache", {}), patch(
                    "mb_api.requests.get", return_value=response
                ), patch("mb_api.cancellable_wait"), patch("apple_music_api._lookup_track") as lookup:
                    identities = get_artist_identities(credits, [])
                    result = _resolve_artist_localization(song, collection, False, [], identities, local_artist)

                self.assertEqual(result, (storefront_artist, storefront_artist))
                self.assertEqual(identities[0]["country"], "")
                lookup.assert_not_called()

    def test_direct_collection_id_falls_back_to_hong_kong_for_tracks(self):
        collection = {
            "wrapperType": "collection",
            "collectionId": 892687697,
            "collectionName": "Album",
            "artistName": "Artist",
            "releaseDate": "1997-01-01T00:00:00Z",
        }
        song = {
            "wrapperType": "track",
            "kind": "song",
            "trackId": 123,
            "trackName": "Target",
            "artistName": "Artist",
            "collectionName": "Album",
            "trackNumber": 2,
            "discNumber": 1,
        }

        def lookup_side_effect(collection_id, country, *args, **kwargs):
            self.assertEqual(collection_id, "892687697")
            if country == "hk":
                return {"resultCount": 2, "results": [collection, song]}
            return {"resultCount": 1, "results": [collection]}

        with patch("apple_music_api._lookup_collection", side_effect=lookup_side_effect) as lookup, patch(
            "apple_music_api._resolve_artist_localization", return_value=("Artist", "Artist")
        ):
            success, data, _, _ = search_apple_music(
                "Target", "Artist", "Album", "2", "1",
                collection_id_override="892687697",
            )

        self.assertTrue(success)
        self.assertEqual(data["metadata_source"], "Apple Music")
        self.assertEqual(data["title"], "Target")
        self.assertTrue(data["is_direct_apple_collection_id"])
        self.assertEqual([call.args[1] for call in lookup.call_args_list], ["us", "cn", "hk"])

    def test_collection_record_album_name_overrides_track_embedded_name(self):
        collection = {
            "wrapperType": "collection",
            "collectionId": 651455891,
            "collectionName": "陳奕迅 國語精選",
            "artistName": "Eason Chan",
            "releaseDate": "2013-05-22T07:00:00Z",
        }
        song = {
            "wrapperType": "track",
            "kind": "song",
            "collectionId": 651455891,
            "trackId": 651456031,
            "trackName": "你的背包",
            "artistName": "Eason Chan",
            "collectionName": "Eason Chan Mandarin Collection",
            "trackNumber": 5,
            "discNumber": 1,
        }

        with patch(
            "apple_music_api._lookup_collection",
            return_value={"resultCount": 2, "results": [collection, song]},
        ), patch(
            "apple_music_api._resolve_artist_localization",
            return_value=("陳奕迅", "陳奕迅"),
        ):
            success, data, _, _ = search_apple_music(
                "你的背包", "陳奕迅", "陳奕迅 國語精選", "5", "1",
                collection_id_override="651455891",
            )

        self.assertTrue(success)
        self.assertEqual(data["album"], "陳奕迅 國語精選")

    def test_direct_collection_uses_page_metadata_and_disc_when_itunes_is_unreachable(self):
        collection_id = "123456789"
        page_url = f"https://music.apple.com/cn/album/test-album/{collection_id}"
        header = {
            "contentDescriptor": {"identifiers": {"storeAdamID": collection_id}},
            "title": "测试专辑",
            "subtitleLinks": [{"title": "专辑艺术家"}],
            "artwork": {
                "dictionary": {"url": "https://is1-ssl.mzstatic.com/image/{w}x{h}{c}.{f}"},
            },
        }
        first_song = {
            "contentDescriptor": {"kind": "song", "identifiers": {"storeAdamID": "10"}},
            "title": "第一碟", "trackNumber": 1, "discNumber": 1,
        }
        second_song = {
            "contentDescriptor": {"kind": "song", "identifiers": {"storeAdamID": "11"}},
            "title": "第二碟", "trackNumber": 1, "discNumber": 2,
            "artistName": "曲目艺术家",
        }
        sections = [
            {"id": f"album-detail-header-section - {collection_id}", "items": [header]},
            {"id": "track-list - 8888", "items": [{**second_song, "title": "其他专辑"}]},
            {"id": f"track-list - {collection_id} - 1", "items": [first_song]},
            {"id": f"track-list - {collection_id} - 2", "items": [second_song]},
        ]
        model = json.dumps({"data": [{"data": {"sections": sections}}]}, ensure_ascii=False)
        html = (
            '<meta property="music:release_date" content="2025-10-05T00:00:00.000Z">'
            f'<script id="serialized-server-data" type="application/json">{model}</script>'
        )
        response = Mock(url=page_url, content=html.encode("utf-8"))

        with (
            patch("apple_music_api._lookup_collection", side_effect=requests.ConnectionError),
            patch("apple_music_api._album_page_cache", {}),
            patch("apple_music_api.requests.get", return_value=response) as get_page,
        ):
            for no_cache in (False, False, True):
                with self.subTest(no_cache=no_cache):
                    success, data, _, message = search_apple_music(
                        "标题待修复", "", "", "1", "2",
                        collection_id_override=collection_id, no_cache=no_cache,
                    )

                    self.assertTrue(success, message)
                    self.assertEqual(data["title"], "第二碟")
                    self.assertEqual(data["artist"], "曲目艺术家")
                    self.assertEqual(data["album"], "测试专辑")
                    self.assertEqual(data["album_artist"], "专辑艺术家")
                    self.assertEqual(data["date"], "2025-10-05")
                    self.assertEqual(data["disc"], "2")
                    self.assertEqual(data["medium_count"], 2)
                    self.assertEqual(data["apple_artwork_url"], "https://is1-ssl.mzstatic.com/image/100x100bb.jpg")

        self.assertEqual(get_page.call_count, 2)

    def test_direct_collection_rejects_a_redirect_to_another_album(self):
        response = Mock(url="https://music.apple.com/cn/album/different-album/987654321")
        with (
            patch("apple_music_api._lookup_collection", return_value={"results": []}),
            patch("apple_music_api._album_page_cache", {}),
            patch("apple_music_api.requests.get", return_value=response),
        ):
            success, _, trace, _ = search_apple_music(
                "Target", "Artist", "Album", "1", "",
                collection_id_override="123456789",
            )

        self.assertFalse(success)
        self.assertTrue(any("不同的店铺或专辑" in content for _, content in trace))


if __name__ == "__main__":
    unittest.main()
