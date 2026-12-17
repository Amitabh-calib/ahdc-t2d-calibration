import os,io,json,hashlib,zipfile,csv,gzip,math,statistics,datetime,fcntl,shutil
from pathlib import Path
from collections import Counter,defaultdict
H=Path(__file__).resolve().parent
R=Path.cwd().resolve()
W=R/'Test6_Light_v1_work'
O=W/'Report'
pins=json.loads((H/'manifest.json').read_text())
T=['Default','Peak60','75P40']
M=['GAUSSIAN_PSF','GAUSSIAN_DIRECT','CAUCHY']
K=['BASELINE']+[f'{m}:{i}' for m in M for i in range(1,6)]
def log(*a):print(datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='seconds'),*a,flush=True)
def require(ok,msg):
    if not ok:raise ValueError(str(msg))
def digest(b):return hashlib.sha256(b).hexdigest()
def sha(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(2**20),b''):h.update(b)
    return h.hexdigest()
def read(p):return json.loads(Path(p).read_bytes())
def save(p,obj):
    tmp=p.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj,indent=2,sort_keys=True,allow_nan=False))
    tmp.replace(p)
def write(name,rows):
    with (O/(name+'.csv')).open('w',newline='') as h:
        if rows:
            w=csv.DictWriter(h,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
def version(arm,t):return 'AHDC_Test6_200K_'+arm+'_T0_'+t+'_v1'
def tab(b):return list(csv.DictReader(io.StringIO(b.decode('utf-8-sig')),delimiter='\t'))
def compressed(b):return csv.DictReader(io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(b)),encoding='utf-8'),delimiter='\t')
class Case:
    def __init__(self,arm,t):
        self.v=version(arm,t)
        self.z=zipfile.ZipFile(R/(self.v+'_Results.zip'))
        b=self.z.read('EXPORT_MANIFEST.json')
        require(digest(b)==pins[self.v],self.v+' archive differs from supplied Test6')
        m=json.loads(b);self.files=m['files'];self.root=Path(m['original_suite'])
        require(m['version']==self.v and m['source_records_used']==200000,self.v)
        self.count={r['dataset']:r for r in tab(self.get('Presentation/Counts_Summary.tsv'))}
        self.layers=tab(self.get('Presentation/Residual_Summary.tsv'))
        self.study=json.loads(self.get('Native_Suite/Code/Study.json'))
        self.setup=json.loads(self.get('Native_Suite/Code/Bound_Setup.json'))
        self.offsets={(r['sector'],r['layer'],r['component']):r['applied_t0'] for r in tab(self.get('Presentation/T0_Applied_Provenance.tsv'))}
        require(len(self.offsets)==576 and set(self.count)==set(K) and self.setup['duplicates_in_prefix']==0,self.v)
    def get(self,p):
        b=self.z.read(p);require(digest(b)==self.files[p]['sha256'],p);return b
    def dataset(self,k):
        stage='CommonBaseline' if k=='BASELINE' else k.split(':')[0]+'/Iter'+k.split(':')[1]+'/Recook'
        cp=json.loads(self.get('Native_Suite/'+stage+'/COMPLETE.json'))
        d='Native_Suite/'+str(Path(cp['analysis_dir']).relative_to(self.root))+'/'
        def get(n):
            b=self.get(d+n)
            if n in cp['analysis_sha256']:require(digest(b)==cp['analysis_sha256'][n],d+n)
            return b
        a=Sample(get)
        r=self.count[k];L=[x for x in self.layers if x['dataset']==k]
        require(len(L)==8 and all(int(r[x])==a.stats[x] for x in ['selected_tracks','selected_hits','selected_events']),d)
        for x in L:
            h=a.layer[x['group']]
            require(len(h)==int(x['n_rows']) and math.isclose(rms(h),float(x['rms_mm']),abs_tol=1e-8),d+x['group'])
        return a
def rms(x):return math.sqrt(math.fsum(v*v for v in x)/len(x)) if x else None
def q(x,p):
    if not x:return None
    a=sorted(x);return a[math.ceil(len(a)*p)-1]
def hit(r):
    return (int(r['superlayer']),int(r['layer']),int(r['wire']),r['raw_adc_row_by_id'],r['raw_ADC_by_id'],r['raw_windex'])
def good(r):return r['raw_hit_link_status']=='ID_AND_WIRE_MATCH' and r['raw_adc_row_by_id']!=''
def tr(r):return (int(r['source_record']),r['run'],r['event'],r['timestamp'],r['trackid'])
class Sample:
    def __init__(self,get):
        self.get=get;self.layer=defaultdict(list);self.events=Counter();self.tracks=defaultdict(list);self.worst=[];self.sig={};self.candidates=defaultdict(list)
        self.evss=Counter();self.ne=Counter()
        self.selection=json.loads(get('Selection.json'))
        for r in compressed(get('selected_track_associated_hits.tsv.gz')):
            k=tr(r);self.tracks[k].append(r)
            if r['fit_eligible'].lower()!='true':continue
            v=float(r['residual']);require(math.isfinite(v),'nonfinite selected hit')
            self.layer['SL'+r['superlayer']+'_L'+r['layer']].append(v)
            self.evss[k[0]]+=v*v;self.ne[k[0]]+=1
            self.worst.append((abs(v),r))
        self.chi={}
        for r in compressed(get('selected_tracks.tsv.gz')):
            k=tr(dict(r,trackid=r['id']))
            require(k in self.tracks and k not in self.chi,'selected hit/track association')
            try:v=float(r['chi2'])
            except (KeyError,ValueError):v=math.nan
            self.chi[k]=v if math.isfinite(v) else None
        require(len(self.chi)==len(self.tracks),'missing selected track')
        self.worst.sort(key=lambda a:-a[0])
        for k,rr in self.tracks.items():
            self.events[k[0]]+=1
            members=tuple(sorted(hit(r) for r in rr))
            if all(map(good,rr)) and len(set(members))==len(rr):self.candidates[k[:-1]+(members,)].append(k)
        self.sig={s:v[0] for s,v in self.candidates.items() if len(v)==1}
        vals=[x[0] for x in self.worst];n=len(vals);e=max(self.evss,key=self.evss.get)
        self.stats=dict(selected_events=len(self.events),selected_tracks=len(self.tracks),selected_hits=n,unique_linked_tracks=len(self.sig),nonfinite_or_missing_chi2=sum(v is None for v in self.chi.values()),median_finite_chi2=q([v for v in self.chi.values() if v is not None],.5),
            rms_mm=rms(vals),median_abs_mm=statistics.median(vals),p95_abs_mm=q(vals,.95),p99_abs_mm=q(vals,.99),max_abs_mm=max(vals),
            worst_source_record=e,worst_event_ss_fraction=self.evss[e]/sum(self.evss.values()),
            rms_without_worst_record_diagnostic_mm=rms([v for v,r in self.worst if int(r['source_record'])!=e]))
def compare(a,b):
    require(a.selection==b.selection,'Selection changed')
    shared=a.sig.keys() & b.sig.keys()
    A=[];B=[];same=0
    for s in sorted(shared):
        def mapping(o):return {hit(r):float(r['residual']) for r in o.tracks[o.sig[s]] if r['fit_eligible'].lower()=='true'}
        x,y=mapping(a),mapping(b)
        same+=x.keys()==y.keys()
        for h in sorted(x.keys() & y.keys()):A.append(x[h]);B.append(y[h])
    new=[float(r['residual']) for s,k in b.sig.items() if s not in a.sig for r in b.tracks[k] if r['fit_eligible']=='true']
    return dict(new_set_hits_B=len(new),new_set_rms_B_mm=rms(new),delta_tracks=len(b.tracks)-len(a.tracks),delta_hits=len(b.worst)-len(a.worst),delta_rms_mm=b.stats['rms_mm']-a.stats['rms_mm'],
        gained_events=len(b.events.keys()-a.events.keys()),lost_events=len(a.events.keys()-b.events.keys()),shared_events=len(a.events.keys()&b.events.keys()),
        exact_associated_tracks=len(shared),also_same_eligible_set=same,unique_only_A=len(a.sig)-len(shared),unique_only_B=len(b.sig)-len(shared),
        unmatchable_A=len(a.tracks)-len(a.sig),unmatchable_B=len(b.tracks)-len(b.sig),common_hits=len(A),common_rms_A_mm=rms(A),common_rms_B_mm=rms(B),
        common_abs_smaller_B=sum(abs(x)>abs(y) for x,y in zip(A,B)),common_abs_larger_B=sum(abs(x)<abs(y) for x,y in zip(A,B)))
def trace(a,b,t,side):
    # Only track sets seen uniquely on B. Look up the other arm's saved associations.
    target=b.sig.keys()-a.sig.keys()
    records={s[0] for s in target}
    index=defaultdict(list);why={}
    for k,rr in a.tracks.items():
        for r in rr:
            if k[0] in records and good(r):index[k[:-1]+(hit(r),)].append(k[-1])
    rejected={}
    for r in compressed(a.get('excluded_tracks.tsv.gz')):
        k=(int(r['source_record']),r['run'],r['event'],r['timestamp'],r['id'])
        rejected[k]=r['reason']
    for r in compressed(a.get('excluded_hits.tsv.gz')):
        k=tr(r)
        if k[0] not in records or k in a.tracks or not good(r):continue
        key=k[:-1]+(hit(r),)
        index[key].append(k[-1]);why[key]=r['reason']
    out=[]
    for s in sorted(target):
        keys=[s[:-1]+(h,) for h in s[-1]]
        refs=[index.get(k,[]) for k in keys]
        ids={x for v in refs for x in v if x and int(x)>0}
        if any(len(v)!=1 for v in refs):reason='missing or ambiguous link'
        elif not ids:reason='no positive association'
        elif len(ids)>1:reason='split across tracks'
        elif any(not v[0] or int(v[0])<=0 for v in refs):reason='partially associated'
        else:
            k=s[:-1]+(next(iter(ids)),)
            reason='different selected membership' if k in a.tracks else rejected.get(k,'unresolved parent')
        rr=b.tracks[b.sig[s]]
        out.append(dict(t0=t,selected_in=side,record=s[0],event=s[2],id=b.sig[s][-1],other_arm=reason,
            chi2=b.chi[b.sig[s]],nonfinite_reason_hits=sum('NONFINITE' in why.get(k,'') for k in keys),associated=len(keys),
            selected_track_rms_mm=rms([float(r['residual']) for r in rr if r['fit_eligible']=='true'])))
    return out
def original(cases):
    stats=[];pairs=[];tails=[];reason=[];layers=[]
    for t in T:
        for k in K:
            log('Saved pair',t,k)
            a,b=[cases[x,t].dataset(k) for x in ['Native','Corrected']]
            pairs.append(dict(t0=t,dataset=k,**compare(a,b)))
            for name,o in [('Native',a),('Corrected',b)]:
                fields=dict(t0=t,dataset=k,arm=name)
                stats.append(dict(**fields,**o.stats))
                for rank,(_,r) in enumerate(o.worst[:25],1):tails.append(dict(**fields,rank=rank,**r))
                for layer,v in sorted(o.layer.items()):
                    layers.append(dict(**fields,layer=layer,hits=len(v),rms_mm=rms(v),median_abs_mm=statistics.median(map(abs,v)),max_abs_mm=max(map(abs,v))))
            if k=='BASELINE':
                reason+=trace(a,b,t,'Corrected')
            del a,b,o
    for n,r in [('Datasets',stats),('Matched',pairs),('Largest25',tails),('BaselineMembership',reason),('Layers',layers)]:write(n,r)
    return stats,pairs,reason
def main():
    W.mkdir(exist_ok=True)
    lock=(W/'lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    out=R/'Test6_Light_Results.zip'
    require(not out.exists(),'Output already present. No overwrite.')
    O.mkdir(exist_ok=True)
    cases={(arm,t):Case(arm,t) for t in T for arm in ('Native','Corrected')}
    require(len({c.study['input_sha256'] for c in cases.values()})==1,'Different input skims')
    for t in T:require(cases['Native',t].offsets==cases['Corrected',t].offsets,'T0 mismatch')
    stats,pairs,reason=original(cases)
    for c in cases.values():c.z.close()
    require(len(stats)==96 and len(pairs)==48,'Incomplete')
    lines=['Test6 200K paired summaries. A = native, B = corrected.','Record ordinals start at zero. No reconstruction or calibration changes.']
    for t in T:
        r=next(x for x in pairs if x['t0']==t and x['dataset']=='BASELINE')
        counts=Counter(x['other_arm'] for x in reason if x['t0']==t)
        require(sum(counts.values())==r['unique_only_B'],'membership accounting')
        lines.extend(['',t+' baseline',f"Track gain {r['delta_tracks']}, exact track pairs {r['exact_associated_tracks']}, common hits {r['common_hits']}",f"Common-hit RMS in mm   native {r['common_rms_A_mm']}   corrected {r['common_rms_B_mm']}",f"Unique corrected sets without unique native match {r['unique_only_B']}. Native association breakdown:",json.dumps(counts,sort_keys=True)])
    for model in M:
        rows=[r for r in pairs if r['dataset'].startswith(model+':') and r['common_hits']]
        lines.append(f"{model} lower corrected RMS on common hits {sum(r['common_rms_B_mm']<r['common_rms_A_mm'] for r in rows)} of {len(rows)} comparable recooks out of 15")
    (O/'Summary.txt').write_text('\n'.join(lines)+'\n')
    shutil.copyfile(H/'README.md',O/'README.md')
    shutil.copyfile(H/'manifest.json',O/'manifest.json')
    tmp=W/'Results.partial'
    files=['README.md','manifest.json','Summary.txt','Matched.csv','Datasets.csv','Largest25.csv','BaselineMembership.csv','Layers.csv']
    with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
        for n in files:z.write(O/n,n)
    with zipfile.ZipFile(tmp) as z:require(all(digest(z.read(n))==sha(O/n) for n in files),'ZIP readback')
    os.link(tmp,out);tmp.unlink()
    print((O/'Summary.txt').read_text())
    log('COMPLETE VERIFIED',out,sha(out))
if __name__=='__main__':main()
