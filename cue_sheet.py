"""Read a single-file CUE sheet paired with a same-name FLAC file."""

from __future__ import annotations

import os
import re


_COMMAND = re.compile(r"^\s*([A-Z]+)(?:\s+(.*?))?\s*$", re.IGNORECASE)
_TRACK = re.compile(r"^(\d{1,3})\s+(AUDIO|MODE\d+/\d+)\s*$", re.IGNORECASE)
_INDEX = re.compile(r"^(\d{1,2})\s+(\d{1,3}:\d{1,2}:\d{1,2})\s*$")
_TIME = re.compile(r"^(\d+):(\d{1,2}):(\d{1,2})$")


class CueSheetError(ValueError):
    """The CUE sheet cannot be safely paired with the provided FLAC file."""


def _read_text(path: str) -> str:
    with open(path, "rb") as source:
        content = source.read()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise CueSheetError("CUE 文件编码无法识别")


def _read_argument(value: str | None) -> tuple[str, str]:
    """Read one quoted CUE argument without treating path slashes as escapes."""
    if value is None:
        return "", ""
    value = value.lstrip()
    if not value.startswith('"'):
        argument, _, remainder = value.partition(" ")
        return argument.strip(), remainder.strip()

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


def read_cue_sheet(cue_path: str, audio_path: str) -> dict:
    """Read album/track labels and INDEX 01 offsets from a paired CUE sheet."""
    album = {"title": "", "performer": "", "genre": "", "date": ""}
    audio_files = []
    tracks = []
    current_track = None

    for line_number, line in enumerate(_read_text(cue_path).splitlines(), start=1):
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
            target = current_track if current_track is not None else album
            target["title" if command == "TITLE" else "performer"] = text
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
        "title": album["title"],
        "performer": album["performer"],
        "genre": album["genre"],
        "date": album["date"],
        "tracks": playable_tracks,
    }
