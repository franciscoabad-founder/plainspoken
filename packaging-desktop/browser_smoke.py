"""End-to-end check on a disposable Windows runner. No real audio devices."""
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "win32":
    raise SystemExit("This test only runs in Windows CI")

install = Path(os.environ["RUNNER_TEMP"]) / "Plainspoken Test"
fixture = Path(__file__).with_name("meeting.wav").resolve()
url = "http://127.0.0.1:5000/start"
assert fixture.is_file()
server = subprocess.Popen(
    [install / ".venv/Scripts/python.exe", "run.py", "--web-only"],
    cwd=install, creationflags=subprocess.CREATE_NO_WINDOW,
)
try:
    for _ in range(60):
        if server.poll() is not None:
            raise RuntimeError("Plainspoken exited during startup")
        try:
            with urlopen(url, timeout=2) as response:
                assert response.status == 200
            break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError("Local application did not start")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=[
            "--mute-audio", "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={fixture}",
        ])
        page = browser.new_page(permissions=[])
        page.on("pageerror", lambda error: print("Browser error", error))
        page.route("**/fixture.wav", lambda route: route.fulfill(
            path=fixture, content_type="audio/wav"))
        # Hosted Windows images have no physical audio endpoint. Feed the WAV
        # into an isolated Web Audio stream, never the speakers or system mic.
        page.add_init_script("""
            const NativeContext = window.AudioContext;
            window.AudioContext = class extends NativeContext {
                constructor() { super({sinkId: {type: 'none'}}); }
            };
            navigator.mediaDevices.getUserMedia = async () => {
                const ctx = new AudioContext();
                await ctx.resume();
                const source = ctx.createBufferSource();
                const wav = await (await fetch('/fixture.wav')).arrayBuffer();
                source.buffer = await ctx.decodeAudioData(wav);
                const virtualMic = ctx.createMediaStreamDestination();
                source.connect(virtualMic);
                source.start(ctx.currentTime + 0.15);
                return virtualMic.stream;
            };
        """)
        page.goto(url, wait_until="networkidle")
        page.select_option("#language", "en")
        page.click("#record")
        page.wait_for_selector('#record[aria-pressed="true"]', timeout=8000)
        page.wait_for_timeout(5350)  # full duration of the fixture
        page.click("#record")
        page.wait_for_selector("#record:enabled", timeout=90000)
        text = page.input_value("#output").lower()
        assert "meeting" in text and "tomorrow" in text, page.inner_text("#status")
        page.click("#clear")
        assert page.input_value("#output") == ""
        assert page.request.get("http://127.0.0.1:5000/api/dictation/inbox").json()["total"] == 0
        browser.close()
        print("First dictation OK through virtual input, browser, local server and Whisper")
finally:
    server.terminate()
    server.wait(timeout=15)
