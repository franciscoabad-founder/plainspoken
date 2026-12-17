import pytest
import asyncio
from unittest.mock import patch, MagicMock, AsyncMock, ANY

import app.media_control as mc

@pytest.fixture(autouse=True)
def reset_module_state():
    """Reset module-level state before each test."""
    original_available = mc._AVAILABLE
    original_paused_sessions = mc._paused_sessions.copy()
    yield
    mc._AVAILABLE = original_available
    mc._paused_sessions = original_paused_sessions

def test_pause_playing_not_available():
    mc._AVAILABLE = False
    with patch('app.media_control.asyncio.run') as mock_run:
        mc.pause_playing()
        mock_run.assert_not_called()

def test_pause_playing_success():
    mc._AVAILABLE = True
    fake_sessions = ["session1", "session2"]

    with patch('app.media_control.asyncio.run', return_value=fake_sessions) as mock_run:
        # Patch the async function itself so we don't return unawaited coroutines
        with patch('app.media_control._pause_all_async', new_callable=AsyncMock) as mock_pause_async:
            mc.pause_playing()
            mock_run.assert_called_once()
            assert mc._paused_sessions == fake_sessions

def test_pause_playing_exception(capsys):
    mc._AVAILABLE = True

    with patch('app.media_control.asyncio.run', side_effect=Exception("mocked error")) as mock_run:
        with patch('app.media_control._pause_all_async', new_callable=AsyncMock):
            mc.pause_playing()

            captured = capsys.readouterr()
            assert "[Plainspoken] media pause error: mocked error" in captured.out

def test_resume_paused_not_available():
    mc._AVAILABLE = False
    mc._paused_sessions = ["session1"]

    with patch('app.media_control.asyncio.run') as mock_run:
        mc.resume_paused()
        mock_run.assert_not_called()
        assert mc._paused_sessions == ["session1"] # Unchanged

def test_resume_paused_success():
    mc._AVAILABLE = True
    mc._paused_sessions = ["session1", "session2"]

    with patch('app.media_control.asyncio.run') as mock_run:
        with patch('app.media_control._resume_all_async', new_callable=AsyncMock) as mock_resume_async:
            mc.resume_paused()

            mock_run.assert_called_once()
            # Ensure _paused_sessions is cleared
            assert mc._paused_sessions == []

def test_resume_paused_empty_list():
    mc._AVAILABLE = True
    mc._paused_sessions = []

    with patch('app.media_control.asyncio.run') as mock_run:
        mc.resume_paused()
        mock_run.assert_not_called()

def test_resume_paused_exception(capsys):
    mc._AVAILABLE = True
    mc._paused_sessions = ["session1"]

    with patch('app.media_control.asyncio.run', side_effect=Exception("mocked error")) as mock_run:
        with patch('app.media_control._resume_all_async', new_callable=AsyncMock):
            mc.resume_paused()

            captured = capsys.readouterr()
            assert "[Plainspoken] media resume error: mocked error" in captured.out
            # List should still be cleared even if exception occurs in run
            assert mc._paused_sessions == []

def test_pause_all_async():
    # Use asyncio.run to test the async function since pytest-asyncio is not available
    asyncio.run(_test_pause_all_async_inner())

async def _test_pause_all_async_inner():
    # Mocking _Manager
    mock_mgr = MagicMock()

    session1 = MagicMock()
    info1 = MagicMock()
    info1.playback_status = mc._PLAYING
    session1.get_playback_info.return_value = info1
    session1.try_pause_async = AsyncMock(return_value=True)

    session2 = MagicMock()
    info2 = MagicMock()
    info2.playback_status = mc._PLAYING
    session2.get_playback_info.return_value = info2
    session2.try_pause_async = AsyncMock(return_value=False)

    session3 = MagicMock()
    info3 = MagicMock()
    info3.playback_status = 5 # Not playing
    session3.get_playback_info.return_value = info3
    session3.try_pause_async = AsyncMock()

    session4 = MagicMock()
    session4.get_playback_info.side_effect = Exception("error")
    session4.try_pause_async = AsyncMock()

    mock_mgr.get_sessions.return_value = [session1, session2, session3, session4]

    # We patch the request_async method that belongs to _Manager if it exists
    # But since it's imported inside a try block, we can just patch it if we are on windows or mock the whole class
    # To make it cross platform we patch app.media_control._Manager
    with patch('app.media_control._Manager', create=True) as MockManager:
        MockManager.request_async = AsyncMock(return_value=mock_mgr)

        paused = await mc._pause_all_async()

        assert paused == [session1]
        session1.try_pause_async.assert_called_once()
        session2.try_pause_async.assert_called_once()
        session3.try_pause_async.assert_not_called()

def test_resume_all_async():
    asyncio.run(_test_resume_all_async_inner())

async def _test_resume_all_async_inner():
    session1 = MagicMock()
    session1.try_play_async = AsyncMock()

    session2 = MagicMock()
    session2.try_play_async = AsyncMock(side_effect=Exception("error"))

    await mc._resume_all_async([session1, session2])

    session1.try_play_async.assert_called_once()
    session2.try_play_async.assert_called_once()
