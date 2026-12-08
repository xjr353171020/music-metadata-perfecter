import unittest
import os
import tempfile
from unittest.mock import patch

from cue_sheet import CueSheetError
from metadata_save_service import MetadataRestoreService, MetadataSaveService
from save_plan import SaveItem, SavePlan, SavePlanRequest, build_save_plan
from undo_manager import (
    ManagedMetadataSnapshot,
    SavedFileChange,
    SavedMetadataTransaction,
)


class SavePlanTests(unittest.TestCase):
    def _request(self, **overrides):
        base = {
            "selected_paths": ["one.mp3"],
            "field_updates": {},
            "checked_fields": frozenset(),
            "cover_modified": False,
            "cover_data": None,
            "all_files_data": {"one.mp3": {"album": "Album", "cover_data": b"cover"}},
            "selected_files_data": {"one.mp3": {"album": "Album", "cover_data": b"cover"}},
            "locks_data": {},
            "album_sync_keys": ("album", "album_artist", "date", "genre"),
            "virtual_album_map": {},
            "track_paths": ["one.mp3"],
        }
        base.update(overrides)
        return SavePlanRequest(**base)

    def test_single_file_writes_title_artist_album_date_and_cover(self):
        plan = build_save_plan(self._request(
            field_updates={
                "title": "Title",
                "artist": "Artist",
                "album": "New Album",
                "date": "2026-01-02",
            },
            checked_fields=frozenset({"title", "artist", "album", "date"}),
            cover_modified=True,
            cover_data=b"new-cover",
        ))

        self.assertEqual(len(plan.items), 1)
        item = plan.items[0]
        self.assertEqual(item.metadata["title"], "Title")
        self.assertEqual(item.metadata["artist"], "Artist")
        self.assertEqual(item.metadata["album"], "New Album")
        self.assertEqual(item.metadata["date"], "2026-01-02")
        self.assertTrue(item.write_cover)
        self.assertEqual(item.cover_data, b"new-cover")

    def test_multi_file_does_not_overwrite_track_specific_fields(self):
        files = {
            "one.mp3": {"title": "One", "artist": "A", "track": "1", "disc": "1", "album": "Old", "cover_data": b"cover"},
            "two.mp3": {"title": "Two", "artist": "B", "track": "2", "disc": "1", "album": "Old", "cover_data": b"cover"},
        }
        plan = build_save_plan(self._request(
            selected_paths=["one.mp3", "two.mp3"],
            field_updates={"album": "New Album"},
            checked_fields=frozenset({"album"}),
            all_files_data=files,
            selected_files_data=files,
            track_paths=list(files),
        ))

        self.assertEqual(len(plan.items), 2)
        for item in plan.items:
            self.assertEqual(item.metadata, {"album": "New Album"})
            for key in ("title", "artist", "track", "disc"):
                self.assertNotIn(key, item.metadata)

    def test_album_sync_uses_only_configured_keys(self):
        files = {
            "one.mp3": {
                "album": "Old", "album_artist": "Album Artist", "date": "2026", "genre": "Rock",
                "composer": "Composer A", "cover_data": b"cover",
            },
            "two.mp3": {
                "album": "Old", "album_artist": "Other", "date": "2025", "genre": "Jazz",
                "composer": "Composer B", "cover_data": b"cover",
            },
        }
        plan = build_save_plan(self._request(
            field_updates={"album": "New"},
            checked_fields=frozenset({"album", "album_artist", "date", "genre", "composer"}),
            all_files_data=files,
            selected_files_data=files,
            track_paths=list(files),
        ))

        sync = next(item for item in plan.items if item.kind == "sync")
        self.assertEqual(sync.metadata["album"], "New")
        self.assertEqual(sync.metadata["album_artist"], "Album Artist")
        self.assertEqual(sync.metadata["date"], "2026")
        self.assertEqual(sync.metadata["genre"], "Rock")
        self.assertNotIn("composer", sync.metadata)

    def test_sync_compares_cover_contents_and_only_writes_changed_art(self):
        art = b"cover" * 200
        files = {
            "one.mp3": {"album": "Album", "cover_data": art},
            "two.mp3": {"album": "Album", "cover_data": memoryview(art).tobytes()},
            "three.mp3": {"album": "Album", "cover_data": b"other"},
        }
        request = dict(
            field_updates={"album": "New"}, all_files_data=files,
            selected_files_data=files, track_paths=list(files),
        )
        plan = build_save_plan(self._request(**request))
        self.assertEqual([item.path for item in plan.items], ["one.mp3", "two.mp3"])
        self.assertFalse(plan.items[1].write_cover)
        plan = build_save_plan(self._request(**request, cover_modified=True, cover_data=b"new"))
        self.assertTrue(plan.items[1].write_cover)
        self.assertEqual(plan.items[1].cover_data, b"new")

    def test_locked_sync_field_is_not_included(self):
        files = {
            "one.mp3": {"album": "Old", "album_artist": "Album Artist", "date": "2026", "cover_data": b"cover"},
            "two.mp3": {"album": "Old", "album_artist": "Other", "date": "2025", "cover_data": b"cover"},
        }
        plan = build_save_plan(self._request(
            field_updates={"album": "New"},
            checked_fields=frozenset({"album", "album_artist", "date"}),
            all_files_data=files,
            selected_files_data=files,
            locks_data={"two.mp3": {"album_artist": True}},
            track_paths=list(files),
        ))

        sync = next(item for item in plan.items if item.kind == "sync")
        self.assertEqual(sync.metadata["album"], "New")
        self.assertEqual(sync.metadata["date"], "2026")
        self.assertNotIn("album_artist", sync.metadata)

    def test_lock_does_not_block_the_current_file_direct_save(self):
        plan = build_save_plan(self._request(
            field_updates={"album": "New"},
            checked_fields=frozenset({"album"}),
            locks_data={"one.mp3": {"album": True}},
        ))

        self.assertEqual(plan.items[0].metadata, {"album": "New"})

    def test_primary_plan_maps_disc_fields_to_paired_cue(self):
        cue_sheet = {
            "path": "one.cue",
            "source_sha256": "cue-hash",
            "title": "Old Album",
            "performer": "Old Artist",
            "tracks": [],
        }
        plan = build_save_plan(self._request(
            field_updates={
                "album": "New Album",
                "album_artist": "New Artist",
                "title": "Track Title",
            },
            all_files_data={"one.mp3": {"album": "Old Album", "cue_sheet": cue_sheet}},
        ))

        item = plan.items[0]
        self.assertEqual(item.cue_path, "one.cue")
        self.assertEqual(item.expected_cue_hash, "cue-hash")
        self.assertEqual(item.cue_metadata, {
            "album": "New Album",
            "album_artist": "New Artist",
        })
        self.assertEqual(item.metadata["title"], "Track Title")

    def test_album_sync_plan_updates_paired_cue_disc_artist(self):
        files = {
            "one.flac": {
                "album": "Album", "album_artist": "Old Artist", "cover_data": b"cover",
                "cue_sheet": {"path": "one.cue", "source_sha256": "one-hash"},
            },
            "two.flac": {
                "album": "Album", "album_artist": "Other Artist", "cover_data": b"cover",
                "cue_sheet": {"path": "two.cue", "source_sha256": "two-hash"},
            },
        }

        plan = build_save_plan(self._request(
            selected_paths=["one.flac"],
            field_updates={"album_artist": "New Artist"},
            checked_fields=frozenset({"album_artist"}),
            all_files_data=files,
            selected_files_data={"one.flac": files["one.flac"]},
            track_paths=list(files),
        ))

        sync = next(item for item in plan.items if item.kind == "sync")
        self.assertEqual(sync.path, "two.flac")
        self.assertEqual(sync.cue_path, "two.cue")
        self.assertEqual(sync.expected_cue_hash, "two-hash")
        self.assertEqual(sync.cue_metadata, {
            "album": "Album",
            "album_artist": "New Artist",
        })


class MetadataSaveServiceTests(unittest.TestCase):
    def test_save_and_restore_update_cue_disc_metadata_with_conflict_check(self):
        with tempfile.TemporaryDirectory() as directory:
            audio_path = os.path.join(directory, "Disc.flac")
            cue_path = os.path.join(directory, "Disc.cue")
            with open(audio_path, "wb") as audio_file:
                audio_file.write(b"fake audio")
            original_cue = (
                'REM DISCID 12345678\n'
                'FILE "Disc.flac" WAVE\n'
                'TRACK 01 AUDIO\n'
                'TITLE "Track title"\n'
                'PERFORMER "Track performer"\n'
                'INDEX 01 00:00:00\n'
            ).encode("utf-8")
            with open(cue_path, "wb") as cue_file:
                cue_file.write(original_cue)

            class FakeTagger:
                values = {
                    audio_path: {"title": "Track title", "album": "", "album_artist": ""}
                }

                def __init__(self, path):
                    self.path = path

                def update_tags(self, metadata):
                    self.values[self.path].update(metadata)

                def read_tags(self):
                    return dict(self.values[self.path])

                def restore_managed_tags(self, snapshot):
                    self.values[self.path] = snapshot.restore_payload()

            from cue_sheet import read_cue_sheet

            cue = read_cue_sheet(cue_path, audio_path)
            plan = SavePlan((SaveItem(
                path=audio_path,
                metadata={"album_artist": "Album Artist"},
                cue_path=cue_path,
                cue_metadata={"album_artist": "Album Artist"},
                expected_cue_hash=cue["source_sha256"],
            ),))
            saved = MetadataSaveService(FakeTagger).execute(plan)

            self.assertEqual(saved.success_files, [audio_path])
            self.assertEqual(FakeTagger.values[audio_path]["album_artist"], "Album Artist")
            self.assertEqual(saved.saved_cue_sheets[audio_path]["performer"], "Album Artist")
            with open(cue_path, "rb") as cue_file:
                saved_cue = cue_file.read()
            self.assertEqual(saved.cue_changes[audio_path], (cue_path, original_cue, saved_cue))
            change = SavedFileChange(
                audio_path,
                ManagedMetadataSnapshot.from_metadata(saved.before_metadata[audio_path]),
                ManagedMetadataSnapshot.from_metadata(saved.saved_metadata[audio_path]),
                cue_path=cue_path,
                cue_before=original_cue,
                cue_after=saved_cue,
            )

            restored = MetadataRestoreService(FakeTagger).execute({audio_path: change})

            self.assertEqual(restored.success_files, [audio_path])
            self.assertEqual(FakeTagger.values[audio_path]["album_artist"], "")
            self.assertEqual(restored.restored_cue_sheets[audio_path]["performer"], "")
            with open(cue_path, "rb") as cue_file:
                self.assertEqual(cue_file.read(), original_cue)
            self.assertIn('PERFORMER "Track performer"', original_cue.decode("utf-8"))

            transaction = SavedMetadataTransaction.create([change])
            transaction.mark_restored([audio_path])
            redo = transaction.reversed("redo")
            redone = MetadataRestoreService(FakeTagger).execute(redo.changes)
            self.assertEqual(redone.success_files, [audio_path])
            self.assertEqual(FakeTagger.values[audio_path]["album_artist"], "Album Artist")
            self.assertEqual(redone.restored_cue_sheets[audio_path]["performer"], "Album Artist")
            with open(cue_path, "rb") as cue_file:
                self.assertEqual(cue_file.read(), saved_cue)

    def test_restore_refuses_to_overwrite_externally_changed_cue(self):
        with tempfile.TemporaryDirectory() as directory:
            audio_path = os.path.join(directory, "Disc.flac")
            cue_path = os.path.join(directory, "Disc.cue")
            with open(audio_path, "wb") as audio_file:
                audio_file.write(b"fake audio")
            with open(cue_path, "wb") as cue_file:
                cue_file.write(
                    b'FILE "Disc.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
                )

            class FakeTagger:
                value = {"title": "Saved", "album_artist": "Saved artist"}

                def __init__(self, _path):
                    pass

                def read_tags(self):
                    return dict(self.value)

                def restore_managed_tags(self, snapshot):
                    self.value = snapshot.restore_payload()

            before_cue = b'FILE "Disc.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
            after_cue = before_cue.replace(b"TRACK 01", b"TRACK 01") + b"REM SAVED\n"
            with open(cue_path, "wb") as cue_file:
                cue_file.write(after_cue)
            external_cue = after_cue + b"REM EXTERNAL change\n"
            with open(cue_path, "wb") as cue_file:
                cue_file.write(external_cue)
            change = SavedFileChange(
                audio_path,
                ManagedMetadataSnapshot(title="Before"),
                ManagedMetadataSnapshot(title="Saved", album_artist="Saved artist"),
                cue_path=cue_path,
                cue_before=before_cue,
                cue_after=after_cue,
            )

            result = MetadataRestoreService(FakeTagger).execute({audio_path: change})

            self.assertEqual(result.conflict_files, [cue_path])
            self.assertEqual(FakeTagger.value["title"], "Saved")
            with open(cue_path, "rb") as cue_file:
                self.assertEqual(cue_file.read(), external_cue)

    def test_save_refuses_stale_cue_before_writing_audio_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            audio_path = os.path.join(directory, "Disc.flac")
            cue_path = os.path.join(directory, "Disc.cue")
            with open(audio_path, "wb") as audio_file:
                audio_file.write(b"fake audio")
            with open(cue_path, "wb") as cue_file:
                cue_file.write(
                    b'FILE "Disc.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
                )
            from cue_sheet import read_cue_sheet
            cue = read_cue_sheet(cue_path, audio_path)

            class FakeTagger:
                values = {audio_path: {"title": "Original"}}
                writes = []

                def __init__(self, path):
                    self.path = path

                def update_tags(self, metadata):
                    self.writes.append(dict(metadata))
                    self.values[self.path].update(metadata)

                def read_tags(self):
                    return dict(self.values[self.path])

            with open(cue_path, "ab") as cue_file:
                cue_file.write(b"REM EXTERNAL change\n")

            result = MetadataSaveService(FakeTagger).execute(SavePlan((SaveItem(
                path=audio_path,
                metadata={"album_artist": "Artist"},
                cue_path=cue_path,
                cue_metadata={"album_artist": "Artist"},
                expected_cue_hash=cue["source_sha256"],
            ),)))

            self.assertEqual(result.success_files, [])
            self.assertEqual(result.failed_files, [cue_path])
            self.assertEqual(FakeTagger.writes, [])
            self.assertEqual(FakeTagger.values[audio_path]["title"], "Original")

    def test_save_rejects_overlong_cue_performer_before_writing_audio_tags(self):
        with tempfile.TemporaryDirectory() as directory:
            audio_path = os.path.join(directory, "Disc.flac")
            cue_path = os.path.join(directory, "Disc.cue")
            with open(audio_path, "wb") as audio_file:
                audio_file.write(b"fake audio")
            with open(cue_path, "wb") as cue_file:
                cue_file.write(
                    b'FILE "Disc.flac" WAVE\nTRACK 01 AUDIO\nINDEX 01 00:00:00\n'
                )
            from cue_sheet import read_cue_sheet
            cue = read_cue_sheet(cue_path, audio_path)

            class FakeTagger:
                writes = []

                def __init__(self, _path):
                    pass

                def update_tags(self, metadata):
                    self.writes.append(metadata)

                def read_tags(self):
                    return {"title": "Original"}

            result = MetadataSaveService(FakeTagger).execute(SavePlan((SaveItem(
                path=audio_path,
                metadata={"album_artist": "A" * 81},
                cue_path=cue_path,
                cue_metadata={"album_artist": "A" * 81},
                expected_cue_hash=cue["source_sha256"],
            ),)))

            self.assertEqual(result.failed_files, [cue_path])
            self.assertEqual(FakeTagger.writes, [])

    def test_failed_primary_cue_write_skips_dependent_album_sync(self):
        writes = []

        class FakeTagger:
            def __init__(self, path):
                self.path = path

            def update_tags(self, metadata):
                writes.append((self.path, dict(metadata)))

            def read_tags(self):
                return {"album": "Album"}

        with tempfile.TemporaryDirectory() as directory:
            primary_cue = os.path.join(directory, "primary.cue")
            sync_cue = os.path.join(directory, "sync.cue")
            for path in (primary_cue, sync_cue):
                with open(path, "wb") as cue_file:
                    cue_file.write(b"cue bytes")
            plan = SavePlan((
                SaveItem(
                    "primary.flac", {"album_artist": "Artist"},
                    cue_path=primary_cue, cue_metadata={"album_artist": "Artist"},
                ),
                SaveItem(
                    "sync.flac", {"album_artist": "Artist"}, kind="sync",
                    depends_on="primary.flac", cue_path=sync_cue,
                    cue_metadata={"album_artist": "Artist"},
                ),
            ))

            def prepare(cue_path, *_args):
                before = b"cue bytes"
                after = before + b"\nREM PREPARED\n"
                return before, after, {"performer": "Artist"}

            with patch(
                "metadata_save_service.prepare_cue_metadata", side_effect=prepare
            ), patch(
                "metadata_save_service.write_cue_metadata",
                side_effect=CueSheetError("CUE write failed"),
            ):
                result = MetadataSaveService(FakeTagger).execute(plan)

        self.assertEqual([path for path, _payload in writes], ["primary.flac"])
        self.assertEqual(result.success_files, ["primary.flac"])
        self.assertEqual(result.failed_files, [primary_cue])

    def test_service_passes_cover_data_to_tagger(self):
        writes = []

        class FakeTagger:
            def __init__(self, path):
                self.path = path

            def update_tags(self, metadata):
                writes.append(metadata)

            def read_tags(self):
                return {"title": "Title", "cover_data": b"cover"}

        plan = SavePlan((SaveItem(
            "one.mp3",
            {"title": "Title", "artist": "Artist", "album": "Album", "date": "2026"},
            cover_data=b"cover",
            write_cover=True,
        ),))
        result = MetadataSaveService(FakeTagger).execute(plan)

        self.assertEqual(result.success_files, ["one.mp3"])
        self.assertEqual(writes[0]["cover_data"], b"cover")
        self.assertEqual(result.saved_metadata["one.mp3"]["cover_data"], b"cover")

    def test_failures_do_not_stop_remaining_files(self):
        writes = []

        class FakeTagger:
            def __init__(self, path):
                self.path = path

            def update_tags(self, metadata):
                if self.path == "bad.flac":
                    raise OSError("write failed")
                writes.append((self.path, metadata))

            def read_tags(self):
                return {"path": self.path}

        plan = SavePlan((
            SaveItem("one.mp3", {"title": "One"}),
            SaveItem("bad.flac", {"title": "Bad"}),
            SaveItem("two.mp3", {"title": "Two"}),
        ))
        result = MetadataSaveService(FakeTagger).execute(plan)

        self.assertEqual(result.success_files, ["one.mp3", "two.mp3"])
        self.assertEqual(result.failed_files, ["bad.flac"])
        self.assertEqual(result.errors, {"bad.flac": "write failed"})
        self.assertEqual([path for path, _ in writes], ["one.mp3", "two.mp3"])

    def test_progress_callback_reports_each_attempted_item(self):
        progress = []

        class FakeTagger:
            def __init__(self, path):
                self.path = path

            def update_tags(self, metadata):
                pass

            def read_tags(self):
                return {"path": self.path}

        plan = SavePlan((
            SaveItem("one.mp3", {"title": "One"}),
            SaveItem("two.mp3", {"album": "Album"}, kind="sync", depends_on="one.mp3"),
        ))
        MetadataSaveService(FakeTagger).execute(
            plan,
            progress_callback=lambda current, total, item: progress.append((current, total, item.path, item.kind)),
        )

        self.assertEqual(progress, [
            (1, 2, "one.mp3", "primary"),
            (2, 2, "two.mp3", "sync"),
        ])


if __name__ == "__main__":
    unittest.main()
