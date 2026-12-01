import shutil
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TIT2, TXXX, TYER
from PIL import Image

from audio_tagger import AudioTagger
from cover_resize import resize_cover_to_jpeg
from metadata_save_service import MetadataRestoreService, MetadataSaveService
from undo_manager import ManagedMetadataSnapshot, SavedFileChange, SavedMetadataTransaction, UndoManager


def encode(image, format="PNG", **kwargs):
    output = BytesIO()
    image.save(output, format, **kwargs)
    return output.getvalue()


class CoverResizeTests(unittest.TestCase):
    def test_exact_size_with_centered_aspect_ratio_preserving_padding(self):
        cases = (
            ((300, 300), (230, 250), (0, 10, 230, 240)),
            ((300, 300), (250, 230), (10, 0, 240, 230)),
            ((400, 200), (250, 250), (0, 62, 250, 187)),
            ((1, 2000), (250, 250), (124, 0, 125, 250)),
        )
        for source_size, target_size, expected_bounds in cases:
            with self.subTest(source_size=source_size, target_size=target_size):
                source = encode(Image.new("RGB", source_size, "white"))
                data = resize_cover_to_jpeg(source, target_size)
                with Image.open(BytesIO(data)) as image:
                    self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", target_size))
                    self.assertFalse(image.info.get("progressive"))
                    bounds = image.convert("L").point(lambda value: 255 if value > 128 else 0).getbbox()
                    self.assertEqual(bounds, expected_bounds)

    def test_transparency_is_composited_onto_black(self):
        image = Image.new("RGBA", (40, 40), (255, 255, 255, 0))
        image.paste((255, 255, 255, 255), (10, 10, 30, 30))
        converted = resize_cover_to_jpeg(encode(image), (80, 80))
        with Image.open(BytesIO(converted)) as jpeg:
            self.assertEqual(jpeg.getpixel((4, 4)), (0, 0, 0))
            self.assertEqual(jpeg.getpixel((40, 40)), (255, 255, 255))

    def test_compatible_jpeg_is_reused_but_progressive_jpeg_is_reencoded(self):
        size = (230, 250)
        image = Image.new("RGB", size, "blue")
        baseline = encode(image, "JPEG")
        self.assertIs(resize_cover_to_jpeg(baseline, size), baseline)
        progressive = encode(image, "JPEG", progressive=True)
        result = resize_cover_to_jpeg(progressive, size)
        self.assertNotEqual(result, progressive)
        with Image.open(BytesIO(result)) as jpeg:
            self.assertFalse(jpeg.info.get("progressive"))

    def test_orientation_is_applied_before_fitting(self):
        source = Image.new("RGB", (40, 20), "white")
        exif = Image.Exif()
        exif[274] = 6
        data = resize_cover_to_jpeg(encode(source, "JPEG", exif=exif), (40, 40))
        with Image.open(BytesIO(data)) as image:
            self.assertEqual(image.getpixel((0, 20)), (0, 0, 0))
            self.assertEqual(image.getpixel((20, 0)), (255, 255, 255))
            self.assertIsNone(image.getexif().get(274))


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for real tag fixtures")
class RealCoverResizeTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.directory = Path(temp_dir.name)
        self.front = encode(Image.new("RGB", (460, 460), "blue"))
        self.other = encode(Image.new("RGB", (36, 24), "red"))

    def _audio(self, filename):
        path = self.directory / filename
        subprocess.run(
            [
                "ffmpeg", "-loglevel", "error", "-f", "lavfi",
                "-i", "anullsrc=r=44100:cl=stereo", "-t", "0.15", "-y", str(path),
            ],
            check=True,
        )
        return str(path)

    def _set_mp3_pictures(self, path, version):
        tags = ID3(path, translate=False)
        tags.add(TIT2(encoding=1, text=["Original title"]))
        tags.add(TXXX(encoding=1, desc="CUSTOM", text=["keep me"]))
        if version == 3:
            tags.add(TYER(encoding=1, text=["2026"]))
        tags.add(APIC(encoding=1, type=3, desc="Front", mime="image/png", data=self.front))
        tags.add(APIC(encoding=1, type=4, desc="Back", mime="image/png", data=self.other))
        tags.save(path, v2_version=version)

    def _assert_mp3_pictures(self, path, version, front_data, mime):
        tags = ID3(path, translate=False)
        self.assertEqual(tags.version[1], version)
        self.assertEqual(tags["TIT2"].text, ["Original title"])
        self.assertEqual(tags["TXXX:CUSTOM"].text, ["keep me"])
        if version == 3:
            self.assertEqual(str(tags["TYER"].text[0]), "2026")
        self.assertEqual((tags["APIC:Front"].mime, tags["APIC:Front"].data), (mime, front_data))
        self.assertEqual((tags["APIC:Back"].mime, tags["APIC:Back"].data), ("image/png", self.other))

    def test_mp3_versions_and_flac_preserve_secondary_images_and_support_undo_redo(self):
        versions = {self._audio("v23.mp3"): 3, self._audio("v24.MP3"): 4}
        for path, version in versions.items():
            self._set_mp3_pictures(path, version)

        flac_path = self._audio("with-cover.flac")
        flac = FLAC(flac_path)
        flac["custom"] = ["keep me"]
        for index, data in ((4, self.other), (3, self.front)):
            picture = Picture()
            picture.type = index
            picture.mime = "image/png"
            picture.data = data
            flac.add_picture(picture)
        flac.save()

        size = (230, 250)
        paths = {*versions, flac_path}
        original_files = {path: Path(path).read_bytes() for path in paths}
        service = MetadataSaveService()
        preview = service.prepare_cover_resize(str(self.directory), size)
        self.assertEqual({item.path for item in preview.plan.items}, paths, preview.errors)
        for path, original in original_files.items():
            self.assertEqual(Path(path).read_bytes(), original)

        result = service.execute(preview.plan)
        self.assertEqual(set(result.success_files), paths, result.errors)
        jpeg = resize_cover_to_jpeg(self.front, size)
        for path, version in versions.items():
            self._assert_mp3_pictures(path, version, jpeg, "image/jpeg")
        flac = FLAC(flac_path)
        self.assertEqual(flac["custom"], ["keep me"])
        back, front = flac.pictures
        self.assertEqual((back.type, back.data), (4, self.other))
        self.assertEqual((front.type, front.data, front.mime), (3, jpeg, "image/jpeg"))
        self.assertEqual((front.width, front.height, front.depth, front.colors), (*size, 24, 0))

        transaction = SavedMetadataTransaction.create(
            SavedFileChange(
                path,
                ManagedMetadataSnapshot.from_metadata(result.before_metadata[path]),
                ManagedMetadataSnapshot.from_metadata(result.saved_metadata[path]),
                cover_only=True,
            )
            for path in result.success_files
        )
        manager = UndoManager(max_bytes=preview.undo_bytes)
        manager.push(transaction)
        self.assertIs(manager.peek(), transaction)
        self.assertEqual(manager.memory_bytes, preview.undo_bytes)
        restore = MetadataRestoreService().execute(transaction.changes)
        self.assertEqual(set(restore.success_files), {*versions, flac_path}, restore.errors)
        for path, version in versions.items():
            self._assert_mp3_pictures(path, version, self.front, "image/png")
        self.assertEqual([picture.data for picture in FLAC(flac_path).pictures], [self.other, self.front])

        transaction.mark_restored(restore.success_files)
        redo = MetadataRestoreService().execute(transaction.reversed("redo").changes)
        self.assertEqual(set(redo.success_files), {*versions, flac_path}, redo.errors)
        for path, version in versions.items():
            self._assert_mp3_pictures(path, version, jpeg, "image/jpeg")

    def test_batch_skips_missing_and_compatible_covers_and_continues_on_failure(self):
        plain = Path(self._audio("no-cover.mp3"))
        compatible = Path(self._audio("already-good.flac"))
        fixable = Path(self._audio("z-resize.mp3"))
        corrupt = Path(self._audio("broken-cover.mp3"))
        nested = self.directory / "nested"
        nested.mkdir()
        nested_path = nested / "inside.mp3"

        size = (250, 230)
        jpeg = resize_cover_to_jpeg(self.front, size)
        AudioTagger(str(compatible)).update_tags({"cover_data": jpeg})
        AudioTagger(str(fixable)).update_tags({"cover_data": self.front})
        AudioTagger(str(corrupt)).update_tags({"cover_data": b"invalid image"})
        shutil.copyfile(fixable, nested_path)
        original = {
            path: path.read_bytes() for path in (plain, compatible, fixable, corrupt, nested_path)
        }

        service = MetadataSaveService()
        preview = service.prepare_cover_resize(str(self.directory), size)

        self.assertEqual(list(preview.errors), [str(corrupt)])
        self.assertEqual((preview.no_cover_count, preview.compatible_count), (1, 1))
        for path, data in original.items():
            self.assertEqual(path.read_bytes(), data)

        added_later = Path(self._audio("added-after-preview.mp3"))
        shutil.copyfile(fixable, added_later)
        original[added_later] = added_later.read_bytes()
        result = service.execute(preview.plan)

        self.assertEqual(result.success_files, [str(fixable)], result.errors)
        self.assertEqual(result.failed_files, [])
        self.assertEqual(AudioTagger(str(fixable)).read_cover(), (jpeg, "image/jpeg"))
        for path, data in original.items():
            if path != fixable:
                self.assertEqual(path.read_bytes(), data)

    def test_cover_changed_between_scan_and_save_is_preserved(self):
        path = self._audio("changed.mp3")
        AudioTagger(path).update_tags({"cover_data": self.front})
        service = MetadataSaveService()
        preview = service.prepare_cover_resize(str(self.directory), (230, 250))
        AudioTagger(path).update_tags({"cover_data": self.other})
        external_version = Path(path).read_bytes()

        result = service.execute(preview.plan)

        self.assertEqual(result.success_files, [])
        self.assertEqual(result.failed_files, [path])
        self.assertEqual(Path(path).read_bytes(), external_version)

    def test_text_tags_changed_after_preview_prevent_write_for_that_file_only(self):
        changed = self._audio("changed.mp3")
        unchanged = self._audio("unchanged.flac")
        for path in (changed, unchanged):
            AudioTagger(path).update_tags({"title": "Original", "cover_data": self.front})
        service = MetadataSaveService()
        preview = service.prepare_cover_resize(str(self.directory), (230, 250))
        AudioTagger(changed).update_tags({"title": "External edit"})
        external_version = Path(changed).read_bytes()

        result = service.execute(preview.plan)

        self.assertEqual(result.success_files, [unchanged], result.errors)
        self.assertEqual(result.failed_files, [changed])
        self.assertEqual(Path(changed).read_bytes(), external_version)
