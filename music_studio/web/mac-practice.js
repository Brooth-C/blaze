/* Piano-first practice over the existing player, analysis and separation engines. */
(() => {
 'use strict';
 const engine=window.BlazePracticeEngine;
 if(document.documentElement.dataset.presentation!=='mac'||!engine)return;
 const host=document.getElementById('studio-panel'),player=document.getElementById('media'),cmd=engine.commands;
 const root=document.createElement('section');root.id='practice-workspace';root.setAttribute('aria-label','Song practice');
 root.innerHTML=`
  <header class="practice-header"><div class="practice-song"><h1 id="practice-title">Practice</h1><p id="practice-song-detail"></p></div><div class="practice-header-actions"><button id="practice-open">Open song</button><button id="practice-find">Find a song</button></div></header>
  <div class="practice-content">
   <section id="practice-empty" class="practice-empty"><h2>Choose a song</h2><p>Open a file or find a song to practise.</p></section>
   <div id="practice-song-controls" hidden>
    <div class="practice-listening"><div class="practice-mode" role="group" aria-label="Listening mode"><button id="practice-original" aria-pressed="true">Original</button><button id="practice-piano" aria-pressed="false">Piano</button><button id="practice-backing" aria-pressed="false">Backing</button></div><p id="practice-preparation" role="status"></p><button id="practice-preparation-details" class="practice-quiet" hidden>Details</button></div>
    <section class="practice-passage" aria-label="Song passage"><div class="practice-wave-heading"><span id="practice-mode-label">Original recording</span><span id="practice-wave-status"></span></div><div id="practice-wave-area" class="practice-wave-area"><canvas id="practice-wave" role="slider" tabindex="0" aria-label="Song waveform. Click to seek; shift-drag to loop a passage." aria-valuemin="0" aria-valuemax="100"></canvas><div id="practice-loop-range" class="practice-loop-range" hidden></div><div id="practice-playhead" class="practice-playhead" aria-hidden="true"></div><span id="practice-wave-empty">Reading waveform…</span></div><div class="practice-wave-times"><span>0:00</span><span id="practice-song-duration">0:00</span></div>
     <div class="practice-loop-tools"><div class="practice-loop-points"><button id="practice-set-a">Set A <span id="practice-a-value">—</span></button><button id="practice-set-b">Set B <span id="practice-b-value">—</span></button></div><button id="practice-loop-toggle" aria-pressed="false">Loop passage</button><button id="practice-clear-loop" class="practice-quiet">Clear</button><span id="practice-loop-hint" title="Set A and B at the playback position, or hold Shift and drag on the waveform.">Shift-drag to loop</span></div>
    </section>
    <section class="practice-chords" aria-labelledby="practice-chords-heading"><div class="practice-section-heading"><h2 id="practice-chords-heading">Chord guide</h2><span id="practice-key-tempo"></span><div class="practice-recognition"><button id="practice-quick" class="practice-quiet" title="Find common chords and key without detecting rhythm">Quick chords</button><button id="practice-analyze" class="practice-quiet">Full analysis</button></div></div><p id="practice-chord-help" role="status">Analyse this song to follow its chords while you play.</p><div id="practice-analysis-progress" class="practice-analysis-progress" role="progressbar" aria-label="Analysing chords" aria-describedby="practice-chord-help" hidden><span aria-hidden="true"></span></div><div class="practice-chord-pair"><button id="practice-current-chord" class="practice-chord"><span>Current</span><strong aria-live="polite">—</strong><small>Not analysed</small></button><button id="practice-next-chord" class="practice-chord"><span>Up next</span><strong>—</strong><small>Not analysed</small></button></div></section>
   </div>
   <section class="practice-saved" aria-labelledby="practice-saved-heading"><div class="practice-section-heading"><h2 id="practice-saved-heading">Saved practices</h2><button id="practice-save" class="practice-quiet" disabled>Save practice</button></div><p id="practice-save-status" role="status"></p><div id="practice-sessions" role="group" aria-label="Saved practices"></div></section>
  </div>
  <footer class="practice-transport" aria-label="Practice playback"><div class="practice-speed"><label for="practice-speed">Speed <output id="practice-speed-value">1×</output></label><input id="practice-speed" type="range" min=".5" max="1.25" step=".05" value="1"><div class="practice-speed-presets"><button data-rate=".5">0.5×</button><button data-rate=".75">0.75×</button><button data-rate="1" aria-pressed="true">1×</button></div></div><div class="practice-play-controls"><button id="practice-back" class="practice-icon practice-seek" aria-label="Back five seconds" title="Back five seconds"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 8a8 8 0 1 1-.4 7M4 3.5V8h4.5"/><text x="12" y="16">5</text></svg></button><button id="practice-play" class="practice-play" aria-label="Play song"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m8 4 12 8-12 8Z"/></svg></button><button id="practice-forward" class="practice-icon practice-seek" aria-label="Forward five seconds" title="Forward five seconds"><svg viewBox="0 0 24 24" aria-hidden="true"><path transform="translate(24 0) scale(-1 1)" d="M4 8a8 8 0 1 1-.4 7M4 3.5V8h4.5"/><text x="12" y="16">5</text></svg></button><output id="practice-position">0:00 / 0:00</output></div><div class="practice-volume"><label for="practice-volume">Volume</label><input id="practice-volume" type="range" min="0" max="1" step=".01" value="1"></div><p id="practice-status" role="status"></p></footer>`;
 host.prepend(root);
 const chordSection=root.querySelector('.practice-chords');root.querySelector('.practice-header').after(chordSection);
 const semitones=()=>Array.from({length:25},(_,i)=>i-12).map(n=>'<option value="'+n+'"'+(n===0?' selected':'')+'>'+(n>0?'+':'')+n+(n===0?' · Original':'')+'</option>').join('');
 chordSection.querySelector('.practice-section-heading').insertAdjacentHTML('afterend',`<div class="practice-transpose"><div class="practice-guide-modes" role="group" aria-label="Chord guide display"><button id="practice-guide-piano" aria-pressed="true" title="Hold brief passing detections into longer phrases for piano practice.">Piano phrasing</button><button id="practice-guide-detected" aria-pressed="false" title="Show every detected chord change.">Detected</button></div><label for="practice-pitch-value">Transpose chords</label><button id="practice-pitch-down" aria-label="Transpose chords down one semitone">−</button><select id="practice-pitch-value" aria-label="Chord transpose semitones">${semitones()}</select><button id="practice-pitch-up" aria-label="Transpose chords up one semitone">+</button><button id="practice-pitch-reset">Reset</button><small id="practice-pitch-status" role="status" title="Transposing chords changes notation only. Playback and downloads keep their original pitch.">Chords only</small></div>`);
 root.querySelector('.practice-listening').insertAdjacentHTML('afterend',`<section class="practice-tools" aria-label="Optional audio tools"><details class="practice-audio-pitch"><summary>Audio pitch (optional)</summary><div class="practice-transpose"><label for="practice-audio-pitch-value">Audio semitones</label><select id="practice-audio-pitch-value" aria-label="Audio pitch semitones">${semitones()}</select><button id="practice-audio-pitch-reset">Reset audio</button><small id="practice-audio-pitch-status" role="status">Original audio</small></div></details><details class="practice-download"><summary>Download WAV</summary><div><label for="practice-download-pitch-value">Audio pitch</label><select id="practice-download-pitch-value" aria-label="Download audio pitch semitones">${semitones()}</select><button id="practice-download-source">Recording WAV</button><button id="practice-download-piano">Piano WAV</button><button id="practice-download-backing">Backing WAV</button><button id="practice-download-both">Both WAVs (.zip)</button><small id="practice-download-status" role="status"></small></div></details></section>`);

 const nodes=new Map(),styles=new WeakMap();
 const $=id=>{if(!nodes.has(id))nodes.set(id,root.querySelector('#practice-'+id));return nodes.get(id);},text=(node,value)=>{value=String(value??'');if(node.textContent!==value)node.textContent=value;};
 const prop=(node,key,value)=>{if(node[key]!==value)node[key]=value;};
 const attr=(node,key,value)=>{value=String(value);if(node.getAttribute(key)!==value)node.setAttribute(key,value);};
 const style=(node,key,value)=>{let values=styles.get(node);if(!values){values={};styles.set(node,values);}if(values[key]!==value){values[key]=value;node.style.setProperty(key,value);}};
 const transport=root.querySelector('.practice-transport'),headerActions=root.querySelector('.practice-header-actions'),savedSection=root.querySelector('.practice-saved');
 const savedMenu=document.createElement('details');savedMenu.className='practice-saved-menu';
 savedMenu.innerHTML='<summary aria-label="Saved practices" title="Saved practices">Saved</summary>';
 headerActions.append($('save'));savedMenu.append(savedSection);headerActions.append(savedMenu);
 const closeSaved=()=>{savedMenu.open=false;};
 const dismissSaved=event=>{if(savedMenu.open&&!savedMenu.contains(event.target))closeSaved();};
 const escapeSaved=event=>{if(event.key==='Escape'&&savedMenu.open){closeSaved();savedMenu.querySelector('summary').focus();event.preventDefault();event.stopPropagation();}};
 document.addEventListener('pointerdown',dismissSaved);root.addEventListener('keydown',escapeSaved);
 const chordViews=['current-chord','next-chord'].map(id=>{const button=$(id);return{id,button,label:button.querySelector('strong'),heading:button.querySelector('span'),detail:button.querySelector('small'),event:undefined};});
 const entryActions=document.createElement('div');entryActions.className='practice-entry-actions';$('empty').append(entryActions);
 const downloadMenu=root.querySelector('.practice-download'),downloadSummary=downloadMenu.querySelector('summary');
 const dismissDownload=event=>{if(downloadMenu.open&&!downloadMenu.contains(event.target))downloadMenu.open=false;};
 const escapeDownload=event=>{if(event.key==='Escape'&&downloadMenu.open){downloadMenu.open=false;downloadSummary.focus();event.preventDefault();event.stopPropagation();}};
 document.addEventListener('pointerdown',dismissDownload);root.addEventListener('keydown',escapeDownload);
 const reducedMotion=matchMedia('(prefers-reduced-motion: reduce)');
 let playFrame=0,updateFrame=0,timer=0,pendingRestore=null;
 let transposeValue=0,audioPitchValue=0,pitchBusy=false,pitchEpoch=0,downloadBusy=false;
 let active=true,stopped=false,state=engine.viewState(),meta={sessions:[],current:null,pianoJobId:null,recordingId:null,sourceRevision:-1,guide:null};
 let metadataBusy=false,metadataWait=null,metadataAgain=false,metadataSerial=0,actionEpoch=0,modeBusy=false,queuedMode=null,pendingMode=null,restoring=false;
 let message='',error='',saveMessage='',saving=false,saveTimer=0,saveAgain=false,lastSaveAt=0,lastSavedFingerprint='',lastControlsFingerprint='',lastKey=null,lastMetaTrigger='';
 const noBeats=[];
 let guideMode='piano',guideBeats=noBeats,lastGuideBeats=null,lastGuideMode=null;
 let a=null,b=null,previewRange=null,pointer=null,peaksIdentity=null,lastCanvasWidth=0,lastGuide=null,events=[],currentChord=null,nextChord=null,rowsIdentity='',sessionRows=null;
 const stamp=value=>{value=Math.max(0,Number(value)||0);return Math.floor(value/60)+':'+String(Math.floor(value%60)).padStart(2,'0');};
 const precise=value=>value===null?'—':stamp(value)+(Math.abs(value-Math.round(value))>.02?'.'+Math.floor(value%1*10):'');
 const hasSong=()=>!!sourceName;
 const currentJob=()=>state.tracks.find(t=>t.id===state.selected)?.jobId||state.tracks.find(t=>t.id==='source')?.jobId||null;
 const actualMode=()=>currentJob()===meta.pianoJobId&&state.selected==='piano'?'piano':currentJob()===meta.pianoJobId&&state.selected==='accompaniment'?'backing':'original';
 const settings=()=>({transpose:transposeValue,audioPitch:audioPitchValue,position:Math.max(0,Number(player.currentTime)||0),rate:player.playbackRate||1,loopStart:a,loopEnd:b,loopEnabled:!!(state.loop&&a!==null&&b!==null),mode:actualMode()});
 const fingerprint=value=>JSON.stringify([value.rate,value.loopStart,value.loopEnd,value.loopEnabled,value.mode,value.transpose||0,value.audioPitch||0]);
 function report(failure){error=failure?.message||String(failure);update();}
 const run=action=>async()=>{error='';try{await action();}catch(failure){report(failure);}finally{update();}};
 function visibility(){if(document.body.classList.contains('practice-workspace-active')===host.hidden)document.body.classList.toggle('practice-workspace-active',!host.hidden);prop(root,'hidden',false);if(host.hidden||document.hidden){downloadMenu.open=false;closeSaved();cancelAnimationFrame(playFrame);playFrame=0;}}
 function showPractice(){active=true;if(amount!==transposeValue)shift(transposeValue-amount);visibility();void refreshMetadata();update();}
 $('open').onclick=run(()=>cmd.import());$('find').onclick=run(()=>cmd.browse());
 $('play').onclick=run(()=>cmd.play());$('back').onclick=run(()=>cmd.seek((Number(player.currentTime)||0)-5));$('forward').onclick=run(()=>cmd.seek((Number(player.currentTime)||0)+5));
 const keepPitch=()=>{player.preservesPitch=true;if('webkitPreservesPitch'in player)player.webkitPreservesPitch=true;if('mozPreservesPitch'in player)player.mozPreservesPitch=true;};
 $('speed').oninput=()=>{keepPitch();cmd.rate(Number($('speed').value));changed();update();};
 for(const button of root.querySelectorAll('[data-rate]'))button.onclick=()=>{keepPitch();cmd.rate(Number(button.dataset.rate));changed();update();};
 $('volume').oninput=()=>{cmd.volume(Number($('volume').value));update();};
 function applyLoop(enabled=true){if(a===null||b===null||b-a<.05)return;cmd.setLoop(a,b,enabled);changed();update();}
 $('set-a').onclick=()=>{a=Math.max(0,Number(player.currentTime)||0);if(b!==null&&b<=a)b=null;if(b!==null)applyLoop(state.loop);else cmd.clearLoop();changed();update();};
 $('set-b').onclick=()=>{const end=Number(player.currentTime)||0;if(a===null)a=0;if(end<=a+.05){error='Set B after A.';update();return;}b=end;applyLoop(true);};
 $('loop-toggle').onclick=()=>applyLoop(!state.loop);
 $('clear-loop').onclick=()=>{a=b=null;cmd.clearLoop();changed();update();};
 $('quick').onclick=run(()=>cmd.quickChords());
 $('analyze').onclick=run(()=>state.analysisBusy?cmd.cancelAnalysis():cmd.analyze());
 for(const mode of ['piano','detected'])$('guide-'+mode).onclick=()=>{guideMode=mode;renderChords();};
 $('preparation-details').onclick=run(()=>window.BlazeMacStems.open());
 function changed(){if(restoring||!hasSong())return;lastControlsFingerprint=fingerprint(settings());scheduleSave();}
 function scheduleSave(delay=750,reset=true){if(!reset&&saveTimer)return;clearTimeout(saveTimer);if(!meta.current?.id||!meta.recordingId||restoring)return;saveTimer=setTimeout(()=>{saveTimer=0;void save(false);},delay);}
 async function save(explicit){
  if(!hasSong()||restoring)return;
  if(saving){saveAgain=true;return;}
  const revision=sourceRevision;if(meta.sourceRevision!==revision){saveMessage='Reading song…';update();await refreshMetadata();if(sourceRevision!==revision||meta.sourceRevision!==revision)return;if(saving){saveAgain=true;return;}}const key=meta.recordingId;
  saving=true;saveAgain=false;saveMessage='Saving practice…';error='';update();
  try{
   const serial=metadataSerial,value=settings(),answer=await api('/api/practice-save',{sourceRevision:revision,...(meta.current?.id?{sessionId:meta.current.id}:{}),...value});
   if(key===meta.recordingId&&revision===sourceRevision){
    // A delayed autosave can predate a new pair or separation preference.
    if(serial===metadataSerial&&!metadataBusy)meta=answer;
    else await refreshMetadata({fresh:true});
    if(key!==meta.recordingId||revision!==sourceRevision)return;
    lastSavedFingerprint=fingerprint(value);lastControlsFingerprint=lastSavedFingerprint;lastSaveAt=performance.now();saveMessage='Saved on this Mac';
   }
   else{saveMessage='Practice saved';await refreshMetadata();}
  }catch(failure){if(explicit||key===meta.recordingId)report(failure);saveMessage='Practice could not be saved.';}
  finally{saving=false;update();if(saveAgain&&meta.recordingId===key)scheduleSave();}
 }
 $('save').onclick=()=>void save(true);
 async function renderAudio(kind,semitones,selected=false){
  const revision=sourceRevision;if(meta.sourceRevision!==revision)await refreshMetadata();
  if(revision!==sourceRevision||meta.sourceRevision!==revision)throw Error('The recording changed. Try again.');
  const jobId=selected?null:meta.pianoJobId;if(kind!=='source'&&!jobId)throw Error('Prepare piano and backing first.');
  let answer=await api('/api/practice-render',{kind,semitones,sourceRevision:revision,...(jobId?{jobId}:{})});
  while(answer.status==='pending'){
   await new Promise(resolve=>setTimeout(resolve,200));if(stopped||revision!==sourceRevision)throw Error('The recording changed. Try again.');
   answer=await api('/api/practice-render?id='+encodeURIComponent(answer.requestId));
  }
  if(answer.status!=='ready')throw Error(answer.error||'Could not prepare audio.');
  return {...answer,url:'/api/practice-audio?id='+encodeURIComponent(answer.requestId)+'&token='+encodeURIComponent(token)};
 }
 async function applyAudioPitch(value,{force=false,resume=null,rawSource=false}={}){
  if(!hasSong()||(!force&&value===audioPitchValue))return;
  const epoch=++pitchEpoch,revision=sourceRevision;pitchBusy=true;error='';text($('audio-pitch-status'),'Preparing optional audio pitch…');update();
  let previous=null,committed=false;
  try{
   const prepared=await renderAudio('source',value,true);
   if(epoch!==pitchEpoch||revision!==sourceRevision)return;
   const position=Number(player.currentTime)||0,rate=player.playbackRate,playing=resume??!player.paused;
   previous={src:player.currentSrc||player.src,position,rate,playing};
   player.pause();
   await new Promise((resolve,reject)=>{
    const timeout=setTimeout(()=>finish(Error('Prepared audio did not load.')),15000);
    const loaded=()=>finish(),failed=()=>finish(Error('Prepared audio could not play.'));
    function finish(failure){clearTimeout(timeout);player.removeEventListener('loadedmetadata',loaded);player.removeEventListener('error',failed);failure?reject(failure):resolve();}
    player.addEventListener('loadedmetadata',loaded,{once:true});player.addEventListener('error',failed,{once:true});player.src=prepared.url;player.load();
   });
   if(epoch!==pitchEpoch||revision!==sourceRevision)return;
   previous=null;
   player.classList.add('audio-only');player.controls=false;window.BlazeDesktop.mediaFormatChanged();
   audioPitchValue=value;committed=true;keepPitch();player.playbackRate=rate;player.currentTime=Math.min(position,Number(player.duration)||position);
   if(playing)await player.play();changed();
  }catch(failure){if(epoch===pitchEpoch){
   if(previous&&revision===sourceRevision){const restore=previous;player.addEventListener('loadedmetadata',()=>{if(epoch!==pitchEpoch||revision!==sourceRevision)return;player.playbackRate=restore.rate;player.currentTime=Math.min(restore.position,Number(player.duration)||restore.position);if(restore.playing)player.play().catch(report);},{once:true});player.src=restore.src;player.load();}
   if(rawSource&&!committed&&revision===sourceRevision){audioPitchValue=0;if(resume&&!previous)player.play().catch(report);changed();}
   report(failure);
  }}
  finally{if(epoch===pitchEpoch){pitchBusy=false;text($('audio-pitch-status'),audioPitchValue?'Audio '+(audioPitchValue>0?'+':'')+audioPitchValue+' · playback':'Original audio');update();}}
 }
 function transposeChords(value){if(!hasSong())return;transposeValue=Math.max(-12,Math.min(12,value));shift(transposeValue-amount);changed();update();}
 $('pitch-value').onchange=()=>transposeChords(Number($('pitch-value').value));
 $('pitch-down').onclick=()=>transposeChords(transposeValue-1);
 $('pitch-up').onclick=()=>transposeChords(transposeValue+1);
 $('pitch-reset').onclick=()=>transposeChords(0);
 $('audio-pitch-value').onchange=()=>void applyAudioPitch(Number($('audio-pitch-value').value));
 $('audio-pitch-reset').onclick=()=>void applyAudioPitch(0);
 async function downloadAudio(kind){
  if(downloadBusy)return;
  const exportPitch=Number($('download-pitch-value').value);
  downloadBusy=true;text($('download-status'),'Preparing WAV…');update();
  try{
   const prepared=await renderAudio(kind,exportPitch);
   if(prepared.nativeSaveAvailable){
    text($('download-status'),'Choose where to save…');
    const saved=await api('/api/practice-save-audio',{requestId:prepared.requestId});
    if(saved.status!=='saved'&&saved.status!=='cancelled')throw Error('The file could not be saved. Try again.');
    text($('download-status'),saved.status==='saved'?'Saved '+(saved.filename||prepared.filename):'Save cancelled.');
   }else{
    const link=document.createElement('a');link.href=prepared.url+'&download=1';link.download=prepared.filename;document.body.append(link);link.click();setTimeout(()=>link.remove(),1000);
    text($('download-status'),'Download started.');
   }
  }
  catch(failure){text($('download-status'),failure.message||'Could not download audio.');}
  finally{downloadBusy=false;update();}
 }
 for(const kind of ['source','piano','backing','both'])$('download-'+kind).onclick=()=>void downloadAudio(kind);
 async function refreshMetadata({fresh=false}={}){
  // A pending read may predate a preference or session change.
  if(fresh&&metadataBusy)await metadataWait;
  if(stopped)return;
  if(metadataBusy){metadataAgain=true;const outcome=await metadataWait;if(outcome==='stale'&&!stopped)return refreshMetadata();return;}
  metadataBusy=true;const serial=++metadataSerial;let notifyMetadata,outcome='error';metadataWait=new Promise(resolve=>{notifyMetadata=resolve;});
  try{
   const answer=await api('/api/practice');if(serial!==metadataSerial||stopped)return;
   if(Number.isSafeInteger(sourceRevision)&&answer.sourceRevision!==sourceRevision){outcome='stale';metadataAgain=true;return;}
   const changedSong=lastKey!==null&&answer.recordingId!==lastKey;
   const reloaded=meta.sourceRevision>=0&&answer.sourceRevision!==meta.sourceRevision;
   meta=answer;outcome='fresh';
   if((changedSong||reloaded)&&!restoring&&!modeBusy){++actionEpoch;++pitchEpoch;pitchBusy=false;transposeValue=0;audioPitchValue=0;shift(-amount);pendingMode=null;queuedMode=null;a=b=null;saveMessage='';error='';clearTimeout(saveTimer);lastSavedFingerprint='';lastControlsFingerprint='';}
   if(lastKey!==answer.recordingId){lastKey=answer.recordingId;lastControlsFingerprint=fingerprint(settings());}
   if(pendingMode&&pendingMode.recordingId!==meta.recordingId)pendingMode=null;
   if(active)update();
  }catch(failure){if(active)report(failure);}
  finally{metadataBusy=false;metadataWait=null;notifyMetadata(outcome);if(metadataAgain){metadataAgain=false;setTimeout(()=>void refreshMetadata(),120);}}
 }
 async function chooseMode(mode,{prepared=false}={}){
  const intent=++actionEpoch,revision=sourceRevision;error='';
  if(modeBusy){queuedMode=mode;return;}
  if(!hasSong())return;
  if(mode!=='original'&&!prepared&&pianoSpeedSetting.pending){
   const saved=await pianoSpeedSetting.pending;
   if(!saved||intent!==actionEpoch||revision!==sourceRevision)return;
  }
  if(meta.sourceRevision!==sourceRevision)await refreshMetadata();
  if(intent!==actionEpoch||meta.sourceRevision!==sourceRevision)return;
  const key=meta.recordingId,pair=meta.pianoJobId;
  // Keep the current pair playable. Only a new choice from Original upgrades it.
  const upgrade=!prepared&&meta.pianoCanUpgrade===true;
  if(mode==='original')pendingMode=null;
  if(mode!=='original'&&(!pair||upgrade)){
   const task=window.BlazeMacStems.snapshot();
   if(task.status==='running'){
    if(pendingMode?.recordingId===key){pendingMode.mode=mode;update();return;}
    error='Another preparation is running. You can keep practising this song.';update();return;
   }
   modeBusy=true;pendingMode={mode,recordingId:key,jobId:null};update();
   try{
    const job=currentJob();if(state.selected!=='source'&&job)await cmd.practiceTrack(job,'source');
    if(intent!==actionEpoch||meta.recordingId!==key)return;
    const started=await window.BlazeMacStems.start('piano');
    if(intent===actionEpoch&&pendingMode?.recordingId===key){if(['running','done'].includes(started.status)&&started.mode==='piano')pendingMode.jobId=started.jobId;else if(started.status==='failed')throw Error(started.error||'Piano preparation could not start.');}
    await refreshMetadata();
   }catch(failure){if(intent===actionEpoch){pendingMode=null;report(failure);}}
   finally{modeBusy=false;update();runQueued();}
   return;
  }
  const job=pair||currentJob();if(!job){update();return;}
  const stem={original:'source',piano:'piano',backing:'accompaniment'}[mode];
  if(currentJob()===job&&state.selected===stem){update();return;}
  modeBusy=true;update();
  const resume=!player.paused;if(audioPitchValue)player.pause();
  try{await cmd.practiceTrack(job,stem);if(intent===actionEpoch&&meta.recordingId===key){pendingMode=null;await refreshMetadata();if(audioPitchValue)await applyAudioPitch(audioPitchValue,{force:true,resume,rawSource:true});changed();}}
  catch(failure){if(intent===actionEpoch)report(failure);}
  finally{modeBusy=false;update();runQueued();}
 }
 function runQueued(){if(queuedMode){const next=queuedMode;queuedMode=null;void chooseMode(next);}}
 for(const mode of ['original','piano','backing'])$(mode).onclick=()=>void chooseMode(mode);
 async function openSaved(id){
  const intent=++actionEpoch,revision=sourceRevision;cancelRestore();pendingMode=null;restoring=true;let awaitingMetadata=false;error='';clearTimeout(saveTimer);message='Opening saved practice…';update();
  try{
   const answer=await api('/api/practice-open',{id,sourceRevision:revision});if(intent!==actionEpoch)return;
   const expected=answer.sourceRevision;await window.BlazeMac.importCompleted();if(intent!==actionEpoch||sourceRevision!==expected)return;
   meta=answer;lastKey=answer.recordingId;const value=answer.settings||answer.opened.settings;audioPitchValue=0;++pitchEpoch;pitchBusy=false;transposeChords(value.transpose||0);
   const ready=async()=>{
    if(pendingRestore?.handler===ready)pendingRestore=null;
    if(intent!==actionEpoch||sourceRevision!==expected){restoring=false;return;}
    if(value.audioPitch)await applyAudioPitch(value.audioPitch,{force:true,rawSource:true});if(intent!==actionEpoch||sourceRevision!==expected)return;
    keepPitch();cmd.rate(value.rate);a=value.loopStart;b=value.loopEnd;
    if(a!==null&&b!==null)cmd.setLoop(a,b,value.loopEnabled);else cmd.clearLoop();
    cmd.seek(value.position);restoring=false;lastControlsFingerprint=fingerprint(settings());lastSavedFingerprint=lastControlsFingerprint;lastSaveAt=performance.now();message=answer.notice||'';update();
   };
   if(player.readyState>=1)await ready();else{awaitingMetadata=true;pendingRestore={revision:expected,handler:ready};player.addEventListener('loadedmetadata',ready,{once:true});}
   saveMessage='Saved practice opened';
  }catch(failure){if(intent===actionEpoch)report(failure);}
  finally{if(!awaitingMetadata)restoring=false;update();}
 }
 function cancelRestore(){if(pendingRestore){player.removeEventListener('loadedmetadata',pendingRestore.handler);pendingRestore=null;restoring=false;}}
 function renderSessions(){
  const rows=meta.sessions||[];if(rows===sessionRows)return;sessionRows=rows;const identity=JSON.stringify(rows.map(row=>[row.id,row.title,row.available,row.updatedAt]));if(identity===rowsIdentity)return;rowsIdentity=identity;$('sessions').replaceChildren();
  if(!rows.length){const empty=document.createElement('p');empty.className='practice-no-saved';empty.textContent='Your saved songs will appear here.';$('sessions').append(empty);return;}
  for(const row of rows){const button=document.createElement('button');button.className='practice-saved-row';button.dataset.practiceId=row.id;attr(button,'aria-label','Resume '+row.title);prop(button,'disabled',row.available===false);
   const name=document.createElement('strong');name.textContent=row.title;const details=document.createElement('span'),value=row.settings;
   details.textContent=row.available===false?'Recording unavailable':[(value.rate||1)+'×',value.loopEnabled&&value.loopStart!==null?'Loop '+stamp(value.loopStart)+'–'+stamp(value.loopEnd):'From '+stamp(value.position),({original:'Original',piano:'Piano',backing:'Backing'})[value.mode]||'Original',value.transpose?'Chords '+(value.transpose>0?'+':'')+value.transpose:'',value.audioPitch?'Audio '+(value.audioPitch>0?'+':'')+value.audioPitch:''].filter(Boolean).join(' · ');
   button.append(name,details);button.onclick=()=>{closeSaved();void openSaved(row.id);};$('sessions').append(button);}
 }
 function chordLabel(chord){if(!chord||chord==='X')return 'Uncertain';if(chord==='N')return 'No chord';return pretty(chord);}
 function renderChords(){
  const recordingGuide=meta.sourceRevision===sourceRevision?meta.guide:null;
  // Practice metadata may still contain the preview or an older correction.
  // Keep the original recording's guide while listening to a separated stem.
  const live=state.practiceGuide;
  const sameAnalysis=live?.analysis_id&&live.analysis_id===recordingGuide?.analysisId;
  const guide=state.selected==='source'&&sameAnalysis?live:recordingGuide||live;
  // Keep waveform estimates local to this view. They are never an editable,
  // saved or exportable analysis, and never replace an existing guide.
  const known=guide?.chords?.length?guide.chords:state.practiceChords?.length?state.practiceChords:state.chords||[];
  const recognizing=state.analysisStarting||(state.analysisBusy&&state.analysisTask?.phase==='chords'&&
   state.analysisTask.sourceRevision===sourceRevision);
  const quick=guide?.engine_version==='quick1';
  const quickRunning=state.quickRequested||(state.analysisBusy&&state.analysisTask?.quick);
  const sketch=!quickRunning&&!known.length&&recognizing&&state.selected==='source'&&
   state.peaks?.sourceRevision===sourceRevision&&state.peaks.chordPreview?.length>0;
  const candidate=sketch?state.peaks.chordPreview:known;
  const beats=guide?.beats||noBeats;
  if(candidate!==lastGuide||beats!==lastGuideBeats||guideMode!==lastGuideMode){lastGuide=candidate;lastGuideBeats=beats;lastGuideMode=guideMode;guideBeats=beats;events=BlazePracticeGuide.build(candidate,{mode:guideMode,beats});}
  for(const mode of ['piano','detected']){attr($('guide-'+mode),'aria-pressed',String(mode===guideMode));prop($('guide-'+mode),'disabled',!events.length);}
  const cue=practiceCue();currentChord=cue.current;nextChord=cue.next;
  paintChordProgress();
  for(const view of chordViews){const event=view.id==='current-chord'?currentChord:nextChord;const button=view.button;const label=event?chordLabel(event.chord):'—';if(view.label.textContent!==label){text(view.label,label);view.animation?.cancel();if(!reducedMotion.matches&&events.length)view.animation=view.label.animate([{opacity:0,transform:'translateY(7px) scale(.97)'},{opacity:1,transform:'translateY(0) scale(1)'}],{duration:240,easing:'cubic-bezier(.2,.8,.2,1)'});}text(view.detail,event?stamp(event.start)+'–'+stamp(event.end):'');prop(button,'disabled',!event);const seekTarget=view.id==='next-chord'&&cue.looping?Math.max(Number(state.loopStart)||0,event?.start||0):event?.start;if(view.event!==event||view.seekTarget!==seekTarget){view.event=event;view.seekTarget=seekTarget;button.onclick=event?()=>cmd.seek(seekTarget):null;}}
  paintPrepareCue(cue);
  const key=guide?.key||state.key,tempo=guide?.tempo_bpm||guide?.tempo||state.tempo;
  const keyLabel=key&&key!=='—'?key.replace(/^([A-G][#b]?)/,note=>roots[(pitch(note)+transposeValue+12)%12]):'';
  const details=events.length?[quick?'Quick chords':'',keyLabel,tempo?Math.round(tempo)+' BPM':''].filter(Boolean).join(' · '):'';text($('key-tempo'),details);
  const task=state.analysisTask,guideId=guide?.analysisId||guide?.analysis_id;
  const matchingTask=task?.analysisId&&guideId?task.analysisId===guideId:task?.sourceRevision===sourceRevision;
  const findingRhythm=state.analysisBusy&&matchingTask&&task?.phase==='rhythm'&&task.chordsReady&&events.length;
  const provisional=guide?.analysis_stage==='chords';
  const canFinish=provisional&&matchingTask&&task?.canResumeRhythm;
  const readyMessage=provisional?(guide.rhythm_status==='failed'?'Chords ready · Rhythm unavailable':guide.rhythm_status==='cancelled'?'Chords ready · Rhythm stopped':'Chords ready · Timing not refined'):'';
  text($('chord-help'),sketch?'Preview · Checking chords…':findingRhythm?'Chords ready · Finding rhythm…':state.analysisBusy?'Analysing '+(task?.sourceName||'your recording')+'…':events.length?readyMessage:'');
  prop($('key-tempo'),'title',quick?'Quick chords skips beat detection. Use Full analysis for rhythm and a wider range of chords.':'');
  prop($('chord-help'),'title',sketch?'Estimated major and minor chords. The full guide will replace this preview.':provisional?'Chord timing will be refined when rhythm analysis finishes.':'');
  const analysingThisSong=!!state.analysisBusy&&task?.sourceRevision===sourceRevision;
  prop($('analysis-progress'),'hidden',!analysingThisSong);
  attr($('analysis-progress'),'aria-label',findingRhythm?'Finding rhythm. Chords are ready.':'Analysing chords');
  attr($('analysis-progress'),'data-phase',findingRhythm?'rhythm':'chords');
  attr(chordSection,'data-analysis-stage',sketch?'preview':provisional?'chords':'complete');
  prop($('quick'),'hidden',!!known.length||state.analysisBusy||state.selected!=='source');
  prop($('quick'),'disabled',!hasSong()||state.analysisStarting);
  text($('analyze'),findingRhythm?'Stop rhythm':state.analysisBusy?'Cancel analysis':canFinish?'Finish rhythm':events.length&&!quick?'Analyse again':'Full analysis');prop($('analyze'),'disabled',!hasSong());
 }
 function drawWave(){
  const canvas=$('wave'),width=canvas.clientWidth,height=canvas.clientHeight,dpr=devicePixelRatio||1,data=state.peaks;
  if(data===peaksIdentity&&width===lastCanvasWidth&&canvas.height===Math.round(height*dpr))return;peaksIdentity=data;lastCanvasWidth=width;canvas.width=Math.max(1,Math.round(width*dpr));canvas.height=Math.max(1,Math.round(height*dpr));
  const context=canvas.getContext('2d');context.setTransform(dpr,0,0,dpr,0,0);context.clearRect(0,0,width,height);if(!data?.peaks?.length)return;
  const style=getComputedStyle(root);context.fillStyle=style.getPropertyValue('--practice-wave-ink').trim();const channels=data.peaks.length>1?data.peaks:[data.peaks[0]],gap=channels.length>1?12:0,band=(height-gap)/channels.length;
  channels.forEach((samples,channel)=>{const middle=channel*(band+gap)+band/2,scale=(band-16)/2;for(let x=0;x<width;x++){const from=Math.floor(x*samples.length/width),to=Math.max(from+1,Math.floor((x+1)*samples.length/width));let low=0,high=0;for(let i=from;i<Math.min(to,samples.length);i++){low=Math.min(low,Number(samples[i][0])||0);high=Math.max(high,Number(samples[i][1])||0);}context.fillRect(x,middle-Math.min(1,high)*scale,1,Math.max(1,(Math.min(1,high)-Math.max(-1,low))*scale));}});
 }
 const at=event=>{const bounds=$('wave').getBoundingClientRect();return Math.max(0,Math.min(state.duration,(event.clientX-bounds.left)/Math.max(1,bounds.width)*state.duration));};
 $('wave').onpointerdown=event=>{if(event.button!==0||!state.enabled||restoring||!state.duration)return;event.preventDefault();$('wave').focus();$('wave').setPointerCapture(event.pointerId);pointer={start:at(event),loop:event.shiftKey};if(pointer.loop)previewRange=[pointer.start,pointer.start];else cmd.seek(pointer.start);update();};
 $('wave').onpointermove=event=>{if(!pointer||!$('wave').hasPointerCapture(event.pointerId))return;const position=at(event);if(pointer.loop)previewRange=[Math.min(pointer.start,position),Math.max(pointer.start,position)];else cmd.seek(position);update();};
 const finishWave=event=>{if(!pointer)return;if(pointer.loop&&previewRange&&previewRange[1]-previewRange[0]>=.05){[a,b]=previewRange;applyLoop(true);}previewRange=null;pointer=null;if($('wave').hasPointerCapture(event.pointerId))$('wave').releasePointerCapture(event.pointerId);update();};
 $('wave').onpointerup=finishWave;$('wave').onpointercancel=event=>{previewRange=null;pointer=null;if($('wave').hasPointerCapture(event.pointerId))$('wave').releasePointerCapture(event.pointerId);update();};
 $('wave').onkeydown=event=>{const position=Number(player.currentTime)||0,steps={ArrowLeft:position-5,ArrowRight:position+5,Home:0,End:state.duration};if(Object.hasOwn(steps,event.key)){event.preventDefault();cmd.seek(steps[event.key]);update();}};
 function update(){
  if(stopped)return;visibility();if(!active||host.hidden||document.hidden)return;if(pendingRestore&&pendingRestore.revision!==sourceRevision)cancelRestore();state=engine.viewState();
  const song=hasSong(),mode=actualMode(),task=window.BlazeMacStems?.snapshot()||{};
  prop(chordSection,'hidden',!song);prop($('pitch-value'),'value',String(transposeValue));if(!pitchBusy)prop($('audio-pitch-value'),'value',String(audioPitchValue));
  for(const id of ['pitch-down','pitch-up','pitch-reset','pitch-value'])prop($(id),'disabled',!song||restoring||(id==='pitch-down'&&transposeValue<=-12)||(id==='pitch-up'&&transposeValue>=12));
  for(const id of ['audio-pitch-value','audio-pitch-reset'])prop($(id),'disabled',!song||pitchBusy||downloadBusy||modeBusy||restoring);
  for(const kind of ['source','piano','backing','both'])prop($('download-'+kind),'disabled',(kind==='source'?!song:!meta.pianoJobId)||downloadBusy||pitchBusy||modeBusy||restoring);
  prop($('download-pitch-value'),'disabled',downloadBusy);
  text($('title'),song?(state.title&&!/^Untitled/.test(state.title)?state.title:sourceName):'Practice');prop($('title'),'title',$('title').textContent);text($('song-detail'),'');
  prop($('empty'),'hidden',song);prop($('song-controls'),'hidden',!song);prop(transport,'hidden',!song);
  const actionHost=song?headerActions:entryActions;
  if($('open').parentElement!==actionHost)actionHost.append($('open'),$('find'));
  prop(headerActions,'hidden',!song&&!meta.sessions?.length);prop($('save'),'hidden',!song);
  prop(savedMenu,'hidden',!meta.sessions?.length);if(!meta.sessions?.length)closeSaved();
  for(const value of ['original','piano','backing']){attr($(value),'aria-pressed',String(mode===value));prop($(value),'disabled',!song||restoring||pitchBusy||(modeBusy&&value!=='original'));attr($(value),'aria-busy',String(modeBusy||pitchBusy||pendingMode?.mode===value));}
  style(root.querySelector('.practice-mode'),'--mode-index',String(['original','piano','backing'].indexOf(mode)));
  const isPreparing=task.status==='running';text($('preparation'),isPreparing?'Preparing piano · '+Math.round((task.progress||0)*100)+'%':'');prop($('preparation-details'),'hidden',!isPreparing&&task.status!=='failed');
  text($('mode-label'),mode==='original'?'Original recording':mode==='piano'?'Piano only':'Backing without piano');text($('wave-status'),state.loading||state.pending?'Loading waveform…':'');prop($('wave-empty'),'hidden',!!state.peaks);text($('wave-empty'),state.loading||state.pending?'Reading waveform…':'Waveform unavailable. Playback is still available.');
  const position=Number(player.currentTime)||0,length=state.duration||0;text($('song-duration'),stamp(length));text($('position'),stamp(position)+' / '+stamp(length));
  attr($('wave'),'aria-valuenow',String(Math.round(length?position/length*100:0)));attr($('wave'),'aria-valuetext',stamp(position)+' of '+stamp(length));
  if(state.loopStart!==null&&state.loopStart!==undefined&&state.loopEnd!==null&&state.loopEnd!==undefined){a=state.loopStart;b=state.loopEnd;}
  const range=previewRange||(a!==null&&b!==null?[a,b]:null);prop($('loop-range'),'hidden',!range||!length);if(range&&length){style($('loop-range'),'left',(range[0]/length*100)+'%');style($('loop-range'),'width',((range[1]-range[0])/length*100)+'%');if($('loop-range').classList.contains('enabled')!==!!state.loop)$('loop-range').classList.toggle('enabled',!!state.loop);}
  text($('a-value'),precise(a));text($('b-value'),precise(b));prop($('set-a'),'disabled',!state.enabled||restoring);prop($('set-b'),'disabled',!state.enabled||restoring);prop($('loop-toggle'),'disabled',!state.enabled||restoring||a===null||b===null);prop($('clear-loop'),'disabled',a===null&&b===null);attr($('loop-toggle'),'aria-pressed',String(!!state.loop&&a!==null&&b!==null));
  const playing=!player.paused;attr($('play'),'aria-label',playing?'Pause song':'Play song');if($('play').dataset.playing!==String(playing)){$('play').dataset.playing=String(playing);$('play').innerHTML=playing?'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4h4v16H7ZM15 4h4v16h-4Z"/></svg>':'<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m8 4 12 8-12 8Z"/></svg>';}
  for(const id of ['play','back','forward','speed','volume'])prop($(id),'disabled',!state.enabled||restoring);
  if(document.activeElement!==$('speed'))prop($('speed'),'value',String(player.playbackRate||1));text($('speed-value'),Number((player.playbackRate||1).toFixed(2))+'×');for(const preset of root.querySelectorAll('[data-rate]'))attr(preset,'aria-pressed',String(Math.abs(Number(preset.dataset.rate)-player.playbackRate)<.001));
  if(document.activeElement!==$('volume'))prop($('volume'),'value',String(player.volume));
  prop($('save'),'disabled',!song||saving||restoring);text($('save'),saving?'Saving…':meta.current?.id?'Save changes':'Save practice');text($('save-status'),saveMessage);
  text($('status'),error||(state.messageState==='error'?state.message:'')||message);attr($('status'),'data-error',String(!!error||state.messageState==='error'));
  drawWave();paintPlayback();renderChords();renderSessions();if(player.paused){cancelAnimationFrame(playFrame);playFrame=0;}else animatePlayback();
  const trigger=JSON.stringify([sourceRevision,task.status,task.jobId,state.analysisBusy,state.practiceGuide?.analysis_id,state.practiceGuide?.analysis_stage,state.practiceGuide?.rhythm_status]);if(trigger!==lastMetaTrigger){lastMetaTrigger=trigger;void refreshMetadata();}
  // A quick separation can reach Practice before the stem poll registers
  // the new tracks. Keep the requested mode until the player can select it.
  if(pendingMode?.jobId&&meta.pianoJobId===pendingMode.jobId&&meta.recordingId===pendingMode.recordingId&&
     !modeBusy&&!state.pending&&task.sessions?.some(row=>row.jobId===pendingMode.jobId)){
   const desired=pendingMode.mode;pendingMode=null;void chooseMode(desired,{prepared:true});
  }
  if(pendingMode&&['failed','cancelled'].includes(task.status)&&task.jobId===pendingMode.jobId){error=task.error||'Piano preparation was cancelled.';pendingMode=null;}
  const value=settings(),controls=fingerprint(value);if(meta.current?.id&&!restoring&&meta.sourceRevision===sourceRevision){if(lastControlsFingerprint&&controls!==lastControlsFingerprint){lastControlsFingerprint=controls;scheduleSave();}if(!player.paused&&performance.now()-lastSaveAt>8000&&!saving)scheduleSave(300,false);}
 }
 function practiceCue(){return BlazePracticeGuide.cue(events,Number(player.currentTime)||0,{beats:guideBeats,rate:player.playbackRate,loopStart:state.loopStart,loopEnd:state.loopEnd,loopEnabled:state.loop});}
 function paintPrepareCue(cue){
  const view=chordViews[1],remaining=cue.next?(cue.remainingBeats!==null&&Number.isFinite(cue.remainingBeats)?'In '+Math.max(1,Math.ceil(cue.remainingBeats))+' '+(Math.ceil(cue.remainingBeats)===1?'beat':'beats'):'In '+Math.max(1,Math.ceil(cue.remainingSeconds))+'s'):'';
  text(view.heading,cue.preparing?'Prepare':'Up next');text(view.detail,remaining);attr(view.button,'data-preparing',String(!!cue.preparing));
  style(view.button,'--prepare-progress',String(reducedMotion.matches?0:Math.round(Math.max(0,Math.min(1,cue.prepareProgress||0))*10000)/10000));
 }
 function paintChordProgress(){const progress=currentChord?Math.max(0,Math.min(100,((Number(player.currentTime)||0)-currentChord.start)/Math.max(.001,currentChord.end-currentChord.start)*100)):0;style($('current-chord'),'--chord-progress',String(progress/100));}
 function paintPlayback(){if(loopEnd!==null&&player.currentTime>=loopEnd&&!player.paused)player.currentTime=loopStart;if(events.length){const cue=practiceCue();if(cue.current!==currentChord||cue.next!==nextChord)renderChords();else paintPrepareCue(cue);}paintChordProgress();const length=state.duration||0,position=Number(player.currentTime)||0;const percentage=length?Math.max(0,Math.min(100,position/length*100)):0;style($('playhead'),'transform','translateX('+(percentage/100*lastCanvasWidth)+'px)');text($('position'),stamp(position)+' / '+stamp(length));}
 function animatePlayback(){if(playFrame||stopped||!active||host.hidden||document.hidden||player.paused)return;playFrame=requestAnimationFrame(()=>{playFrame=0;if(stopped||!active||host.hidden||document.hidden||player.paused)return;paintPlayback();animatePlayback();});}
 function requestUpdate(){if(updateFrame||stopped||document.hidden)return;updateFrame=requestAnimationFrame(()=>{updateFrame=0;update();});}
 // The frame loop already paints playback; timeupdate need not rebuild all controls.
 const timeUpdated=()=>{if(player.paused&&!host.hidden)requestUpdate();};
 player.addEventListener('timeupdate',timeUpdated);
 const mediaEvents=['play','pause','loadedmetadata','seeked','ratechange','volumechange','ended'];for(const event of mediaEvents)player.addEventListener(event,requestUpdate);
 const saveOnPause=()=>{if(meta.current?.id&&!restoring)scheduleSave(300,false);};player.addEventListener('pause',saveOnPause);player.addEventListener('seeked',saveOnPause);window.addEventListener('blaze-mac-media-changed',requestUpdate);window.addEventListener('blaze-mac-practice-state-changed',requestUpdate);window.addEventListener('blaze-mac-analysis-changed',requestUpdate);
 const refreshPalette=()=>{peaksIdentity=null;requestUpdate();};
 const resize=new ResizeObserver(refreshPalette);resize.observe(root);
 const systemAppearance=matchMedia('(prefers-color-scheme: light)');systemAppearance.addEventListener('change',refreshPalette);
 const appearanceObserver=new MutationObserver(refreshPalette);appearanceObserver.observe(document.documentElement,{attributes:true,attributeFilter:['data-appearance']});
 const observer=new MutationObserver(()=>{visibility();if(!host.hidden&&active){void refreshMetadata();update();}});observer.observe(host,{attributes:true,attributeFilter:['hidden']});
 function poll(){if(stopped)return;update();const busy=state.analysisBusy||modeBusy||pitchBusy||pendingMode||window.BlazeMacStems?.snapshot().status==='running';timer=setTimeout(poll,document.hidden||host.hidden?2000:busy?250:1000);}
 const visibilityChanged=()=>{visibility();if(!document.hidden){clearTimeout(timer);requestUpdate();timer=setTimeout(poll,0);}};
 const motionChanged=()=>{if(reducedMotion.matches)for(const view of chordViews)view.animation?.cancel();};
 document.addEventListener('visibilitychange',visibilityChanged);reducedMotion.addEventListener('change',motionChanged);
 keepPitch();showPractice();timer=setTimeout(poll,1000);
 for(const [id,label]of [['tab-studio','Practice'],['now-studio','Practise']]){const node=document.getElementById(id);if(node)node.textContent=label;}
 window.BlazeMac.navigate('studio');
 window.BlazeMacPractice={showPractice,refresh:refreshMetadata,snapshot:()=>({visible:active&&!host.hidden,mode:actualMode(),guideMode,requestedMode:pendingMode?.mode||null,transpose:transposeValue,audioPitch:audioPitchValue,pitchBusy,downloadBusy,recordingId:meta.recordingId,sessionId:meta.current?.id||null,pianoJobId:meta.pianoJobId,pianoNeedsUpgrade:meta.pianoNeedsUpgrade===true,preparing:window.BlazeMacStems?.snapshot().status==='running',loopStart:a,loopEnd:b,loopEnabled:!!(state.loop&&a!==null&&b!==null),rate:player.playbackRate,pitchPreserved:player.preservesPitch,position:Number(player.currentTime)||0,savedSessions:meta.sessions?.length||0,saving,error})};
 window.addEventListener('pagehide',()=>{stopped=true;clearTimeout(timer);clearTimeout(saveTimer);cancelAnimationFrame(playFrame);cancelAnimationFrame(updateFrame);document.removeEventListener('visibilitychange',visibilityChanged);reducedMotion.removeEventListener('change',motionChanged);systemAppearance.removeEventListener('change',refreshPalette);appearanceObserver.disconnect();for(const view of chordViews)view.animation?.cancel();cancelRestore();resize.disconnect();observer.disconnect();document.removeEventListener('pointerdown',dismissSaved);root.removeEventListener('keydown',escapeSaved);document.removeEventListener('pointerdown',dismissDownload);root.removeEventListener('keydown',escapeDownload);for(const event of mediaEvents)player.removeEventListener(event,requestUpdate);player.removeEventListener('timeupdate',timeUpdated);player.removeEventListener('pause',saveOnPause);player.removeEventListener('seeked',saveOnPause);window.removeEventListener('blaze-mac-media-changed',requestUpdate);window.removeEventListener('blaze-mac-practice-state-changed',requestUpdate);window.removeEventListener('blaze-mac-analysis-changed',requestUpdate);},{once:true});
})();
