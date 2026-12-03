import os
import tempfile
import unittest

from cue_sheet import (
    CueSheetError,
    prepare_cue_metadata,
    read_cue_sheet,
    write_cue_metadata,
)


class CueSheetTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.cue_path = os.path.join(self.temp_dir.name, "disc.cue")
        self.audio_path = os.path.join(self.temp_dir.name, "Disc.FLAC")

    def tearDown(self):
        self.temp_dir.cleanup()

    def _write_cue(self, content, encoding="utf-8"):
        with open(self.cue_path, "wb") as target:
            target.write(content.encode(encoding))

    def test_reads_album_tracks_offsets_and_utf8_bom(self):
        self._write_cue(
            '\ufeffFILE "Disc.flac" WAVE\n'
            '  TITLE "专辑名称"\n'
            '  PERFORMER "合辑艺人"\n'
            '  REM GENRE "古典"\n'
            '  REM DATE 2024\n'
            '  TRACK 01 AUDIO\n'
            '    TITLE "第一首"\n'
            '    INDEX 00 00:00:00\n'
            '    INDEX 01 00:00:37\n'
            '  TRACK 02 AUDIO\n'
            '    TITLE "第二首"\n'
            '    PERFORMER "独唱者"\n'
            '    INDEX 01 00:30:00\n'
        )

        result = read_cue_sheet(self.cue_path, self.audio_path)

        self.assertEqual(result["title"], "专辑名称")
        self.assertEqual(result["performer"], "合辑艺人")
        self.assertEqual(result["genre"], "古典")
        self.assertEqual(result["date"], "2024")
        self.assertEqual(result["tracks"], [
            {
                "number": 1,
                "title": "第一首",
                "performer": "合辑艺人",
                "start_ms": 493,
                "end_ms": 30000,
            },
            {
                "number": 2,
                "title": "第二首",
                "performer": "独唱者",
                "start_ms": 30000,
                "end_ms": None,
            },
        ])

    def test_falls_back_to_gb18030_for_legacy_chinese_sheet(self):
        self._write_cue(
            'FILE "Disc.flac" WAVE\n'
            'TITLE "专辑"\n'
            'TRACK 01 AUDIO\n'
            'TITLE "歌曲"\n'
            'INDEX 01 00:00:00\n',
            "gb18030",
        )

        result = read_cue_sheet(self.cue_path, self.audio_path)

        self.assertEqual(result["title"], "专辑")
        self.assertEqual(result["tracks"][0]["title"], "歌曲")

    def test_rejects_wrong_audio_reference_and_multi_file_sheets(self):
        self._write_cue(
            'FILE "other.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n'
        )
        with self.assertRaisesRegex(CueSheetError, "不匹配"):
            read_cue_sheet(self.cue_path, self.audio_path)

        self._write_cue(
            'FILE "subfolder/Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n'
        )
        with self.assertRaisesRegex(CueSheetError, "不匹配"):
            read_cue_sheet(self.cue_path, self.audio_path)

        self._write_cue(
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n'
            'FILE "other.flac" WAVE\n'
            'TRACK 02 AUDIO\n'
            'INDEX 01 00:30:00\n'
        )
        with self.assertRaisesRegex(CueSheetError, "单个音频文件"):
            read_cue_sheet(self.cue_path, self.audio_path)

    def test_rejects_invalid_cd_frame_timestamp(self):
        self._write_cue(
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:75\n'
        )

        with self.assertRaisesRegex(CueSheetError, "超出范围"):
            read_cue_sheet(self.cue_path, self.audio_path)

    def test_writes_disc_fields_before_file_and_preserves_track_structure(self):
        original = (
            'REM DISCID 12345678\r\n'
            'FILE "Disc.flac" WAVE\r\n'
            'TITLE "Legacy disc title"\r\n'
            'PERFORMER "Legacy disc performer"\r\n'
            'TRACK 01 AUDIO\r\n'
            'TITLE "Track title"\r\n'
            'PERFORMER "Track performer"\r\n'
            'INDEX 01 00:00:00\r\n'
        ).encode("utf-8")
        with open(self.cue_path, "wb") as target:
            target.write(original)
        current = read_cue_sheet(self.cue_path, self.audio_path)

        before, after, updated = write_cue_metadata(
            self.cue_path,
            self.audio_path,
            {
                "album": "New Disc Title",
                "album_artist": "New Disc Performer",
                "genre": "Progressive Rock",
                "date": "2026",
            },
            current["source_sha256"],
        )

        saved_text = after.decode("utf-8")
        header, track_body = saved_text.split("TRACK 01 AUDIO", 1)
        self.assertLess(header.index("TITLE \"New Disc Title\""), header.index("FILE"))
        self.assertLess(header.index("PERFORMER \"New Disc Performer\""), header.index("FILE"))
        self.assertIn('REM GENRE "Progressive Rock"', header)
        self.assertIn("REM DATE 2026", header)
        self.assertIn("REM DISCID 12345678", header)
        self.assertIn('TITLE "Track title"', track_body)
        self.assertIn('PERFORMER "Track performer"', track_body)
        self.assertIn("INDEX 01 00:00:00", track_body)
        self.assertEqual(updated["title"], "New Disc Title")
        self.assertEqual(updated["performer"], "New Disc Performer")
        self.assertEqual(updated["genre"], "Progressive Rock")
        self.assertEqual(updated["date"], "2026")
        self.assertEqual(before, original)
        self.assertEqual(_read_bytes_for_test(self.cue_path), after)

    def test_clears_disc_performer_without_removing_track_performers(self):
        self._write_cue(
            'PERFORMER "Album Artist"\n'
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'TITLE "Track"\n'
            'PERFORMER "Track Artist"\n'
            'INDEX 01 00:00:00\n'
        )
        current = read_cue_sheet(self.cue_path, self.audio_path)

        _before, after, updated = write_cue_metadata(
            self.cue_path,
            self.audio_path,
            {"album_artist": ""},
            current["source_sha256"],
        )

        saved_text = after.decode("utf-8")
        self.assertNotIn('PERFORMER "Album Artist"', saved_text)
        self.assertIn('PERFORMER "Track Artist"', saved_text)
        self.assertEqual(updated["performer"], "")
        self.assertEqual(updated["tracks"][0]["performer"], "Track Artist")

    def test_writes_legacy_chinese_cue_in_original_encoding(self):
        self._write_cue(
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n',
            "gb18030",
        )
        original = _read_bytes_for_test(self.cue_path)
        current = read_cue_sheet(self.cue_path, self.audio_path)

        _before, after, updated = write_cue_metadata(
            self.cue_path,
            self.audio_path,
            {"album_artist": "专辑艺人"},
            current["source_sha256"],
        )

        self.assertEqual(after.decode("gb18030"), _read_bytes_for_test(self.cue_path).decode("gb18030"))
        self.assertNotEqual(after, original)
        self.assertEqual(updated["performer"], "专辑艺人")

    def test_saving_unchanged_disc_values_does_not_reformat_the_cue(self):
        original = (
            'PERFORMER Solo\n'
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n'
        ).encode("utf-8")
        with open(self.cue_path, "wb") as target:
            target.write(original)
        current = read_cue_sheet(self.cue_path, self.audio_path)

        before, after, _updated = write_cue_metadata(
            self.cue_path,
            self.audio_path,
            {"album_artist": "Solo"},
            current["source_sha256"],
        )

        self.assertEqual(before, original)
        self.assertEqual(after, original)
        self.assertEqual(_read_bytes_for_test(self.cue_path), original)

    def test_rejects_external_edit_since_load(self):
        self._write_cue(
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n'
        )
        current = read_cue_sheet(self.cue_path, self.audio_path)
        with open(self.cue_path, "ab") as target:
            target.write(b"REM EXTERNAL edit\n")
        external_bytes = _read_bytes_for_test(self.cue_path)

        with self.assertRaisesRegex(CueSheetError, "外部修改"):
            write_cue_metadata(
                self.cue_path,
                self.audio_path,
                {"album_artist": "Artist"},
                current["source_sha256"],
            )

        self.assertEqual(_read_bytes_for_test(self.cue_path), external_bytes)

    def test_rejects_disc_text_longer_than_cue_cd_text_limit(self):
        self._write_cue(
            'FILE "Disc.flac" WAVE\n'
            'TRACK 01 AUDIO\n'
            'INDEX 01 00:00:00\n'
        )
        current = read_cue_sheet(self.cue_path, self.audio_path)

        with self.assertRaisesRegex(CueSheetError, "80 个字符"):
            prepare_cue_metadata(
                self.cue_path,
                self.audio_path,
                {"album_artist": "A" * 81},
                current["source_sha256"],
            )


def _read_bytes_for_test(path):
    with open(path, "rb") as source:
        return source.read()


if __name__ == "__main__":
    unittest.main()
