"""Optional macOS 26 WebKit integration test. Loads the public spoken zoo clip
without starting playback. This checks presentation, isolation and cleanup,
not whether YouTube grants playback on the current network.
"""
from pathlib import Path
from types import SimpleNamespace
import sys
import time
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.mac_chrome import MacNavigation


def pump_until(condition):
    from Foundation import NSRunLoop, NSDate
    deadline = time.monotonic() + 20
    while not condition():
        if time.monotonic() > deadline:
            raise RuntimeError('Timed out waiting for the YouTube sheet.')
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))


def main():
    import AppKit
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    app.finishLaunching()
    window = AppKit.NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        AppKit.NSMakeRect(100, 120, 900, 650), AppKit.NSWindowStyleMaskTitled, AppKit.NSBackingStoreBuffered, False)
    window.setReleasedWhenClosed_(False)
    window.makeKeyAndOrderFront_(None)
    adapter = MacNavigation(SimpleNamespace(native=window))
    adapter.native = window
    try:
        discovery = SimpleNamespace(denied_video=lambda request: 'jNQXAC9IVRw')
        adapter.watch_youtube(discovery, 'failed')
        pump_until(lambda: adapter.youtube_sheet is not None and window.attachedSheet())
        sheet = adapter.youtube_sheet
        player = sheet.accessoryView()
        assert not player.configuration().websiteDataStore().isPersistent()
        assert not player.configuration().userContentController().userScripts()
        pump_until(lambda: player.URL() and not player.isLoading())
        answer = []
        player.evaluateJavaScript_completionHandler_(
            "document.querySelector('iframe').src", lambda value, error: answer.append((value, error)))
        pump_until(lambda: answer)
        url = urlsplit(answer[0][0])
        assert url.scheme == 'https' and url.netloc == 'www.youtube-nocookie.com'
        assert url.path == '/embed/jNQXAC9IVRw'
        params = parse_qs(url.query)
        assert params['enablejsapi'] == ['1'] and params['origin'] == ['https://com.broothc.blaze']
        state = []
        player.evaluateJavaScript_completionHandler_(
            "JSON.stringify({controls:document.querySelectorAll('nav button').length,"
            "api:!!window.YT?.Player,ready:typeof player?.getCurrentTime==='function'})",
            lambda value, error: state.append((value, error)))
        pump_until(lambda: state)
        import json
        features = json.loads(state[0][0])
        assert features['controls'] == 4
        print('YouTube sheet checks', features)
        assert player.frame().size.width >= 480 and player.frame().size.height >= 340
        sheet.buttons()[0].performClick_(None)
        pump_until(lambda: adapter.youtube_sheet is None and not window.attachedSheet())
        assert sheet.accessoryView() is None
        print('YouTube sheet presented with the selected ID in an isolated WebKit view and closed cleanly.')
    finally:
        adapter.stop()
        window.close()


if __name__ == '__main__':
    main()
