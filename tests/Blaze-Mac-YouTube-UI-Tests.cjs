/* Test the isolated document and IFrame API bindings with no external media. */
'use strict';
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const {execFileSync}=require('node:child_process');
const assert=require('node:assert/strict');
const root=require('node:path').resolve(__dirname,'..');
const html=execFileSync(process.env.BLAZE_TEST_PYTHON||'python3',
    ['-c',"from music_studio.mac_youtube import player_html; print(player_html('abcdefghijk'))"],{cwd:root,encoding:'utf8'});

(async()=>{
    const browser=await chromium.launch({headless:true,executablePath:process.env.PLAYWRIGHT_CHROMIUM||undefined});
    try{
        const page=await browser.newPage({viewport:{width:480,height:340}});
        const errors=[];
        page.on('pageerror',err=>errors.push(err.message));
        await page.route('**/*',route=>{
            const url=new URL(route.request().url());
            if(url.hostname==='com.broothc.blaze')return route.fulfill({contentType:'text/html',body:html});
            if(url.hostname==='www.youtube-nocookie.com')return route.fulfill({contentType:'text/html',body:'<p>Player</p>'});
            if(url.href!=='https://www.youtube.com/iframe_api')return route.abort();
            return route.fulfill({contentType:'application/javascript',body:`
                window.YT={Player:class {
                    constructor(id,{events}){
                        window.test=this;this.events=events;this.t=0;this.state=2;this.speed=1;this.seeks=[];
                        setTimeout(()=>events.onReady(),0);
                    }
                    getAvailablePlaybackRates(){return [.5,.75,1,1.25,1.5,2]}
                    getPlaybackRate(){return this.speed}
                    setPlaybackRate(r){this.speed=r;this.events.onPlaybackRateChange()}
                    getPlayerState(){return this.state}
                    getCurrentTime(){return this.t}
                    seekTo(t){this.seeks.push(t);this.t=t}
                    stateChange(state){this.state=state;this.events.onStateChange({data:state})}
                }};
                onYouTubeIframeAPIReady();`});
        });
        await page.goto('https://com.broothc.blaze/');
        await page.waitForFunction(()=>window.test&&!document.getElementById('rate').disabled);
        assert(await page.isDisabled('#start'));
        await page.evaluate(()=>{test.stateChange(1);test.t=68.25});
        await page.click('#start');
        await page.click('#end');
        assert(await page.isDisabled('#toggle'));
        await page.evaluate(()=>test.t=78.6);
        await page.click('#end');
        assert.equal(await page.getAttribute('#toggle','aria-pressed'),'true');
        await page.selectOption('#rate','0.75');
        assert.equal(await page.evaluate(()=>test.speed),.75);
        await page.evaluate(()=>test.t=79);
        await page.waitForFunction(()=>test.seeks.length===2);
        assert.deepEqual(await page.evaluate(()=>test.seeks),[68.25,68.25]);
        assert(await page.evaluate(()=>document.body.scrollWidth<=480&&document.body.scrollHeight<=340));
        await page.click('#toggle');
        await page.evaluate(()=>{test.t=80;repeat()});
        assert.equal(await page.evaluate(()=>test.seeks.length),2);
        await page.click('#clear');
        assert(await page.isDisabled('#end'));
        await page.evaluate(()=>test.events.onError({data:101}));
        assert(await page.isDisabled('#start'));
        assert.match(await page.textContent('#hint'),/unavailable/);
        assert.deepEqual(errors,[]);
        console.log('Isolated YouTube controls passed with a simulated player: timing, speed, pause, cleanup and errors.');
    }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
