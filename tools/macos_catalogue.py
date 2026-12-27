"""Private metadata-only pipe in the standalone Mac downloader."""
from contextlib import redirect_stdout
import json
import sys


def serve():
    from yt_dlp import YoutubeDL

    # Keep each search isolated. Share the frozen Python runtime and imports,
    # never a prior query's cookies, playlist state or output.
    output = sys.stdout.buffer
    output.write(b'blaze-catalogue-1\n')
    output.flush()
    with redirect_stdout(sys.stderr):
        while raw := sys.stdin.buffer.readline(8193):
            if len(raw) > 8192 or not raw.endswith(b'\n'):
                return
            target, limit = json.loads(raw)
            if (type(limit) is not int or not 1 <= limit <= 60 or
                    not target.startswith((f'ytsearch{limit}:', 'https://music.youtube.com/search?',
                                           'https://www.youtube.com/results?'))):
                return
            options = dict(quiet=True, no_warnings=True, noprogress=True, cachedir=False,
                           retries=0, extractor_retries=0, socket_timeout=8, simulate=True,
                           skip_download=True, extract_flat='in_playlist', playlist_items=f'1:{limit}')
            try:
                with YoutubeDL(options) as ydl:
                    page = ydl.extract_info(target, download=False)
                    reply = {'page': ydl.sanitize_info(page)}
                encoded = json.dumps(reply, ensure_ascii=False).encode()
                if len(encoded) > 1024**2:
                    encoded = b'{"error":"oversize"}'
            except Exception as error:
                # The parent maps diagnostics to fixed messages before the UI.
                encoded = json.dumps({'error': str(error)[:4096]}).encode()
            output.write(encoded + b'\n')
            output.flush()
