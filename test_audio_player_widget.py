import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from audio_player_widget import AudioPlayerWidget


class AudioPlayerCueTests(unittest.TestCase):
    def test_selecting_a_cue_track_limits_slider_to_its_segment(self):
        track = {
            "number": 2,
            "title": "Second",
            "performer": "Artist",
            "start_ms": 30000,
            "end_ms": 60000,
        }
        player = Mock()
        player.duration.return_value = 90000
        slider = Mock()
        state = SimpleNamespace(
            _cue_tracks=[track],
            _audio_path="disc.flac",
            player=player,
            slider=slider,
            track_label=Mock(),
            _cue_start_ms=0,
            _cue_end_ms=None,
            _active_cue_track=None,
            _on_position_changed=lambda position: None,
        )

        AudioPlayerWidget._select_cue_track(state, 0)

        self.assertIs(state._active_cue_track, track)
        self.assertEqual(state._cue_start_ms, 30000)
        self.assertEqual(state._cue_end_ms, 60000)
        slider.setRange.assert_called_once_with(30000, 60000)
        player.setPosition.assert_called_once_with(30000)

    def test_playback_stops_at_the_next_cue_track(self):
        player = Mock()
        slider = Mock()
        slider.isSliderDown.return_value = False
        time_label = Mock()
        state = SimpleNamespace(
            _active_cue_track={"number": 1},
            _cue_start_ms=5000,
            _cue_end_ms=30000,
            player=player,
            slider=slider,
            time_label=time_label,
            _format_time=AudioPlayerWidget._format_time,
        )

        AudioPlayerWidget._on_position_changed(state, 30000)

        player.pause.assert_called_once_with()
        player.setPosition.assert_called_once_with(5000)
        slider.setValue.assert_called_once_with(5000)
        time_label.setText.assert_called_once_with("0:00 / 0:25")


if __name__ == "__main__":
    unittest.main()
