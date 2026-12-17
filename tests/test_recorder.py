from unittest.mock import patch

from app import recorder


def test_elapsed_not_recording():
    """Test elapsed returns 0.0 when not recording."""
    recorder._recording = False
    assert recorder.elapsed() == 0.0


def test_elapsed_recording_start_time_zero():
    """Test elapsed returns 0.0 when recording but _start_time is 0."""
    recorder._recording = True
    recorder._start_time = 0
    assert recorder.elapsed() == 0.0


@patch("time.time")
def test_elapsed_recording_normal(mock_time):
    """Test elapsed accurately calculates duration when recording."""
    recorder._recording = True
    recorder._start_time = 100.0
    mock_time.return_value = 105.5

    assert recorder.elapsed() == 5.5
