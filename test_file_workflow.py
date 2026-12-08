import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from file_workflow import (
    _converter_batches, clean_lrc_files, convert_ncm_files, list_ncm_files,
    move_audio_files,
)


class FileWorkflowTests(unittest.TestCase):
    def test_workflows_use_the_literal_configured_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            selected, sibling = root / "set[1]", root / "set1"
            target = root / "library"
            for directory in (selected, sibling):
                directory.mkdir()
                for name in ("song.mp3", "song.lrc", "song.ncm"):
                    (directory / name).write_text(directory.name)
            (selected / "folder.flac").mkdir()

            self.assertEqual(list_ncm_files(selected), [str(selected / "song.ncm")])
            moved, message = move_audio_files(selected, target)
            self.assertTrue(moved, message)
            self.assertEqual((target / "song.mp3").read_text(), selected.name)
            self.assertTrue((selected / "folder.flac").is_dir())
            self.assertTrue((sibling / "song.mp3").is_file())
            clean_lrc_files([selected])
            self.assertFalse((selected / "song.lrc").exists())
            self.assertTrue((sibling / "song.lrc").is_file())

    def test_empty_source_does_not_move_files_from_working_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("file_workflow.glob.iglob") as scan:
                moved, _ = move_audio_files("", root / "library")
            self.assertFalse(moved)
            scan.assert_not_called()

    def test_move_to_equivalent_directory_preserves_filenames(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "child").mkdir()
            (root / "song.mp3").touch()
            moved, message = move_audio_files(root, root / "child" / "..")
            self.assertFalse(moved, message)
            self.assertEqual(list(root.glob("*.mp3")), [root / "song.mp3"])

    def test_move_with_missing_or_invalid_target_preserves_source(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            song = root / "song.mp3"
            song.touch()
            for target in ("", song / "library"):
                with self.subTest(target=target):
                    moved, message = move_audio_files(root, target)
                    self.assertFalse(moved, message)
                    self.assertTrue(song.is_file())

    def test_move_reports_partial_and_total_failure_and_refreshes_only_after_move(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            library = root / "library"
            (root / "available.flac").touch()
            (root / "locked.mp3").touch()
            real_move = shutil.move

            def move_unlocked(source, target):
                if Path(source).name == "locked.mp3":
                    raise PermissionError("locked")
                return real_move(source, target)

            with patch("file_workflow.shutil.move", side_effect=move_unlocked):
                moved, message = move_audio_files(root, library)
                self.assertTrue(moved)
                self.assertIn("已移动 1 个文件，1 个移动失败", message)
                self.assertIn("locked.mp3", message)
                self.assertTrue((library / "available.flac").is_file())
                moved, message = move_audio_files(root, library)
                self.assertFalse(moved)
                self.assertIn("已移动 0 个文件，1 个移动失败", message)
                self.assertTrue((root / "locked.mp3").is_file())

    def test_convert_passes_multiple_ncm_files_to_one_process(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = []
            for name in ("one.ncm", "two.ncm", "three.ncm"):
                path = os.path.join(directory, name)
                open(path, "wb").close()
                paths.append(path)
            converter = os.path.join(directory, "Ncm拖一拖.exe")
            open(converter, "wb").close()

            with patch(
                "file_workflow.get_bundled_exe_path", return_value=converter
            ), patch("file_workflow.subprocess.run") as run:
                success, message = convert_ncm_files(directory)

        self.assertTrue(success)
        self.assertIn("3", message)
        run.assert_called_once_with(
            [converter, *sorted(paths, key=lambda path: os.path.basename(path).casefold())],
            check=True,
            cwd=directory,
        )

    def test_converter_batches_only_split_when_command_line_is_too_long(self):
        converter = r"C:\tool.exe"
        files = [rf"C:\music\{'x' * 20}-{index}.ncm" for index in range(4)]

        batches = _converter_batches(converter, files, limit=75)

        self.assertGreater(len(batches), 1)
        self.assertEqual([path for batch in batches for path in batch], files)


if __name__ == "__main__":
    unittest.main()
