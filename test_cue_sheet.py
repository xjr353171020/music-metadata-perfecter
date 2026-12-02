import os
import tempfile
import unittest

from cue_sheet import CueSheetError, read_cue_sheet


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


if __name__ == "__main__":
    unittest.main()
