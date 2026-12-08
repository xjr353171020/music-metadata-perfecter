# Architecture

This document describes the current repository, including current limitations. It is not a target architecture. Mandatory agent rules are in [`../AGENTS.md`](../AGENTS.md); investigation procedures are in [`DEBUGGING_GUIDE.md`](DEBUGGING_GUIDE.md).

## 1. System overview

The application is a Windows-oriented PyQt6 desktop metadata editor. It scans only top-level `.mp3` and `.flac` files in the configured music directory, reads and edits a fixed set of embedded tags, compares MusicBrainz and Apple Music/iTunes results, resolves storefront-specific artist presentation, downloads album art, writes tags, and keeps in-memory undo/restore history. Auxiliary workflows convert NCM files, permanently delete reviewed NCM sources, move converted audio into the main directory, delete `.lrc` files, and preview local audio.

External data sources are:

- MusicBrainz Web Service 2 (`release`, `recording`, and `artist` requests);
- Apple iTunes Search/Lookup APIs, used as the Apple Music metadata/storefront adapter;
- Cover Art Archive release artwork;
- optional DeepSeek `deepseek-chat`, used either to choose among existing Apple artist-name candidates or, after a separate explicit action, to structure evidence already present in one filename stem.

The architectural style is a Qt window coordinator around extracted data, rule, service, adapter, and worker modules. The code is already modular around session state, save planning, filesystem execution, tag formats, undo data, Provider adapters, cancellation, background work, cover fetching, and reusable widgets. `main_window.py` remains centralized because it coordinates widget state, selection, caches, worker lifecycles, source choice, save/undo presentation, and local workflows. This is not an MVC/MVVM or dependency-injection architecture, and it should not be rewritten as one without a concrete need.

## 2. Application startup

Importing `config.py` immediately resolves `APP_DIR`, defines the product name in `APP_NAME` and release identifier in `APP_VERSION`, reads `settings.json` beside the source module or packaged executable, and exposes mutable module-global `APP_SETTINGS`. `main.py` then performs this path:

```text
main.py
  -> initialize versioned runtime logging
       -> runtime_logs/runtime-v<APP_VERSION>-YYYYMMDD.log
       -> transcribe stdout/stderr and uncaught exception tracebacks
  -> init_mb_api()                         # currently a no-op
  -> set Qt high-DPI environment variables
  -> QApplication(sys.argv)
  -> apply bundled application icon
  -> apply Windows app-theme palette, stylesheet, and dark title-bar handling
  -> APP_SETTINGS["MAIN_MUSIC_DIR"] or fallback
  -> MusicEditorWindow(music_dir)
       -> create AlbumSession, UndoManager, caches, request counters
       -> build UI and connect undo/event filters
  -> showMaximized()
  -> start_initial_load()
       -> QTimer.singleShot(0, load_file_list)
       -> FileLoaderWorker(music_dir)
       -> up to four stable reader partitions
       -> AudioTagger.read_tags() per top-level MP3/FLAC
       -> FileLoadProgressDialog lane per active reader thread
       -> on_load_finished(sortable, all_files_data)
       -> populate list and establish editor baseline
  -> QApplication.exec()
```

There is no command-line configuration parser, dependency bootstrap, settings schema validation, or database initialization. If the configured directory does not exist, `load_file_list()` returns without starting a loader. An additional window creates a completely new `MusicEditorWindow`, session, and runtime settings copy. Saving settings still updates the process-global persisted defaults and Provider configuration, but already-open windows keep their own workflow/music-directory values. Provider caches remain process-global.

`APP_NAME` is the single user-facing product name used by window titles, startup logs, and the machine-local shortcut. `APP_VERSION` is the single release/log version source. Each behavior-changing iteration updates that constant once; log producers consume it rather than maintaining independent versions. The `v` marker belongs to filenames and display headers, while the configured value itself uses a date-and-iteration shape such as `2026.12.03.2`.

Application icon resources live in `assets/app_icon.png` and `assets/app_icon.ico`. `config.APP_ICON_PATH` resolves the PNG from the source tree or PyInstaller's temporary bundle directory. `main.py` applies it to the `QApplication`, while `build_release.ps1` uses the ICO for the Windows executable and embeds the PNG for runtime use.

For development without VS Code, the supported machine-local entry point is the `Music Metadata Perfecter` Windows desktop shortcut discoverable by searching `meta` in Listary. Its target is the absolute interpreter configured in `.vscode/settings.json`, its argument is the absolute repository `main.py`, and its working directory is the repository root. The shortcut is outside the repository and is not a portable configuration artifact. It does not need to change for normal iterations while those two paths remain stable. Startup through this shortcut follows the same `main.py` path and writes the same runtime log, so diagnostics do not depend on a visible console.

## 3. Module responsibility map

| Module | Responsibility and important API | Allowed dependencies | Prohibited responsibility | Risk |
| --- | --- | --- | --- | --- |
| `main.py` | Process entry point, runtime stream/exception logging, Qt/DPI setup, theme setup, first window | `config`, `mb_api`, `main_window`, `theme`, Qt | Metadata rules or I/O workflows | Low |
| `config.py` | Application path, `APP_NAME`, `APP_VERSION`, `settings.json`, `APP_SETTINGS` | stdlib | UI, Provider logic, tag writes | Medium: import-time mutable config |
| `main_window.py` | `MusicEditorWindow`; UI construction, selection/editor coordination, worker lifecycle, source choice, save/undo reporting | All feature modules and Qt | New Provider algorithms, tag encoding, save/restore rules | High |
| `album_session.py` | `AlbumSession`; loaded/selected metadata, virtual groups, locks, sync keys | stdlib only | Qt, network, filesystem mutation | Medium |
| `save_plan.py` | `SavePlanRequest`, `SaveItem`, `SavePlan`, `build_save_plan`; pure primary/dependent write rules | stdlib only | Qt, taggers, filesystem I/O | High |
| `metadata_save_service.py` | `MetadataSaveService`, `MetadataRestoreService`, result DTOs; prepare cover plans, snapshot, execute FLAC/CUE saves, read back, and conflict-check restore | `audio_tagger`, `cover_resize`, `cue_sheet`, `file_workflow`, `save_plan`, `undo_manager` | Widget state, Provider logic | High |
| `audio_tagger.py` | `AudioTagger`; MP3 ID3 and FLAC read/update/exact managed restore | Mutagen; optional Pillow; `cover_resize` for oversized FLAC artwork | UI, album sync, Provider matching | High |
| `cue_sheet.py` | Read a paired single-file CUE; atomically update disc-level TITLE/PERFORMER/REM metadata and restore conflict-checked byte snapshots | stdlib | FLAC tag mutation, Qt, audio decoding | Medium: preserve encoding and track commands |
| `cover_resize.py` | Decode, fit, pad, and encode artwork; constrain oversized FLAC pictures at the highest fitting JPEG quality before downscaling | Pillow, stdlib | Qt, tag writes | Low |
| `undo_manager.py` | Editor snapshots, managed tag snapshots, optional paired CUE byte snapshots, `SessionPatch`, LIFO saved transactions and limits | stdlib only | Applying widgets or writing files | High |
| `filename_clue.py` | `analyze_filename_clues()`; strict DeepSeek filename contract, evidence validation, cancellation checkpoints, and deterministic whole-result fallback | stdlib, `requests`, `config`, cancellation | Qt, Provider matching, tag writes, caches | High |
| `metadata_api.py` | Run both Providers, normalize cross-source scores, select a default, retain both results | Provider adapters, cancellation | UI, tag writing | High |
| `mb_api.py` | MusicBrainz release/recording/artist requests, matching, identities, caches, pacing | `requests`, `config`, cancellation | UI, Apple rules, tag writes | High |
| `apple_music_api.py` | iTunes collection/track search, storefront strategy, matching, localization calls, caches | `requests`, MB similarity helpers, resolver, cancellation | UI, tag writes | High |
| `artist_name_resolver.py` | Select an existing Apple artist variant; optional DeepSeek tie-break | `requests`, `config` | Inventing artist metadata, tag writes | High |
| `search_cancellation.py` | `SearchCancelled`, event checks, cancellable wait | stdlib | UI reporting, request identity | Low |
| `background_workers.py` | `FetchWorker`, `FilenameClueWorker`, `FileLoaderWorker`, `SaveWorker`, `CoverResizeWorker`, `RestoreWorker` and signal contracts | Qt, filename analysis, tagger, services, cancellation | Direct widget mutation | Medium |
| `cover_fetch_worker.py` | `CoverFetchWorker`; Apple/CAA artwork requests, retry, cancellation, debug stats | Qt, `requests`; delayed MB similarity import | Gallery UI, tag persistence | High |
| `cover_gallery.py` | `CoverGalleryDialog`; display candidates and return selected bytes | Qt | Network or tag writes | Low |
| `library_widgets.py` | Touch-safe list/combo/index widgets and smooth scrolling | Qt | Metadata/session rules | Low |
| `theme.py` | Windows app-theme detection, palette/QSS application, local-style translation, native title-bar mode | Qt, Windows registry/DWM when available | Metadata, Provider, filesystem, session rules | Medium: presentation-wide behavior |
| `ui_components.py` | Loading, settings, versioned raw-debug/export dialogs | Qt, `config` | Provider matching or save rules | Medium: writes debug logs/settings |
| `audio_player_widget.py` | `AudioPlayerWidget`; Qt playback, Mutagen duration read, and CUE-segment preview | Qt Multimedia, Mutagen | Metadata mutation or CUE writes | Low |
| `album_initials.py` | Cross-script album initial/sort key | optional `pypinyin`, `pykakasi` | UI/session mutation | Low |
| `file_workflow.py` | NCM converter resolution/execution, NCM deletion, audio move, `.lrc` cleanup | stdlib, bundled executable | User confirmation or UI messages | High: destructive operations |
| `test_*.py` | `unittest` coverage for state, save/restore, UI, cancellation, Apple behavior | production modules, mocks, Qt, optional `ffmpeg` | Production behavior | Low |
| `.test_audio_meta_diff.py` | Standalone MP3/FLAC container/tag byte-diff diagnostic | stdlib | Production mutation | Low |

No active circular import was found. A few imports are deliberately local: `FetchWorker.run()` imports `metadata_api`, `CoverFetchWorker.run()` imports MB similarity, and `TouchSafeFileList` lazily imports `QScroller`. Moving these to module scope can alter import/startup behavior even though no verified cycle currently requires them.

## 4. UI architecture

`MusicEditorWindow` builds three main areas: workflow actions, a library pane, and local/result metadata panels. It owns Qt objects, event handling, progress dialogs, selection, keyboard shortcuts, request generations, per-window caches, and service factories used by tests. It converts UI state to plain requests and converts plain worker results back to widgets.

Widget-local/presentation state includes:

- editable combo values, checkboxes, lock buttons, cursor/selection positions;
- result-panel line edits and selected Provider button;
- filename-clue action availability, its compact source/no-result text, and fixed pending-field indicators;
- list/header items, hidden search rows, scroll animation, and status markers;
- `current_cover_data`, mixed/modified flags, overlay/progress state;
- audio-player media state.

State that belongs outside widgets includes loaded metadata, virtual groups, lock records, save rules, Provider matching, tag format logic, managed snapshots, filesystem restore, and cancellation checkpoints. These are already extracted and must not be reintroduced into widgets.

Reusable components are deliberately narrow:

- `library_widgets.py`: touch/wheel/list/index behavior only;
- `cover_gallery.py`: choose one downloaded byte payload;
- `audio_player_widget.py`: preview only;
- `theme.py`: process-wide presentation palette and Windows 11 app-theme follow-up;
- `ui_components.py`: loading, settings, and raw-debug dialogs;
- `album_initials.py`: deterministic navigation labels.

Remaining coupling in `main_window.py` is real rather than merely line-count related: editor widgets mirror session metadata; source preferences depend on album identity; save completion updates session, list, undo, and navigation; cover search can chain from metadata search; and undo re-applies both widget and selected session patches. Any extraction must preserve one state owner and these signal boundaries.

### Theme behavior

`main.py` creates a `ThemeController` before the first window. On Windows it reads
`HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize\\AppsUseLightTheme`
(`0` means dark), applies a matching `QPalette` and fallback stylesheet, and asks
DWM for a dark title bar when available. The controller listens for Qt's
`colorSchemeChanged` signal and polls the same preference so a running window
follows later Windows 11 theme changes. Existing widget-local styles are retained
as light-source strings and translated only for dark presentation; switching back
restores those original strings. Non-CSS list colours use semantic colours from
`theme.py` and are refreshed through the controller's `theme_changed` signal.

## 5. Session and editor state

| State | Owner | Lifetime/mutability | Classification and consumers |
| --- | --- | --- | --- |
| `AlbumSession.all_files_data[path]` | `AlbumSession` | Per window/directory; replaced after load, save, restore | Authoritative in-memory metadata view; list, editor, album identity, save plan |
| `selected_files_data[path]` | `AlbumSession` | Rebuilt on selection | Derived/mirrored selection view, usually referencing current loaded dicts; editor comparison and save request |
| `virtual_album_map` / `virtual_album_anchors` | `AlbumSession` | Per directory | Authoritative session-only grouping and stable sorting anchor |
| `locks_data[path][field]` | `AlbumSession` | Per directory | Authoritative lock records; mirrored by visible lock buttons |
| `album_sync_keys` | `AlbumSession` | Per session; defaults to album, album artist, date, genre | Save-plan configuration; preserved by `reset_for_file_load()` |
| `last_selected_album` | `AlbumSession` | Selection lifetime | Derived marker for auto-clearing manually supplied IDs |
| `inputs` / `checkboxes` | Window widgets | Current selection/edit | Authoritative pending unsaved text and elected fields |
| `pending_field_indicators` | Window widgets | Current selection/edit | Derived direct-save difference display; reads `inputs`, checkboxes, and selected Loaded metadata, and never enters a save plan or undo snapshot |
| visible lock buttons | Window widgets | Current selection | Mirror of the first selected path; toggling applies to all selected paths |
| `_editor_baseline` | Window | Replaced after selection/action | Mirrored last captured widget snapshot used to form undo commands |
| `_selection_metadata_baseline` | Window | Replaced after selection/save/restore | Text/cover baseline used to warn before abandoning unsaved metadata edits |
| `current_cover_data` | Window | Current selection/edit | Pending cover bytes or `None`; paired with `_cover_is_mixed` and `cover_modified_in_batch` |
| `mb_inputs`, `available_source_results`, `_current_metadata_source` | Window | Current Provider result | Displayed candidate and source map; result-level source selection; candidate comparison reads current `inputs` |
| filename-clue draft state, status text, and request identity | Window | Current selection/editor/request | Frozen target/source/accepted-value provenance is captured in editor undo; searchable and saveable values themselves still live only in `inputs` |
| `api_cache[path]` | Window | Until directory reload | Cached normalized Provider result, raw logs, and display strings |
| `album_source_preferences[key]` | Window | Until directory reload | Preferred source per virtual/physical album identity |
| `_physical_album_key_cache`, `_cover_fingerprint_cache` | Window | Invalidated on known metadata updates | Derived album/cover identity acceleration |
| `_track_item_cache`, `_header_item_cache` | Window | Directory/list lifetime | Derived Qt object identity, not metadata truth |
| request generations/active IDs/cancelled-ID sets | Window | Per window/process run | Async identity and stale-completion protection |
| `UndoManager` history | Window | Until directory reload/window close | Authoritative in-memory editor/save undo and redo stacks; a new command clears redo |
| MB/Apple/resolver caches | Provider modules | Python process lifetime | Process-global network/decision cache shared by windows |

Parallel-source risks:

- `selected_files_data` is rebuilt on selection and explicitly refreshed for successful save/restore read-back affecting the current selection.
- Widget edits are intentionally not copied into `all_files_data` until a successful write, except the existing lock-propagation path, which updates synchronized in-memory fields immediately.
- Provider query arguments and candidate coloring read the current editor widgets. The `local_metadata` attached to raw debug output deliberately remains a Loaded metadata snapshot.
- `api_cache` is per file and is not generally invalidated by a metadata save; source preference uses album plus cover identity and may change when those fields change.
- Files changed outside the application make `all_files_data` stale until reload/read-back. Saved restore detects managed-field divergence only when undo is attempted.

## 6. Complete metadata lifecycle

| Stage | Owner | Input -> output / transformation | Error, cancellation, and source of truth |
| --- | --- | --- | --- |
| Local scan | `FileLoaderWorker` | configured directory -> top-level MP3/FLAC paths -> up to four round-robin reader partitions; each same-stem FLAC is optionally paired with a validated same-directory single-file CUE | One `ThreadPoolExecutor` task owns each active partition; CUE errors remain a non-fatal per-file read status; no cancellation/generation; filesystem is source |
| Tag read | `AudioTagger.read_tags()` | ID3/Vorbis/Picture tags -> normalized metadata dict | Returns empty defaults and prints format read errors; file is source |
| CUE sidecar read | `cue_sheet.read_cue_sheet()` | CUE text -> disc fields, audio-track labels, INDEX 01 offsets, source path and content hash | Rejects multi-file sheets and mismatched FILE references; disc-level TITLE/PERFORMER must precede FILE in saved output |
| Loaded state | `on_load_finished()` / `AlbumSession` | worker dict -> `all_files_data`, sortable list | UI thread; in-memory dict becomes current window truth |
| Selection | `MusicEditorWindow` | selected paths -> `selected_files_data`, mixed/single combo values, cover state | Reads file directly only if path absent from loaded state; selection view is derived |
| Filename clue draft | `FilenameClueWorker` + `filename_clue.py` + window | explicit single-track basename -> optional DeepSeek five-field result or deterministic local result -> blank unlocked editor fields plus minimal provenance | One uncached 15 s request at most; strict rejection falls back as a whole; cancellation does not fall back; editor remains the only pending metadata source |
| Search request | `do_fetch()` | first selected path plus visible title/artist/album/track/disc and optional IDs -> `FetchWorker` arguments | UI validates required title/track clues; first selected item supplies local debug metadata |
| MusicBrainz | `mb_api.search_mb()` | local clues/MBID -> normalized MB dict, raw records | Cooperative cancellation; 10 s requests, paced waits; release track titles override shared recording titles, and artist credits use the application multi-value separator |
| Apple | `apple_music_api.search_apple_music()` | clues, MB artist identities, optional collection ID -> normalized Apple dict | Cooperative cancellation; 12 s requests; no live retry in this adapter |
| Cross-source comparison | `metadata_api.search_metadata()` | successful source dicts -> one default dict plus `source_results` | Direct IDs override fuzzy choice; textual tie prefers MB; failure only if both fail |
| Artist presentation | Apple adapter + resolver | Apple storefront variants + MB identities -> one existing artist/album-artist pair | Optional DeepSeek tie-break is a selector; its 15 s request lacks cancellation input |
| Result display | window `_fill_mb_panel()` | selected normalized dict -> read-only fields compared with current Editor draft | UI thread; styles refresh on editor changes; Provider result remains a proposal, not local truth |
| User choice/edit | window | source button/field apply/manual combo edit/checkbox/lock/cover -> pending widget state | Editor undo snapshots changes; locked fields reject Provider application |
| Save request | `_execute_save()` | widgets/session -> `SavePlanRequest` | `<preserve>` values are omitted; `<blank>` becomes empty string; no filesystem access |
| Save planning | `build_save_plan()` | request -> immutable `SavePlan` of primary/sync items | Pure; no cancellation; request/session state is source |
| Save execution | `SaveWorker` + `MetadataSaveService` | plan -> FLAC before snapshots, managed tag writes/read-back, then paired CUE disc-field updates/read-back | A stale CUE hash blocks its primary write; a later CUE write failure is reported separately after a successful tag write; no transaction-wide rollback/cancel |
| Tag mutation | `AudioTagger.update_tags()` | partial metadata payload -> MP3/FLAC managed tags | Tagger owns encoding and cover replacement; file becomes persistent truth |
| CUE mutation | `cue_sheet.write_cue_metadata()` | checked `album`, `album_artist`, `genre`, `date` -> disc `TITLE`, `PERFORMER`, `REM GENRE`, `REM DATE` | Preserves encoding, line endings, unrelated commands and track metadata; writes by same-directory temporary file plus replace |
| In-memory refresh | `_finish_save()` | successful read-back -> `all_files_data`, current selection mirror, list status/header | Album rename headers update in place and retain their current-session order; failed/skipped paths keep previous values |
| Saved undo record | `_finish_save()` / `UndoManager` | before/after FLAC snapshots plus optional before/after CUE bytes -> one `SavedMetadataTransaction` | In-memory only; successful paths' editor commands are discarded first |
| Restore/redo | `RestoreWorker` + `MetadataRestoreService` | saved changes or their reversed snapshots -> conflict-checked FLAC restore and exact CUE byte restore -> read-back | Each current side must match either its saved after-state or already-restored before-state; partial operations remain retryable |

MusicBrainz and Apple run sequentially inside one fetch worker. A successful search never writes local tags automatically. Source switching selects a complete normalized result, after which the user may apply individual fields or all eligible fields.

Each local metadata row reserves a fixed 14 x 32 hover target containing an 8 x 8 amber circle. The circle is derived from direct primary-save semantics: it lights only when the field is checked, is not `<保留>`, and its concrete value (`<留白>` means empty) differs from at least one selected Loaded metadata value. Locks do not suppress it, and dependent album synchronization is intentionally not previewed. The tooltip shows the one Loaded metadata value, `（空）`, or `多个不同值`. Selection, editor text, checkbox changes, save/restore read-back, and directory reload refresh this derived presentation.

For a paired single-file CUE, the editor reads disc-level `TITLE`, `PERFORMER`, `REM GENRE`, and `REM DATE` as fallback/primary values for the album, album artist, genre, and date fields. Those same checked fields are written to FLAC tags and to their canonical disc-level CUE commands before `FILE`; disc `TITLE`/`PERFORMER` values are limited to 80 characters, while per-track `TITLE`, `PERFORMER`, `INDEX`, `FILE`, and unknown commands remain untouched. CUE text retains its detected UTF-8/UTF-8-BOM/GB18030 encoding and line ending style. A source SHA-256 prevents overwriting a sidecar changed since load. Successful CUE writes are recorded as exact before/after bytes alongside the corresponding FLAC snapshot so Ctrl+Z/Ctrl+Y restore both files with conflict checks. Only single-FILE sheets whose FILE resolves to the paired audio path are accepted.

The `缺失首曲` scan treats a valid paired CUE as a multi-track disc. It checks the effective disc fields `album`, `album_artist`, and `date`, while blank FLAC-level `title`, `artist`, `track`, and `disc` fields do not make that CUE disc incomplete. Ordinary MP3/FLAC files continue to require the full single-track field set.

### Versioned diagnostics

The application produces three diagnostic log families tied to the same `APP_VERSION`:

| Log family | Filename | Creation and contents |
| --- | --- | --- |
| Runtime | `runtime_logs/runtime-v<version>-YYYYMMDD.log` | Created/appended during startup; contains transcribed stdout/stderr and uncaught exception tracebacks for that version and day |
| Metadata search export | `metadata-search-v<version>-YYYYMMDD-HHMMSS.log` | Explicit export from the metadata debug dialog; contains the displayed search records and a version header |
| Cover search export | `cover-search-v<version>-YYYYMMDD-HHMMSS.log` | Explicit export from the cover debug dialog; contains the displayed cover-search records and a version header |

Runtime logs live under `runtime_logs/` at the application directory. Search logs are user-selected exports and may live elsewhere. Search debugging data remains owned by Provider/worker results and the dialog only renders and exports it; adding a version marker does not move matching or acquisition logic into the UI.

Logs are diagnostic artifacts, not application state, caches, undo history, or test fixtures. They may contain file paths and metadata even though secrets and binary payloads are excluded, so they must not be committed. For active debugging, keep the current version and, when comparison is useful, the immediately preceding version. Once the current version has captured the reproduction, older-version and legacy unversioned logs can be deleted without affecting application behavior.

## 7. Metadata field semantics

The normalized managed shape contains these text fields plus binary cover state:

`title`, `artist`, `album`, `album_artist`, `composer`, `track`, `disc`, `date`, `genre`, `comment`, `cover_data`.

### MP3

| Normal field | ID3 handling |
| --- | --- |
| `title` | `TIT2` |
| `artist` | all `TPE1` text values |
| `album` | `TALB` |
| `album_artist` | all `TPE2` values |
| `composer` | all `TCOM` values |
| `track` / `disc` | `TRCK` / `TPOS`, retained as strings |
| `date` | read `TDRC`, fallback `TYER`; write `TDRC` and remove legacy `TYER`, `TDAT`, `TORY` |
| `genre` | all `TCON` values |
| `comment` | all `COMM` plus `TXXX` entries whose description contains `163 key`; write replaces all `COMM` and those `163 key` entries |
| `cover_data` | first `APIC` on read; writes replace all `APIC` frames |

### FLAC

Text uses Vorbis fields `title`, `artist`, `album`, `albumartist`, `composer`, `tracknumber`, `discnumber`, `date`, and `genre`. Date falls back to `year`; writing `date` removes `year`. Comments combine `comment`, `description`, and keys containing `163 key`; writing removes those managed comment forms and writes values to `description`. The first FLAC picture is read; cover writes clear all pictures and add one front-cover `Picture`.

The application-level multi-value separator is the literal two-backslash string `\\`. MP3 frames and FLAC value lists are joined to this string on read and split on write for artist, album artist, composer, and genre. Track/disc values are not reformatted for writing; Provider matching uses the first numeric substring, and list sorting uses the portion before `/` only when it is entirely numeric.

MusicBrainz artist credits discard Provider joinphrases such as `feat.`, `Remixed by`, `&`, or punctuation and join all non-empty credit names with the same application-level multi-value separator.

An exact `VA` after removing dots/spaces is normalized to `Various Artists` during tag reading and MusicBrainz input preparation. This normalization is not a general artist canonicalizer.

Cover MIME is inferred as PNG only from the PNG signature; every other payload is treated as JPEG. Optional Pillow fills FLAC picture dimensions, but absence of Pillow does not block saving. Normal updates touch only supplied managed fields. Exact restore supplies every managed field and explicit cover state. Existing real MP3/FLAC tests verify that representative unrelated custom tags survive restore.

No format other than MP3 and FLAC is supported by scan/tag/write/restore code.

## 8. External metadata architecture

### MusicBrainz

`search_mb()` accepts fuzzy clues or an explicit release/recording MBID. The clipboard preserves the entity type in a URL. A bare UUID looks up `/release/{id}` first and tries `/recording/{id}` only if the release request returns HTTP 404. Typed URLs do not try the other entity. A direct recording request uses `/recording/{id}?inc=releases+artist-credits+work-rels+artist-rels`; it takes the first returned release. A direct release ID skips release search but still selects a track from that release.

Normal matching is three-stage:

1. Search `/release` with tiered Lucene terms derived from album and lead artist. Rank release text as album 75% and artist 25%; accept at least 0.25.
2. If no release is found, search `/recording` by title/artist and choose a linked release using album 60% and artist 40%.
3. Fetch `/release/{id}?inc=recordings+artist-credits`, score tracks as title 75% and artist 25%, then add 2.0 for an exact numeric track match and 0.5 for an exact numeric disc match. Unless `only_album` or direct release mode applies, reject below 0.35. Fetch the chosen recording detail for final title/artist, composer relations, and date fallback.

For the normalized `artist` field, prefer the embedded recording artist credit and fall back to the release-specific track credit only when the recording credit is absent. MusicBrainz may use the release track credit for a work composer or another release-specific attribution; both credits remain eligible as matching clues, but only the recording credit is emitted as the recording artist.

Artist identities come from `/artist/{id}?inc=aliases`, producing MBID, canonical name, country, aliases, locale, and primary flags. Requests use 10 s timeouts and a cancellable 1 s wait before MusicBrainz calls. Direct entity lookups retry the same request once on HTTP 503 after a cancellable 2 s delay. Ordinary fuzzy matching and optional enrichment do not retry. Raw JSON/status records are accumulated for the debug dialog.

Module caches cover release search keys, release tracklists by release ID, recording details by recording ID, and artist identity by artist MBID. `no_cache=True` bypasses reads but successful calls still populate caches.

### Apple Music/iTunes

The adapter uses `https://itunes.apple.com/search` and `/lookup`, with public Apple Music album pages as a direct-ID fallback.

1. Search albums with a query normally composed from album and artist. Search artist home-country storefronts from MusicBrainz identity evidence, then US and CN, stopping when a storefront contains a collection baseline of at least 0.90.
2. Deduplicate collection IDs and inspect at most the four best collections. Lookup collection tracks across storefront fallbacks; CN can fall back to HK/US, and HK/TW can fall through HK/CN/US.
3. Score a song as title 50%, album 30%, lead artist 20%; without title, album is 70% and artist 30%. Matching track/disc add 0.08/0.04 and the result is capped at 1.0. A direct collection ID plus numeric local track requires exact track/disc for a score of 1.0.
4. Reject below 0.40 except in `only_album` mode. For album-level metadata, prefer the lookup response's collection record over redundant fields embedded in a track; this applies to both matching and the normalized album name. Prefer collection release date over track release date and truncate to ten characters.
5. If a sibling storefront supplied a missing tracklist, look up the selected track ID in the preferred storefront. Then resolve artist presentation with available MB identity evidence.

For a direct collection ID with no songs from any iTunes storefront, try the public Apple Music album page. Prioritize storefronts where iTunes returned the collection, then try CN and the remaining storefronts. Verify the destination storefront and album ID before reading the page's structured track list. Use the same title and track/disc matching, and fill missing collection metadata from the page.

Album search, collection lookup, track lookup, and successful album-page reads each have process-global caches keyed by query/ID plus country. Requests have 12 s timeouts and no adapter-level retry. The exact matched collection's artwork URL/storefront is included for the cover workflow.

### Combined selection

`metadata_api.py` recalculates comparable source quality using title 50%, artist 20%, and album 30%, reweighting when an expected field is absent. Each textual comparison is 85% normalized MB-style similarity plus 15% literal case-folded similarity. Artist comparison permits the local lead artist to match one collaborator component.

Track/disc bonuses are intentionally excluded from cross-source quality. A direct MBID or direct Apple collection ID receives normalized quality 1.0. If both direct overrides are supplied and MusicBrainz succeeds, the explicit MBID takes precedence. Otherwise explicit Apple wins when successful; fuzzy ties prefer MusicBrainz because it provides relationship and Cover Art Archive evidence.

Selection is result-level, not an automatic field-by-field merge. A successful direct result takes precedence over the remembered album source when first displayed and when reselected from cache, without changing that preference. The UI retains both normalized dictionaries in `source_results`, permits explicit source switching, and permits later per-field application. If a direct lookup fails, the combiner records the error in the debug trace; a result from the other source remains available with a visible warning.

## 9. Artist-name resolution

Apple can return different official display names for one track ID across storefronts. MusicBrainz supplies identity evidence: canonical names, country, aliases, locale, and primary flags. `select_artist_variant()` deduplicates existing Apple candidates by artist/album-artist and applies this order when uniquely decisive:

1. artist home-country storefront;
2. MusicBrainz canonical-name match;
3. Japanese JP-storefront writing backed by local/MB Japanese evidence;
4. any MusicBrainz identity/alias match;
5. a sole readable Latin/Japanese candidate;
6. tie-breaker.

The tie-breaker checks an in-memory decision cache, then optionally calls DeepSeek using `DEEPSEEK_API_KEY` from the environment or `APP_SETTINGS`. The model receives local artist text, MusicBrainz identities, and the finite candidate list. Its response is only a country code; code maps that back to an existing candidate. Therefore it is not allowed or able through the normal path to create a new name. If unavailable or invalid, deterministic storefront priority is used.

Privacy/security rules:

- never log or expose the API key;
- remember that candidate names and MusicBrainz identity evidence are sent to DeepSeek;
- do not add file paths, local tags unrelated to identity, or secrets to that payload;
- `settings.json` stores the key as plaintext and must not be committed or pasted into reports.

The decision-cache key currently contains candidate country/name pairs but not identity evidence or local artist. It lasts for the process. The DeepSeek request has a 15 s timeout and does not accept the search cancellation event, so cancellation may be delayed at this stage.

## 10. Save architecture

```text
editor widgets + AlbumSession
  -> SavePlanRequest
  -> build_save_plan()
  -> SavePlan(primary SaveItem(s) with optional disc-level CUE updates, optional dependent sync SaveItem(s))
  -> SaveWorker
  -> MetadataSaveService.execute()
       -> capture every unique path's managed before-state
       -> enforce depends_on success
       -> AudioTagger.update_tags(payload)
       -> read managed tags back
       -> update paired CUE after its primary tag write succeeds
  -> SaveResult
  -> MusicEditorWindow updates all_files_data/list/status
  -> SavedMetadataTransaction(before, after) for successful paths
```

The UI owns sentinel interpretation and field election. Checked fields are recorded separately from actual `field_updates`: `<preserve>` produces no direct update, while `<blank>` produces an empty string. Automatic Provider application respects locks and, on multi-selection, does not apply `title`, `artist`, `track`, or `disc`. A user's explicit current-file write is not blocked by a lock.

Every selected path gets a primary item. Only a single selected primary can produce dependent synchronization:

- a virtual reference syncs only within the same virtual group;
- a physical reference syncs only ungrouped paths with the same non-empty trimmed album and byte-equal artwork (two absent covers also match);
- album can be propagated when non-empty and target-unlocked;
- other fields are restricted to configured `album_sync_keys`, checked state, non-`None` value, and target lock;
- a non-empty reference cover propagates to targets with different artwork. A primary item can request cover removal by marking a `None` cover as modified;
- each sync item depends on successful completion of the reference primary.

`MetadataSaveService` captures all unique before-states before the first mutation. Snapshot-capture failure marks that path failed. Other item failures do not stop later independent items. A dependent item whose dependency failed is skipped; it is not written and is not currently reported as a failed item. Progress is emitted before dependency evaluation. There is no transaction-wide filesystem rollback.

Responsibility placement:

- UI input validation/sentinel handling: `MusicEditorWindow`;
- album/write business rules: `save_plan.py`;
- mutation ordering, snapshots, read-back, partial result: `metadata_save_service.py`;
- FLAC format-specific validation/encoding: `audio_tagger.py`; CUE syntax/serialization: `cue_sheet.py`;
- progress/dialog/errors/in-memory refresh: `MusicEditorWindow` through `SaveWorker` signals;
- later user-requested restore: `MetadataRestoreService` and undo transaction, not save execution.

The directory cover workflow has a user-visible read-only preparation phase. `MetadataSaveService.prepare_cover_resize()` reads the current primary covers, builds the exact cover-only `SavePlan`, estimates undo memory from the snapshots, and returns a `CoverResizePreview` without writing files. `MusicEditorWindow` shows the target directory, chosen size policy, pending file list, skip/error counts, and a confirmation checkbox whose destructive button starts disabled. Only after confirmation does `SaveWorker` execute the prepared plan. A batch is rejected before writing when its saved undo transaction cannot fit the current history byte limit.

## 11. Undo and restore architecture

Two different mechanisms share one LIFO `UndoManager`:

### Unsaved editor undo

`EditorStateSnapshot` contains selected paths, current field text, checkbox/lock state, cursor selections, cover/mixed/modified state, result-panel values, selected source, status/score text, and the optional filename-clue provenance record. `SessionPatch` optionally stores previous metadata/locks or source-preference/API-cache entries. Lock commands scope their session patch to selected tracks plus any same-album tracks actually affected by lock propagation, and physical-album matching reuses the existing cover-identity caches. Continuous typing in the same field/path can merge within 0.55 seconds. Applying undo suspends recording so restoration does not create a new command.

The undo and redo stacks share limits of 40 commands and 128 MiB. Equal cover bytes share storage through a dictionary keyed by the immutable bytes themselves. The history size walk also identifies which payloads the pool still needs. Undo moves a command to redo, redo moves it back to undo, and a new command clears redo. Virtual-album grouping, skip markers, settings, and local file workflows are not represented as editor undo commands.

### Saved-file restore

Before/after managed metadata is represented by immutable `ManagedMetadataSnapshot`, including empty fields and explicit cover state. Successful writes are grouped into one `SavedMetadataTransaction`. Before pushing it, editor commands affecting successful paths are discarded, so the next Ctrl+Z restores the saved files rather than only changing stale widgets.

`MetadataRestoreService` reads current managed metadata and compares its fingerprint to the transaction's recorded `after` snapshot. A mismatch is an external-change conflict and is not overwritten. A matching file is restored through `AudioTagger.restore_managed_tags()`, read back, and verified against `before`. Unmanaged tags are outside the fingerprint and are preserved by the format-specific managed restore.

Restore runs in `RestoreWorker`. Successful paths update `all_files_data`, are removed from the transaction, and can restore selection to the first success. Failed/conflicting paths remain in the same top transaction for retry. History is not persisted to disk; application exit or directory reload loses it. There is no durable journal, crash recovery, or automatic rollback after save failure.

## 12. Threading and asynchronous execution

| Worker | Input | Output signals | Cancellation/stale handling |
| --- | --- | --- | --- |
| `FileLoaderWorker` | directory | progress `(current,total,filename)`, finished `(sortable,data)` | No cancellation or request generation |
| `FetchWorker` | local clues, IDs, local metadata, request ID/event | progress text; finished `(success,data,raw,msg,path,id,cancelled)` | Event + `requestInterruption`; Provider checkpoints; window ID rejection |
| `FilenameClueWorker` | one basename, API key, target path, request ID/event | finished `(result,path,id,cancelled)` | Analyzer checks cancellation before/after the optional blocking request; window rechecks request ID, path, current blanks, and locks |
| `CoverFetchWorker` | artist, album, release/artwork identity, request ID/event | progress text; finished `(images,stats,raw,id,cancelled)` | Event + interruption; retry waits are cancelable; window ID rejection |
| `SaveWorker` | immutable `SavePlan`, service | item progress, result/failure | No cancellation; close is blocked while running |
| `RestoreWorker` | transaction changes, service | item progress, result/failure | No cancellation; close is blocked while running |

All workers are `QThread` subclasses. They own plain inputs and emit plain results; they do not access widgets. `MetadataSaveService` and `MetadataRestoreService` are Qt-free and report progress through callbacks that workers convert to signals. UI updates happen in connected window slots.

Metadata/cover/filename-clue cancellation sets a `threading.Event`, calls `requestInterruption()`, marks the active request ID as cancelled, and disables conflicting controls until completion. Provider code checks the event before/after network calls and inside loops; MB pacing and cover retry waits are event-aware. Filename analysis checks before and after its single DeepSeek call, so `Esc` prevents fallback or editor mutation but a blocking request can only return control after response or its 15 s timeout. The artist-name DeepSeek tie-break request remains separate and has no cancellation argument.

Stale-result prevention is separate: metadata, cover, and filename-clue generations monotonically assign IDs; completion slots return immediately unless the ID equals the active ID. Cancelled IDs also prevent a cancellation race from being displayed as failure. Filename completion additionally requires both its emitted path and the currently selected path to equal the active target. Progress signals do not carry IDs, so metadata/cover progress safety depends on only one same-kind worker being active and cancelled fetch progress being suppressed.

MusicBrainz and Apple metadata acquisition are sequential within one worker, not parallel. Auxiliary NCM conversion, audio moves, lyric deletion, settings writes, debug-log export, and temporary cover-file writes still execute synchronously on the UI thread.

Filename clue analysis is a separate explicit single-track action. With a configured key, the Qt-free entry sends only the filename stem, fixed five-key schema, and extraction constraints to `deepseek-chat`; it does not send directory paths, tags, covers, audio, or settings. Any malformed, duplicate-key, extra-key, wrong-type, out-of-range, or lexically untraceable response is discarded in full before deterministic local parsing starts from the original stem. Local parsing accepts `-` without surrounding spaces; for artist/title splits it prefers hyphens with spaces on both sides, ignores hyphens inside parentheses, and leaves standalone version qualifiers such as `Live` and `Remastered` intact. There is no retry or cache. The window writes accepted non-empty values into blank, unlocked editor fields through one `_record_editor_mutation()` command, preserves checkbox state, and does not invoke Provider search, `SavePlan`, or tag writes.

After application, `FilenameClueDraftState` retains only the target path, source, and values actually filled by that result. It is provenance for the current editor draft, not another metadata store. While this provenance is active, the filename action remains disabled so another result cannot replace or mix its source record. An actual change to `title`, `artist`, `album`, `track`, or `disc` through typing, a combo selection, or Provider application clears the provenance inside the same reversible editor command; checkbox, lock, cover, and other-field changes do not. Successful primary save read-back removes only fields whose planned and read-back values both equal the accepted filename value. The status clears when none remain, while unchecked or failed fields retain it. Accepted selection changes and directory reload cancel any active filename request, invalidate its request identity, and clear the provenance.

Worker cleanup connects `QThread.finished` to a slot that calls `deleteLater()` and clears the stored worker only if identities match. Closing during a search requests cancellation and ignores that close event; closing during save/restore is simply ignored until completion.

## 13. Cover-art workflow

```text
normalized metadata result
  -> MusicBrainz release_id and/or Apple artwork URL/storefront
  -> CoverFetchWorker
       -> exact Apple artwork reuse, else fuzzy iTunes cover search
       -> first front image from Cover Art Archive release
       -> retry selected transient HTTP statuses
  -> raw byte candidates + per-source stats/debug records
  -> CoverGalleryDialog decodes thumbnails with QImage
  -> selected bytes
  -> current_cover_data + cover_modified_in_batch
  -> SavePlan cover flags
  -> AudioTagger APIC/FLAC picture replacement
```

When metadata already matched an Apple collection, its artwork URL is preferred and fuzzy Apple cover search is skipped. The URL's `100x100bb` segment is changed to `10000x10000bb`. Otherwise the worker searches US, GB, JP, and CN using album/artist variants. It scores every artwork candidate in the current response (75% album, 25% artist) before it stops searching at 0.75. The minimum accepted score is 0.25.

Cover Art Archive uses the MusicBrainz release ID and downloads the first image marked `front`. The common request helper retries up to four times for 429/500/502/503/504 and request exceptions, with incremental cancelable waits and 10/15 s request timeouts.

The worker does not transform or explicitly validate downloaded image bytes. The gallery's `QImage.fromData()` supplies display dimensions and implicit decode feedback, but invalid bytes are not rejected by a dedicated validation layer. `复制封面` publishes both a standard clipboard image and an application-specific MIME payload containing the exact embedded bytes; an in-application paste prefers that validated raw payload, so JPEG/PNG encoding and byte size are preserved. Clipboard images from other applications still fall back to PNG when alpha is present, otherwise high-quality JPEG. Saved bytes remain separate from Provider text metadata.

Selection cover states are:

- all selected covers byte-equal: `current_cover_data` holds that value and `_cover_is_mixed=False`;
- selected covers differ: `current_cover_data=None`, `_cover_is_mixed=True`;
- user pasted/chose a cover: bytes set, mixed cleared, `cover_modified_in_batch=True`;
- unchanged selection: `cover_modified_in_batch=False`, so primary save does not rewrite cover.

Cover changes are editor-undoable, and saved cover state participates in filesystem restore fingerprints. There is no durable cover cache; only exact Apple artwork identity retained in `api_cache` can avoid a fuzzy lookup.

Both directory cover buttons run `CoverResizePreviewWorker` with the window's directory. The resize button passes the configured width and height; the JPG-only button passes `None`. `cover_resize.py` produces baseline RGB JPEG in both modes, applying EXIF orientation and compositing transparency over black when re-encoding. A fixed size fits and pads the artwork; no target retains the oriented image dimensions without resampling. Already compliant JPEG bytes are reused, and no write is planned if the stored MIME is also `image/jpeg`.

The service scans top-level files and returns an exact `SavePlan` of independent cover-only items without writing. The modal dialog defaults to Cancel and enables the write button only after the checkbox is selected. Execution checks the prepared managed-metadata fingerprint. The tagger replaces the primary picture in place, preferring front artwork and using the description to break ties. It preserves other pictures and the existing MP3 ID3v2.3 or ID3v2.4 version. Successful read-back refreshes the loaded/selected metadata and cover preview without saving the editor draft. Cover-only undo/redo uses the same saved transaction history.

## 14. Local file workflow

`file_workflow.py` verifies these behaviors:

- `convert_ncm_files()` runs the bundled `Ncm...exe` once per top-level `.ncm` file with `subprocess.run(check=True)`. It preserves source NCM files. In development the executable is resolved beside the module; in a frozen PyInstaller process it is resolved under `sys._MEIPASS`.
- `delete_ncm_files()` permanently deletes the exact reviewed list. `MusicEditorWindow.confirm_delete_ncm()` displays a modal file list and explicit destructive confirmation first. This operation is not undoable.
- `move_audio_files()` moves top-level MP3/FLAC files between distinct directories, creates the target, and avoids existing names with ` (n)` suffixes. Directory names are literal for NCM enumeration, audio moves, and lyric cleanup. The move result includes individual failures and triggers a library refresh whenever at least one file moved.
- `clean_lrc_files()` permanently deletes top-level `.lrc` files in both configured directories. The current UI invokes it without confirmation and it is not undoable.
- `SettingsDialog` edits download directory, music directory, DeepSeek key, and the batch cover width and height. `save_settings()` writes UTF-8 JSON next to the source application or packaged executable. Changing the main directory triggers a reload.

These helpers currently run synchronously under a wait cursor, so large operations can block the UI. Return success generally means the workflow ran, not that every individual conversion/move succeeded; individual failures are printed and counts can be lower than discovered files.

`config.py` checks `sys.frozen` and uses the executable directory for packaged settings. `build_release.ps1` is the reproducible Windows packaging entry point: it requires an explicit Python interpreter, reads `config.APP_VERSION`, builds a one-file/no-console PyInstaller executable with the NCM converter embedded, creates a ZIP containing the EXE and license notices, and writes SHA-256 checksums. Generated `build/`, `dist/`, and `.spec` files remain ignored.

## 15. Caches and identity

| Cache/identity | Key | Lifetime/invalidation | Stale-data risk |
| --- | --- | --- | --- |
| MB release search | normalized album/sub/artist word tuples + mode | Process; bypass read with `no_cache`; no clear API | Provider data and heuristics can outlive edits/windows |
| MB release tracklist | release MBID | Process | Remote release changes not observed |
| MB recording detail | recording MBID | Process | Remote relationship changes not observed |
| MB artist identity | artist MBID | Process | Country/alias changes not observed |
| Apple album search | case-folded query + country | Process | Remote/storefront changes not observed |
| Apple collection lookup | collection ID + country | Process | Tracklist/storefront changes not observed |
| Apple public album page | collection ID + country | Process | Successful page metadata and tracklists can become stale |
| Apple track lookup | track ID + country | Process | Localized name changes not observed |
| Resolver decision | candidate country/artist/album-artist tuples | Process; only DeepSeek success cached | Key omits local/MB identity evidence |
| `api_cache` | absolute file path | Per window; cleared on directory load | Saved/manual metadata can leave cached proposal based on old clues |
| source preference | virtual group, physical `(album,cover hash)`, or file path | Per window; cleared on load; undo patchable | Album/cover changes alter identity; old key can remain |
| physical album key | path + observed album/cover object identity | Per window; explicit invalidation on known metadata changes | External edits are invisible until reload |
| cover fingerprint | byte-object identity | Per window; globally cleared on known metadata changes | Memory growth bounded only by session/reset |
| list items/headers | path/header identity | Per directory/list rebuild | Must not be treated as metadata truth |
| metadata/cover request ID | monotonic per-window generation | Window lifetime | Guards completion, not module caches |

`no_cache` prevents reading per-Provider caches but successful calls still write them. Directory reload clears window caches but not module caches. Most cache writes follow request cancellation checks; no transactional cache invalidation contract exists.

## 16. Architectural invariants

1. Persistent metadata mutation flows through `SavePlan` -> save service -> `AudioTagger`.
2. Planning remains pure and independent of Qt/filesystem state.
3. Filesystem services remain independent of widgets and report plain result objects.
4. `AudioTagger` alone maps normalized fields to MP3/FLAC tags.
5. `AlbumSession` remains free of Qt, network, and filesystem dependencies.
6. Physical album identity is non-empty album text plus cover fingerprint; virtual album identity is explicit group membership.
7. Multi-selection does not generate dependent album-sync writes.
8. Locks affect Provider application and dependent writes, not an explicit direct primary write.
9. Track-specific fields are not automatically applied from one Provider result to multiple selected tracks.
10. Cover mixed/absent/modified states remain distinct.
11. Before-state is captured before any item in a plan is mutated.
12. Dependent writes require their primary path to have succeeded.
13. Partial save success is retained; no automatic rollback is implied.
14. Saved restore requires current managed state to equal recorded post-save state.
15. Restore replaces every managed field and explicit cover state while preserving unrelated tags.
16. Editor undo never performs filesystem restoration; saved transactions always do.
17. Worker threads never mutate widgets directly.
18. Cooperative cancellation does not replace request-generation stale-result checks.
19. A cancelled completion is not shown as an ordinary Provider failure.
20. Provider source choice is whole-result choice; field application remains explicit.
21. DeepSeek may select only an existing candidate and secrets never enter debug logs.
22. Directory reload resets per-window state/history; saved undo is not durable.
23. Filename-clue provenance never supplies search or save metadata; only the existing editor inputs do.
24. Pending-field indicators are non-interactive derived presentation and never alter direct-save, lock, synchronization, or undo behavior.

## 17. Known risks and technical debt

### Risk: dense window coordination

**Where:** `main_window.py`, `MusicEditorWindow`

**Why it exists:** One window coordinates several state mirrors and Qt lifecycles.

**Failure mode:** A local change can omit cache invalidation, undo baseline, control state, or worker cleanup.

**Safe modification strategy:** Trace one workflow end to end; extract only a proven responsibility with one owner and explicit signals.

**Verification:** Relevant UI tests plus full suite; manually exercise the exact selection/search/save/undo path.

### Risk: mirrored editor/session state

**Where:** `all_files_data`, `selected_files_data`, widgets, `_editor_baseline`, `api_cache`

**Why it exists:** Unsaved UI edits and loaded/persisted metadata have different lifetimes.

**Failure mode:** Display, planning, album identity, or undo can consume an older mirror.

**Safe modification strategy:** Fix the earliest synchronization boundary and avoid another cache/store.

**Verification:** Compare local, selected, widget, plan, written, read-back, and restored values.

### Risk: album synchronization identity

**Where:** `save_plan.py`, physical/virtual album helpers in `main_window.py`

**Why it exists:** Physical grouping uses album plus cover; temporary grouping overrides physical identity.

**Failure mode:** Unrelated files receive dependent writes, or intended siblings are missed.

**Safe modification strategy:** Preserve virtual membership, ungrouped exclusion, cover fingerprint, checkbox, sync-key, and lock rules together.

**Verification:** Extend `test_save_plan.py` with physical, virtual, locked, cover, and dependency cases.

### Risk: partial save without rollback

**Where:** `metadata_save_service.py`, `_finish_save()`

**Why it exists:** Each file is independently mutable and failures do not stop later independent writes.

**Failure mode:** Some files are changed while others fail; dependency-skipped files are not listed as failed.

**Safe modification strategy:** Do not add implicit rollback in UI code. Change result semantics/service behavior only with explicit tests and UX decisions.

**Verification:** Inject capture/write/read-back/dependency failures and inspect saved transaction membership.

### Risk: undo consistency is memory-only

**Where:** `undo_manager.py`, save/restore completion in `main_window.py`

**Why it exists:** History stores rich snapshots but has no durable journal.

**Failure mode:** Exit/reload loses restore ability; external managed edits create conflicts; mirrored selection can remain stale.

**Safe modification strategy:** Preserve fingerprints, strict LIFO, partial retry, recording suspension, and successful-path filtering.

**Verification:** `test_undo_manager.py`, `test_metadata_restore.py`, application-level undo tests.

### Risk: Provider heuristics and normalization

**Where:** `mb_api.py`, `apple_music_api.py`, `metadata_api.py`, `audio_tagger.py`

**Why it exists:** Matching, presentation, and format normalization occur at different legitimate boundaries.

**Failure mode:** A scoring bonus selects an unrelated release, presentation changes unexpectedly, or two layers normalize differently.

**Safe modification strategy:** Decide whether a rule is Provider acquisition, cross-source comparison, artist selection, or tag encoding; change only that owner.

**Verification:** Deterministic mocked candidates, including conflicting exact/fuzzy and numeric-position cases.

### Risk: global cache invalidation

**Where:** MB/Apple/resolver module globals and window `api_cache`

**Why it exists:** Caches optimize a personal desktop process with no expiry layer.

**Failure mode:** Remote changes or edited local clues do not trigger a fresh decision.

**Safe modification strategy:** Preserve existing keys unless a bug proves them insufficient; add explicit invalidation tests before changing scope.

**Verification:** Run repeated searches with/without `no_cache` and assert network calls and selected data.

### Risk: cancellation gaps and stale workers

**Where:** workers, `search_cancellation.py`, window request IDs, DeepSeek call, loader

**Why it exists:** HTTP calls block until timeout; metadata, cover, and filename-clue operations have distinct generations and cancellation timing.

**Failure mode:** Cancellation appears slow, old UI progress leaks, or overlapping directory loads overwrite state.

**Safe modification strategy:** Keep event checkpoints and generation checks separate; add identity to any newly concurrent operation.

**Verification:** Controlled delayed workers that finish out of order, cancel during waits/calls, and emit completion after a new ID.

### Risk: cover state and validation

**Where:** window cover flags, `CoverFetchWorker`, gallery, save plan, snapshots

**Why it exists:** Binary payload, mixed selection, unchanged cover, and explicit absence are distinct.

**Failure mode:** Mixed cover becomes removal, unchanged cover is rewritten, invalid bytes are saved, or restore misses cover state.

**Safe modification strategy:** Carry bytes and flags separately and add explicit decode/validation only in the cover acquisition boundary.

**Verification:** Mixed, cover-only, text-only, no-cover restore, invalid image, and dependent-cover cases.

### Risk: hidden local configuration and release inputs

**Where:** `.vscode/settings.json`, `settings.json`, `requirements*.txt`, `config.py`, `build_release.ps1`, build artifacts

**Why it exists:** The interpreter and settings are machine-local, while release packaging embeds a converter and generates artifacts beside ignored settings and logs.

**Failure mode:** Wrong Python, dependency drift, leaked API key/local metadata, omitted bundled resources, or accidental publication of settings/logs.

**Safe modification strategy:** Follow `AGENTS.md` interpreter rules, keep runtime/build manifests current, use `build_release.ps1`, and publish only its named EXE/ZIP/checksum outputs.

**Verification:** Report the exact interpreter; run `pip check` and tests; inspect the archive/ZIP; launch the packaged EXE from an isolated directory; never publish settings or logs.

### Risk: synchronous destructive local workflows

**Where:** `file_workflow.py` calls from `main_window.py`

**Why it exists:** Auxiliary operations predate worker abstractions.

**Failure mode:** UI freezes, source files move/delete without undo, and partial failure is under-reported.

**Safe modification strategy:** Preserve source-retention and confirmations; require explicit scope before changing destructive semantics or threading.

**Verification:** Temporary directories with collisions/failures and confirmation-path UI tests.

### Risk: live external behavior is untested

**Where:** all Provider and artwork integrations

**Why it exists:** Automated tests mock network calls.

**Failure mode:** Endpoint/schema/rate-limit/storefront changes break runtime despite green tests.

**Safe modification strategy:** Keep raw-debug records, bounded timeouts, and graceful fallback; avoid tests that require live services by default.

**Verification:** Authorized manual lookup with non-sensitive data plus mocked regression coverage.

## 18. Safe extension points

| Extension | Correct owner and files to review |
| --- | --- |
| New metadata Provider | Add a normalized adapter, then review `metadata_api.py`, `background_workers.py`, source controls/cache in `main_window.py`, cancellation, raw-debug format, and Provider tests. Current UI is hard-coded to two sources. |
| New metadata field | Update `audio_tagger.py` managed mappings, both managed-field lists/snapshot model in `undo_manager.py`, UI `field_configs`, Provider normalized outputs as applicable, save/restore tests, and multi-select/sync policy. |
| New audio format | Update loader glob/filter, every `AudioTagger` read/update/restore branch, file-move filters, managed restore tests, cover semantics, and packaging dependencies. |
| New sidecar format | Keep sidecar parsing/serialization separate from tag interpretation; define pair validation and atomic writes in a stdlib module, include before/after bytes in saved transactions, and verify conflict-checked restore. |
| New matching rule | Provider-internal rule belongs in `mb_api.py` or `apple_music_api.py`; cross-source comparability belongs in `metadata_api.py`; add deterministic score/selection tests. |
| New cover source | Extend `CoverFetchWorker` result/stats/debug handling and cancellation/retry behavior; review gallery and cover tests. Do not write tags there. |
| New background operation | Add a focused worker/signal contract in `background_workers.py` or a dedicated worker module, then create/clean it in the window with close/cancel rules and stale identity if overlap is possible. |
| New editor command | Use `_record_user_editor_change()` for normal widget signals or `_record_editor_mutation()` for atomic programmatic actions; extend snapshots/session patches only for state required to reverse it. |
| New filename-clue rule | Keep evidence parsing in `filename_clue.py`, return only the fixed five-field result, and test through `analyze_filename_clues()` plus the existing window boundary. Do not turn it into a Provider or tag writer. |
| New save rule | Implement in `save_plan.py` with plain request data and tests; review service result semantics and window reporting only if the plan/result contract changes. |

Do not create an interface or registry merely to anticipate one of these extensions. Add the narrowest boundary required by an actual feature.
