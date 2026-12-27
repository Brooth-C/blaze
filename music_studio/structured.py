"""MIT pretrained chord components fused with BTC and sequence decoding.

Weights are from Music X Lab's released five-fold ensemble. Only local,
checksum-verified ONNX files are used. Acoustic support is not calibrated.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
import hashlib,json,tempfile
import os
import sys
import weakref
import numpy as np
from .lv_frontend import PortableLVFrontend
from .evidence import grouped_candidates
from .chords import notes

CORE_FAMILIES={
 'maj':['maj','maj6','maj7','7'], 'min':['min','min6','min7','minmaj7'],
 'dim':['dim','dim7','hdim7'], 'aug':['aug'], 'sus2':['sus2'], 'sus4':['sus4']}
FAMILY={'maj6':'maj','maj7':'maj','7':'maj','9':'maj','maj9':'maj','11':'maj','13':'maj','maj13':'maj',
 'min6':'min','min7':'min','minmaj7':'min','min9':'min','min11':'min','min13':'min','dim7':'dim','hdim7':'dim','7sus4':'sus4'}
PARENT={'9':'7','11':'7','13':'7','maj9':'maj7','maj13':'maj7','min9':'min7','min11':'min7','min13':'min7','7sus4':'sus4'}



def silence_mask(pcm,times,check=lambda:None):
    """Keep original frame boundaries and threshold with bounded batch work."""
    silent=np.ones(len(times),dtype=bool)
    comparison_dtype=np.result_type(pcm.dtype.type(0),1e-5)
    windows=np.lib.stride_tricks.sliding_window_view(pcm,512) if len(pcm)>=512 else None
    for first in range(0,len(times),128):
        check();last=min(len(times),first+128)
        starts=(times[first:last]*22050).astype(np.int64)
        full=(starts>=0)&(starts+512<=len(pcm))
        if np.any(full):
            peaks=np.max(np.abs(windows[starts[full]]),axis=1,initial=0)
            # Scalar NumPy comparisons promote float32 peaks against the Python
            # threshold. Match that rule at the exact silence boundary.
            silent[first:last][full]=peaks.astype(comparison_dtype)<1e-5
        for offset in np.flatnonzero(~full):
            start=int(starts[offset])
            silent[first+offset]=np.max(np.abs(pcm[start:min(len(pcm),start+512)]),initial=0)<1e-5
    return silent



def observation_scores(priors,columns,baseline_frames,heads,components,start,end):
    """Log each distinct component once before expanding the chord vocabulary."""
    prior=1.2*np.log(np.maximum(priors[baseline_frames[start:end]],1e-7))
    # Many labels share a component. Gather contiguous frame vectors for each
    # label, then pack rows for the decoder after all six additions.
    score=np.ascontiguousarray(prior.T)[columns]
    for k,head in enumerate(heads):
        weight=1.0 if k==0 else .65
        values=weight*np.log(np.maximum(head[start:end],1e-7))
        score+=np.ascontiguousarray(values.T)[components[:,k]]
    return np.ascontiguousarray(score.T)


def _sequence_step(row,top,previous,scores,penalty,lookup,ranks):
    """Reference beam update, also used for ambiguous native sort ties."""
    # -2 is outside the beam and -1 is a newly suggested label. Scanning
    # the workspace emits the same sorted union used to break score ties.
    lookup[top]=-1
    lookup[previous]=ranks[:len(previous)]
    ids=np.flatnonzero(lookup>=-1).astype(np.int32)
    if not len(previous):
        values=row[ids].astype(np.float64);parents=np.full(len(ids),-1,dtype=np.int16)
    else:
        best=int(np.argmax(scores));changed=scores[best]-penalty
        stay=lookup[ids];stay_scores=scores[np.maximum(stay,0)]
        keep=(stay>=0)&(stay_scores>=changed)
        parents=np.where(keep,stay,best).astype(np.int16)
        values=np.where(keep,stay_scores,changed)+row[ids]
    lookup[ids]=-2
    retained=np.argsort(values)[-len(ranks):]
    scores=values[retained]
    scores-=scores.max()
    return ids[retained],scores,parents[retained]


def sequence_decode(emissions,penalties,beam=20,check=lambda:None,preselected=False):
    """Beam Viterbi with soft change costs; every frame may change chord."""
    history=[];previous=np.empty(0,dtype=np.int32);scores=np.empty(0,dtype=np.float64)
    lookup=np.empty(0,dtype=np.int32)
    ranks=np.arange(beam,dtype=np.int32)
    for t,emission in enumerate(emissions):
        if t%256==0:check()
        if preselected:row,top=emission
        else:
            row=emission
            top=np.argpartition(row,-min(beam,len(row)))[-beam:]
        if len(lookup)!=len(row):
            lookup=np.full(len(row),-2,dtype=np.int32)
        previous,scores,parents=_sequence_step(row,top,previous,scores,penalties[t],lookup,ranks)
        history.append((previous,parents))
    if not history:return np.empty(0,dtype=np.int32)
    cursor=int(np.argmax(scores));path=np.empty(len(history),dtype=np.int32)
    for t in range(len(history)-1,-1,-1):
        ids,parents=history[t];path[t]=ids[cursor];cursor=int(parents[cursor])
    return path


def stabilize_equivalent_names(frames):
    """Name one uninterrupted sounding set consistently; retain slash bass."""
    sounding_cache={}
    def sounding_set(label):
        if label not in sounding_cache:sounding_cache[label]=notes(label)
        return sounding_cache[label]
    start=0
    while start<len(frames):
        label=frames[start]['chord']
        if label in ('X','N') or '/' in label:start+=1;continue
        sounding=sounding_set(label);end=start+1
        while end<len(frames):
            next_label=frames[end]['chord']
            if next_label in ('X','N') or '/' in next_label or sounding_set(next_label)!=sounding:break
            end+=1
        support={}
        for frame in frames[start:end]:
            support[frame['chord']]=support.get(frame['chord'],0)+(frame['end']-frame['start'])*max(.1,frame['model_score'] or 0)
        chosen=max(support,key=support.get)
        for frame in frames[start:end]:frame['chord']=chosen
        start=end
    return frames


def _frame_count(duration):
    # Duration comes from an integer 22.05 kHz sample count. For example,
    # 6460 exact windows round-trip as 6460.000000000001 in floating point.
    # A ceiling there would add a chord starting at the end of the file.
    samples = round(duration * 22050)
    return (samples + 511) // 512


class StructuredRecognizer:
    def __init__(self,directory):
        # Android shares the exact NumPy decoder while Java owns ORT sessions.
        # Importing this module therefore does not require Python ORT.
        import onnxruntime as ort
        from .stem_runtime import StemRuntime
        from .verified_session import VerifiedSession
        self.directory=Path(directory)
        self.manifest=json.loads((self.directory/'structured_manifest.json').read_text(encoding='utf-8'))
        if self.manifest.get('schema_version')!=1 or self.manifest.get('feature_size')!=252 or len(self.manifest['models'])!=5:
            raise ValueError('Invalid structured chord model bundle.')
        ort.disable_telemetry_events()
        self.runtime=StemRuntime()
        self.networks=[]
        for asset in self.manifest['models']:
            # Session setup mutates provider options. Never share them across workers.
            options=ort.SessionOptions()
            options.intra_op_num_threads=2
            options.inter_op_num_threads=1
            options.execution_mode=ort.ExecutionMode.ORT_SEQUENTIAL
            self.networks.append(VerifiedSession(self.directory,asset,self.runtime,options,100*1024**2))
        self.parallel_folds = self.runtime.backend == 'coreml' and not self.runtime.profile
        self._asset(self.manifest['frontend'])
        self.frontend=PortableLVFrontend(self.directory/self.manifest['frontend']['file'])
        self.labels=[a['label'] for a in self.manifest['labels']]
        self.components=np.asarray([a['components'] for a in self.manifest['labels']],dtype=np.int32)
        self.components[:,1]+=1
        if self.components.shape!=(len(self.labels),6) or np.any(self.components<0):raise ValueError('Invalid chord component vocabulary.')
        self.audio=tempfile.TemporaryFile();self.samples=0
        self._candidate_evidence_cache=None

    def _asset(self,metadata):
        name=metadata['file']
        if Path(name).name!=name:raise ValueError('Invalid structured asset path.')
        path=self.directory/name
        if not path.is_file() or path.stat().st_size>100*1024**2:raise ValueError('Structured model is missing or too large.')
        data=path.read_bytes()
        if hashlib.sha256(data).hexdigest()!=metadata['sha256']:raise ValueError('Structured model verification failed.')
        return data

    def feed(self,pcm):
        samples=np.ascontiguousarray(pcm,dtype=np.float32)
        if samples.size:self.audio.write(memoryview(samples).cast('B'))
        self.samples+=len(pcm)

    def close(self):
        if not self.audio.closed:
            self.audio.close()
        self._candidate_evidence_cache=None

    def finish(self):
        for network in self.networks:
            network.close()

    def begin(self):
        self.close();self.audio=tempfile.TemporaryFile();self.samples=0

    def mapped_audio(self):
        self.audio.flush()
        return np.memmap(self.audio, dtype=np.float32, mode='r', shape=(self.samples,))

    def features(self):
        pcm=self.mapped_audio()
        try:return self.frontend.extract(pcm)[:,18:270],pcm
        except BaseException:del pcm;raise

    def predict_features(self,features,check=lambda:None,progress=lambda message:None):
        """Run bounded groups of ensemble models, preserving per-context sums."""
        size=len(features);outputs=None;weights=np.zeros(size,dtype=np.float32)
        check()
        # The frontend crops 252 columns from a 288-column matrix. Pack a
        # normal song once instead of recopying overlapping windows for each
        # of five models. Long recordings retain bounded window-at-a-time I/O.
        if features.size*np.dtype(np.float32).itemsize <= 16*1024**2:
            features=np.ascontiguousarray(features,dtype=np.float32)
        context=1292;stride=1034
        contexts=[]
        for start in range(0,size,stride):
            end=min(size,start+context)
            contexts.append((start,end))
            if end==size:break
        averages=[None]*len(contexts)
        # Pair independent networks on Apple Silicon. Each sees exactly the
        # original contexts, and reductions always occur in model order.
        paired = getattr(self, 'parallel_folds', False)
        width = 2 if paired else 1
        with (ThreadPoolExecutor(max_workers=1, thread_name_prefix='chord-fold')
              if paired else nullcontext()) as worker:
            for first in range(0, len(self.networks), width):
                group = self.networks[first:first+width]
                pending = None
                try:
                    for index, (start, end) in enumerate(contexts):
                        check()
                        value = np.ascontiguousarray(features[start:end][None], dtype=np.float32)
                        if len(group) == 2:
                            pending = worker.submit(group[1].run, None, {'features': value})
                        for offset, net in enumerate(group):
                            raw = net.run(None, {'features': value}) if offset == 0 else pending.result()
                            check()
                            probs = []
                            for head in raw:
                                head = head - head.max(axis=1, keepdims=True)
                                np.exp(head, out=head)
                                head /= head.sum(axis=1, keepdims=True)
                                probs.append(head)
                            if averages[index] is None:
                                averages[index] = probs
                            else:
                                for total, head in zip(averages[index], probs):
                                    total += head
                        progress(f'Advanced chord ensemble · model {first+len(group)} / {len(self.networks)} · {end*512/22050:.1f} seconds analysed')
                finally:
                    # On cancellation or another fold's failure the worker can
                    # still own the ONNX session. Drain it before closing either.
                    if pending is not None and not pending.cancel():
                        pending.exception()
                    for net in group:
                        net.close()
        for (start,end),average in zip(contexts,averages):
            check()
            for head in average:head/=len(self.networks)
            if outputs is None:outputs=[np.zeros((size,a.shape[1]),dtype=np.float32) for a in average]
            weight=np.minimum(np.minimum(np.arange(end-start)+1,np.arange(end-start,0,-1)),129)/129
            for dest,head in zip(outputs,average):dest[start:end]+=head*weight[:,None]
            weights[start:end]+=weight
        # These are private accumulation buffers; normalize them without
        # allocating another full recording's worth of ensemble outputs.
        for head in outputs:np.divide(head,weights[:,None],out=head)
        return outputs

    def decode(self,heads,baseline,baseline_labels,duration,beats,pcm,check=lambda:None):
        count=min(len(heads[0]), _frame_count(duration))
        times=np.arange(count)*512/22050
        baseline_labels=tuple(baseline_labels)
        lookup={label:i for i,label in enumerate(baseline_labels)}
        baseline_frames=np.minimum((times*22050/2048).astype(int),len(baseline)-1)
        groups=[];group_lookup={};prior_columns=[]
        # A shared root/triad prior leaves the extension decision to the ensemble.
        for n,label in enumerate(self.labels):
            if label=='N':key=((lookup['N'],),(),False)
            else:
                root,q=label.split('/')[0].split(':');family=FAMILY.get(q,q)
                family_indexes=tuple(lookup[root+':'+name] for name in CORE_FAMILIES[family] if root+':'+name in lookup)
                primary=(lookup[root+':'+PARENT.get(q,q)],)
                key=(primary,family_indexes,q in PARENT)
            if key not in group_lookup:group_lookup[key]=len(groups);groups.append(key)
            prior_columns.append(group_lookup[key])
        values=[]
        for primary,family,extension in groups:
            value=baseline[:,primary].sum(axis=1)
            if family:
                family_value=baseline[:,family].sum(axis=1)
                value=np.maximum(value,.25*family_value) if extension else np.minimum(1,value+.03*family_value)
            values.append(value)
        priors=np.stack(values,axis=1)
        prior_columns=np.asarray(prior_columns)
        # Derive a silence mask directly from the original audio, not a model guess.
        silent=silence_mask(pcm,times,check)
        penalties=np.full(count,2.8,dtype=np.float32)
        if beats:
            positions=np.searchsorted(beats,times)
            a=np.asarray(beats)[np.clip(positions,0,len(beats)-1)];b=np.asarray(beats)[np.clip(positions-1,0,len(beats)-1)]
            penalties[np.minimum(np.abs(times-a),np.abs(times-b))<.07]=1.8
        beam=20
        def observation_blocks():
            for start in range(0,count,128):
                end=min(count,start+128)
                score=observation_scores(priors,prior_columns,baseline_frames,heads,self.components,start,end)
                quiet=silent[start:end]
                score[quiet]=-1000;score[quiet,0]=0
                # Partition the same independent rows in one bounded call.
                # Keep only the beam columns; do not retain full-song logits.
                if use_native:
                    from . import native_chords
                    tops = native_chords.top_candidates(score, beam)
                else:
                    tops=np.argpartition(score,-min(beam,score.shape[1]),axis=1)[:,-beam:].copy()
                yield score,tops

        # The portable Android package shares this file without the Mac library.
        use_native = False
        if sys.platform == 'darwin' or os.environ.get('BLAZE_REQUIRE_NATIVE_CHORDS') == '1':
            from . import native_chords
            use_native = priors.dtype == np.float32 and native_chords.available()
        if use_native:
            chosen = native_chords.decode_blocks(observation_blocks(), penalties, check)
        else:
            observations = (pair for scores, tops in observation_blocks() for pair in zip(scores, tops))
            chosen = sequence_decode(observations, penalties, beam=beam, check=check, preselected=True)
        bass_frames=np.minimum(np.arange(len(baseline))*4,len(heads[1])-1)
        cached=getattr(self,'_candidate_evidence_cache',None)
        if (cached is not None and cached[0]() is baseline and cached[1]() is heads[1]
                and cached[2]==baseline_labels):
            base_names,base_confidence,base_margins=cached[3]
        else:
            base_names,base_confidence,base_margins=grouped_candidates(
                baseline,baseline_labels,heads[1][bass_frames])
            self._candidate_evidence_cache=(weakref.ref(baseline),weakref.ref(heads[1]),
                                             baseline_labels,(base_names,base_confidence,base_margins))
        # A selected label repeats across many frames. Resolve its spelling and
        # active extension heads once per vocabulary entry, outside the hot loop.
        label_info=[]
        for label,components in zip(self.labels,self.components):
            root,_,quality=label.split('/',1)[0].partition(':')
            suffix=tuple((head,int(column)) for head,column in enumerate(components[2:],2) if column>0)
            label_info.append((root,PARENT.get(quality,quality),suffix))
        base_spelling={label:label.split(':') for label in set(base_names) if label not in ('X','N')}
        frames=[]
        for t,index in enumerate(chosen):
            label=self.labels[index];support=float(heads[0][t,self.components[index,0]])
            frame=int(baseline_frames[t]);base_score=float(base_confidence[frame]);base_label=base_names[frame]
            base_reliable=base_label not in ('X','N') and base_score>=.35 and base_margins[frame]>=.04
            root,parent,suffix=label_info[index]
            base_parts=base_spelling.get(base_label)
            same_root=base_reliable and root==base_parts[0]
            agrees=label!='N' and same_root and parent==base_parts[-1]
            if not silent[t] and label!='N':
                # Extensions need positive acoustic support from their output head.
                supported=all(heads[head][t,column]>=.35 or (head==2 and agrees) for head,column in suffix)
                if (support<.20 and not agrees) or not supported:label='X'
            if not silent[t] and base_reliable:
                if label in ('X','N'):
                    label,support=base_label,base_score
                elif base_score>=.55 and label!=base_label:
                    # Only gather extension scores when they can change this decision.
                    enrich=False
                    if same_root and suffix:
                        if support>=.55:
                            enrich=True
                        elif agrees:
                            extra=[float(heads[head][t,column]) for head,column in suffix if head>2]
                            enrich=bool(extra) and min(extra)>=.6
                    if not enrich:label,support=base_label,base_score
            frames.append({'start':float(times[t]),'end':min(duration,float((t+1)*512/22050)),
                           'chord':'N' if silent[t] else label,'model_score':0.0 if silent[t] else support,'edited':False})
        return stabilize_equivalent_names(frames)
