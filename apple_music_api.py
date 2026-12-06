# -*- coding: utf-8 -*-
"""Apple Music/iTunes Search API adapter for metadata lookup.

The Search API's ``entity=album`` response contains only collection data.  A
second lookup with ``entity=song`` usually provides the tracks. A specified
album can also use its public Apple Music tracklist when iTunes omits it.
"""
from html.parser import HTMLParser
import json
import re
import urllib.parse

import requests

from artist_name_resolver import select_artist_variant
from mb_api import calculate_similarity, safe_int
from search_cancellation import check_cancelled


ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
ITUNES_LOOKUP_URL = "https://itunes.apple.com/lookup"
APPLE_MUSIC_URL = "https://music.apple.com"
_album_search_cache = {}
_album_lookup_cache = {}
_album_page_cache = {}
_track_lookup_cache = {}
_DECISIVE_MATCH_SCORE = 0.90


def _artist_home_countries(artist_identities):
    countries = (
        str(identity.get("country", "")).strip().lower()
        for identity in artist_identities or []
    )
    return tuple(
        dict.fromkeys(
            country for country in countries
            if len(country) == 2 and country.isalpha() and country != "xw"
        )
    )


def _collection_lookup_countries(collection):
    """Return unique storefronts that can expose a collection's track list."""
    source_country = str(collection.get("_search_country", "")).strip().lower()
    if source_country == "cn":
        countries = ("cn", "hk", "us")
    elif source_country in {"hk", "tw"}:
        countries = (source_country, "hk", "cn", "us")
    else:
        countries = (source_country, "us", "cn", "hk")
    return tuple(dict.fromkeys(country for country in countries if country))


def _artist_lookup_countries(collection, artist_identities):
    """Prefer the artist's home storefront and avoid unrelated locale probes."""
    home_countries = _artist_home_countries(artist_identities)
    source_country = str(collection.get("_search_country", "")).strip().lower()
    countries = (*home_countries, source_country, "us")
    return tuple(
        dict.fromkeys(
            country for country in countries
            if len(country) == 2 and country.isalpha()
        )
    )


def _normalise_artist(value):
    """Keep the primary artist, matching the MusicBrainz search convention."""
    if not value:
        return ""
    return re.split(r"\s*(?:,|&|/|\\\\|\band\b)\s*", str(value), maxsplit=1, flags=re.IGNORECASE)[0].strip()


def _collection_baseline(album, artist, collection):
    score = (calculate_similarity(album, collection.get("collectionName", "")) if album else 1.0) * 0.75
    score += (
        calculate_similarity(_normalise_artist(artist), _normalise_artist(collection.get("artistName", "")))
        if artist else 1.0
    ) * 0.25
    return score


def _album_search_countries(artist_identities):
    return tuple(dict.fromkeys((*_artist_home_countries(artist_identities), "us", "cn")))


def _format_artist_credit(value):
    """Use the same ID3v2 multi-value separator as the MusicBrainz adapter."""
    if not value:
        return ""
    # Apple separates a list of artists as "A, B, C & D".  The commas are
    # separators in this API field, not part of a person-name sort format.
    artists = re.split(r"\s*(?:,|\band\b|&)\s*", str(value), flags=re.IGNORECASE)
    return "\\\\".join(artist.strip() for artist in artists if artist.strip())


def _authoritative_collection_name(song, collection):
    """Prefer the lookup's album record over a track's redundant album field."""
    return collection.get("collectionName", "") or song.get("collectionName", "")


def _request_json(url, params, cancel_event=None):
    check_cancelled(cancel_event)
    response = requests.get(
        url,
        params=params,
        headers={"Accept": "application/json", "User-Agent": "MusicMetaAutoTagger/6.0"},
        timeout=12,
    )
    check_cancelled(cancel_event)
    response.raise_for_status()
    return response.json(), response.url


def _search_collections(query, country, no_cache, raw_json_list, cancel_event=None):
    check_cancelled(cancel_event)
    key = (query.casefold(), country)
    if not no_cache and key in _album_search_cache:
        data, url = _album_search_cache[key]
        raw_json_list.append((f"🍎 Apple Music 专辑搜索缓存 [{country.upper()}]", json.dumps(data, indent=4, ensure_ascii=False)))
        return data

    data, url = _request_json(ITUNES_SEARCH_URL, {
        "term": query, "entity": "album", "country": country, "limit": 8,
    }, cancel_event)
    raw_json_list.append((f"🍎 Apple Music 专辑搜索 [{country.upper()}]", f"检索内容: {query}\n请求地址: {url}\n\n" + json.dumps(data, indent=4, ensure_ascii=False)))
    _album_search_cache[key] = (data, url)
    return data


def _lookup_collection(collection_id, country, no_cache, raw_json_list, cancel_event=None):
    check_cancelled(cancel_event)
    key = (str(collection_id), country)
    if not no_cache and key in _album_lookup_cache:
        data, url = _album_lookup_cache[key]
        raw_json_list.append((f"🍎 Apple Music 曲目查询缓存 [{country.upper()}]", json.dumps(data, indent=4, ensure_ascii=False)))
        return data

    data, url = _request_json(ITUNES_LOOKUP_URL, {
        "id": collection_id, "entity": "song", "country": country,
    }, cancel_event)
    raw_json_list.append((f"🍎 Apple Music 专辑及曲目查询 [{country.upper()}]", f"collectionId: {collection_id}\n请求地址: {url}\n\n" + json.dumps(data, indent=4, ensure_ascii=False)))
    _album_lookup_cache[key] = (data, url)
    return data


class _AlbumPageParser(HTMLParser):
    """Extract the public album model and release date from Apple Music HTML."""

    def __init__(self):
        super().__init__()
        self.album_model = ""
        self.release_date = ""
        self._reading_model = False

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self._reading_model = dict(attrs).get("id") == "serialized-server-data"
        elif tag == "meta":
            attrs = dict(attrs)
            if attrs.get("property") == "music:release_date":
                self.release_date = attrs.get("content") or ""

    def handle_data(self, data):
        if self._reading_model:
            self.album_model += data

    def handle_endtag(self, tag):
        if tag == "script":
            self._reading_model = False


def _parse_album_page(html, collection_id):
    parser = _AlbumPageParser()
    parser.feed(html)
    if not parser.album_model:
        raise ValueError("Apple Music 页面缺少专辑数据")
    model = json.loads(parser.album_model)
    sections = [
        section for page in model["data"] for section in page["data"]["sections"]
    ]

    header = next((
        item for section in sections
        if section.get("id") == f"album-detail-header-section - {collection_id}"
        for item in section["items"]
        if item["contentDescriptor"]["identifiers"]["storeAdamID"] == collection_id
    ), None)
    if not header or not header.get("title"):
        raise ValueError("Apple Music 页面缺少指定专辑")

    album_artist = ", ".join(
        link["title"] for link in header.get("subtitleLinks") or [] if link.get("title")
    )
    artwork = (header.get("artwork") or {}).get("dictionary") or {}
    artwork_url = (
        (artwork.get("url") or "")
        .replace("{w}", "100")
        .replace("{h}", "100")
        .replace("{c}", "bb")
        .replace("{f}", "jpg")
    )
    collection = {
        "collectionId": collection_id,
        "collectionName": header["title"],
        "artistName": album_artist,
        "releaseDate": parser.release_date,
        "artworkUrl100": artwork_url if "{" not in artwork_url else "",
    }

    songs = []
    track_section_id = f"track-list - {collection_id}"
    for section in sections:
        section_id = section.get("id", "")
        if section_id != track_section_id and not section_id.startswith(f"{track_section_id} - "):
            continue
        for item in section["items"]:
            descriptor = item.get("contentDescriptor") or {}
            track_id = (descriptor.get("identifiers") or {}).get("storeAdamID", "")
            if descriptor.get("kind") != "song" or not str(track_id).isdigit() or not item.get("title"):
                continue
            songs.append({
                "trackId": track_id,
                "trackName": item["title"],
                "artistName": item.get("artistName") or album_artist,
                "composerName": item.get("composer") or "",
                "trackNumber": item.get("trackNumber"),
                "discNumber": item.get("discNumber"),
            })
    if not songs:
        raise ValueError("Apple Music 页面缺少指定专辑的曲目")
    disc_count = max(safe_int(song["discNumber"]) or 1 for song in songs)
    for song in songs:
        song["discCount"] = disc_count
    return collection, songs


def _lookup_album_page(collection_id, country, no_cache, raw_json_list, cancel_event=None):
    check_cancelled(cancel_event)
    key = (collection_id, country)
    label = f"🍎 Apple Music 专辑网页 [{country.upper()}]"
    if not no_cache and key in _album_page_cache:
        collection, songs, url = _album_page_cache[key]
        label += "（缓存）"
    else:
        response = requests.get(
            f"{APPLE_MUSIC_URL}/{country}/album/{collection_id}",
            headers={"Accept": "text/html", "User-Agent": "MusicMetaAutoTagger/6.0"},
            timeout=12,
        )
        check_cancelled(cancel_event)
        response.raise_for_status()
        url = response.url
        page_url = urllib.parse.urlsplit(url)
        album_path = rf"/{country}/album/(?:[^/]+/)?{collection_id}/?"
        if (
            page_url.scheme != "https" or page_url.netloc != "music.apple.com"
            or not re.fullmatch(album_path, page_url.path)
        ):
            raise ValueError("Apple Music 网页跳转到了不同的店铺或专辑")
        try:
            collection, songs = _parse_album_page(response.content.decode("utf-8"), collection_id)
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Apple Music 网页的专辑结构无法识别") from exc
        check_cancelled(cancel_event)
        _album_page_cache[key] = (collection, songs, url)
    raw_json_list.append((
        label,
        f"collectionId: {collection_id}\n请求地址: {url}\n"
        f"曲目数: {len(songs)}",
    ))
    return collection, songs


def _lookup_track(track_id, country, no_cache, raw_json_list, cancel_event=None):
    check_cancelled(cancel_event)
    key = (str(track_id), country)
    if not no_cache and key in _track_lookup_cache:
        data, url = _track_lookup_cache[key]
        raw_json_list.append((f"🍎 Apple Music 艺术家名称候选缓存 [{country.upper()}]", json.dumps(data, indent=4, ensure_ascii=False)))
        return data

    data, url = _request_json(
        ITUNES_LOOKUP_URL,
        {"id": track_id, "country": country},
        cancel_event,
    )
    raw_json_list.append((f"🍎 Apple Music 艺术家名称候选 [{country.upper()}]", f"trackId: {track_id}\n请求地址: {url}\n\n" + json.dumps(data, indent=4, ensure_ascii=False)))
    _track_lookup_cache[key] = (data, url)
    return data


def _resolve_artist_localization(song, collection, no_cache, raw_json_list,
                                 artist_identities, local_artist, cancel_event=None):
    track_id = song.get("trackId")
    if not track_id:
        return song.get("artistName", "") or collection.get("artistName", ""), song.get("collectionArtistName", "") or collection.get("artistName", "")

    variants = []
    home_countries = _artist_home_countries(artist_identities)
    source_country = str(collection.get("_search_country", "")).strip().lower()
    source_artist = song.get("artistName", "") or collection.get("artistName", "")
    if source_country and source_artist:
        variants.append({
            "country": source_country,
            "artist": source_artist,
            "album_artist": song.get("collectionArtistName", "") or collection.get("artistName", "") or source_artist,
        })
        if not home_countries or source_country in home_countries:
            selected = select_artist_variant(
                variants, raw_json_list, artist_identities, local_artist
            )
            return selected["artist"], selected["album_artist"]

    for country in _artist_lookup_countries(collection, artist_identities):
        if country == source_country:
            continue
        check_cancelled(cancel_event)
        try:
            data = _lookup_track(
                track_id, country, no_cache, raw_json_list, cancel_event
            )
            track = next((item for item in data.get("results", []) if item.get("wrapperType") == "track" and item.get("kind") == "song"), None)
            if track:
                variants.append({
                    "country": country,
                    "artist": track.get("artistName", ""),
                    "album_artist": track.get("collectionArtistName", "") or track.get("artistName", ""),
                })
                break
        except (requests.RequestException, ValueError):
            raw_json_list.append((f"🍎 Apple Music 艺术家名称候选失败 [{country.upper()}]", f"trackId: {track_id}"))

    selected = select_artist_variant(variants, raw_json_list, artist_identities, local_artist)
    if selected:
        return selected["artist"], selected["album_artist"]
    return song.get("artistName", "") or collection.get("artistName", ""), song.get("collectionArtistName", "") or collection.get("artistName", "")


def _candidate_score(title, artist, album, local_track, local_disc, song, collection):
    song_title = song.get("trackName", "")
    song_artist = song.get("artistName", "") or collection.get("artistName", "")
    collection_name = _authoritative_collection_name(song, collection)

    title_score = calculate_similarity(title, song_title) if title else 1.0
    album_score = calculate_similarity(album, collection_name) if album else 1.0
    artist_score = calculate_similarity(_normalise_artist(artist), _normalise_artist(song_artist)) if artist else 1.0
    if title:
        score = title_score * 0.50 + album_score * 0.30 + artist_score * 0.20
    else:
        score = album_score * 0.70 + artist_score * 0.30

    # Numbers are strong evidence but do not replace a textual match.
    local_track_number, local_disc_number = safe_int(local_track), safe_int(local_disc)
    if local_track_number is not None and local_track_number == safe_int(song.get("trackNumber")):
        score += 0.08
    if local_disc_number is not None and local_disc_number == safe_int(song.get("discNumber")):
        score += 0.04
    return min(score, 1.0)


def _score_song(title, artist, album, local_track, local_disc, song, collection,
                collection_id_override):
    score = _candidate_score(
        title, artist, album, local_track, local_disc, song, collection
    )
    local_track_number = safe_int(local_track)
    if collection_id_override and local_track_number is not None:
        if local_track_number == safe_int(song.get("trackNumber")) and (
            not local_disc or safe_int(local_disc) == safe_int(song.get("discNumber"))
        ):
            return 1.0
        return 0.0
    return score


def _best_song(title, artist, album, local_track, local_disc, songs, collection,
               collection_id_override):
    song_candidates = (
        (
            _score_song(
                title, artist, album, local_track, local_disc,
                song, collection, collection_id_override,
            ),
            song,
            collection,
        )
        for song in songs
    )
    return max(song_candidates, key=lambda value: value[0])


def search_apple_music(title, artist, album, local_track, local_disc,
                       mode="auto", no_cache=False, progress_callback=None, artist_identities=None,
                       collection_id_override="", cancel_event=None):
    """Return the best Apple Music track as the application's normal metadata dict.

    Artist home-country storefronts are authoritative when MusicBrainz gives
    us a country.  A sibling storefront may supply a missing track list, but
    the selected track is localized back to the authoritative storefront.
    """
    raw_json_list = []
    check_cancelled(cancel_event)
    collection_id_override = str(collection_id_override or "").strip()
    if collection_id_override and not collection_id_override.isdigit():
        return False, {}, raw_json_list, "Apple Music 专辑 ID 必须为数字或有效的专辑网址"

    query_parts = [part.strip() for part in (album, artist, title) if part and part.strip()]
    query = " ".join(query_parts[:2]) or (title or album or artist).strip()
    if not query and not collection_id_override:
        return False, {}, raw_json_list, "Apple Music 检索缺少标题、专辑或艺术家线索"

    if progress_callback:
        progress_callback("🍎 正在检索 Apple Music 专辑与曲目…")

    collections = []
    if collection_id_override:
        raw_json_list.append((
            "🍎 Apple Music 指定专辑 ID",
            f"collectionId: {collection_id_override}\n将跳过模糊专辑搜索，直接查询专辑曲目表。",
        ))
        collections.append({"collectionId": collection_id_override, "_search_country": "us"})
    else:
        try:
            # A decisive home-storefront result avoids unrelated album and
            # track-list requests in other regions.
            for country in _album_search_countries(artist_identities):
                check_cancelled(cancel_event)
                data = _search_collections(
                    query, country, no_cache, raw_json_list, cancel_event
                )
                storefront_collections = []
                for item in data.get("results", []):
                    if item.get("wrapperType") == "collection" and item.get("collectionId"):
                        item = dict(item)
                        item["_search_country"] = country
                        collections.append(item)
                        storefront_collections.append(item)
                if storefront_collections and max(
                    _collection_baseline(album, artist, item)
                    for item in storefront_collections
                ) >= _DECISIVE_MATCH_SCORE:
                    raw_json_list.append((
                        "🍎 Apple Music 专辑店铺选择",
                        f"{country.upper()} 店铺已有高置信度专辑，跳过其他店铺的模糊搜索。",
                    ))
                    break
        except (requests.RequestException, ValueError) as exc:
            return False, {}, raw_json_list, f"Apple Music 专辑搜索失败: {exc}"

    if not collections:
        return False, {}, raw_json_list, "Apple Music 未找到相关专辑"

    if collection_id_override:
        ranked_collections = collections
    else:
        # Deduplicate global IDs, then inspect only the most plausible albums.
        unique = {}
        for item in collections:
            check_cancelled(cancel_event)
            collection_id = item["collectionId"]
            baseline = _collection_baseline(album, artist, item)
            if collection_id not in unique or baseline > unique[collection_id][0]:
                unique[collection_id] = (baseline, item)

        ranked_collections = [value[1] for value in sorted(unique.values(), key=lambda value: value[0], reverse=True)[:4]]
    candidates = []
    for collection in ranked_collections:
        check_cancelled(cancel_event)
        collection_id = collection["collectionId"]
        preferred_country = collection.get("_search_country", "us")
        collection_candidates = []
        albums_without_tracks = {}
        lookup_countries = _collection_lookup_countries(collection)
        for lookup_country in lookup_countries:
            check_cancelled(cancel_event)
            try:
                lookup = _lookup_collection(
                    collection_id, lookup_country, no_cache, raw_json_list,
                    cancel_event,
                )
                records = lookup.get("results", [])
                songs = [
                    item for item in records
                    if item.get("wrapperType") == "track" and item.get("kind") == "song"
                ]
                source_collection = next((
                    item for item in records if item.get("wrapperType") == "collection"
                ), {})
                if not songs:
                    if collection_id_override and str(source_collection.get("collectionId")) == collection_id:
                        albums_without_tracks[lookup_country] = source_collection
                    continue
                source_collection = dict(source_collection or collection)
                source_collection.setdefault("releaseDate", collection.get("releaseDate", ""))
                source_collection["_search_country"] = lookup_country
                best_storefront = _best_song(
                    title, artist, album, local_track, local_disc, songs,
                    source_collection, collection_id_override,
                )

                # Some CN collections expose no track list even though each
                # individual track is localized in CN.  Locate the track in a
                # sibling storefront, then relocalize only that selected ID.
                if preferred_country and preferred_country != lookup_country:
                    track_id = best_storefront[1].get("trackId")
                    if track_id:
                        try:
                            localized_lookup = _lookup_track(
                                track_id, preferred_country, no_cache,
                                raw_json_list, cancel_event,
                            )
                            localized_song = next((
                                item for item in localized_lookup.get("results", [])
                                if item.get("wrapperType") == "track" and item.get("kind") == "song"
                            ), None)
                            if localized_song:
                                localized_collection = dict(collection)
                                localized_collection["_search_country"] = preferred_country
                                best_storefront = (
                                    _score_song(
                                        title, artist, album, local_track,
                                        local_disc, localized_song,
                                        localized_collection,
                                        collection_id_override,
                                    ),
                                    localized_song,
                                    localized_collection,
                                )
                        except (requests.RequestException, ValueError) as exc:
                            raw_json_list.append((
                                f"🍎 Apple Music 单曲本地化失败 [{track_id}/{preferred_country.upper()}]",
                                str(exc),
                            ))

                collection_candidates.append(best_storefront)
                if best_storefront[0] >= _DECISIVE_MATCH_SCORE:
                    break
            except (requests.RequestException, ValueError) as exc:
                raw_json_list.append((
                    f"🍎 Apple Music 曲目查询失败 [{collection_id}/{lookup_country.upper()}]",
                    str(exc),
                ))

        if collection_id_override and not collection_candidates:
            # China can expose the album and songs on Apple Music while iTunes
            # returns only the collection record or no results at all.
            page_countries = dict.fromkeys((*albums_without_tracks, "cn", *lookup_countries))
            for country in page_countries:
                try:
                    page_collection, songs = _lookup_album_page(
                        collection_id, country, no_cache, raw_json_list, cancel_event,
                    )
                except (requests.RequestException, ValueError) as exc:
                    raw_json_list.append((
                        f"🍎 Apple Music 专辑网页查询失败 [{collection_id}/{country.upper()}]",
                        str(exc),
                    ))
                    continue
                source_collection = dict(page_collection)
                source_collection.update({
                    key: value for key, value in albums_without_tracks.get(country, {}).items()
                    if value
                })
                source_collection["_search_country"] = country
                best_storefront = _best_song(
                    title, artist, album, local_track, local_disc, songs,
                    source_collection, collection_id_override,
                )
                collection_candidates.append(best_storefront)
                if best_storefront[0] >= _DECISIVE_MATCH_SCORE:
                    break

        if collection_candidates:
            best_collection = max(collection_candidates, key=lambda value: value[0])
            candidates.append(best_collection)
            if best_collection[0] >= _DECISIVE_MATCH_SCORE:
                break

    if not candidates:
        return False, {}, raw_json_list, "Apple Music 未能获得候选专辑的曲目表"

    score, song, collection = max(candidates, key=lambda value: value[0])
    if score < 0.40 and mode != "only_album":
        return False, {}, raw_json_list, f"Apple Music 曲目匹配度过低 (最高分: {score:.2f})"

    artist_name, album_artist_name = _resolve_artist_localization(
        song, collection, no_cache, raw_json_list, artist_identities or [], artist,
        cancel_event,
    )
    check_cancelled(cancel_event)
    # iTunes can attach a recording's original release date to individual
    # tracks while the collection has its own album release date.  Album
    # metadata must use the collection date so every track in one matched
    # collection receives the same value.
    collection_release_date = collection.get("releaseDate", "")
    track_release_date = song.get("releaseDate", "")
    release_date = collection_release_date or track_release_date
    api_data = {
        "title": song.get("trackName", ""),
        "artist": _format_artist_credit(artist_name),
        "album": _authoritative_collection_name(song, collection),
        "album_artist": _format_artist_credit(album_artist_name),
        "date": str(release_date)[:10],
        "track": str(song.get("trackNumber", "") or ""),
        "disc": str(song.get("discNumber", "") or ""),
        "medium_count": int(song.get("discCount", 1) or 1),
        "composer": song.get("composerName", ""),
        "match_score": score,
        "metadata_source": "Apple Music",
        "is_direct_apple_collection_id": bool(collection_id_override),
        "apple_collection_id": str(collection.get("collectionId", "")),
        # Preserve the matched collection's artwork so the cover workflow can
        # download it directly instead of repeating a fuzzy Apple search.
        "apple_artwork_url": collection.get("artworkUrl100", "") or song.get("artworkUrl100", ""),
        "apple_storefront": collection.get("_search_country", "us"),
        "release_id": "",
    }
    raw_json_list.append(("🍎 Apple Music 最终采纳", json.dumps({
        "match_score": round(score, 4), "collectionId": api_data["apple_collection_id"],
        "trackId": song.get("trackId"),
        "title": api_data["title"], "artist": api_data["artist"], "album": api_data["album"],
        "collection_release_date": collection_release_date,
        "track_release_date": track_release_date,
        "applied_album_date": api_data["date"],
    }, indent=4, ensure_ascii=False)))
    return True, api_data, raw_json_list, "Apple Music 元数据提取成功"
