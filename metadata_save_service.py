"""Filesystem execution for a previously calculated metadata save plan."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Any, Callable, Mapping

from audio_tagger import AudioTagger
from cover_resize import resize_cover_to_jpeg
from file_workflow import list_audio_files
from save_plan import SaveItem, SavePlan
from undo_manager import (
    ManagedMetadataSnapshot,
    SavedFileChange,
    SavedMetadataTransaction,
    UndoManager,
)


@dataclass
class SaveResult:
    success_files: list[str] = field(default_factory=list)
    failed_files: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    saved_metadata: dict[str, dict[str, Any]] = field(default_factory=dict)
    successful_items: list[SaveItem] = field(default_factory=list)
    failed_items: list[SaveItem] = field(default_factory=list)
    before_metadata: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class CoverResizeResult:
    """Compatibility result for non-UI callers that execute a prepared batch."""

    saved: SaveResult
    no_cover_count: int
    compatible_count: int


@dataclass(frozen=True)
class CoverResizePreview:
    """The check results and the exact plan eligible for confirmation."""

    directory: str
    target_size: tuple[int, int] | None
    plan: SavePlan
    errors: Mapping[str, str]
    no_cover_count: int
    compatible_count: int
    undo_bytes: int


@dataclass
class RestoreResult:
    success_files: list[str] = field(default_factory=list)
    failed_files: list[str] = field(default_factory=list)
    conflict_files: list[str] = field(default_factory=list)
    errors: dict[str, str] = field(default_factory=dict)
    restored_metadata: dict[str, dict[str, Any]] = field(default_factory=dict)


class MetadataSaveService:
    """Execute a save plan without any dependency on Qt or editor state."""

    def __init__(self, tagger_factory: Callable[[str], Any] = AudioTagger):
        self._tagger_factory = tagger_factory

    @staticmethod
    def _read_managed(tagger):
        reader = getattr(tagger, "read_managed_tags", tagger.read_tags)
        return reader()

    def prepare_cover_resize(
        self,
        directory: str,
        target_size: tuple[int, int] | None,
        progress_callback: Callable[[int, int, str, str], None] | None = None,
    ) -> CoverResizePreview:
        """Prepare a read-only batch; None converts to JPEG without resizing."""
        paths = list_audio_files(directory)
        items = []
        changes = []
        errors = {}
        no_cover_count = compatible_count = 0
        for current, path in enumerate(paths, start=1):
            if progress_callback:
                progress_callback(current, len(paths), path, "cover_scan")
            try:
                tagger = self._tagger_factory(path)
                cover, mime = tagger.read_cover()
                if cover is None:
                    no_cover_count += 1
                    continue
                jpeg = resize_cover_to_jpeg(cover, target_size)
                if jpeg == cover and mime.lower() == "image/jpeg":
                    compatible_count += 1
                    continue
                before = ManagedMetadataSnapshot.from_metadata(self._read_managed(tagger))
                if before.cover_data != cover:
                    raise ValueError("内嵌封面在检查期间已被修改")
                item = SaveItem(
                    path=path, metadata={}, cover_data=jpeg, write_cover=True,
                    kind="cover_resize",
                    expected_cover_hash=sha256(cover).hexdigest(),
                    expected_metadata_fingerprint=before.fingerprint(),
                )
                changes.append(SavedFileChange(
                    path, before, replace(before, cover_data=jpeg), cover_only=True,
                ))
                items.append(item)
            except Exception as exc:
                errors[path] = str(exc)

        undo_bytes = (
            UndoManager.estimate_saved_transaction_bytes(SavedMetadataTransaction.create(changes))
            if changes else 0
        )
        return CoverResizePreview(
            directory, target_size, SavePlan(tuple(items)), errors,
            no_cover_count, compatible_count, undo_bytes,
        )

    def execute_cover_resize(
        self,
        directory: str,
        target_size: tuple[int, int],
        progress_callback: Callable[[int, int, str, str], None] | None = None,
    ) -> CoverResizeResult:
        """Execute the legacy low-level path; the UI always confirms first."""
        preview = self.prepare_cover_resize(directory, target_size, progress_callback)

        def report_write(current, total, item):
            if progress_callback:
                progress_callback(current, total, item.path, item.kind)

        saved = self.execute(preview.plan, progress_callback=report_write)
        saved.failed_files.extend(preview.errors)
        saved.errors.update(preview.errors)
        return CoverResizeResult(
            saved, preview.no_cover_count, preview.compatible_count,
        )

    def execute(
        self,
        plan: SavePlan,
        progress_callback: Callable[[int, int, SaveItem], None] | None = None,
    ) -> SaveResult:
        """Execute a plan and optionally report each attempted write.

        The callback deliberately stays framework-agnostic so this service can
        still be used by tests and non-Qt callers.
        """
        result = SaveResult()
        successful_paths: set[str] = set()
        total = len(plan.items)

        taggers: dict[str, Any] = {}
        capture_errors: dict[str, str] = {}
        for item in plan.items:
            if item.path in taggers or item.path in capture_errors:
                continue
            try:
                tagger = self._tagger_factory(item.path)
                result.before_metadata[item.path] = self._read_managed(tagger)
                taggers[item.path] = tagger
            except Exception as exc:
                capture_errors[item.path] = f"Unable to capture pre-save snapshot: {exc}"

        for current, item in enumerate(plan.items, start=1):
            if progress_callback:
                progress_callback(current, total, item)

            if item.depends_on and item.depends_on not in successful_paths:
                continue

            if item.path in capture_errors:
                result.failed_files.append(item.path)
                result.errors[item.path] = capture_errors[item.path]
                result.failed_items.append(item)
                continue

            payload = dict(item.metadata)
            if item.write_cover:
                payload["cover_data"] = item.cover_data

            try:
                tagger = taggers[item.path]
                if item.kind == "cover_resize":
                    before = ManagedMetadataSnapshot.from_metadata(result.before_metadata[item.path])
                    if (
                        item.expected_metadata_fingerprint is not None
                        and before.fingerprint() != item.expected_metadata_fingerprint
                    ) or (
                        item.expected_metadata_fingerprint is None
                        and item.expected_cover_hash is not None
                        and sha256(before.cover_data or b"").hexdigest() != item.expected_cover_hash
                    ):
                        raise ValueError("内嵌封面或受管标签在检查后已被修改")
                    tagger.replace_cover_data(item.cover_data, before.cover_data)
                else:
                    tagger.update_tags(payload)
                saved = self._read_managed(tagger)
                if item.kind == "cover_resize" and saved.get("cover_data") != item.cover_data:
                    raise OSError("写入后的封面与目标图像不一致")
                result.saved_metadata[item.path] = saved
            except Exception as exc:
                result.failed_files.append(item.path)
                result.errors[item.path] = str(exc)
                result.failed_items.append(item)
                continue

            successful_paths.add(item.path)
            result.success_files.append(item.path)
            result.successful_items.append(item)

        return result


class MetadataRestoreService:
    """Restore managed snapshots while detecting later external changes."""

    def __init__(self, tagger_factory: Callable[[str], Any] = AudioTagger):
        self._tagger_factory = tagger_factory

    @staticmethod
    def _read_managed(tagger):
        reader = getattr(tagger, "read_managed_tags", tagger.read_tags)
        return reader()

    def execute(
        self,
        changes: Mapping[str, SavedFileChange],
        progress_callback: Callable[[int, int, SavedFileChange], None] | None = None,
    ) -> RestoreResult:
        result = RestoreResult()
        pending = list(changes.values())
        total = len(pending)
        for current, change in enumerate(pending, start=1):
            if progress_callback:
                progress_callback(current, total, change)
            try:
                tagger = self._tagger_factory(change.path)
                current_snapshot = ManagedMetadataSnapshot.from_metadata(
                    self._read_managed(tagger)
                )
                if current_snapshot.fingerprint() != change.after.fingerprint():
                    result.conflict_files.append(change.path)
                    result.errors[change.path] = "File metadata changed after this save"
                    continue

                if change.cover_only:
                    tagger.replace_cover_data(change.before.cover_data, change.after.cover_data)
                else:
                    tagger.restore_managed_tags(change.before)
                restored = self._read_managed(tagger)
                restored_snapshot = ManagedMetadataSnapshot.from_metadata(restored)
                if restored_snapshot.fingerprint() != change.before.fingerprint():
                    raise OSError("Restored metadata did not match the saved snapshot")
            except Exception as exc:
                result.failed_files.append(change.path)
                result.errors[change.path] = str(exc)
                continue

            result.success_files.append(change.path)
            result.restored_metadata[change.path] = restored
        return result
