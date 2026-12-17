import pytest
from unittest.mock import patch
from app.paste_service import paste_text

@pytest.fixture
def mock_dependencies():
    with patch('app.paste_service.pyautogui') as mock_pyautogui, \
         patch('app.paste_service.pyperclip') as mock_pyperclip, \
         patch('app.paste_service._get_clipboard_seq') as mock_seq, \
         patch('time.sleep'):
        yield mock_pyautogui, mock_pyperclip, mock_seq

def test_paste_text_happy_path(mock_dependencies):
    mock_pyautogui, mock_pyperclip, mock_seq = mock_dependencies
    mock_pyperclip.paste.return_value = "old_text"
    mock_seq.side_effect = [1, 2, 2] # before, ours, now

    result = paste_text("new_text")

    assert result == "clipboard"
    mock_pyperclip.copy.assert_any_call("new_text")
    mock_pyautogui.hotkey.assert_called_with("ctrl", "v")
    mock_pyperclip.copy.assert_any_call("old_text")

def test_paste_text_sequence_changed(mock_dependencies):
    mock_pyautogui, mock_pyperclip, mock_seq = mock_dependencies
    mock_pyperclip.paste.return_value = "old_text"
    mock_seq.side_effect = [1, 2, 3] # changed by external program during paste

    result = paste_text("new_text")

    assert result == "clipboard"
    mock_pyperclip.copy.assert_any_call("new_text")
    mock_pyautogui.hotkey.assert_called_with("ctrl", "v")
    # Should NOT restore old clipboard since sequence changed
    assert mock_pyperclip.copy.call_count == 1
    mock_pyperclip.copy.assert_called_with("new_text")

def test_paste_text_clipboard_read_fails(mock_dependencies):
    mock_pyautogui, mock_pyperclip, mock_seq = mock_dependencies
    mock_pyperclip.paste.side_effect = Exception("Clipboard locked")
    mock_seq.side_effect = [1, 2, 2]

    result = paste_text("new_text")

    assert result == "clipboard"
    mock_pyperclip.copy.assert_any_call("new_text")
    mock_pyautogui.hotkey.assert_called_with("ctrl", "v")
    # Restore should gracefully handle prev_clip being None/empty
    mock_pyperclip.copy.assert_any_call("")

def test_paste_text_fallback_to_sendinput(mock_dependencies):
    mock_pyautogui, mock_pyperclip, mock_seq = mock_dependencies
    mock_pyperclip.paste.return_value = "old_text"
    mock_seq.side_effect = [1, 2, 2]
    # Simulate hotkey failure
    mock_pyautogui.hotkey.side_effect = Exception("Simulated hotkey error")

    with patch('app.paste_service._send_unicode') as mock_send_unicode:
        mock_send_unicode.return_value = True

        result = paste_text("new_text")

        assert result == "sendinput"
        mock_send_unicode.assert_called_with("new_text")
        # Should attempt to restore clipboard
        mock_pyperclip.copy.assert_any_call("old_text")

def test_paste_text_fallback_to_sendinput_sequence_changed(mock_dependencies):
    mock_pyautogui, mock_pyperclip, mock_seq = mock_dependencies
    mock_pyperclip.paste.return_value = "old_text"
    mock_seq.side_effect = [1, 2, 3] # sequence changed
    mock_pyautogui.hotkey.side_effect = Exception("Simulated hotkey error")

    with patch('app.paste_service._send_unicode') as mock_send_unicode:
        mock_send_unicode.return_value = True

        result = paste_text("new_text")

        assert result == "sendinput"
        mock_send_unicode.assert_called_with("new_text")
        # Should NOT restore clipboard because sequence changed
        assert mock_pyperclip.copy.call_count == 1
        mock_pyperclip.copy.assert_called_with("new_text")

def test_paste_text_complete_failure(mock_dependencies):
    mock_pyautogui, mock_pyperclip, mock_seq = mock_dependencies
    mock_pyperclip.paste.return_value = "old_text"
    mock_seq.side_effect = [1, 2, 2]
    mock_pyautogui.hotkey.side_effect = Exception("Simulated hotkey error")

    with patch('app.paste_service._send_unicode') as mock_send_unicode:
        mock_send_unicode.return_value = False

        result = paste_text("new_text")

        assert result == "failed"
        mock_send_unicode.assert_called_with("new_text")

def test_paste_text_pyperclip_missing():
    with patch('app.paste_service.pyperclip', None), \
         patch('app.paste_service._send_unicode') as mock_send_unicode:
        mock_send_unicode.return_value = True
        result = paste_text("new_text")
        assert result == "sendinput"

def test_paste_text_pyautogui_missing():
    with patch('app.paste_service.pyautogui', None), \
         patch('app.paste_service._send_unicode') as mock_send_unicode:
        mock_send_unicode.return_value = True
        result = paste_text("new_text")
        assert result == "sendinput"
