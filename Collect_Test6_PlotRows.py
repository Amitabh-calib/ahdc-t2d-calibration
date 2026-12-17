"""Run once with python3 from Run_022522. Read only the six existing Test6 results ZIPs."""
import csv, gzip, hashlib, io, json, os, tempfile, zipfile
from pathlib import Path
from collections import Counter
PINS = {'AHDC_Test6_200K_Native_T0_Default_v1_Results.zip': '446c850667f1ded666c3ef3e314881d7a5fb9cdee67ad1d727e54d287c524a7d', 'AHDC_Test6_200K_Native_T0_Peak60_v1_Results.zip': 'd51676ce71e385e0b1af2a7859cddbe3a15748b6e7ba59da9c90179a26cbe8c2', 'AHDC_Test6_200K_Native_T0_75P40_v1_Results.zip': '682876d33b0d378c1ca8176ba7b476d0ade21cf6281ce0508501628d2a1c799b', 'AHDC_Test6_200K_Corrected_T0_Default_v1_Results.zip': 'b11e6dc62e90bf96228d196e61214fb1a0b11e0894bc11dc58cba1a6b12858a7', 'AHDC_Test6_200K_Corrected_T0_Peak60_v1_Results.zip': '47bad5bf7d098f3637973b531b4142d7c25a38f00540a5bce64462341b8e56e1', 'AHDC_Test6_200K_Corrected_T0_75P40_v1_Results.zip': 'c59590e5ad20437d5e672f370ad5084a032bac46d4162851d2e815ebb52edf25'}
def sha(b):return hashlib.sha256(b).hexdigest()
def check(condition,msg):
    if not condition:raise ValueError(msg)
def tables(z,t,out):
    raw=z.read('EXPORT_MANIFEST.json')
    m=json.loads(raw)
    check(sha(raw)==PINS[z.filename],'Wrong results version '+z.filename)
    def read(n):
        b=z.read(n)
        check(sha(b)==m['files'][n]['sha256'],n)
        return b
    def put(name,b):
        out.writestr(t+'/'+name,b)
    summary=list(csv.DictReader(io.StringIO(read('Presentation/Counts_Summary.tsv').decode('utf-8-sig')),delimiter='\t'))
    check(len(set(r['dataset'] for r in summary))==16,'Dataset count')
    for r in summary:
        k=r['dataset']
        step='CommonBaseline' if k=='BASELINE' else k.replace(':','/Iter')+'/Recook'
        cp=json.loads(read('Native_Suite/'+step+'/COMPLETE.json'))
        d='Native_Suite/'+str(Path(cp['analysis_dir']).relative_to(m['original_suite']))+'/'
        prefix=step+'/'
        for field in ('tracks','hits'):
            f='selected_'+field+'.tsv.gz'
            b=read(d+f)
            check(gzip.decompress(b).count(b'\n')==int(r['selected_'+field])+1,d+f)
            put(prefix+f,b)
        if k=='BASELINE':
            for f in ['Tracks.tsv.gz','Hits.tsv.gz']:
                p=d[:-len('Analysis/')]+'Export/'+f
                b=read(p)
                if f.startswith('Tracks'):
                    put(prefix+f,b)
                    continue
                counts=Counter()
                with gzip.GzipFile(fileobj=io.BytesIO(b)) as src, out.open(t+'/'+prefix+'LinkedHits.tsv','w',force_zip64=True) as dst:
                    h=src.readline()
                    dst.write(h)
                    names=h.rstrip().split(b'\t')
                    adc=names.index(b'adc')
                    tid=names.index(b'trackid')
                    for row in src:
                        a=row.split(b'\t')
                        counts[a[adc].decode()]+=1
                        if float(a[tid])>0:dst.write(row)
                put(prefix+'ADC.json',json.dumps(counts).encode())
        print('Checked',t,k,flush=True)
def run(arm):
    name=Path('Test6_'+arm+'_PlotRows.zip')
    if name.exists():
        with zipfile.ZipFile(name) as z:
            check(len(z.namelist())==106 and json.loads(z.read('Pins.json'))==PINS and z.testzip() is None,'Existing output not verified')
        print('Already verified',name);return
    with tempfile.TemporaryDirectory(dir='.') as td:
        tmp=Path(td)/name
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED,compresslevel=1) as out:
            out.writestr('Pins.json',json.dumps(PINS))
            for t in ['Default','Peak60','75P40']:
                with zipfile.ZipFile('AHDC_Test6_200K_'+arm+'_T0_'+t+'_v1_Results.zip') as z:tables(z,t,out)
        with zipfile.ZipFile(tmp) as z:
            check(len(set(z.namelist()))==106 and z.testzip() is None,'Readback failed')
        os.link(tmp,name)
    print('VERIFIED',name,name.stat().st_size,flush=True)
if __name__=='__main__':
    for arm in ['Native','Corrected']:run(arm)
