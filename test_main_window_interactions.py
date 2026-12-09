# -*- coding: utf-8 -*-
import os
import threading
import time
import unittest
from io import BytesIO
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QAbstractAnimation, QEvent, QThread, Qt, pyqtSignal
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox
from PIL import Image

from main_window import MusicEditorWindow
from metadata_save_service import MetadataRestoreService, MetadataSaveService
from ui_components import SettingsDialog
from undo_manager import ManagedMetadataSnapshot, SavedMetadataTransaction


class SlowTagger:
    writes = []
    fail_paths = set()

    def __init__(self, path):
        self.path = path

    def update_tags(self, metadata):
        time.sleep(0.03)
        if self.path in self.fail_paths:
            raise OSError("write failed")
        self.writes.append((self.path, metadata))

    def read_tags(self):
        return {"title": "saved", "album": "Album", "cover_data": b"cover"}


class TailFetchWorker(QThread):
    progress_sig = pyqtSignal(str)
    finished_sig = pyqtSignal(bool, dict, list, str, str, int, bool)

    def __init__(self, *args, request_id=0, cancel_event=None):
        super().__init__()
        self.path = args[8]
        self.request_id = request_id
        self.result_emitted = threading.Event()
        self.tail_release = threading.Event()

    def cancel(self):
        self.tail_release.set()
        self.requestInterruption()

    def run(self):
        self.finished_sig.emit(
            False, {}, [], "probe result", self.path, self.request_id, False
        )
        self.result_emitted.set()
        self.tail_release.wait(2)


class WindowInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MusicEditorWindow(os.getcwd())
        self.window.show()
        self._populate(8)
        self.window._save_service_factory = lambda: MetadataSaveService(SlowTagger)
        SlowTagger.writes = []
        SlowTagger.fail_paths = set()

    def tearDown(self):
        self._wait_until(lambda: not self.window._save_in_progress)
        self._wait_until(lambda: getattr(self.window, "save_worker", None) is None)
        self._wait_until(lambda: getattr(self.window, "restore_worker", None) is None)
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _populate(self, count):
        data = {}
        sortable = []
        for index in range(count):
            path = os.path.join(os.getcwd(), f"test-track-{index:04}.mp3")
            album = f"Album {index // 2:02}"
            data[path] = {
                "title": f"Track {index}", "artist": "Artist", "album": album,
                "album_artist": "Artist", "track": str(index + 1), "disc": "1",
                "date": "2026", "genre": "Rock", "comment": "", "cover_data": b"cover",
            }
            sortable.append(((album, 1, index + 1, os.path.basename(path)), path))
        self.window.album_session.all_files_data = data
        self.window.full_sortable_list = sortable
        self.window.populate_file_list(sortable)
        first = next(item for item in self.window._track_item_cache.values() if self.window.file_list.row(item) >= 0)
        self.window.file_list.setCurrentItem(first)
        first.setSelected(True)
        self.window.on_file_selected()
        self.app.processEvents()

    def _wait_until(self, predicate, timeout=3000):
        end = time.monotonic() + timeout / 1000
        while time.monotonic() < end:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(0.005)
        self.fail("timed out waiting for Qt condition")

    def _visible_track_paths(self):
        return {
            path for path, item in self.window._track_item_cache.items()
            if not item.isHidden()
        }

    def _send_key(self, event_type, key, modifiers=Qt.KeyboardModifier.NoModifier, autorepeat=False):
        event = QKeyEvent(event_type, key, modifiers, "", autorepeat)
        QApplication.sendEvent(self.window, event)

    def test_reload_library_button_calls_existing_load_entrypoint(self):
        with patch.object(MusicEditorWindow, "load_file_list") as load_file_list:
            window = MusicEditorWindow(os.getcwd())
            try:
                self.assertEqual(window.btn_reload_library.text(), "🔄 重新读取音乐目录")
                window.btn_reload_library.click()
                load_file_list.assert_called_once_with(False)
            finally:
                window.close()
                window.deleteLater()
                self.app.processEvents()

    def test_save_busy_state_blocks_repeated_and_modified_enter(self):
        actions = []
        self.window.skip_current_files = lambda: actions.append("skip")
        self.window.do_fetch = lambda *args, **kwargs: actions.append("fetch")
        self.window.save_current_files()
        self.assertTrue(self.window._save_in_progress)
        self.window.save_current_files()
        self._send_key(QEvent.Type.KeyPress, Qt.Key.Key_Return, autorepeat=True)
        self._send_key(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self._send_key(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        self.assertTrue(self.window._save_in_progress)
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(len(SlowTagger.writes), 1)
        self.assertEqual(actions, [])
        self._send_key(QEvent.Type.KeyRelease, Qt.Key.Key_Return, autorepeat=True)
        self._send_key(QEvent.Type.KeyPress, Qt.Key.Key_Return, autorepeat=True)
        self.app.processEvents()
        self.assertFalse(self.window._save_in_progress)
        self.assertEqual(len(SlowTagger.writes), 1)
        # The real release can go to a different window before the next press.
        self._send_key(QEvent.Type.KeyPress, Qt.Key.Key_Return)
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(len(SlowTagger.writes), 2)

    def test_enter_release_during_save_does_not_block_next_press(self):
        self.window.advance_to_next_item = lambda *args, **kwargs: None
        self.window.file_list.setFocus()

        QTest.keyClick(self.window.file_list, Qt.Key.Key_Return)
        self.assertTrue(self.window._save_in_progress)
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(self.window._blocked_key_releases, set())

        QTest.keyClick(self.window.file_list, Qt.Key.Key_Return)
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(len(SlowTagger.writes), 2)

    def test_metadata_overlay_stays_until_thread_finishes_then_enter_saves(self):
        self.window.advance_to_next_item = lambda *args, **kwargs: None
        self.window.file_list.setFocus()

        with patch("main_window.FetchWorker", TailFetchWorker):
            self.window.do_fetch("auto", is_auto=True)
            worker = self.window.worker
            self._wait_until(worker.result_emitted.is_set)
            self._wait_until(lambda: self.window._active_metadata_search_id is None)

            self.assertTrue(worker.isRunning())
            self.assertTrue(self.window.overlay.isVisible())
            QTest.keyClick(self.window.file_list, Qt.Key.Key_Return)
            self.assertFalse(self.window._save_in_progress)

            worker.tail_release.set()
            self._wait_until(lambda: self.window.worker is None)

        self.assertFalse(self.window.overlay.isVisible())
        QTest.keyClick(self.window.file_list, Qt.Key.Key_Return)
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(len(SlowTagger.writes), 1)

    def test_first_enter_after_search_advances_when_release_went_to_save_dialog(self):
        window = self.window
        window.activateWindow()
        window.file_list.setFocus()
        self.assertIs(window.focusWidget(), window.file_list)
        enter_released = threading.Event()
        update_tags = SlowTagger.update_tags

        def hold_save_until_release(tagger, metadata):
            if not enter_released.wait(10):
                raise TimeoutError("Enter was not released during save")
            update_tags(tagger, metadata)

        def search_metadata(title, artist, album, *args, **kwargs):
            return True, {
                "title": title, "artist": artist, "album": album,
                "metadata_source": "MusicBrainz",
            }, [], ""

        with (
            patch.object(SlowTagger, "update_tags", hold_save_until_release),
            patch("metadata_api.search_metadata", side_effect=search_metadata) as search,
            patch.object(
                window, "save_current_files", wraps=window.save_current_files
            ) as save,
        ):
            window.btn_fetch_auto.click()
            self._wait_until(
                lambda: search.call_count == 1 and window.worker is None, timeout=10_000
            )

            try:
                QTest.keyPress(window.windowHandle(), Qt.Key.Key_Return)
                self.assertTrue(window._save_in_progress)
                dialog = window.save_progress_dialog
                self.assertTrue(dialog.isVisible())
                QTest.keyRelease(dialog.windowHandle(), Qt.Key.Key_Return)
            finally:
                enter_released.set()

            self._wait_until(
                lambda: search.call_count == 2 and window.worker is None, timeout=10_000
            )
            self.assertFalse(window.overlay.isVisible())

            QTest.keyClick(window.windowHandle(), Qt.Key.Key_Return)

            self.assertEqual(save.call_count, 2)
            self._wait_until(
                lambda: search.call_count == 3 and window.worker is None, timeout=10_000
            )
            self.assertEqual(
                [call.args[0] for call in search.call_args_list],
                ["Track 0", "Track 1", "Track 2"],
            )

    def test_enter_saves_after_focus_returns_to_metadata_combo(self):
        self.window.advance_to_next_item = lambda *args, **kwargs: None
        line_edit = self.window.inputs["title"].lineEdit()
        line_edit.setFocus()
        self.app.processEvents()

        QTest.keyClick(line_edit, Qt.Key.Key_Return)

        self.assertTrue(self.window._save_in_progress)
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(len(SlowTagger.writes), 1)
        self.assertEqual(self.window._blocked_key_releases, set())

    def test_ctrl_s_saves_checked_editor_values_and_keeps_selection(self):
        selected = self.window.file_list.currentItem()
        path = os.path.join(self.window.music_dir, self.window.get_real_filename(selected))
        title_combo = self.window.inputs["title"]
        line_edit = title_combo.lineEdit()
        self.window.activateWindow()
        title_combo.setFocus()
        self._wait_until(title_combo.hasFocus)

        line_edit.selectAll()
        QTest.keyClicks(line_edit, "Edited title")
        self.window.checkboxes["title"].setChecked(True)
        self.window.last_fetch_success = True
        self.window.mb_inputs["title"].setText("Provider title")

        QTest.keyClick(
            self.window.windowHandle(), Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier
        )

        self._wait_until(lambda: SlowTagger.writes and not self.window._save_in_progress)
        self.assertEqual(
            [(target, metadata["title"]) for target, metadata in SlowTagger.writes],
            [(path, "Edited title")],
        )
        self.assertEqual(self.window.file_list.selectedItems(), [selected])

    def test_local_search_enter_still_filters_instead_of_saving(self):
        self.window.search_input.setText("track 7")
        self.window.search_input.setFocus()
        self.app.processEvents()

        QTest.keyClick(self.window.search_input, Qt.Key.Key_Return)

        self.assertFalse(self.window._save_in_progress)
        self.assertEqual(SlowTagger.writes, [])
        self.assertLess(
            sum(not item.isHidden() for item in self.window._track_item_cache.values()),
            8,
        )

    def test_filename_search_matches_basename_on_enter_and_after_refresh(self):
        combo = self.window.search_combo
        index = combo.findData("filename")
        self.assertGreaterEqual(index, 0)
        combo.setCurrentIndex(index)
        self.assertEqual(combo.currentText(), "文件名")
        self.window.search_input.setText("  TRACK-0007.MP3  ")
        self.window.search_input.setFocus()
        self.app.processEvents()

        QTest.keyClick(self.window.search_input, Qt.Key.Key_Return)

        expected = {os.path.join(os.getcwd(), "test-track-0007.mp3")}
        self.assertEqual(self._visible_track_paths(), expected)
        self.assertEqual(SlowTagger.writes, [])
        self.window.refresh_list_items()
        self.assertEqual(self._visible_track_paths(), expected)

    def test_filename_search_does_not_match_metadata_or_parent_directory(self):
        combo = self.window.search_combo
        index = combo.findData("filename")
        self.assertGreaterEqual(index, 0)
        combo.setCurrentIndex(index)
        for query in ("Track 7", os.path.join(os.getcwd(), "")):
            with self.subTest(query=query):
                self.window.search_input.setText(query)
                self.window.perform_local_search()
                self.assertEqual(self._visible_track_paths(), set())

    def test_search_clear_defers_full_list_restore(self):
        self.window.search_input.setText("track 7")
        self.window.perform_local_search()
        self.assertTrue(self.window._local_search_active)

        self.window.search_input.clear()

        self.assertTrue(self.window._local_search_active)
        self._wait_until(lambda: not self.window._local_search_active)
        self.assertEqual(
            sum(not item.isHidden() for item in self.window._track_item_cache.values()),
            len(self.window._track_item_cache),
        )

    def test_unsaved_metadata_prompts_before_selection_switch(self):
        original_path = self.window._loaded_selection_paths[0]
        line_edit = self.window.inputs["title"].lineEdit()
        line_edit.selectAll()
        QTest.keyClicks(line_edit, "Unsaved title")
        target = next(
            item
            for path, item in self.window._track_item_cache.items()
            if path != original_path
        )

        with patch.object(
            QMessageBox,
            "question",
            return_value=QMessageBox.StandardButton.No,
        ) as question:
            self.window.file_list.blockSignals(True)
            self.window.file_list.clearSelection()
            target.setSelected(True)
            self.window.file_list.setCurrentItem(target)
            self.window.file_list.blockSignals(False)
            self.window.on_file_selected()

        question.assert_called_once()
        self.assertEqual(self.window._loaded_selection_paths, (original_path,))
        self.assertEqual(self.window.inputs["title"].currentText(), "Unsaved title")
        self.assertTrue(self.window._track_item_cache[original_path].isSelected())

    def test_direct_apple_score_wraps_without_horizontal_scrollbar(self):
        self.window.mb_score_label.setText(
            "Match Confidence: 100% (Direct Apple Collection ID)  |  "
            "MusicBrainz 80%；Apple Music 100%"
        )
        self.app.processEvents()

        self.assertTrue(self.window.mb_score_label.wordWrap())
        self.assertEqual(
            self.window.metadata_result_scroll.horizontalScrollBarPolicy(),
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )

    def test_additional_window_settings_are_runtime_isolated(self):
        child = MusicEditorWindow(
            self.window.music_dir,
            self.window.window_settings,
        )
        try:
            child.window_settings["VIP_DOWNLOAD_DIR"] = "child-only"
            child.window_settings["MAIN_MUSIC_DIR"] = "child-library"

            self.assertNotEqual(
                self.window.window_settings["VIP_DOWNLOAD_DIR"],
                child.window_settings["VIP_DOWNLOAD_DIR"],
            )
            self.assertEqual(self.window.music_dir, os.getcwd())
            self.assertEqual(self.window.windowTitle(), "Music Metadata Perfecter")
        finally:
            child.close()
            child.deleteLater()
            self.app.processEvents()

    def test_cover_resize_size_persists_from_workflow_settings(self):
        def change_size(dialog):
            dialog.cover_width_input.setValue(230)
            dialog.cover_height_input.setValue(250)
            return QDialog.DialogCode.Accepted

        with patch.object(SettingsDialog, "exec", change_size), patch(
            "main_window.APP_SETTINGS", {}
        ), patch("main_window.save_settings") as save, patch.object(
            self.window, "load_file_list"
        ) as reload:
            self.window.open_settings()

        settings = save.call_args.args[0]
        self.assertEqual((settings["COVER_RESIZE_WIDTH"], settings["COVER_RESIZE_HEIGHT"]), (230, 250))
        self.assertIn("230 × 250", self.window.btn_resize_covers.toolTip())
        reload.assert_not_called()

    def _cover_resize_fixture(self, size=(300, 300)):
        path = self.window._loaded_selection_paths[0]
        image_buffer = BytesIO()
        Image.new("RGB", size, "blue").save(image_buffer, "PNG")
        original = image_buffer.getvalue()
        disk = dict(self.window.album_session.all_files_data[path], cover_data=original)
        tagger = Mock()
        tagger.read_cover.side_effect = lambda: (disk["cover_data"], "image/png")
        tagger.read_managed_tags.side_effect = disk.copy

        def replace_cover(cover, expected):
            if disk["cover_data"] != expected:
                raise ValueError("cover changed")
            disk["cover_data"] = cover

        tagger.replace_cover_data.side_effect = replace_cover
        self.window._save_service_factory = lambda: MetadataSaveService(lambda _: tagger)
        self.window._restore_service_factory = lambda: MetadataRestoreService(lambda _: tagger)
        self.window.window_settings.update(COVER_RESIZE_WIDTH=250, COVER_RESIZE_HEIGHT=230)
        return path, tagger, disk

    def _wait_for_cover_confirmation(self, title="确认批量缩放封面"):
        def active_confirmation():
            dialog = QApplication.activeModalWidget()
            return isinstance(dialog, QMessageBox) and dialog.windowTitle() == title

        self._wait_until(active_confirmation)
        dialog = QApplication.activeModalWidget()
        write = next(button for button in dialog.buttons() if button.text() == "写入封面")
        return dialog, write

    def test_cover_resize_entry_does_not_write_without_confirmation(self):
        path, tagger, disk = self._cover_resize_fixture()
        history_before = self.window.undo_manager.peek()
        original = disk.copy()

        for key in (Qt.Key.Key_Return, Qt.Key.Key_Escape, None):
            with self.subTest(key=key):
                with patch("metadata_save_service.list_audio_files", return_value=[path]), patch.object(
                    QMessageBox, "warning"
                ), patch.object(QMessageBox, "information"):
                    self.window.btn_resize_covers.click()
                    dialog, write = self._wait_for_cover_confirmation()
                    try:
                        cancel = dialog.button(QMessageBox.StandardButton.Cancel)
                        self.assertIs(dialog.defaultButton(), cancel)
                        self.assertIs(dialog.escapeButton(), cancel)
                        self.assertFalse(dialog.checkBox().isChecked())
                        self.assertFalse(write.isEnabled())
                        self.assertFalse(write.autoDefault())
                        write.click()
                        self.assertTrue(dialog.isVisible())
                        if key is None:
                            dialog.close()
                        else:
                            # Enter is still Cancel even after arming the write button.
                            if key == Qt.Key.Key_Return:
                                dialog.checkBox().setChecked(True)
                                write.setFocus()
                            QTest.keyClick(dialog.focusWidget() or dialog, key)
                        self.assertFalse(dialog.isVisible())
                    finally:
                        if dialog.isVisible():
                            dialog.reject()
                    self._wait_until(lambda: not self.window._save_in_progress)

                self.assertEqual(tagger.replace_cover_data.call_count, 0)
                self.assertEqual(disk, original)
                self.assertIs(self.window.undo_manager.peek(), history_before)
                self.assertTrue(self.window.btn_resize_covers.isEnabled())

    def test_confirmed_cover_resize_supports_ctrl_z_and_ctrl_y_without_saving_the_draft(self):
        path, tagger, disk = self._cover_resize_fixture()
        original = disk.copy()
        self.window.inputs["title"].setEditText("Unsaved title")

        with patch("metadata_save_service.list_audio_files", return_value=[path]), patch.object(
            QMessageBox, "information"
        ) as information, patch.object(QMessageBox, "warning") as warning:
            self.window.btn_resize_covers.click()
            dialog, write = self._wait_for_cover_confirmation()
            try:
                tagger.replace_cover_data.assert_not_called()
                self.assertIn(self.window.music_dir, dialog.informativeText())
                self.assertIn("250 × 230", dialog.informativeText())
                self.assertIn("不限于所选曲目", dialog.informativeText())
                self.assertIn(os.path.basename(path), dialog.detailedText())
                QTest.mouseClick(dialog.checkBox(), Qt.MouseButton.LeftButton)
                self.assertTrue(write.isEnabled())
                QTest.mouseClick(write, Qt.MouseButton.LeftButton)
            finally:
                if dialog.isVisible():
                    dialog.reject()
            self._wait_until(lambda: not self.window._save_in_progress)

        warning.assert_not_called()
        tagger.replace_cover_data.assert_called_once()
        self.assertIn("已写入 1 首", information.call_args.args[2])
        self.assertIn("Ctrl+Z", information.call_args.args[2])
        resized_cover = disk["cover_data"]
        self.assertNotEqual(resized_cover, original["cover_data"])
        with Image.open(BytesIO(resized_cover)) as jpeg:
            self.assertEqual((jpeg.format, jpeg.size), ("JPEG", (250, 230)))
        self.assertEqual(disk["title"], original["title"])
        self.assertEqual(self.window._loaded_selection_paths, (path,))
        self.assertEqual(self.window.inputs["title"].currentText(), "Unsaved title")
        self.assertTrue(self.window._has_unsaved_metadata_changes())
        self.assertEqual(self.window.current_cover_data, resized_cover)
        self.assertFalse(self.window.cover_modified_in_batch)
        transaction = self.window.undo_manager.peek()
        self.assertIsInstance(transaction, SavedMetadataTransaction)
        self.assertTrue(transaction.changes[path].cover_only)

        for key, expected in ((Qt.Key.Key_Z, original["cover_data"]), (Qt.Key.Key_Y, resized_cover)):
            with self.subTest(key=key), patch.object(QMessageBox, "warning") as warning:
                QTest.keyClick(self.window.inputs["title"].lineEdit(), key, Qt.KeyboardModifier.ControlModifier)
                self._wait_until(lambda: not self.window._undo_in_progress)

                warning.assert_not_called()
                self.assertEqual(disk["cover_data"], expected)
                self.assertEqual(self.window.current_cover_data, expected)
                self.assertEqual(self.window.inputs["title"].currentText(), "Unsaved title")
                self.assertEqual(disk["title"], original["title"])

    def test_cover_resize_refuses_a_batch_that_cannot_be_retained_for_undo(self):
        path, tagger, disk = self._cover_resize_fixture()
        self.window.undo_manager.max_bytes = 1
        original = disk.copy()
        with patch("metadata_save_service.list_audio_files", return_value=[path]), patch.object(
            self.window, "_show_cover_resize_confirmation"
        ) as confirm, patch.object(QMessageBox, "warning") as warning:
            self.window.btn_resize_covers.click()
            self._wait_until(lambda: not self.window._save_in_progress)

        confirm.assert_not_called()
        tagger.replace_cover_data.assert_not_called()
        self.assertEqual(disk, original)
        self.assertIn("没有写入任何文件", warning.call_args.args[2])
        self.assertFalse(self.window.undo_manager.can_undo)

    def test_unify_to_jpg_keeps_size_and_respects_confirmation_and_undo(self):
        size = (420, 180)
        path, tagger, disk = self._cover_resize_fixture(size)
        original = disk.copy()
        button = self.window.btn_convert_covers_to_jpg

        with patch("metadata_save_service.list_audio_files", return_value=[path]), patch.object(
            QMessageBox, "information"
        ) as information, patch.object(QMessageBox, "warning") as warning:
            for confirmed in (False, True):
                button.click()
                dialog, write = self._wait_for_cover_confirmation("确认统一封面为 JPG")
                try:
                    self.assertFalse(button.isEnabled())
                    self.assertFalse(write.isEnabled())
                    self.assertIn("保留原图尺寸，不缩放", dialog.informativeText())
                    tagger.replace_cover_data.assert_not_called()
                    if confirmed:
                        dialog.checkBox().setChecked(True)
                        write.click()
                    else:
                        dialog.button(QMessageBox.StandardButton.Cancel).click()
                finally:
                    if dialog.isVisible():
                        dialog.reject()
                self._wait_until(lambda: not self.window._save_in_progress)
                self.assertTrue(button.isEnabled())
                if not confirmed:
                    self.assertEqual(disk, original)

            tagger.replace_cover_data.assert_called_once()
            self.assertIn("已写入 1 首", information.call_args.args[2])
            with Image.open(BytesIO(disk["cover_data"])) as image:
                self.assertEqual((image.format, image.size), ("JPEG", size))

            self.window.perform_undo()
            self._wait_until(lambda: not self.window._undo_in_progress)
            self.assertEqual(disk, original)
        warning.assert_not_called()

    def test_successful_save_flashes_only_written_fields(self):
        for key, checkbox in self.window.checkboxes.items():
            checkbox.setChecked(key == "title")
        self.window.inputs["title"].setCurrentText("Changed")
        self.window.save_left_only_and_stay()
        self._wait_until(lambda: not self.window._save_in_progress)
        self.assertEqual(set(self.window._field_flash_animations), {self.window.inputs["title"]})
        self._wait_until(lambda: not self.window._field_flash_animations, timeout=1500)

    def test_disc_level_cue_metadata_precedes_flac_tags_in_editor(self):
        path = next(iter(self.window.album_session.all_files_data))
        metadata = self.window.album_session.all_files_data[path]
        metadata["album"] = ""
        metadata["album_artist"] = ""
        metadata["cue_sheet"] = {
            "title": "Cue Album",
            "performer": "Cue Performer",
            "tracks": [],
        }

        self.assertEqual(self.window._display_album_name(path), "Cue Album")
        self.assertEqual(
            self.window._effective_metadata_value(metadata, "album_artist"),
            "Cue Performer",
        )
        metadata["album"] = "Embedded Album"
        self.assertEqual(self.window._display_album_name(path), "Cue Album")
        self.window._on_file_selected_without_undo()
        self.assertEqual(self.window.inputs["album_artist"].currentText(), "Cue Performer")

    def test_missing_scan_uses_disc_fields_for_cue_and_track_fields_for_audio(self):
        cue_path = next(iter(self.window.album_session.all_files_data))
        metadata = self.window.album_session.all_files_data[cue_path]
        metadata.update({
            "title": "",
            "artist": "",
            "album": "",
            "album_artist": "",
            "track": "",
            "disc": "",
            "date": "",
            "cue_sheet": {
                "title": "NEON GENESIS EVANGELION / SINGLE COLLECTION",
                "performer": "Various Artists",
                "date": "2003",
                "tracks": [{
                    "number": 1,
                    "title": "",
                    "performer": "",
                    "start_ms": 0,
                    "end_ms": None,
                }],
            },
        })

        with patch.object(QMessageBox, "information") as information:
            self.window.locate_first_incomplete_track()
            information.assert_called_once()

            regular_path = next(
                path for path in self.window.album_session.all_files_data
                if path != cue_path
            )
            self.window.album_session.all_files_data[regular_path]["artist"] = ""
            self.window.locate_first_incomplete_track()

        information.assert_called_once()
        self.assertEqual(
            self.window.file_list.currentItem().data(Qt.ItemDataRole.UserRole),
            os.path.basename(regular_path),
        )

    def test_save_readback_keeps_cue_preview_data_outside_tag_snapshot(self):
        path = next(iter(self.window.album_session.all_files_data))
        cue_sheet = {"title": "Cue Album", "tracks": [{"number": 1}]}
        self.window.album_session.all_files_data[path]["cue_sheet"] = cue_sheet
        readback = {path: {"title": "Saved", "album": "Embedded Album"}}

        self.window._preserve_cue_sheet_data(readback)

        self.assertIs(readback[path]["cue_sheet"], cue_sheet)
        self.assertEqual(readback[path]["title"], "Saved")
        snapshot = ManagedMetadataSnapshot.from_metadata(readback[path])
        self.assertEqual(snapshot.album, "Embedded Album")
        self.assertFalse(hasattr(snapshot, "cue_sheet"))

    def test_metadata_editor_preserves_typed_case_without_completion(self):
        combo = self.window.inputs["album_artist"]
        self.assertIsNone(combo.completer())
        combo.clear()
        combo.addItems(["Life-work", "<留白>"])
        combo.setCurrentText("Life-work")

        line_edit = combo.lineEdit()
        line_edit.setFocus()
        line_edit.setSelection(5, 1)
        QTest.keyClicks(line_edit, "W")
        QTest.keyClick(line_edit, Qt.Key.Key_Right)
        self.assertEqual(combo.currentText(), "Life-Work")

        for key, checkbox in self.window.checkboxes.items():
            checkbox.setChecked(key == "album_artist")
        self.window.album_session.album_sync_keys = []
        self.window.save_left_only_and_stay()
        self._wait_until(lambda: not self.window._save_in_progress)

        self.assertEqual(len(SlowTagger.writes), 1)
        self.assertEqual(SlowTagger.writes[0][1]["album_artist"], "Life-Work")
        self.assertEqual(combo.currentText(), "Life-Work")

    def test_save_progress_partial_failure_and_field_flash(self):
        tracks = [
            item for item in self.window._track_item_cache.values()
            if self.window.file_list.row(item) >= 0
        ]
        tracks[1].setSelected(True)
        selected_path = self.window._item_path(tracks[0])
        SlowTagger.fail_paths = {selected_path}
        original_warning = QMessageBox.warning
        QMessageBox.warning = staticmethod(lambda *args: QMessageBox.StandardButton.Ok)
        try:
            self.window.save_current_files()
            self.assertIsNotNone(self.window.save_progress_dialog)
            self._wait_until(lambda: "直接保存" in self.window.save_progress_dialog.labelText())
            self._wait_until(lambda: not self.window._save_in_progress)
        finally:
            QMessageBox.warning = original_warning
        self.assertTrue(self.window.btn_save_apply.isEnabled())
        self.assertEqual(len(SlowTagger.writes), 1)
        self.assertTrue(self.window._field_flash_animations)
        self._wait_until(lambda: not self.window._field_flash_animations, timeout=1500)

    def test_search_restore_group_and_index_geometry(self):
        original_count = self.window.file_list.count()
        selected_first = self.window.file_list.currentItem()
        self.window.search_input.setText("track 7")
        self.window.perform_local_search()
        self.assertLess(sum(not item.isHidden() for item in self.window._track_item_cache.values()), 8)
        self.assertFalse(selected_first.isSelected())
        self.window.search_input.clear()
        self._wait_until(lambda: not self.window._local_search_active)
        self.assertEqual(self.window.file_list.count(), original_count)
        self.assertTrue(selected_first.isSelected())
        first = next(item for item in self.window._track_item_cache.values() if self.window.file_list.row(item) >= 0)
        self.window.file_list.clearSelection()
        first.setSelected(True)
        self.window.file_list.setCurrentItem(first)
        self.window.toggle_virtual_album_group()
        self.window.toggle_virtual_album_group()
        self.window._position_album_index()
        self.assertGreaterEqual(self.window.album_index.x(), self.window.file_list.x())
        self.assertLessEqual(
            self.window.album_index.x() + self.window.album_index.width(),
            self.window.file_list.viewport().geometry().left() + self.window.file_list.x() + 24,
        )

    def test_smooth_scroll_animation_is_reused(self):
        self._populate(100)
        items = [item for item in self.window._track_item_cache.values() if self.window.file_list.row(item) >= 0]
        self.window.file_list.smooth_scroll_to_item(items[-1])
        animation = self.window.file_list._scroll_animation
        self.assertNotEqual(animation.state(), QAbstractAnimation.State.Stopped)
        self.window.file_list.smooth_scroll_to_item(items[0])
        self.assertIs(animation, self.window.file_list._scroll_animation)


if __name__ == "__main__":
    unittest.main()
