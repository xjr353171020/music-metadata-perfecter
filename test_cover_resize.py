import shutil
import subprocess
import tempfile
import unittest
from io import BytesIO
from unittest.mock import patch
from pathlib import Path

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TIT2, TXXX, TYER
from PIL import Image, features

from audio_tagger import AudioTagger, FLAC_MAX_METADATA_BLOCK_SIZE
from cover_resize import _encode_flac_jpeg, fit_cover_for_flac, resize_cover_to_jpeg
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

    @unittest.skipUnless(features.check("webp"), "Pillow WebP support is required")
    def test_format_only_converts_webp_without_resizing(self):
        size = (480, 180)
        source = Image.new("RGBA", size, (255, 255, 255, 0))
        source.paste((255, 255, 255, 255), (80, 40, 400, 140))
        data = resize_cover_to_jpeg(encode(source, "WEBP", lossless=True), None)
        with Image.open(BytesIO(data)) as jpeg:
            self.assertEqual((jpeg.format, jpeg.mode, jpeg.size), ("JPEG", "RGB", size))
            self.assertFalse(jpeg.info.get("progressive"))
            self.assertEqual(jpeg.getpixel((10, 10)), (0, 0, 0))
            self.assertEqual(jpeg.getpixel((240, 90)), (255, 255, 255))

    def test_format_only_keeps_compatible_jpeg_bytes_and_normalizes_orientation(self):
        source = Image.new("RGB", (80, 40), "white")
        baseline = encode(source, "JPEG")
        self.assertIs(resize_cover_to_jpeg(baseline, None), baseline)

        exif = Image.Exif()
        exif[274] = 6
        data = resize_cover_to_jpeg(encode(source, "JPEG", exif=exif), None)
        with Image.open(BytesIO(data)) as jpeg:
            self.assertEqual(jpeg.size, (40, 80))
            self.assertIsNone(jpeg.getexif().get(274))


class FlacCoverLimitTests(unittest.TestCase):
    def _picture_block(self, data, mime="image/jpeg"):
        picture = Picture()
        picture.type = 3
        picture.mime = mime
        picture.desc = "Cover"
        picture.data = data
        return picture

    def test_jpeg_encoder_retries_without_optimization_after_pillow_error(self):
        image = Image.effect_noise((24, 24), 20).convert("RGB")
        original_save = image.save
        optimize_options = []

        def save_with_optimized_failure(output, image_format, **options):
            optimize_options.append(options.get("optimize"))
            if options.get("optimize"):
                output.write(b"partial encoder output")
                raise OSError("broken data stream when writing image file")
            return original_save(output, image_format, **options)

        with patch.object(image, "save", side_effect=save_with_optimized_failure):
            result = _encode_flac_jpeg(image, 90, None)

        self.assertEqual(optimize_options, [True, False])
        with Image.open(BytesIO(result)) as saved:
            self.assertEqual((saved.format, saved.mode, saved.size), ("JPEG", "RGB", image.size))

    def test_cover_within_flac_limit_keeps_original_bytes(self):
        original = encode(Image.new("RGB", (120, 120), "blue"))
        self.assertIs(fit_cover_for_flac(original, FLAC_MAX_METADATA_BLOCK_SIZE), original)

    def test_oversized_png_keeps_dimensions_and_finds_fitting_jpeg_quality(self):
        image = Image.effect_noise((256, 256), 100).convert("RGB")
        original = encode(image)
        max_block_size = 60_000

        result = fit_cover_for_flac(original, max_block_size)
        picture = self._picture_block(result)

        with Image.open(BytesIO(result)) as saved:
            self.assertEqual((saved.format, saved.mode, saved.size), ("JPEG", "RGB", image.size))
        self.assertLessEqual(len(picture.write()), max_block_size)
        Picture._writeblock(picture)

    def test_cover_is_downscaled_only_when_minimum_quality_cannot_fit(self):
        image = Image.effect_noise((512, 512), 100).convert("RGB")
        original = encode(image)
        max_block_size = 10_000

        result = fit_cover_for_flac(original, max_block_size)
        picture = self._picture_block(result)

        with Image.open(BytesIO(result)) as saved:
            self.assertEqual(saved.format, "JPEG")
            self.assertLess(saved.width, image.width)
            self.assertLess(saved.height, image.height)
        self.assertLessEqual(len(picture.write()), max_block_size)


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

    def _set_mp3_pictures(self, path, version, front_mime="image/png"):
        tags = ID3(path, translate=False)
        tags.add(TIT2(encoding=1, text=["Original title"]))
        tags.add(TXXX(encoding=1, desc="CUSTOM", text=["keep me"]))
        if version == 3:
            tags.add(TYER(encoding=1, text=["2026"]))
        tags.add(APIC(encoding=1, type=3, desc="Front", mime=front_mime, data=self.front))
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

    def test_flac_undo_and_redo_after_auto_compressing_cover(self):
        path = self._audio("over-limit-cover-undo.flac")
        tagger = AudioTagger(path)
        before = ManagedMetadataSnapshot.from_metadata(tagger.read_managed_tags())
        image = Image.effect_noise((256, 256), 100).convert("RGB")
        original = encode(image)

        with patch("audio_tagger.FLAC_MAX_METADATA_BLOCK_SIZE", 60_000):
            tagger.update_tags({"title": "Undoable cover", "cover_data": original})
            after = ManagedMetadataSnapshot.from_metadata(tagger.read_managed_tags())
            changes = {path: SavedFileChange(path, before, after)}
            restored = MetadataRestoreService().execute(changes)

        self.assertEqual(restored.success_files, [path], restored.errors)
        self.assertIsNone(AudioTagger(path).read_cover()[0])

        redo = MetadataRestoreService().execute(SavedMetadataTransaction.create(
            [SavedFileChange(path, after, before)]
        ).changes)
        self.assertEqual(redo.success_files, [path], redo.errors)
        data, mime = AudioTagger(path).read_cover()
        self.assertEqual(mime, "image/jpeg")
        self.assertEqual(data, after.cover_data)

    def test_flac_save_auto_compresses_over_limit_cover(self):
        path = self._audio("over-limit-cover.flac")
        image = Image.effect_noise((256, 256), 100).convert("RGB")
        original = encode(image)

        with patch("audio_tagger.FLAC_MAX_METADATA_BLOCK_SIZE", 60_000):
            AudioTagger(path).update_tags({"title": "Saved with cover", "cover_data": original})

        saved_data, mime = AudioTagger(path).read_cover()
        self.assertEqual(mime, "image/jpeg")
        with Image.open(BytesIO(saved_data)) as saved:
            self.assertEqual((saved.format, saved.size), ("JPEG", image.size))
        flac = FLAC(path)
        self.assertEqual(flac["title"], ["Saved with cover"])
        self.assertLessEqual(len(flac.pictures[0].write()), FLAC_MAX_METADATA_BLOCK_SIZE)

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

    @unittest.skipUnless(features.check("webp"), "Pillow WebP support is required")
    def test_format_only_handles_real_webp_and_png_covers_with_undo(self):
        mp3_path = self._audio("webp.mp3")
        flac_path = self._audio("png.flac")
        jpg_path = self._audio("already-jpg.flac")
        mp3_size, flac_size = (420, 180), (180, 420)
        self.front = encode(Image.new("RGB", mp3_size, "blue"), "WEBP", lossless=True)
        self._set_mp3_pictures(mp3_path, 3, front_mime="image/webp")
        png = encode(Image.new("RGB", flac_size, "green"))
        AudioTagger(flac_path).update_tags({"title": "Keep FLAC title", "cover_data": png})
        jpg = encode(Image.new("RGB", (301, 151), "red"), "JPEG")
        AudioTagger(jpg_path).update_tags({"cover_data": jpg})
        originals = {path: Path(path).read_bytes() for path in (mp3_path, flac_path, jpg_path)}

        service = MetadataSaveService()
        preview = service.prepare_cover_resize(str(self.directory), None)
        self.assertIsNone(preview.target_size)
        self.assertEqual(preview.compatible_count, 1)
        self.assertEqual({item.path for item in preview.plan.items}, {mp3_path, flac_path}, preview.errors)
        for path, data in originals.items():
            self.assertEqual(Path(path).read_bytes(), data)

        result = service.execute(preview.plan)
        self.assertEqual(set(result.success_files), {mp3_path, flac_path}, result.errors)
        for path, size in ((mp3_path, mp3_size), (flac_path, flac_size)):
            data, mime = AudioTagger(path).read_cover()
            self.assertEqual(mime, "image/jpeg")
            with Image.open(BytesIO(data)) as image:
                self.assertEqual((image.format, image.mode, image.size), ("JPEG", "RGB", size))
        self._assert_mp3_pictures(mp3_path, 3, result.saved_metadata[mp3_path]["cover_data"], "image/jpeg")
        self.assertEqual(FLAC(flac_path)["title"], ["Keep FLAC title"])
        self.assertEqual(Path(jpg_path).read_bytes(), originals[jpg_path])

        changes = {
            path: SavedFileChange(
                path,
                ManagedMetadataSnapshot.from_metadata(result.before_metadata[path]),
                ManagedMetadataSnapshot.from_metadata(result.saved_metadata[path]),
                cover_only=True,
            )
            for path in result.success_files
        }
        restored = MetadataRestoreService().execute(changes)
        self.assertEqual(set(restored.success_files), set(changes), restored.errors)
        self._assert_mp3_pictures(mp3_path, 3, self.front, "image/webp")
        self.assertEqual(AudioTagger(flac_path).read_cover(), (png, "image/png"))
