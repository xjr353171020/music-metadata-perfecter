"""Conservative filename evidence extraction for an editor draft."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from enum import Enum
from typing import Mapping

import requests

from config import DEEPSEEK_CHAT_URL
from search_cancellation import check_cancelled


FILENAME_CLUE_FIELDS = ("title", "artist", "album", "track", "disc")
_AUDIO_EXTENSIONS = {".mp3", ".flac"}
_DEEPSEEK_TIMEOUT_SECONDS = 15
_LEADING_TRACK_PATTERN = re.compile(
    r"^\s*(?P<track>\d{1,3})\s*-(?!-)\s*(?P<remainder>\S.*)$"
)
_STANDALONE_VERSION_QUALIFIER_PATTERN = re.compile(
    r"^(?:"
    r"live(?:\b.*)?|"
    r"(?:\d{2,4}\s+)?remaster(?:ed)?(?:\b.*)?|"
    r"acoustic(?:\b.*)?|"
    r"instrumental(?:\b.*)?|"
    r"demo(?:\b.*)?|"
    r"radio\s+edit|"
    r"extended\s+mix|"
    r"mono|stereo"
    r")$",
    re.IGNORECASE,
)
_DEEPSEEK_SYSTEM_PROMPT = """\
你只负责拆分一个 Windows 音乐文件名主体中明确存在的线索。
只返回一个 JSON 对象，且必须恰好包含以下五个字符串键：
{"title":"","artist":"","album":"","track":"","disc":""}
没有明确线索的字段返回空字符串。不得联网搜索、猜测、翻译、修正、
补全或生成文件名中不存在的字符和事实。数字必须保持文件名中的原始写法。
半角连字符 "-" 可用在开头曲号之后，也可分隔艺人与标题，两侧不要求有空格。
优先使用两侧有空格的分隔符；不要拆开括号内的文字，或把 Live、Remastered 等
版本后缀单独作为标题。有多个无法区分的分隔位置时保留完整标题线索。"""


class FilenameClueSource(str, Enum):
    LOCAL_RULES = "local_rules"
    DEEPSEEK = "deepseek"


@dataclass(frozen=True)
class FilenameClueResult:
    values: Mapping[str, str]
    source: FilenameClueSource


def analyze_filename_clues(
    filename: str,
    *,
    api_key: str = "",
    transport=None,
    cancel_event=None,
) -> FilenameClueResult:
    """Analyze one filename, falling back atomically to deterministic rules."""
    stem = _filename_stem(filename)
    check_cancelled(cancel_event)
    api_key = str(api_key or "").strip()
    if api_key:
        request = transport or _request_deepseek
        payload = _deepseek_payload(stem)
        try:
            response_data = request(
                payload=payload,
                api_key=api_key,
                timeout=_DEEPSEEK_TIMEOUT_SECONDS,
            )
            check_cancelled(cancel_event)
            deepseek_values = _validated_deepseek_values(response_data, stem)
            if deepseek_values is not None:
                return FilenameClueResult(
                    deepseek_values,
                    FilenameClueSource.DEEPSEEK,
                )
        except Exception:
            check_cancelled(cancel_event)

    check_cancelled(cancel_event)
    return _analyze_with_local_rules(stem)


def _filename_stem(filename: str) -> str:
    basename = os.path.basename(str(filename or "")).strip()
    stem, extension = os.path.splitext(basename)
    if extension.casefold() not in _AUDIO_EXTENSIONS:
        stem = basename
    return stem.strip()


def _deepseek_payload(stem: str) -> dict:
    return {
        "model": "deepseek-chat",
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": _DEEPSEEK_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps({"filename": stem}, ensure_ascii=False),
            },
        ],
    }


def _request_deepseek(*, payload, api_key, timeout):
    response = requests.post(
        DEEPSEEK_CHAT_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=timeout,
    )
    response.raise_for_status()
    return response.json()


def _json_object_without_duplicate_keys(pairs):
    values = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate JSON key")
        values[key] = value
    return values


def _validated_deepseek_values(response_data, stem):
    try:
        content = response_data["choices"][0]["message"]["content"]
        if not isinstance(content, str):
            return None
        values = json.loads(
            content,
            object_pairs_hook=_json_object_without_duplicate_keys,
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    if type(values) is not dict or set(values) != set(FILENAME_CLUE_FIELDS):
        return None

    validated = {}
    for field in FILENAME_CLUE_FIELDS:
        value = values[field]
        if type(value) is not str:
            return None
        value = value.strip()
        if value and not _value_is_traceable(field, value, stem):
            return None
        validated[field] = value
    return validated


def _value_is_traceable(field, value, stem):
    if field in ("track", "disc"):
        if not re.fullmatch(r"\d{1,3}", value):
            return False
        number = int(value)
        if number < 1 or number > 999:
            return False
        return bool(re.search(rf"(?<!\d){re.escape(value)}(?!\d)", stem))
    return value in stem


def _artist_title_separator_positions(remainder: str) -> list[int]:
    """Prefer spaced hyphens and ignore hyphens inside parenthetical text."""
    positions = []
    spaced = []
    depth = 0
    for index, char in enumerate(remainder):
        if char in "(（":
            depth += 1
        elif char in ")）" and depth:
            depth -= 1
        elif char == "-" and depth == 0:
            positions.append(index)
            if (
                0 < index < len(remainder) - 1
                and remainder[index - 1].isspace()
                and remainder[index + 1].isspace()
            ):
                spaced.append(index)
    return spaced or positions


def _analyze_with_local_rules(stem: str) -> FilenameClueResult:
    """Return only clues that can be copied directly from a local filename."""

    values = {field: "" for field in FILENAME_CLUE_FIELDS}
    if not stem:
        return FilenameClueResult(values, FilenameClueSource.LOCAL_RULES)

    remainder = stem
    track_match = _LEADING_TRACK_PATTERN.fullmatch(stem)
    if track_match:
        values["track"] = track_match.group("track")
        remainder = track_match.group("remainder").strip()

    separators = _artist_title_separator_positions(remainder)
    values["title"] = stem if separators else remainder
    if len(separators) == 1:
        index = separators[0]
        artist = remainder[:index].strip()
        title = remainder[index + 1 :].strip()
        if (
            artist
            and title
            and not _STANDALONE_VERSION_QUALIFIER_PATTERN.fullmatch(
                title.strip(" ()（）")
            )
        ):
            values["artist"] = artist
            values["title"] = title

    return FilenameClueResult(values, FilenameClueSource.LOCAL_RULES)
