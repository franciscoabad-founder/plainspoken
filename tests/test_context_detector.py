from unittest.mock import patch, MagicMock

from app.context_detector import get_foreground_window_title

@patch('app.context_detector.ctypes.windll', create=True)
@patch('app.context_detector.ctypes.create_unicode_buffer')
def test_get_foreground_window_title_happy_path(mock_create_unicode_buffer, mock_windll):
    # Setup mocks
    mock_hwnd = 12345
    mock_windll.user32.GetForegroundWindow.return_value = mock_hwnd
    mock_windll.user32.GetWindowTextLengthW.return_value = 10

    mock_buffer = MagicMock()
    mock_buffer.value = "Zoom Meeting"
    mock_create_unicode_buffer.return_value = mock_buffer

    # Call function
    title = get_foreground_window_title()

    # Assert
    assert title == "Zoom Meeting"
    mock_windll.user32.GetForegroundWindow.assert_called_once()
    mock_windll.user32.GetWindowTextLengthW.assert_called_once_with(mock_hwnd)
    mock_create_unicode_buffer.assert_called_once_with(11)
    mock_windll.user32.GetWindowTextW.assert_called_once_with(mock_hwnd, mock_buffer, 11)

@patch('app.context_detector.ctypes.windll', create=True)
def test_get_foreground_window_title_no_window(mock_windll):
    # Setup mock to return 0 for hwnd
    mock_windll.user32.GetForegroundWindow.return_value = 0

    # Call function
    title = get_foreground_window_title()

    # Assert
    assert title == ""
    mock_windll.user32.GetForegroundWindow.assert_called_once()
    mock_windll.user32.GetWindowTextLengthW.assert_not_called()

@patch('app.context_detector.ctypes.windll', create=True)
def test_get_foreground_window_title_no_title(mock_windll):
    # Setup mocks
    mock_hwnd = 12345
    mock_windll.user32.GetForegroundWindow.return_value = mock_hwnd
    mock_windll.user32.GetWindowTextLengthW.return_value = 0

    # Call function
    title = get_foreground_window_title()

    # Assert
    assert title == ""
    mock_windll.user32.GetForegroundWindow.assert_called_once()
    mock_windll.user32.GetWindowTextLengthW.assert_called_once_with(mock_hwnd)
    mock_windll.user32.GetWindowTextW.assert_not_called()

@patch('app.context_detector.ctypes.windll', create=True)
def test_get_foreground_window_title_exception(mock_windll):
    # Setup mock to raise Exception
    mock_windll.user32.GetForegroundWindow.side_effect = Exception("Some error")

    # Call function
    title = get_foreground_window_title()

    # Assert
    assert title == ""
