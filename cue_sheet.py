"""Read a single-file CUE sheet paired with a same-name FLAC file."""

from __future__ import annotations

import os
import re
import stat
import tempfile
from hashlib import sha256


_COMMAND = re.compile(r"^\s*([A-Z]+)(?:\s+(.*?))?\s*$", re.IGNORECASE)
_TRACK = re.compile(r"^(\d{1,3})\s+(AUDIO|MODE\d+/\d+)\s*$", re.IGNORECASE)
_INDEX = re.compile(r"^(\d{1,2})\s+(\d{1,3}:\d{1,2}:\d{1,2})\s*$")
_TIME = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})$")


class CueSheetError(ValueError):
    """The CUE sheet cannot be safely paired with the provided FLAC file."""


def _decode_text(content: bytes) -> tuple[str, str]:
    encodings = ("utf-8-sig", "gb18030") if content.startswith(b"\xef\xbb\xbf") else ("utf-8", "gb18030")
    for encoding in encodings:
        try:
            return content.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise CueSheetError("CUE 文件编码无法识别")


def _read_argument(value: str | None) -> tuple[str, str]:
    """Read one quoted CUE argument without treating path slashes as escapes."""
    if value is None:
        return "", ""
    value = value.lstrip()
    if not value.startswith('"'):
        parts = re.split(r"\s+", value, maxsplit=1)
        return parts[0].strip(), parts[1].strip() if len(parts) > 1 else ""

    result = []
    index = 1
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value) and value[index + 1] == '"':
            result.append('"')
            index += 2
            continue
        if char == '"':
            return "".join(result), value[index + 1 :].strip()
        result.append(char)
        index += 1
    raise CueSheetError("CUE 文件包含未闭合的引号")


def _parse_time(value: str) -> int:
    match = _TIME.fullmatch(value)
    if match is None:
        raise CueSheetError(f"CUE 时间格式无效: {value}")
    minutes, seconds, frames = (int(part) for part in match.groups())
    if seconds >= 60 or frames >= 75:
        raise CueSheetError(f"CUE 时间超出范围: {value}")
    return round((minutes * 60 + seconds + frames / 75) * 1000)


def _parse_cue_text(text: str, cue_path: str, audio_path: str) -> dict:
    album = {"title": "", "performer": "", "genre": "", "date": ""}
    audio_files = []
    tracks = []
    current_track = None

    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.lstrip()
        if not stripped or stripped.startswith((";", "#")):
            continue
        match = _COMMAND.fullmatch(line)
        if match is None:
            raise CueSheetError(f"CUE 第 {line_number} 行无法解析")
        command = match.group(1).upper()
        argument = match.group(2)

        if command == "FILE":
            filename, file_type = _read_argument(argument)
            if not filename or not file_type:
                raise CueSheetError(f"CUE 第 {line_number} 行 FILE 格式无效")
            audio_files.append((filename, file_type))
        elif command == "TRACK":
            track_match = _TRACK.fullmatch(argument or "")
            if track_match is None:
                raise CueSheetError(f"CUE 第 {line_number} 行 TRACK 格式无效")
            number, track_type = track_match.groups()
            current_track = {
                "number": int(number),
                "type": track_type.upper(),
                "title": "",
                "performer": "",
                "indices": {},
            }
            tracks.append(current_track)
        elif command in ("TITLE", "PERFORMER"):
            text, _ = _read_argument(argument)
            if current_track is not None:
                current_track["title" if command == "TITLE" else "performer"] = text
            else:
                album["title" if command == "TITLE" else "performer"] = text
        elif command == "INDEX" and current_track is not None:
            index_match = _INDEX.fullmatch(argument or "")
            if index_match is None:
                raise CueSheetError(f"CUE 第 {line_number} 行 INDEX 格式无效")
            index_number, timestamp = index_match.groups()
            if index_number in current_track["indices"]:
                raise CueSheetError(f"CUE 第 {line_number} 行 INDEX 重复")
            current_track["indices"][index_number] = _parse_time(timestamp)
        elif command == "REM" and current_track is None:
            rem_match = re.match(r"^\s*([A-Z]+)(?:\s+(.*))?$", argument or "", re.IGNORECASE)
            if rem_match:
                rem_key = rem_match.group(1).upper()
                if rem_key in ("GENRE", "DATE"):
                    value, _ = _read_argument(rem_match.group(2))
                    album[rem_key.lower()] = value

    if len(audio_files) != 1:
        raise CueSheetError("仅支持单个音频文件的 CUE")
    cue_audio, _file_type = audio_files[0]
    cue_audio_path = os.path.normcase(
        os.path.abspath(os.path.join(os.path.dirname(cue_path), cue_audio))
    )
    if cue_audio_path != os.path.normcase(os.path.abspath(audio_path)):
        raise CueSheetError("CUE 引用的音频文件与同名 FLAC 不匹配")

    playable_tracks = []
    seen_numbers = set()
    for track in tracks:
        if track["number"] in seen_numbers:
            raise CueSheetError("CUE 曲目序号重复")
        seen_numbers.add(track["number"])
        if track["type"] != "AUDIO":
            continue
        start_ms = track["indices"].get("01")
        if start_ms is None:
            continue
        playable_tracks.append({
            "number": track["number"],
            "title": track["title"],
            "performer": track["performer"] or album["performer"],
            "start_ms": start_ms,
            "end_ms": None,
        })

    if not playable_tracks:
        raise CueSheetError("CUE 中没有带 INDEX 01 的 AUDIO 曲目")
    playable_tracks.sort(key=lambda track: (track["start_ms"], track["number"]))
    for current, following in zip(playable_tracks, playable_tracks[1:]):
        if following["start_ms"] <= current["start_ms"]:
            raise CueSheetError("CUE 曲目 INDEX 01 时间必须递增")
        current["end_ms"] = following["start_ms"]

    return {
        "path": os.path.abspath(cue_path),
        "title": album["title"],
        "performer": album["performer"],
        "genre": album["genre"],
        "date": album["date"],
        "tracks": playable_tracks,
    }


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as source:
        return source.read()


def read_cue_sheet(cue_path: str, audio_path: str) -> dict:
    """Read a single-file CUE sheet paired with its referenced audio file."""
    content = _read_bytes(cue_path)
    result = _parse_cue_text(_decode_text(content)[0], cue_path, audio_path)
    result["source_sha256"] = sha256(content).hexdigest()
    return result


def _format_argument(value: str) -> str:
    if value and re.fullmatch(r"[^\s\"]+", value):
        return value
    return '"' + value.replace('"', '\\"') + '"'


def _line_command(line: str):
    return _COMMAND.fullmatch(line.rstrip("\r\n"))


def _replace_global_metadata(text: str, updates: dict[str, str]) -> str:
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in text else "\n"
    def command_index(command: str) -> int:
        return next(
            (index for index, line in enumerate(lines)
             if (match := _line_command(line)) is not None
             and match.group(1).upper() == command),
            len(lines),
        )
    cue_commands = {
        "album": ("TITLE", "title", 2),
        "album_artist": ("PERFORMER", "performer", 3),
        "genre": ("REM", "genre", 0),
        "date": ("REM", "date", 1),
    }
    insertions = []
    for field, (command, value_key, priority) in cue_commands.items():
        if field not in updates:
            continue
        value = str(updates[field] or "").strip()
        matching = []
        header_end = command_index("TRACK")
        first_file = command_index("FILE")
        for index, line in enumerate(lines[:header_end]):
            match = _line_command(line)
            if match is None:
                continue
            line_command = match.group(1).upper()
            argument = match.group(2) or ""
            if command == "REM":
                rem_match = re.match(r"^\s*([A-Z]+)(?:\s+(.*))?$", argument, re.IGNORECASE)
                rem_command = rem_match.group(1) if rem_match else ""
                if line_command == "REM" and rem_command.upper() == value_key.upper():
                    matching.append(index)
            elif line_command == command:
                matching.append(index)

        prefix_matches = [index for index in matching if index < first_file]
        if value and prefix_matches:
            index = prefix_matches[0]
            argument = _format_argument(value)
            rendered = f'{command} {value_key.upper()} {argument}' if command == "REM" else f"{command} {argument}"
            line_ending = "\r\n" if lines[index].endswith("\r\n") else "\n" if lines[index].endswith("\n") else ""
            indent = lines[index][: len(lines[index]) - len(lines[index].lstrip())]
            lines[index] = f"{indent}{rendered}{line_ending}"
            for duplicate in reversed(matching):
                if duplicate != index:
                    del lines[duplicate]
        elif value:
            for duplicate in reversed(matching):
                del lines[duplicate]
            argument = _format_argument(value)
            rendered = f'{command} {value_key.upper()} {argument}' if command == "REM" else f"{command} {argument}"
            insertions.append((priority, rendered + newline))
        else:
            for duplicate in reversed(matching):
                del lines[duplicate]

    if insertions:
        first_file = command_index("FILE")
        lines[first_file:first_file] = [line for _, line in sorted(insertions)]
    return "".join(lines)


def prepare_cue_metadata(
    cue_path: str,
    audio_path: str,
    updates: dict[str, str],
    expected_sha256: str,
) -> tuple[bytes, bytes, dict]:
    """Validate and render disc-level updates without changing the CUE file."""
    before = _read_bytes(cue_path)
    actual_hash = sha256(before).hexdigest()
    if actual_hash != expected_sha256:
        raise CueSheetError("CUE 文件在载入后已被外部修改")

    original_text, encoding = _decode_text(before)
    current_sheet = _parse_cue_text(original_text, cue_path, audio_path)
    current_values = {
        "album": current_sheet["title"],
        "album_artist": current_sheet["performer"],
        "genre": current_sheet["genre"],
        "date": current_sheet["date"],
    }
    changed_updates = {
        field: value
        for field, value in updates.items()
        if field in current_values
        and str(value or "").strip() != str(current_values[field] or "").strip()
    }
    for field in ("album", "album_artist"):
        if len(str(changed_updates.get(field, ""))) > 80:
            label = "TITLE" if field == "album" else "PERFORMER"
            raise CueSheetError(f"CUE {label} 最多支持 80 个字符")
    if not changed_updates:
        current_sheet["source_sha256"] = actual_hash
        return before, before, current_sheet

    updated_text = _replace_global_metadata(original_text, changed_updates)
    after = updated_text.encode(encoding)
    if after == before:
        current_sheet["source_sha256"] = actual_hash
        return before, after, current_sheet

    updated_sheet = _parse_cue_text(updated_text, cue_path, audio_path)
    return before, after, updated_sheet


def write_cue_metadata(
    cue_path: str,
    audio_path: str,
    updates: dict[str, str],
    expected_sha256: str,
) -> tuple[bytes, bytes, dict]:
    """Atomically update disc-level fields with a pre-write conflict check."""
    before, after, updated_sheet = prepare_cue_metadata(
        cue_path, audio_path, updates, expected_sha256
    )
    if before == after:
        return before, after, updated_sheet

    directory = os.path.dirname(os.path.abspath(cue_path))
    file_mode = stat.S_IMODE(os.stat(cue_path).st_mode)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=directory,
            prefix=f".{os.path.basename(cue_path)}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = temporary.name
            temporary.write(after)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.chmod(temporary_path, file_mode)
        if sha256(_read_bytes(cue_path)).hexdigest() != expected_sha256:
            raise CueSheetError("CUE 文件在保存前再次发生外部修改")
        os.replace(temporary_path, cue_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)

    updated_sheet["source_sha256"] = sha256(after).hexdigest()
    return before, after, updated_sheet


def restore_cue_bytes(cue_path: str, expected: bytes, restore: bytes) -> None:
    """Atomically restore a saved CUE snapshot after a conflict check."""
    current = _read_bytes(cue_path)
    if current != expected:
        raise CueSheetError("CUE 文件在保存后已被外部修改")
    directory = os.path.dirname(os.path.abspath(cue_path))
    file_mode = stat.S_IMODE(os.stat(cue_path).st_mode)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=directory,
            prefix=f".{os.path.basename(cue_path)}.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = temporary.name
            temporary.write(restore)
            temporary.flush()
            os.fsync(temporary.fileno())
        os.chmod(temporary_path, file_mode)
        if _read_bytes(cue_path) != expected:
            raise CueSheetError("CUE 文件在恢复前再次发生外部修改")
        os.replace(temporary_path, cue_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)
