/* Mac content QA against the authenticated loopback server and real media.
 * Browser plugin not available: regular Playwright is used. Native AppKit
 * geometry is represented by the WKWebView detail viewport, not simulated as
 * proof of Cocoa rendering. Catalogue data is controlled; no live YouTube.
 */
'use strict';
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const path=require('node:path');
const fs=require('node:fs');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const root=path.resolve(__dirname,'..');
const screenshots=process.env.BLAZE_UI_SCREENSHOTS;
if(screenshots)fs.mkdirSync(screenshots,{recursive:true});
const fixture=String.raw`
import math, shutil, struct, subprocess, tempfile, wave
from pathlib import Path
from music_studio.server import Studio, create_server
from music_studio.downloads import Downloads
from music_studio.mac_smoke import MacSmokeCatalogue

with tempfile.TemporaryDirectory(prefix='blaze-mac-content-') as directory:
    data=Path(directory)
    artwork=data/'discovery-fixtures'
    artwork.mkdir()
    for name in ('piano','acoustic','jazz','sunset'):
        shutil.copy2(Path('android/app/src/main/res/drawable-nodpi')/('discovery_'+name+'.png'), artwork/(name+'.png'))
    output=data/'downloads'
    output.mkdir()
    audio=output/'Golden Hour.wav'
    with wave.open(str(audio),'wb') as target:
        target.setparams((1,2,22050,0,'NONE','not compressed'))
        target.writeframes(b''.join(struct.pack('<h',int(2500*math.sin(i*2*math.pi*220/22050))) for i in range(22050*30)))
    video=output/'Live Session.webm'
    decoder=shutil.which('ffmpeg')
    if not decoder: raise RuntimeError('Install FFmpeg for real video decoding QA.')
    # Chromium's CI build omits AVC; native Cocoa package tests cover AVC/AAC.
    subprocess.run([decoder,'-y','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=10',
                    '-i',str(audio),'-t','10','-c:v','libvpx','-deadline','realtime',
                    '-cpu-used','8','-pix_fmt','yuv420p','-c:a','libopus',str(video)],check=True,timeout=30)
    studio=Studio(data,decoder)
    studio.presentation='mac'
    studio.discovery=MacSmokeCatalogue(data,audio,video)
    studio.downloader=Downloads(data,data/'tools',output)
    server=create_server(studio)
    print('http://127.0.0.1:'+str(server.server_port),flush=True)
    try: server.serve_forever()
    finally: server.server_close();studio.close()
`;
const server=spawn(process.env.BLAZE_TEST_PYTHON||'python3',['-u','-c',fixture],{cwd:root,stdio:['ignore','pipe','pipe']});
let stderr='';server.stderr.on('data',chunk=>stderr+=chunk);
async function start(){return new Promise((resolve,reject)=>{
    let output='';const timer=setTimeout(()=>reject(Error('Mac content startup timed out: '+stderr)),20000);
    server.stdout.on('data',chunk=>{output+=chunk;const match=output.match(/http:\/\/127\.0\.0\.1:\d+/);if(match){clearTimeout(timer);resolve(match[0]);}});
    server.once('exit',code=>{clearTimeout(timer);reject(Error('Studio exited '+code+': '+stderr));});
});}
async function shot(page,name){if(screenshots)await page.screenshot({path:path.join(screenshots,'mac-'+name+'.png'),fullPage:false});}
async function fit(page,ids,message){
    const invalid=await page.evaluate(ids=>ids.flatMap(id=>{
        const element=document.getElementById(id),r=element?.getBoundingClientRect();
        return r&&r.width>0&&r.height>0&&r.top>=0&&r.left>=0&&r.right<=innerWidth+1&&r.bottom<=innerHeight+1?[]:[{id,rect:r?.toJSON()}];
    }),ids);
    assert.deepEqual(invalid,[],message);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Mac detail has horizontal overflow');
}
(async()=>{
    let browser,page;
    try{
        const base=await start();
        browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM||undefined,args:['--no-sandbox','--autoplay-policy=no-user-gesture-required']});
        page=await browser.newPage({viewport:{width:1230,height:840}});
        const errors=[],selections=[],searchRequests=[];
        let expectStaleSelection=false;
        page.on('pageerror',error=>errors.push(error.stack));
        page.on('console',message=>{
            const url=message.location().url;
            // Native import deliberately invalidates an in-flight waveform.
            // Its authenticated 409 is an expected stale-result rejection.
            const staleWaveform=url.includes('/api/studio-waveform?')&&message.text().includes('409 (Conflict)');
            const staleSelection=expectStaleSelection&&url.endsWith('/api/discovery-select')&&message.text().includes('400 (Bad Request)');
            if(staleSelection)expectStaleSelection=false;
            if(message.type()==='error'&&!url.endsWith('/favicon.ico')&&!staleWaveform&&!staleSelection)errors.push(message.text());
        });
        page.on('request',request=>{if(request.method()==='POST'&&request.url()===base+'/api/discovery-select')selections.push(request.postDataJSON());});
        page.on('request',request=>{if(request.method()==='POST'&&request.url()===base+'/api/discovery')searchRequests.push(request.postDataJSON());});
        const failNextListing=()=>page.route('**/api/discovery?*',route=>route.fulfill({
            json:{status:'failed',error:'YouTube is temporarily unavailable. Try again.'}
        }),{times:1});
        await failNextListing();
        // Isolate retained engine controls; default production layout has its own live suite.
        await page.goto(base);
        assert.equal(await page.title(),'Blaze');
        assert.equal(new URL(page.url()).origin,base);
        assert.equal(await page.locator('html').getAttribute('data-presentation'),'mac');
        await page.waitForFunction(()=>!!window.BlazeMac);
        await page.evaluate(()=>{window.BlazeMac.installNativeChrome({sidebar:true,search:true});window.BlazeMac.navigate('explore');});
        await page.waitForFunction(()=>document.body.dataset.nativeSidebar==='true');
        await page.locator('#explore-retry').waitFor({state:'visible'});
        assert.equal(await page.locator('.discovery-loading').count(),0,'A failed initial listing still appeared to be loading');
        await fit(page,['explore-status','explore-retry'],'Initial failure hid the error or retry');
        await page.locator('#explore-retry').click();
        await page.locator('.discovery-featured').first().waitFor();
        assert.equal(await page.locator('.discovery-featured').count(),3);
        assert.equal(await page.locator('.discovery-featured img').count(),3,'Featured artwork failed to load');
        assert.equal(await page.locator('.discovery-card img').count(),6,'Catalogue artwork failed to load');
        await page.waitForFunction(()=>[...document.querySelectorAll('.discovery-card img')].every(image=>image.complete&&image.naturalWidth>0));
        await page.locator('.discovery-card img').evaluateAll(images=>Promise.all(images.map(image=>image.decode())));
        await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
        assert(await page.locator('.discovery-featured').evaluateAll(cards=>cards.every(card=>{
            const r=card.getBoundingClientRect(),art=card.querySelector('.discovery-art').getBoundingClientRect();
            return art.width>=r.width-2&&art.height>=r.height-2;
        })),'Featured artwork must cover the card rather than appear as a small thumbnail');
        assert.equal(await page.locator('video').count(),1);
        assert.equal(await page.locator('header').first().isVisible(),false);
        await shot(page,'explore-wide');

        await page.evaluate(()=>{window.testMedia=document.getElementById('media');window.BlazeMac.search('acoustic');});
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('acoustic acoustic session'));
        // The browser handoff is opt-in and carries only the failed job identity.
        const opens=[],openButton=page.getByRole('button',{name:'Open in YouTube',exact:true});
        await page.route('**/api/discovery-open-youtube',route=>{
            opens.push([route.request().method(),route.request().postDataJSON()]);
            return route.fulfill({json:{ok:true}});
        });
        const failPlayback=async(status,openYouTube,practice=false,cachedAudio=false)=>{
            await page.route('**/api/discovery?*',route=>route.fulfill({
                json:{status,openYouTube,cachedAudio,error:'YouTube needs verification on this connection. Blaze cannot use your browser sign-in.'}
            }),{times:1});
            const prepared=page.waitForResponse(base+'/api/discovery-prepare');
            await page.locator(practice?'.discovery-item-actions button:first-child':'.discovery-primary').first().click();
            await page.waitForFunction(()=>document.getElementById('prepare-cancel').textContent==='Dismiss');
            return (await (await prepared).json()).requestId;
        };
        for(const [status,allowed] of [['cancelled',true],['failed',false],['failed','true']]){
            await failPlayback(status,allowed);
            assert.equal(await openButton.count(),0);
            await page.locator('#prepare-cancel').click();
        }
        await failPlayback('failed',true);
        assert(await openButton.isVisible());
        await page.locator('#prepare-cancel').click();
        assert.equal(await page.locator('#open-youtube').count(),0);
        await page.evaluate(()=>window.BlazeMac.installNativeChrome({window:true}));
        const watches=[];
        await page.route('**/api/discovery-watch',route=>{
            watches.push(route.request().postDataJSON());
            return route.fulfill({json:{ok:true}});
        });
        const watchId=await failPlayback('failed',true,false,true);
        await page.setViewportSize({width:570,height:540});
        await fit(page,['playback-message','watch-youtube','practice-local','play-cached-audio','open-youtube','prepare-cancel'],'Compact recovery actions clipped');
        await shot(page,'youtube-recovery');
        assert.deepEqual(watches,[]);
        await page.locator('#watch-youtube').click();
        await page.waitForFunction(()=>!document.getElementById('watch-youtube').disabled);
        assert.deepEqual(watches,[{requestId:watchId}]);
        await page.locator('#prepare-cancel').click();
        assert.equal(await page.locator('#playback-actions').count(),0);
        const imports=await page.evaluate(()=>window.BlazeMac.snapshot().importRequest);
        await failPlayback('failed',true,true);
        assert.match(await page.locator('#playback-message').textContent(),/local file/);
        await page.locator('#practice-local').click();
        assert.equal(await page.evaluate(()=>window.BlazeMac.snapshot().importRequest),imports+1);
        assert.equal(await page.locator('#playback-actions').count(),0);
        await page.setViewportSize({width:1230,height:840});
        // A single selected recording defaults to WAV, even for a video.
        await page.evaluate(()=>{document.getElementById('download-playlist').checked=true;});
        await page.locator('.discovery-item-actions button[title="Download"]').last().click();
        assert.equal(await page.locator('#download-mode').inputValue(),'audio');
        assert.equal(await page.locator('#download-format').inputValue(),'wav');
        assert.equal(await page.locator('#download-playlist').isChecked(),false);
        assert.match(await page.locator('#download-urls').inputValue(),/v=fffffffffff/);
        await page.route('**/api/downloads',route=>route.fulfill({json:{
            busy:false,files:[{id:'Golden Hour.wav',name:'Golden Hour.wav'}],
            jobs:[{title:'Golden Hour.wav',mode:'audio',savedFile:'Golden Hour.wav',status:'done'}]
        }}));
        await page.evaluate(()=>refreshDownloads());
        await page.locator('#download-jobs button').click();
        await page.waitForFunction(()=>sourceName==='Golden Hour.wav'&&!document.getElementById('studio-panel').hidden);
        await page.unroute('**/api/downloads');
        await page.evaluate(()=>window.BlazeMac.navigate('explore'));
        const failedId=await failPlayback('failed',true);
        await fit(page,['playback-message','open-youtube','prepare-cancel'],'YouTube action clipped');
        assert.deepEqual(opens,[],'YouTube opened automatically');
        await openButton.click();
        await page.locator('#playback-status').waitFor({state:'hidden'});
        assert.deepEqual(opens,[['POST',{requestId:failedId}]]);
        await failPlayback('failed',true);
        await page.evaluate(()=>window.BlazeDesktop.playbackError(Error('Other error')));
        assert.equal(await openButton.count(),0,'Unrelated error retained the YouTube action');
        await failPlayback('failed',true);
        await page.locator('.discovery-primary').first().click();
        await page.waitForFunction(()=>{const m=document.getElementById('media');return !m.paused&&m.currentTime>.1&&m.duration>29;});
        assert.equal(await page.locator('#open-youtube').count(),0,'New playback retained a stale YouTube action');
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.open),false,'Mac selection interrupted browsing');
        assert.equal(await page.locator('#explore-panel').isVisible(),true);
        await page.locator('#mini-play').click();
        await page.waitForFunction(()=>document.getElementById('media').paused);
        await fit(page,['mini-open','mini-play','mac-mini-seek'],'Wide compact transport clipped');
        // Queue changes update the already-open detail surface as well as the
        // persistent transport, without replacing the shared media element.
        await page.evaluate(()=>window.BlazeMac.action('open-player'));
        await page.locator('#now-dialog').waitFor({state:'visible'});
        await page.locator('#mini-next').click();
        await page.waitForFunction(()=>{const m=document.getElementById('media');return m.videoWidth===320&&!m.paused&&m.currentTime>.1;});
        assert(await page.locator('#now-video-slot #media').isVisible(),'Queued video was hidden in the Studio preview');
        assert(await page.locator('#media').evaluate(el=>el===window.testMedia),'Queue transition replaced the player');
        assert(await page.locator('#media').evaluate(el=>{
            const c=document.createElement('canvas');c.width=32;c.height=18;const g=c.getContext('2d');g.drawImage(el,0,0,32,18);
            return g.getImageData(0,0,32,18).data.some((value,index)=>index%4!==3&&value>100);
        }),'Queued video did not draw a decoded frame');
        await shot(page,'queue-video-wide');
        await page.locator('.discovery-primary').first().click();
        await page.waitForFunction(()=>{const m=document.getElementById('media');return m.classList.contains('audio-only')&&m.duration>29&&!m.paused;});
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.open),true);
        assert(await page.locator('#media').evaluate(el=>el===window.testMedia&&el.parentElement.classList.contains('preview-panel')),'Audio transition did not restore the shared media to its preview owner');
        assert(await page.locator('#now-artwork').isVisible(),'Video-to-audio transition did not restore artwork');
        // Exercise the real ended event, which uses the same queue handoff.
        await page.evaluate(()=>{document.getElementById('media').currentTime=29.95;});
        await page.waitForFunction(()=>{const m=document.getElementById('media');return m.videoWidth===320&&!m.paused&&m.currentTime>.1;});
        assert(await page.locator('#now-video-slot #media').isVisible(),'Automatic queue advance hid the video');
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.open),true);
        await page.evaluate(()=>window.BlazeMac.action('close-player'));
        await page.locator('.discovery-primary').first().click();
        await page.waitForFunction(()=>{const m=document.getElementById('media');return m.classList.contains('audio-only')&&m.duration>29&&!m.paused;});
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.open),false,'Closed player reopened during a queue selection');
        await page.locator('#mini-play').click();
        await page.waitForFunction(()=>document.getElementById('media').paused);
        await page.locator('#mac-mini-seek').fill('400');
        await page.locator('#mac-mini-seek').dispatchEvent('input');
        await page.locator('#mac-mini-seek').dispatchEvent('change');
        await page.waitForFunction(()=>{const m=document.getElementById('media');return m.paused&&m.currentTime>11&&m.currentTime<13;});
        await shot(page,'search-wide');

        // Desktop navigation preserves the same player and paused clock.
        for(const section of ['downloads','library','studio']){
            await page.evaluate(section=>window.BlazeMac.navigate(section),section);
            assert(await page.locator('#media').evaluate(el=>el===window.testMedia&&el.paused&&el.currentTime>11));
            await fit(page,section==='studio'?['practice-play','practice-open','practice-find']:['mini-open','mini-play','mac-mini-seek'],'Navigation hid playback controls');
        }
        // This synthetic result tests notation/layout, not model inference.
        await page.evaluate(()=>{
            seek(0);
            applyResult({duration:30,key:'C major',tempo_bpm:120,analysis_seconds:0,model:{name:'Mac UI fixture'},
                beats:Array.from({length:60},(_,i)=>i*.5),waveform:Array.from({length:100},(_,i)=>.1+Math.abs(Math.sin(i*.7))*.6),
                chords:[{start:0,end:10,chord:'C:maj'},{start:10,end:20,chord:'G:maj'},{start:20,end:30,chord:'A:min'}]});
        });
        await page.waitForFunction(()=>window.BlazeMacStudio.snapshot().waveformReady);
        assert.equal(await page.locator('#logic-preview,#mac-studio-workspace,#practice-advanced').count(),0);
        await fit(page,['practice-play','practice-open','practice-find'],'Wide Practice controls clipped');
        await page.waitForFunction(()=>document.querySelector('#practice-current-chord strong').textContent==='C');
        await shot(page,'practice-wide');
        for(const [width,height] of [[570,540],[569,548]]){
            await page.setViewportSize({width,height});
            await fit(page,['practice-play','practice-open','practice-find'],'Compact Practice controls clipped');
            assert(await page.evaluate(()=>document.documentElement.scrollHeight<=innerHeight+1),'Practice requires outer page scrolling');
            await shot(page,'practice-compact-'+width+'x'+height);
        }
        await page.evaluate(()=>window.BlazeMac.action('settings'));
        await page.locator('#settings-dialog').waitFor({state:'visible'});
        // Native navigation must not change the workspace behind a modal sheet.
        await page.evaluate(()=>window.BlazeMac.navigate('downloads'));
        assert.equal(await page.locator('#studio-panel').isVisible(),true);
        await page.locator('#appearance').selectOption('dark');
        await page.evaluate(()=>appearanceSave);
        assert.equal(await page.locator('html').getAttribute('data-appearance'),'dark');
        await page.locator('#close-settings').click();
        await page.emulateMedia({reducedMotion:'reduce',colorScheme:'dark'});
        await shot(page,'studio-compact-dark');

        // Native file selection must invalidate an in-flight discovery result.
        // The fixture deliberately completes that reply after cancellation.
        await page.evaluate(async()=>{window.nativeChoiceBytes=await(await fetch(document.getElementById('media').currentSrc)).arrayBuffer();});
        await page.evaluate(()=>window.BlazeMac.search('slow handoff'));
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('slow handoff acoustic session'));
        const preparation=page.waitForResponse(response=>response.url()===base+'/api/discovery-prepare'&&response.request().method()==='POST');
        await page.locator('.discovery-primary').first().click();
        const pending=(await (await preparation).json()).requestId;
        const lateReply=page.waitForResponse(response=>response.url()===base+'/api/discovery?id='+encodeURIComponent(pending)+'&wait=1');
        await page.evaluate(async()=>{
            if(!window.BlazeMac.beginImport())throw Error('Native file handoff was refused');
            const response=await fetch('/api/import',{method:'POST',headers:{
                'X-Blaze-Token':document.querySelector('meta[name="blaze-token"]').content,
                'X-File-Name':encodeURIComponent('Native Choice.wav')},body:window.nativeChoiceBytes});
            if(!response.ok)throw Error('The selected local media could not be imported');
            await window.BlazeMac.importCompleted();
        });
        await lateReply;
        await page.evaluate(()=>refresh());
        assert(await page.evaluate(()=>sourceName==='Native Choice.wav'&&document.getElementById('media')===window.testMedia),'Late preparation replaced the native file choice');
        assert(!selections.some(value=>value.requestId===pending),'A cancelled discovery generation selected stale media');

        // Warm queries restore immediately without launching another provider
        // request, while a new search fetches only the first useful page.
        for(const query of ['cache alpha','cache beta','cache alpha']){
            await page.evaluate(query=>window.BlazeMac.search(query,true),query);
            await page.waitForFunction(query=>document.getElementById('explore-results').textContent.includes(query+' acoustic session'),query);
        }
        assert.equal(searchRequests.filter(row=>row.query==='cache alpha').length,1,'Repeated search missed the short-lived cache');
        assert.equal(searchRequests.find(row=>row.query==='cache alpha').limit,16);
        await failNextListing();
        await page.evaluate(()=>window.BlazeMac.search('offline query',true));
        await page.locator('#explore-retry').waitFor({state:'visible'});
        assert.match(await page.locator('#explore-status').innerText(),/temporarily unavailable/);
        await fit(page,['explore-status','explore-retry'],'Compact search failure hid the error or retry');
        assert.equal(await page.locator('#explore-results').getAttribute('aria-busy'),'false');
        assert.equal(await page.locator('.discovery-card,.discovery-loading').count(),0,'Failed query exposed unrelated recordings');
        await page.evaluate(()=>window.BlazeMac.search('a'));
        assert(!await page.locator('#explore-retry').isVisible(),'Shortened query retained a retry for the wrong recording');
        await page.evaluate(()=>{window.BlazeMac.search('ab',true);window.BlazeMac.search('a');});
        assert.equal(await page.locator('#explore-results > *').count(),0,'Cancelled search left stale content');
        await page.evaluate(()=>window.BlazeMac.search('a',true));
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('a acoustic session'));
        await page.evaluate(()=>window.BlazeMac.search('b'));
        assert.equal(await page.locator('#explore-results > *').count(),0,'Last query remained clickable');
        await page.evaluate(()=>window.BlazeMac.search('cache alpha',true));
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('cache alpha acoustic session'));
        assert.equal(searchRequests.filter(row=>row.query==='offline query').length,1,'Typing retried the previous failed query');
        assert.equal(searchRequests.filter(row=>row.query==='cache alpha').length,1,'Previous results were not restored from cache');
        assert(!await page.locator('#explore-retry').isVisible());
        await page.evaluate(()=>{window.BlazeMac.search('duplicate enter',true);window.BlazeMac.search('duplicate enter',true);});
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('duplicate enter acoustic session'));
        assert.equal(searchRequests.filter(row=>row.query==='duplicate enter').length,1,'Enter submitted the same in-flight search twice');
        const typingStarted=page.waitForRequest(request=>request.method()==='POST'&&request.url().endsWith('/api/discovery')&&request.postDataJSON().query==='same typing');
        await page.evaluate(()=>{window.BlazeMac.search('same typing');window.BlazeMac.search('same typing');});
        await typingStarted;
        await page.evaluate(()=>window.BlazeMac.search('same typing'));
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('same typing acoustic session')&&document.getElementById('explore-results').getAttribute('aria-busy')==='false');
        assert.equal(searchRequests.filter(row=>row.query==='same typing').length,1,'Duplicate typing restarted the provider request');
        // Live typing and IME must never submit an unfinished composition.
        await page.evaluate(()=>{
            const input=document.getElementById('explore-search');
            input.dispatchEvent(new CompositionEvent('compositionstart'));
            input.value='unfinished ime';input.dispatchEvent(new InputEvent('input',{isComposing:true}));
        });
        await page.waitForTimeout(250);
        assert(!searchRequests.some(row=>row.query==='unfinished ime'));
        const guarded=await page.evaluate(()=>{
            const input=document.getElementById('explore-search');input.value='live piano';
            input.dispatchEvent(new CompositionEvent('compositionend'));
            return document.getElementById('explore-results').inert;
        });
        assert(guarded,'Previous query remained clickable during debounce');
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('live piano acoustic session')&&!document.getElementById('explore-results').inert);
        assert.equal(await page.locator('#explore-panel').getAttribute('data-view'),'search');
        assert.equal(await page.locator('.search-duration').count(),2);
        assert.equal(await page.locator('.search-creator').count(),2);
        const savedViewport=page.viewportSize();
        for(const width of [1230,570]){
            await page.setViewportSize({width,height:840});
            assert(await page.locator('.discovery-art').first().evaluate(el=>{
                const r=el.getBoundingClientRect();return r.width>=130&&Math.abs(r.width/r.height-16/9)<.02;
            }),'Search thumbnail lost its video proportions');
            assert(await page.locator('.discovery-list').evaluate(el=>getComputedStyle(el).gridTemplateColumns.split(' ').length===1));
            assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Search overflowed horizontally');
            await shot(page,'search-'+width);
        }
        await page.setViewportSize(savedViewport);
        await page.evaluate(()=>window.BlazeMac.search('many results',true));
        for(const count of [16,32,48,60]){
            await page.waitForFunction(count=>document.querySelectorAll('.discovery-card').length===count,count);
            if(count===16){
                await page.evaluate(()=>{window.retainedSearchRow=document.querySelector('.discovery-card');window.retainedSearchImage=window.retainedSearchRow.querySelector('img');});
                await failNextListing();
                await page.locator('#explore-more').click();
                await page.locator('#explore-retry').waitFor({state:'visible'});
                assert.equal(await page.locator('.discovery-card').count(),16,'Failed pagination removed useful results');
                assert(await page.locator('#explore-more').isEnabled());
                assert.equal(await page.locator('#explore-more').innerText(),'Try again');
            }
            if(count>16)assert(await page.evaluate(()=>document.querySelector('.discovery-card')===window.retainedSearchRow&&document.querySelector('.discovery-card img')===window.retainedSearchImage),'More results rebuilt a retained row or its decoded thumbnail');
            if(count<60)await page.locator('#explore-more').click();
        }
        assert.equal(await page.locator('#explore-more').count(),0);
        assert.deepEqual(searchRequests.filter(row=>row.query==='many results').map(row=>row.limit),[16,32,32,48,60]);

        // Hold the actual selection POST, beyond the preparation stage. A
        // native import must still win when that old request reaches the server.
        let heldSelection, releaseSelection;
        const held=new Promise(resolve=>{heldSelection=resolve;});
        const released=new Promise(resolve=>{releaseSelection=resolve;});
        await page.route('**/api/discovery-select',async route=>{heldSelection();await released;await route.continue();});
        await page.evaluate(()=>window.BlazeMac.search('delayed selection',true));
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('delayed selection acoustic session'));
        await page.locator('.discovery-primary').first().click();await held;
        await page.evaluate(async()=>{
            if(!window.BlazeMac.beginImport())throw Error('Native import refused');
            const reply=await fetch('/api/import',{method:'POST',headers:{'X-Blaze-Token':document.querySelector('meta[name="blaze-token"]').content,'X-File-Name':'Newer%20Choice.wav'},body:window.nativeChoiceBytes});
            if(!reply.ok)throw Error('Native import failed');await window.BlazeMac.importCompleted();
        });
        const staleSelection=page.waitForResponse(response=>response.url()===base+'/api/discovery-select');
        expectStaleSelection=true;releaseSelection();assert.equal((await staleSelection).status(),400);
        await page.unroute('**/api/discovery-select');await page.evaluate(()=>refresh());
        assert(await page.evaluate(()=>sourceName==='Newer Choice.wav'&&document.getElementById('mini-title').textContent==='Newer Choice'),'Late selection mismatched the title and current recording');

        await page.evaluate(()=>window.BlazeMac.search('landscape'));
        await page.locator('[data-discovery-filter=videos]').click();
        await page.waitForFunction(()=>document.getElementById('explore-results').textContent.includes('landscape live session'));
        const practiceRequest=page.waitForRequest(base+'/api/discovery-prepare');
        await page.route('**/api/discovery?*',route=>route.fulfill({json:{status:'cancelled'}}),{times:1});
        await page.locator('.discovery-card[data-kind=video] [title="Open for practice"]').click();
        assert.equal((await practiceRequest).postDataJSON().mode,'audio','Practice needs only the selected audio');
        await page.waitForFunction(()=>document.getElementById('prepare-cancel').textContent==='Dismiss');
        await page.locator('#prepare-cancel').click();
        const videoRequest=page.waitForRequest(base+'/api/discovery-prepare');
        await page.locator('.discovery-card[data-kind=video] .discovery-primary').click();
        assert.equal((await videoRequest).postDataJSON().mode,'video');
        await page.waitForFunction(()=>{const m=document.getElementById('media');return m.videoWidth===320&&m.videoHeight===180&&!m.paused&&m.currentTime>.1;});
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.open),false);
        await page.locator('#mini-play').click();
        await page.evaluate(()=>window.BlazeMac.action('open-player'));
        await page.locator('#now-dialog').waitFor({state:'visible'});
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.matches(':modal')),false,'Mac detail became a blocking modal');
        await fit(page,['now-close','now-studio','mini-play','mac-mini-seek'],'Compact expanded video controls clipped');
        assert(await page.locator('#media').evaluate(el=>{
            const c=document.createElement('canvas');c.width=32;c.height=18;const g=c.getContext('2d');g.drawImage(el,0,0,32,18);
            return g.getImageData(0,0,32,18).data.some((value,index)=>index%4!==3&&value>100);
        }),'Decoded video frame blank');
        await shot(page,'video-compact-dark');
        const position=await page.locator('#media').evaluate(el=>el.currentTime);
        await page.locator('#now-studio').click();
        assert(await page.locator('#media').evaluate((el,position)=>el===window.testMedia&&el.paused&&Math.abs(el.currentTime-position)<.1,position),'Studio lost the paused video');
        await page.waitForFunction(()=>document.body.classList.contains('practice-workspace-active'));
        assert.equal(await page.locator('#mini-player').isVisible(),false,'Practice duplicated the browsing transport');
        // Reopening in the same turn leaves the previous dialog close event queued.
        await page.evaluate(async()=>{window.BlazeMac.action('open-player');window.BlazeDesktop.closePlayer();window.BlazeMac.action('open-player');await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));});
        await page.locator('#now-dialog').waitFor({state:'visible'});
        assert.equal(await page.locator('.practice-transport').isVisible(),false,'Playback detail duplicated Practice transport');
        assert(await page.locator('#media').evaluate(el=>el.parentElement.id==='now-video-slot'),'A stale close event removed the reopened video');
        await page.keyboard.press('Escape');
        assert(await page.locator('#practice-play').evaluate(el=>el===document.activeElement),'Closing detail focused a hidden mini player');
        assert.equal(await page.locator('#mini-player').isVisible(),false);
        assert.equal(await page.locator('audio,video').count(),1);
        const detailViewport=page.viewportSize();await page.setViewportSize({width:1230,height:840});
        await page.evaluate(()=>window.BlazeMac.action('open-player'));
        await page.locator('#now-dialog').waitFor({state:'visible'});
        assert.equal(await page.locator('.practice-transport').evaluate(el=>getComputedStyle(el).display),'none','Wide playback detail retained a duplicate transport');
        await page.keyboard.press('Escape');
        assert(await page.locator('#practice-play').evaluate(el=>el===document.activeElement));
        await page.setViewportSize(detailViewport);

        await page.evaluate(()=>window.BlazeMac.search(''));
        await page.waitForFunction(()=>document.querySelectorAll('.discovery-featured').length===3);
        await shot(page,'explore-compact-dark');
        await page.emulateMedia({reducedMotion:'no-preference',colorScheme:'light'});
        await page.evaluate(()=>window.BlazeMac.action('settings'));
        await page.locator('#appearance').selectOption('light');await page.evaluate(()=>appearanceSave);await page.locator('#close-settings').click();
        await page.setViewportSize({width:1230,height:840});
        await page.evaluate(()=>window.BlazeMac.action('open-player'));
        await fit(page,['now-close','now-studio','mini-play','mac-mini-seek'],'Wide detail player controls clipped');
        await shot(page,'video-wide');
        await page.keyboard.press('Escape');
        assert.equal(await page.locator('#now-dialog').evaluate(el=>el.open),false);
        assert(await page.locator('#mini-open').evaluate(el=>el===document.activeElement),'Closing playback detail lost keyboard focus');
        const focusRequest=await page.evaluate(()=>window.BlazeMac.snapshot().focusSearchRequest);
        await page.keyboard.press('Meta+f');
        assert.equal(await page.evaluate(()=>window.BlazeMac.snapshot().focusSearchRequest),focusRequest+1,'Command-F did not request native search focus');
        await page.keyboard.press('Meta+,');
        await page.locator('#settings-dialog').waitFor({state:'visible'});
        await page.locator('#close-settings').click();
        assert.deepEqual(errors,[]);
        console.log('Mac Explore and Practice-only layout PASS: controlled artwork, native bridge search/navigation, real WAV and VP8/Opus decode, selection keeps browsing, one persistent player, seek, chord cards and retired-UI absence,570x540 detail fit, modal navigation guard, late preparation cannot replace native import, nonmodal expanded video, keyboard focus/shortcuts, light/dark/reduced motion, no console errors. AppKit/native glass and live YouTube require separate checks.');
    }catch(error){
        if(stderr.trim())console.error(stderr);
        if(page&&screenshots)await shot(page,'failure').catch(()=>{});
        throw error;
    }finally{if(browser)await browser.close();server.kill('SIGTERM');}
})().catch(error=>{console.error(error);process.exitCode=1;});
