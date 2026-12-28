"""Isolated, view-only YouTube player. No Blaze bridge, media extraction or shared cookies."""
import re


def player_html(video):
    if not isinstance(video, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{11}', video):
        raise ValueError('Choose a YouTube recording.')
    return f'''<!doctype html><html><head>
<meta name="referrer" content="strict-origin-when-cross-origin">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src https://www.youtube-nocookie.com; style-src 'unsafe-inline'">
<style>html,body,iframe{{margin:0;width:100%;height:100%;border:0;display:block;background:#000}}</style>
</head><body><iframe title="YouTube player" sandbox="allow-scripts allow-same-origin allow-presentation"
allow="encrypted-media; fullscreen; picture-in-picture" allowfullscreen
src="https://www.youtube-nocookie.com/embed/{video}?playsinline=1"></iframe></body></html>'''


def player_sheet(video):
    import AppKit
    import WebKit
    from Foundation import NSURL

    html = player_html(video)
    config = WebKit.WKWebViewConfiguration.alloc().init()
    config.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.nonPersistentDataStore())
    player = WebKit.WKWebView.alloc().initWithFrame_configuration_(AppKit.NSMakeRect(0, 0, 480, 270), config)
    # YouTube's WebView integration uses the installed bundle ID as the
    # referring origin. Never send the local web server address or token.
    player.loadHTMLString_baseURL_(html, NSURL.URLWithString_('https://com.broothc.blaze/'))
    sheet = AppKit.NSAlert.alloc().init()
    sheet.setMessageText_('YouTube')
    sheet.setInformativeText_('If YouTube asks you to sign in, open it in your browser. Practice needs a local file.')
    sheet.setAccessoryView_(player)
    sheet.addButtonWithTitle_('Done')
    sheet.addButtonWithTitle_('Open in YouTube')
    return sheet
