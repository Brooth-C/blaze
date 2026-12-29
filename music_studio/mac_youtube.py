"""Isolated YouTube practice player. No Blaze bridge, audio access or shared cookies."""
import re
import secrets


# This document is only loaded by the separate, nonpersistent WebKit sheet.
# The official iframe API controls playback. It never sees a local file, app
# token, or the loopback server's origin.
_PLAYER = """<!doctype html><html lang="en"><head>
<meta charset="utf-8">
<meta name="referrer" content="strict-origin-when-cross-origin">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; frame-src https://www.youtube-nocookie.com; script-src 'nonce-__NONCE__' https://www.youtube.com; style-src 'nonce-__NONCE__'">
<style nonce="__NONCE__">
:root{color-scheme:light dark;font:13px -apple-system,system-ui,sans-serif}
body{margin:0}iframe{display:block;width:100%;height:270px;border:none;background:black}
nav{display:flex;align-items:center;gap:6px;padding:10px 1px 5px}
button,select{min-height:27px;font:inherit;font-variant-numeric:tabular-nums}
#toggle[aria-pressed=true]{color:white;background:#1662ca;border-radius:6px;border:0}
label{margin-left:auto}output{font-size:12px;display:block}
</style></head><body>
<iframe id="youtube" title="YouTube player" sandbox="allow-scripts allow-same-origin allow-presentation"
allow="encrypted-media; fullscreen; picture-in-picture" allowfullscreen
src="https://www.youtube-nocookie.com/embed/__VIDEO__?playsinline=1&amp;enablejsapi=1&amp;origin=https%3A%2F%2Fcom.broothc.blaze"></iframe>
<nav aria-label="Practice controls">
<button id="start" disabled>Set A</button><button id="end" disabled>Set B</button>
<button id="toggle" aria-pressed="false" disabled>Loop</button><button id="clear" disabled>Clear</button>
<label for="rate">Speed</label><select id="rate" disabled><option>1×</option></select>
</nav><output id="hint">Play the video, then set A and B to repeat a passage.</output>
<script nonce="__NONCE__">
const el=id=>document.getElementById(id);
const start=el('start'),end=el('end'),toggle=el('toggle'),clear=el('clear'),rate=el('rate'),hint=el('hint');
let player,a=null,b=null,loop=false,timer,started=false;
function stamp(t){return Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0')+'.'+Math.floor(t*10)%10;}
function draw(){
    start.textContent=a===null?'Set A':'A '+stamp(a);
    end.textContent=b===null?'Set B':'B '+stamp(b);
    start.disabled=!started;end.disabled=clear.disabled=a===null;toggle.disabled=b===null;
    toggle.setAttribute('aria-pressed',String(loop));
    hint.textContent=loop?'Repeating the selected passage.':b!==null?'Loop paused.':a!==null?'Set B at least half a second after A.':'Play the video, then set A and B to repeat a passage.';
}
function repeat(){
    if(document.hidden||!loop||player.getPlayerState()!==1)return;
    if(player.getCurrentTime()>=b)player.seekTo(a,true);
}
function failed(){
    clearInterval(timer);started=loop=false;a=b=null;rate.disabled=true;draw();
    hint.textContent='YouTube playback unavailable. Try Open in YouTube or use a local file.';
}
function syncRate(){
    const rates=player.getAvailablePlaybackRates();
    rate.replaceChildren(...rates.map(r=>new Option(r+'×',String(r))));
    rate.value=String(player.getPlaybackRate());rate.disabled=rates.length<2;
}
start.onclick=()=>{a=player.getCurrentTime();b=null;loop=false;draw();};
end.onclick=()=>{
    const now=player.getCurrentTime();
    if(now<a+.5){hint.textContent='Move at least half a second past A before setting B.';return;}
    b=now;loop=true;player.seekTo(a,true);draw();
};
toggle.onclick=()=>{loop=!loop;if(loop)player.seekTo(a,true);draw();};
clear.onclick=()=>{a=b=null;loop=false;draw();};
rate.onchange=()=>{player.setPlaybackRate(Number(rate.value));setTimeout(syncRate,400);};
function onYouTubeIframeAPIReady(){
    player=new YT.Player('youtube',{events:{
        onReady:()=>{syncRate();},
        onPlaybackRateChange:syncRate,
        onStateChange:({data})=>{
            clearInterval(timer);
            if(data===1){started=true;syncRate();draw();timer=setInterval(repeat,100);}
            if(data===0&&loop&&!document.hidden){player.seekTo(a,true);player.playVideo();}
        },
        onError:failed
    }});
}
window.addEventListener('pagehide',()=>clearInterval(timer));
</script>
<script src="https://www.youtube.com/iframe_api"></script></body></html>"""


def player_html(video):
    if not isinstance(video, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{11}', video):
        raise ValueError('Choose a YouTube recording.')
    return _PLAYER.replace('__VIDEO__', video).replace('__NONCE__', secrets.token_urlsafe(16))


def player_sheet(video):
    import AppKit
    import WebKit
    from Foundation import NSURL

    html = player_html(video)
    config = WebKit.WKWebViewConfiguration.alloc().init()
    config.setWebsiteDataStore_(WebKit.WKWebsiteDataStore.nonPersistentDataStore())
    player = WebKit.WKWebView.alloc().initWithFrame_configuration_(AppKit.NSMakeRect(0, 0, 480, 340), config)
    # YouTube's WebView integration uses the installed bundle ID as the
    # referring origin. Never send the local web server address or token.
    player.loadHTMLString_baseURL_(html, NSURL.URLWithString_('https://com.broothc.blaze/'))
    sheet = AppKit.NSAlert.alloc().init()
    sheet.setMessageText_('Practice with YouTube')
    sheet.setInformativeText_('Chords, stems and WAV export need a local recording.')
    sheet.setAccessoryView_(player)
    sheet.addButtonWithTitle_('Done')
    sheet.addButtonWithTitle_('Open in YouTube')
    return sheet
