# -*- coding: utf-8 -*-
import json
import os
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from main_window import MusicEditorWindow


class CapturingFetchWorker(QThread):
    progress_sig = pyqtSignal(str)
    finished_sig = pyqtSignal(bool, dict, list, str, str, int, bool)
    instances = []

    def __init__(
        self,
        title,
        artist,
        album,
        local_track,
        local_disc,
        mbid,
        apple_collection_id,
        mode,
        path,
        no_cache,
        local_metadata,
        request_id=0,
        cancel_event=None,
    ):
        super().__init__()
        self.query = {
            "title": title,
            "artist": artist,
            "album": album,
            "track": local_track,
            "disc": local_disc,
            "mbid": mbid,
            "apple_collection_id": apple_collection_id,
            "mode": mode,
            "no_cache": no_cache,
        }
        self.path = path
        self.local_metadata = dict(local_metadata)
        self.request_id = request_id
        self.cancel_event = cancel_event or threading.Event()
        self.instances.append(self)

    def cancel(self):
        self.cancel_event.set()
        self.requestInterruption()

    def run(self):
        self.finished_sig.emit(
            False,
            {},
            [],
            "controlled result",
            self.path,
            self.request_id,
            False,
        )


class ProviderEditorDraftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MusicEditorWindow(os.getcwd())
        self.window.show()
        self.paths = [
            os.path.join(os.getcwd(), "provider-draft-one.mp3"),
            os.path.join(os.getcwd(), "provider-draft-two.mp3"),
        ]
        data = {
            self.paths[0]: self._metadata(
                title="Loaded One",
                artist=r"Loaded Lead\\Loaded Guest",
                album="Loaded Album",
                track="1",
                disc="1",
            ),
            self.paths[1]: self._metadata(
                title="Loaded Two",
                artist="Other Artist",
                album="Loaded Album",
                track="2",
                disc="1",
            ),
        }
        sortable = [
            (("Loaded Album", 1, index + 1, os.path.basename(path)), path)
            for index, path in enumerate(self.paths)
        ]
        self.window.album_session.all_files_data = data
        self.window.full_sortable_list = sortable
        self.window.populate_file_list(sortable)
        first = self.window._track_item_cache[self.paths[0]]
        self.window.file_list.setCurrentItem(first)
        first.setSelected(True)
        self.window.on_file_selected()
        self.app.processEvents()
        CapturingFetchWorker.instances = []

    def tearDown(self):
        if self.window.is_metadata_search_running():
            self.window.cancel_active_search()
        self._wait_until(lambda: not self.window.is_metadata_search_running())
        self._wait_until(lambda: getattr(self.window, "worker", None) is None)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    @staticmethod
    def _metadata(**updates):
        values = {
            "title": "",
            "artist": "",
            "album": "",
            "album_artist": "",
            "composer": "",
            "track": "",
            "disc": "",
            "date": "",
            "genre": "",
            "comment": "",
            "cover_data": b"cover",
        }
        values.update(updates)
        return values

    def _wait_until(self, predicate, timeout=3000):
        deadline = time.monotonic() + timeout / 1000
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail("timed out waiting for Qt condition")

    def test_search_uses_unsaved_editor_identity_and_keeps_loaded_debug_snapshot(self):
        draft = {
            "title": "Edited Title",
            "artist": r"Edited Lead\\Edited Guest",
            "album": "Edited Album",
            "track": "07",
            "disc": "02",
        }
        for key, value in draft.items():
            self.window.update_combo_text(self.window.inputs[key], value)

        with patch("main_window.FetchWorker", CapturingFetchWorker):
            self.window.do_fetch("auto", is_auto=True)
            worker = CapturingFetchWorker.instances[-1]
            self._wait_until(lambda: getattr(self.window, "worker", None) is None)

        self.assertEqual(
            worker.query,
            {
                "title": "Edited Title",
                "artist": "Edited Lead",
                "album": "Edited Album",
                "track": "07",
                "disc": "02",
                "mbid": "",
                "apple_collection_id": "",
                "mode": "auto",
                "no_cache": False,
            },
        )
        self.assertEqual(worker.local_metadata["title"], "Loaded One")
        self.assertEqual(
            worker.local_metadata["artist"],
            r"Loaded Lead\\Loaded Guest",
        )
        self.assertNotIn("cover_data", worker.local_metadata)

    def test_pasted_release_mbid_beats_remembered_apple_source(self):
        release_id = "7bef2c32-bd2b-420c-b97f-c7e1c20a55e9"
        title = "メグメル ～cuckool mix 2007～"
        release = {
            "id": release_id,
            "title": "メグメル / だんご大家族",
            "media": [{"position": 1, "tracks": [{
                "title": title, "number": "1", "position": 1,
            }]}],
        }
        apple_candidate = {"title": "Fuzzy Apple title", "metadata_source": "Apple Music"}
        album_key = self.window._album_source_key(self.paths[0])
        self.window.album_source_preferences[album_key] = "Apple Music"

        with (
            patch.object(QApplication, "clipboard", return_value=Mock(text=lambda: release_id)),
            patch("mb_api._release_tracklist_cache", {}),
            patch("mb_api.cancellable_wait"),
            patch("mb_api.requests.get", return_value=Mock(status_code=200, json=lambda: release)) as lookup,
            patch("metadata_api.search_apple_music", return_value=(True, apple_candidate, [], "")),
        ):
            self.window.btn_paste_mbid.click()
            self.window.do_fetch("auto", is_auto=True)
            self._wait_until(lambda: getattr(self.window, "worker", None) is None)

        self.assertEqual(
            [call.args[0] for call in lookup.call_args_list],
            [f"https://musicbrainz.org/ws/2/release/{release_id}?inc=recordings+artist-credits&fmt=json"],
        )
        self.assertEqual(self.window.available_source_results["MusicBrainz"]["release_id"], release_id)
        self.assertEqual(self.window._current_metadata_source, "MusicBrainz")
        self.assertEqual(self.window.mb_inputs["title"].text(), title)
        self.assertIn("Direct MBID", self.window.mb_score_label.text())
        self.assertEqual(self.window.album_source_preferences[album_key], "Apple Music")

        self.window.file_list.setCurrentItem(self.window._track_item_cache[self.paths[1]])
        self.window.file_list.setCurrentItem(self.window._track_item_cache[self.paths[0]])
        self.assertEqual(self.window.mb_inputs["title"].text(), title)
        self.assertIn("Direct MBID", self.window.mb_score_label.text())

        self.window.select_metadata_source("Apple Music")
        self.assertEqual(self.window.mb_inputs["title"].text(), "Fuzzy Apple title")

    def test_pasted_recording_url_keeps_musicbrainz_entity_type(self):
        recording_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        recording_url = f"https://musicbrainz.org/recording/{recording_id}"
        response = Mock(status_code=200, **{"json.return_value": {"title": "Exact recording"}})

        with (
            patch.object(QApplication, "clipboard", return_value=Mock(text=lambda: recording_url)),
            patch("mb_api._release_tracklist_cache", {}),
            patch("mb_api.cancellable_wait"),
            patch("mb_api.requests.get", return_value=response) as lookup,
            patch("metadata_api.search_apple_music", return_value=(False, {}, [], "")),
        ):
            self.window.btn_paste_mbid.click()
            self.window.do_fetch("auto", is_auto=True)
            self._wait_until(lambda: getattr(self.window, "worker", None) is None)

        lookup.assert_called_once()
        self.assertTrue(lookup.call_args.args[0].startswith(f"https://musicbrainz.org/ws/2/recording/{recording_id}?"))
        self.assertEqual(self.window.mb_inputs["title"].text(), "Exact recording")
        self.assertIn("Direct MBID", self.window.mb_score_label.text())

    def test_pasted_apple_album_url_beats_remembered_musicbrainz_source(self):
        collection_id = "892687697"
        album_url = f"https://music.apple.com/us/album/album/{collection_id}?i=123"
        collection = {
            "wrapperType": "collection", "collectionId": int(collection_id),
            "collectionName": "Apple Album", "artistName": "Artist",
        }
        song = {
            "wrapperType": "track", "kind": "song", "trackId": 123,
            "trackName": "Exact Apple title", "trackNumber": 1, "discNumber": 1,
            "artistName": "Artist",
        }
        album_key = self.window._album_source_key(self.paths[0])
        self.window.album_source_preferences[album_key] = "MusicBrainz"

        with (
            patch.object(QApplication, "clipboard", return_value=Mock(text=lambda: album_url)),
            patch("metadata_api.search_mb", return_value=(True, {"title": "Fuzzy MB title"}, [], "")),
            patch("apple_music_api._album_lookup_cache", {}),
            patch("apple_music_api._request_json", return_value=(
                {"results": [collection, song]}, "https://itunes.apple.com/lookup"
            )) as request_json,
        ):
            self.window.paste_apple_collection_id()
            self.window.do_fetch("auto", is_auto=True)
            self._wait_until(lambda: getattr(self.window, "worker", None) is None)

        request_json.assert_called_once()
        self.assertEqual(request_json.call_args.args[:2], (
            "https://itunes.apple.com/lookup", {"id": collection_id, "entity": "song", "country": "us"},
        ))
        self.assertEqual(self.window._current_metadata_source, "Apple Music")
        self.assertEqual(self.window.mb_inputs["title"].text(), "Exact Apple title")
        self.assertIn("Direct Apple Collection ID", self.window.mb_score_label.text())

    def test_pinned_apple_id_uses_public_tracklist_when_itunes_only_returns_album(self):
        collection_id = "1895231092"
        page_url = f"https://music.apple.com/cn/album/{collection_id}"
        collection = {
            "wrapperType": "collection", "collectionId": int(collection_id),
            "collectionName": "Plug Me In - Single", "artistName": "FINO",
            "releaseDate": "2025-10-05T07:00:00Z",
            "artworkUrl100": "https://is1-ssl.mzstatic.com/image/100x100bb.jpg",
        }
        page_sections = [
            {
                "id": f"album-detail-header-section - {collection_id}",
                "itemKind": "containerDetailHeaderLockup",
                "items": [{
                    "title": collection["collectionName"],
                    "subtitleLinks": [{"title": "FINO"}],
                    "contentDescriptor": {"kind": "album", "identifiers": {"storeAdamID": collection_id}},
                }],
            },
            {
                "id": f"track-list - {collection_id}",
                "itemKind": "trackLockup",
                "items": [{
                    "title": "Plug Me In", "artistName": "FINO", "trackNumber": 1, "discNumber": 1,
                    "composer": "Mark Stephen Finocchiaro",
                    "contentDescriptor": {"kind": "song", "identifiers": {"storeAdamID": "6763244938"}},
                }],
            },
        ]
        page_model = {"data": [{"data": {"sections": page_sections}}]}
        page_html = f'<script id="serialized-server-data" type="application/json">{json.dumps(page_model)}</script>'
        page_response = Mock(url=page_url, content=page_html.encode("utf-8"))

        def lookup(url, params, cancel_event):
            self.assertEqual(url, "https://itunes.apple.com/lookup")
            self.assertEqual(params["id"], collection_id)
            self.assertEqual(params["entity"], "song")
            return {"results": [collection] if params["country"] == "cn" else []}, url

        local_fields = {"title": "Plug Me In", "artist": "Fino", "album": "Plug Me In", "track": "1", "disc": ""}
        for key, value in local_fields.items():
            self.window.update_combo_text(self.window.inputs[key], value)
        self.window.input_apple_collection_id.setText(collection_id)
        self.window.chk_no_cache.setChecked(True)
        with (
            patch("metadata_api.search_mb", return_value=(True, {"title": "Fuzzy MB title"}, [], "")),
            patch("apple_music_api._album_lookup_cache", {}),
            patch("apple_music_api._album_page_cache", {}),
            patch("apple_music_api._request_json", side_effect=lookup),
            patch("apple_music_api.requests.get", return_value=page_response) as get_page,
        ):
            self.window.do_fetch("auto", is_auto=True)
            self._wait_until(lambda: getattr(self.window, "worker", None) is None)

        self.assertEqual(self.window._current_metadata_source, "Apple Music")
        get_page.assert_called_once()
        self.assertEqual(get_page.call_args.args[0], page_url)
        self.assertEqual(self.window.mb_inputs["title"].text(), "Plug Me In")
        self.assertEqual(self.window.mb_inputs["composer"].text(), "Mark Stephen Finocchiaro")
        self.assertIn("Direct Apple Collection ID", self.window.mb_score_label.text())
        result = self.window.available_source_results["Apple Music"]
        self.assertEqual(result["apple_collection_id"], collection_id)
        self.assertEqual(result["apple_storefront"], "cn")
        self.assertEqual(result["album"], collection["collectionName"])
        self.assertEqual(result["date"], "2025-10-05")
        self.assertEqual(result["apple_artwork_url"], collection["artworkUrl100"])

    def test_failed_exact_mbid_lookup_marks_apple_as_a_fallback(self):
        release_id = "7bef2c32-bd2b-420c-b97f-c7e1c20a55e9"
        self.window.input_mbid.setText(release_id)
        apple_candidate = {"title": "Fuzzy Apple title", "metadata_source": "Apple Music"}

        with (
            patch("mb_api._release_tracklist_cache", {}),
            patch("mb_api.cancellable_wait"),
            patch("mb_api.requests.get", return_value=Mock(status_code=503)) as lookup,
            patch("metadata_api.search_apple_music", return_value=(True, apple_candidate, [], "")),
        ):
            self.window.do_fetch("auto", is_auto=True)
            self._wait_until(lambda: getattr(self.window, "worker", None) is None)

        self.assertEqual(lookup.call_count, 2)
        self.assertEqual(lookup.call_args_list[0], lookup.call_args_list[1])
        self.assertEqual(self.window._current_metadata_source, "Apple Music")
        self.assertFalse(self.window.btn_use_mb_source.isEnabled())
        self.assertIn("指定 MBID 查询失败", self.window.mb_status_label.text())
        self.assertIn("Apple Music 备选", self.window.mb_status_label.text())
        self.assertIn(
            ("指定 MBID 查询失败", "获取专辑详情失败，HTTP 错误代码 503"),
            self.window.last_api_raw_json_list,
        )

        self.window.file_list.setCurrentItem(self.window._track_item_cache[self.paths[1]])
        self.window.file_list.setCurrentItem(self.window._track_item_cache[self.paths[0]])
        self.assertIn("指定 MBID 查询失败", self.window.mb_status_label.text())

    def test_candidate_style_refreshes_after_manual_and_provider_edits(self):
        self.window.last_fetch_success = True
        self.window._fill_mb_panel({"title": "Provider Title"})
        candidate = self.window.mb_inputs["title"]

        self.assertIn("#e57373", candidate.styleSheet())

        line_edit = self.window.inputs["title"].lineEdit()
        line_edit.setFocus()
        line_edit.selectAll()
        QTest.keyClicks(line_edit, "Provider Title")
        self.app.processEvents()

        self.assertIn("#27ae60", candidate.styleSheet())
        self.assertIn("当前编辑", candidate.toolTip())

        line_edit.selectAll()
        QTest.keyClicks(line_edit, "Another Draft")
        self.app.processEvents()
        self.assertIn("#e57373", candidate.styleSheet())

        self.window.apply_mb_field("title")
        self.assertIn("#27ae60", candidate.styleSheet())

        self.window.perform_undo()
        self.assertIn("#e57373", candidate.styleSheet())

    def test_multiselect_concrete_editor_value_replaces_loaded_comparison_baseline(self):
        second = self.window._track_item_cache[self.paths[1]]
        second.setSelected(True)
        self.window.on_file_selected()
        self.app.processEvents()
        self.assertEqual(self.window.inputs["title"].currentText(), "<保留>")

        self.window.last_fetch_success = True
        self.window._fill_mb_panel({"title": "Shared Draft"})
        candidate = self.window.mb_inputs["title"]
        self.assertIn("#e57373", candidate.styleSheet())

        self.window.update_combo_text(
            self.window.inputs["title"],
            "Shared Draft",
        )
        self.app.processEvents()

        self.assertIn("#27ae60", candidate.styleSheet())


if __name__ == "__main__":
    unittest.main()
