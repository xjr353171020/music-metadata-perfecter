"""Filesystem execution for a previously calculated metadata save plan."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from hashlib import sha256
from typing import Any, Callable, Mapping

from audio_tagger import AudioTagger
from cover_resize import resize_cover_to_jpeg
from cue_sheet import (
    CueSheetError,
    prepare_cue_metadata,
    read_cue_sheet,
    restore_cue_bytes,
    write_cue_metadata,
)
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
    saved_cue_sheets: dict[str, dict[str, Any]] = field(default_factory=dict)
    cue_changes: dict[str, tuple[str, bytes, bytes]] = field(default_factory=dict)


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
    restored_cue_sheets: dict[str, dict[str, Any]] = field(default_factory=dict)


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
        cue_capture_errors: dict[str, str] = {}
        cue_before_data: dict[str, bytes] = {}
        cue_prepared_data: dict[str, tuple[bytes, bytes, dict]] = {}
        for item in plan.items:
            if item.path in taggers or item.path in capture_errors:
                continue
            try:
                tagger = self._tagger_factory(item.path)
                result.before_metadata[item.path] = self._read_managed(tagger)
                taggers[item.path] = tagger
            except Exception as exc:
                capture_errors[item.path] = f"Unable to capture pre-save snapshot: {exc}"
            if item.cue_path and item.path not in cue_capture_errors:
                try:
                    with open(item.cue_path, "rb") as cue_file:
                        cue_bytes = cue_file.read()
                    if item.expected_cue_hash and sha256(cue_bytes).hexdigest() != item.expected_cue_hash:
                        raise CueSheetError("CUE 文件在载入后已被外部修改")
                    cue_before_data[item.path] = cue_bytes
                    cue_prepared_data[item.path] = prepare_cue_metadata(
                        item.cue_path,
                        item.path,
                        dict(item.cue_metadata),
                        item.expected_cue_hash or sha256(cue_bytes).hexdigest(),
                    )
                except Exception as exc:
                    cue_capture_errors[item.path] = str(exc)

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
            if item.path in cue_capture_errors:
                result.failed_files.append(item.cue_path)
                result.errors[item.cue_path] = cue_capture_errors[item.path]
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

            cue_write_succeeded = True
            if item.cue_path:
                try:
                    cue_before, cue_after, cue_sheet = write_cue_metadata(
                        item.cue_path,
                        item.path,
                        dict(item.cue_metadata),
                        item.expected_cue_hash or sha256(cue_before_data[item.path]).hexdigest(),
                    )
                    if (
                        cue_before != cue_prepared_data[item.path][0]
                        or cue_after != cue_prepared_data[item.path][1]
                    ):
                        raise CueSheetError("CUE 文件在准备保存后发生了变化")
                    result.saved_cue_sheets[item.path] = cue_sheet
                    if cue_before != cue_after:
                        result.cue_changes[item.path] = (
                            item.cue_path,
                            cue_before,
                            cue_after,
                        )
                except Exception as exc:
                    cue_write_succeeded = False
                    result.failed_files.append(item.cue_path)
                    result.errors[item.cue_path] = str(exc)
                    result.failed_items.append(item)

            if cue_write_succeeded:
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
            failure_path = change.path
            try:
                tagger = self._tagger_factory(change.path)
                current_snapshot = ManagedMetadataSnapshot.from_metadata(
                    self._read_managed(tagger)
                )
                current_fingerprint = current_snapshot.fingerprint()
                before_fingerprint = change.before.fingerprint()
                after_fingerprint = change.after.fingerprint()
                audio_already_restored = current_fingerprint == before_fingerprint
                if not audio_already_restored and current_fingerprint != after_fingerprint:
                    result.conflict_files.append(change.path)
                    result.errors[change.path] = "File metadata changed after this save"
                    continue

                cue_already_restored = True
                if change.cue_path and change.cue_before is not None and change.cue_after is not None:
                    failure_path = change.cue_path
                    with open(change.cue_path, "rb") as cue_file:
                        current_cue = cue_file.read()
                    cue_already_restored = current_cue == change.cue_before
                    if not cue_already_restored and current_cue != change.cue_after:
                        result.conflict_files.append(change.cue_path)
                        result.errors[change.cue_path] = "CUE 文件在保存后已被外部修改"
                        continue
                    failure_path = change.path

                if not audio_already_restored:
                    if change.cover_only:
                        tagger.replace_cover_data(change.before.cover_data, change.after.cover_data)
                    else:
                        tagger.restore_managed_tags(change.before)
                restored = self._read_managed(tagger)
                restored_snapshot = ManagedMetadataSnapshot.from_metadata(restored)
                if restored_snapshot.fingerprint() != change.before.fingerprint():
                    raise OSError("Restored metadata did not match the saved snapshot")
                if not cue_already_restored:
                    failure_path = change.cue_path
                    restore_cue_bytes(
                        change.cue_path,
                        expected=change.cue_after,
                        restore=change.cue_before,
                    )
                if change.cue_path and change.cue_before is not None:
                    result.restored_cue_sheets[change.path] = read_cue_sheet(
                        change.cue_path, change.path
                    )
            except Exception as exc:
                result.failed_files.append(failure_path)
                result.errors[failure_path] = str(exc)
                continue

            result.success_files.append(change.path)
            result.restored_metadata[change.path] = restored
        return result
