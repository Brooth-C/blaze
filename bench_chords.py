import sys, subprocess, os, json, time, tempfile, resource
from pathlib import Path
root=Path.cwd()
sys.path.insert(0,str(root if sys.argv[1]=='new' else root/'baseline'))
from music_studio.server import Studio
from music_studio.stem_runtime import StemRuntime
from music_studio.waveform import Waveforms
init=StemRuntime.__init__
def configure(self,backend=None,cache=None,profile=None):
    init(self,backend=backend,cache=root/'build'/('cache-'+sys.argv[1]),profile=profile)
StemRuntime.__init__=configure
ffmpeg=str(root/'tools/macos_decoder/output/bin/ffmpeg')
source=root/'build/chord-pipeline/Benchmark session.wav'
models=source.parent/'models'
def canonical(r):
    return {k:v for k,v in r.items() if k!='analysis_seconds'}
with tempfile.TemporaryDirectory() as tmp:
    t=time.perf_counter()
    w=Waveforms(ffmpeg).get(source)
    print('WAVE',sys.argv[1],time.perf_counter()-t,len(w.get('chordPreview',[])))
    before=time.perf_counter()
    s=Studio(tmp,ffmpeg,source,models)
    s.presentation='mac'
    preview=[]
    real=s.store.apply_corrections
    def capture(value):
        if value.get('analysis_stage')=='chords':
            preview.append(canonical(value))
        return real(value)
    s.store.apply_corrections=capture
    s.analyze('powerful')
    s.worker.join(500)
    assert s.state['analysisTask']['status']=='done',s.state['analysisTask']
    assert len(preview)==1
    print('TIMES',sys.argv[1],s.state['analysisTask']['firstChordsSeconds'],time.perf_counter()-before,resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/2**20)
    result=canonical(s.state['result'])
    record=[*preview,result]
    ref=root/'build/first.json'
    if not ref.exists():ref.write_text(json.dumps(record,sort_keys=True))
    original=json.loads(ref.read_text())
    print('IDENTICAL',original==record,flush=True)
    def compare(a,b):
        from tools.benchmark_macos_chord_pipeline import compare_results
        for stage,x,y in zip(('guide','final'),a,b):
            stats=compare_results(json.dumps(x,sort_keys=True),json.dumps(y,sort_keys=True))
            print('DELTA',stage,stats,[k for k in x if x[k]!=y.get(k)])
            if not stats['timeline_and_metadata_exact']:
                print('CHANGES',[(u['start'],u['end'],u['chord'],v['start'],v['end'],v['chord']) for u,v in zip(x['chords'],y['chords']) if (u['start'],u['end'],u['chord'])!=(v['start'],v['end'],v['chord'])][:5])
    compare(record,original)
    previous=root/'build'/('previous-'+sys.argv[1]+'.json')
    if previous.exists():
        print('SAME VARIANT')
        compare(record,json.loads(previous.read_text()))
    previous.write_text(json.dumps(record))
    with (root/'build'/'records.jsonl').open('a') as f:
        print(json.dumps([sys.argv[1],record],sort_keys=True),file=f)
    s.close()
