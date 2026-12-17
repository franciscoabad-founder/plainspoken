"""
Pause/resume system media playback during dictation.

Uses Windows SystemMediaTransportControls (SMTC) via winsdk to find sessions
that are currently Playing, pause them on hotkey down, and resume them on
hotkey up. If winsdk is not installed or no session is playing, it's a no-op.
"""

import asyncio
import threading

try:
    from winsdk.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as _Manager,
    )
    _AVAILABLE = True
except Exception:
    _AVAILABLE = False

_PLAYING = 4  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.PLAYING

_paused_sessions: list = []
_lock = threading.Lock()


async def _pause_all_async():
    mgr = await _Manager.request_async()
    sessions = mgr.get_sessions()
    paused = []
    for s in sessions:
        try:
            info = s.get_playback_info()
            if int(info.playback_status) == _PLAYING:
                ok = await s.try_pause_async()
                if ok:
                    paused.append(s)
        except Exception:
            pass
    return paused


async def _resume_all_async(sessions):
    for s in sessions:
        try:
            await s.try_play_async()
        except Exception:
            pass


def pause_playing():
    """Pause all currently-playing media sessions. Remembers which to resume."""
    global _paused_sessions
    if not _AVAILABLE:
        return
    try:
        with _lock:
            _paused_sessions = asyncio.run(_pause_all_async())
    except Exception as e:
        print(f"[Plainspoken] media pause error: {e}")


def resume_paused():
    """Resume sessions previously paused by pause_playing()."""
    global _paused_sessions
    if not _AVAILABLE:
        return
    try:
        with _lock:
            sessions = _paused_sessions
            _paused_sessions = []
        if sessions:
            asyncio.run(_resume_all_async(sessions))
    except Exception as e:
        print(f"[Plainspoken] media resume error: {e}")
