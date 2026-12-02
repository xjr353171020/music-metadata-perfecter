# -*- coding: utf-8 -*-
"""The self-contained preview player used by the main window."""

import os

from mutagen import File as MutagenFile
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
)


class AudioPlayerWidget(QGroupBox):
    def __init__(self, parent=None):
        super().__init__("试听", parent)
        self.setFixedHeight(80)
        self._cue_tracks = []
        self._active_cue_track = None
        self._cue_start_ms = 0
        self._cue_end_ms = None
        self._audio_path = ""

        self.audio_output = QAudioOutput(self)
        self.player = QMediaPlayer(self)
        self.player.setAudioOutput(self.audio_output)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.playbackStateChanged.connect(self._on_state_changed)

        player_layout = QVBoxLayout(self)
        player_layout.setContentsMargins(8, 7, 8, 7)
        player_layout.setSpacing(4)
        player_row = QHBoxLayout()
        player_row.setContentsMargins(0, 0, 0, 0)
        self.track_label = QLabel("未载入单曲")
        self.track_label.setStyleSheet("color: #34495e; font-size: 9pt;")
        self.track_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.track_label.setMinimumWidth(0)
        self.play_button = QPushButton("▶️")
        self.play_button.setFixedSize(28, 24)
        self.play_button.setToolTip("播放 / 暂停")
        self.play_button.clicked.connect(self._toggle_playback)
        self.stop_button = QPushButton("⏹️")
        self.stop_button.setFixedSize(28, 24)
        self.stop_button.setToolTip("停止")
        self.stop_button.clicked.connect(self.stop)
        player_row.addWidget(self.track_label, stretch=1)
        player_row.addWidget(self.play_button)
        player_row.addWidget(self.stop_button)

        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setFixedWidth(72)
        self.time_label.setStyleSheet("color: #7f8c8d; font-size: 8pt;")
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.slider.sliderMoved.connect(self.player.setPosition)
        progress_row.addWidget(self.slider, stretch=1)
        progress_row.addWidget(self.time_label)
        player_layout.addLayout(player_row)
        self.cue_track_combo = QComboBox()
        self.cue_track_combo.setToolTip("选择 CUE 分轨试听")
        self.cue_track_combo.currentIndexChanged.connect(self._select_cue_track)
        self.cue_track_combo.hide()
        player_layout.addWidget(self.cue_track_combo)
        player_layout.addLayout(progress_row)

    def load_track(self, path, cue_sheet=None, cue_error=""):
        if not path or not os.path.isfile(path):
            return
        source = QUrl.fromLocalFile(path)
        self._audio_path = path
        if self.player.source() != source:
            self.stop()
            self.player.setSource(source)
            duration = self._read_audio_duration(path)
            self.slider.setRange(0, duration)
            self.time_label.setText(f"0:00 / {self._format_time(duration)}")
        cue_sheet = cue_sheet or {}
        album_title = cue_sheet.get("title", "")
        self.track_label.setText(album_title or os.path.basename(path))
        if cue_error:
            self.track_label.setToolTip(f"{path}\nCUE 读取失败：{cue_error}")
        elif album_title:
            self.track_label.setToolTip(
                f"{path}\n专辑：{album_title}\n艺人：{cue_sheet.get('performer', '')}"
            )
        else:
            self.track_label.setToolTip(path)

        self._cue_tracks = list(cue_sheet.get("tracks", []))
        self.cue_track_combo.blockSignals(True)
        self.cue_track_combo.clear()
        for track in self._cue_tracks:
            title = track.get("title") or f"曲目 {track['number']:02d}"
            performer = track.get("performer", "")
            label = f"{track['number']:02d} - {title}"
            if performer:
                label += f" · {performer}"
            self.cue_track_combo.addItem(label, track)
        self.cue_track_combo.setVisible(bool(self._cue_tracks))
        self.cue_track_combo.setCurrentIndex(0 if self._cue_tracks else -1)
        self.cue_track_combo.blockSignals(False)
        self.setFixedHeight(108 if self._cue_tracks else 80)
        if self._cue_tracks:
            self._select_cue_track(0)
        else:
            self._active_cue_track = None
            self._cue_start_ms = 0
            self._cue_end_ms = None
            self.slider.setRange(0, self.player.duration() or self._read_audio_duration(path))

    def stop(self):
        self.player.stop()
        self.player.setPosition(self._cue_start_ms if self._active_cue_track else 0)
        self._on_position_changed(self.player.position())

    def clear(self):
        self.player.stop()
        self.player.setSource(QUrl())
        self._cue_tracks = []
        self._active_cue_track = None
        self._cue_start_ms = 0
        self._cue_end_ms = None
        self._audio_path = ""
        self.cue_track_combo.blockSignals(True)
        self.cue_track_combo.clear()
        self.cue_track_combo.hide()
        self.cue_track_combo.blockSignals(False)
        self.setFixedHeight(80)
        self.slider.setRange(0, 0)
        self.time_label.setText("0:00 / 0:00")
        self.track_label.setText("未载入单曲")
        self.track_label.setToolTip("")

    @staticmethod
    def _format_time(milliseconds):
        seconds = max(0, milliseconds // 1000)
        return f"{seconds // 60}:{seconds % 60:02d}"

    @staticmethod
    def _read_audio_duration(path):
        try:
            audio = MutagenFile(path)
            if audio is not None and getattr(audio, "info", None) is not None:
                return max(0, round(audio.info.length * 1000))
        except Exception:
            pass
        return 0

    def _toggle_playback(self):
        if not self.player.source().isValid():
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def _on_position_changed(self, position):
        if (
            self._active_cue_track
            and self._cue_end_ms is not None
            and position >= self._cue_end_ms
        ):
            self.player.pause()
            self.player.setPosition(self._cue_start_ms)
            position = self._cue_start_ms
        if not self.slider.isSliderDown():
            self.slider.setValue(position)
        display_position = (
            position - self._cue_start_ms if self._active_cue_track else position
        )
        display_duration = (
            self._cue_end_ms - self._cue_start_ms
            if self._active_cue_track and self._cue_end_ms is not None
            else self.player.duration()
        )
        self.time_label.setText(
            f"{self._format_time(display_position)} / {self._format_time(display_duration)}"
        )

    def _on_duration_changed(self, duration):
        if self._active_cue_track:
            if self._cue_end_ms is None:
                self._cue_end_ms = duration
            else:
                self._cue_end_ms = min(self._cue_end_ms, duration)
            self.slider.setRange(
                self._cue_start_ms, max(self._cue_start_ms, self._cue_end_ms)
            )
        else:
            self.slider.setRange(0, max(0, duration))

    def _select_cue_track(self, index):
        if not 0 <= index < len(self._cue_tracks):
            return
        track = self._cue_tracks[index]
        duration = self.player.duration() or self._read_audio_duration(self._audio_path)
        start_ms = max(0, int(track.get("start_ms", 0)))
        end_ms = track.get("end_ms")
        if end_ms is None:
            end_ms = duration
        elif duration:
            end_ms = min(int(end_ms), duration)
        if duration and start_ms >= duration:
            self.track_label.setToolTip(
                f"{self._audio_path}\nCUE 曲目起始时间超出 FLAC 时长。"
            )
            return
        self._active_cue_track = track
        self._cue_start_ms = start_ms
        self._cue_end_ms = max(start_ms, int(end_ms)) if end_ms is not None else None
        self.slider.setRange(
            self._cue_start_ms,
            max(self._cue_start_ms, self._cue_end_ms or duration),
        )
        self.player.setPosition(self._cue_start_ms)
        self._on_position_changed(self._cue_start_ms)

    def _on_state_changed(self, state):
        self.play_button.setText(
            "⏸️" if state == QMediaPlayer.PlaybackState.PlayingState else "▶️"
        )
