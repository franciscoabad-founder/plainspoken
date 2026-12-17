"""
Plainspoken - Context Detector for Meetings
Periodically checks the foreground window. If it matches a meeting app (Meet, Zoom, Teams),
it pops a Windows toast notification suggesting to start recording.
"""

import time
import threading
import ctypes

# Import settings
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

def get_foreground_window_title() -> str:
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return ""
        buff = ctypes.create_unicode_buffer(length + 1)
        ctypes.windll.user32.GetWindowTextW(hwnd, buff, length + 1)
        return buff.value
    except Exception:
        return ""

def _show_toast(title: str, msg: str):
    try:
        from win11toast import toast
        # Use icon.ico if present, else fallback
        icon_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets", "icon.ico")
        if not os.path.exists(icon_path):
            icon_path = None
        
        toast(title, msg, duration="short", icon=icon_path)
    except ImportError:
        pass
    except Exception as e:
        print(f"[ContextDetector] Toast error: {e}")

def start_context_detector():
    """Starts the daemon thread to detect active meetings."""
    def _run():
        notified = False
        last_meeting_time = 0
        
        while True:
            time.sleep(5)
            title = get_foreground_window_title()
            if not title:
                continue

            # Check if it's a meeting
            # Google Meet titles usually contain "Meet - "
            # Zoom titles are usually "Zoom Meeting"
            # Teams usually contains "Microsoft Teams" and maybe "Meeting"
            is_meeting = False
            title_lower = title.lower()
            if "meet -" in title_lower or "zoom meeting" in title_lower or ("teams" in title_lower and "meeting" in title_lower):
                is_meeting = True

            if is_meeting:
                now = time.time()
                # Don't notify if we already did recently (within 2 hours for the same session)
                if not notified and (now - last_meeting_time > 7200):
                    _show_toast("Reunión detectada", "Abre Plainspoken o presiona Ctrl+Alt para empezar a grabar la reunión.")
                    notified = True
                    last_meeting_time = now
            else:
                # If we are no longer in a meeting, we can reset notified after 5 minutes of no meeting
                if notified and (time.time() - last_meeting_time > 300):
                    notified = False

    threading.Thread(target=_run, daemon=True).start()
