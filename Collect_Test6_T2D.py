"""Run in Run_022522 on ifarm. Python 3.9+, standard library. Read-only inputs."""
import csv, hashlib, io, json, os, sys, tempfile, zipfile
from pathlib import Path, PurePosixPath

models = ('GAUSSIAN_PSF','GAUSSIAN_DIRECT','CAUCHY')
layers = 'SL1_L1 SL2_L1 SL2_L2 SL3_L1 SL3_L2 SL4_L1 SL4_L2 SL5_L1'.split()
cases = ['AHDC_Test6_200K_'+arm+'_T0_'+t+'_v1' for arm in ('Native','Corrected') for t in ('Default','Peak60','75P40')]
out = Path('Test6_200K_T2D.zip')
def check(ok,msg):
    if not ok:
        raise ValueError(msg)
def sha(data):
    return hashlib.sha256(data).hexdigest()
def validate(tables):
    def rows(name):
        return list(csv.DictReader(io.StringIO(tables[name+'.tsv'].decode('utf-8-sig')),delimiter='\t'))
    keys = {f'{m}:{i}' for m in models for i in range(1,6)}
    allkeys = keys | {'BASELINE'}
    counts = rows('Counts_Summary')
    check(len(counts)==16 and {r['dataset'] for r in counts}==allkeys,'Missing or duplicate recooks')
    residuals = rows('Residual_Summary')
    expected = {(k,g) for k in allkeys for g in layers}
    check(len(residuals)==128 and {(r['dataset'],r['group']) for r in residuals}==expected,'Residual coverage')
    for r in counts:
        check(int(r['source_records'])==200000 and int(r['selected_hits'])==sum(int(x['n_rows']) for x in residuals if x['dataset']==r['dataset']), 'Source or hit count mismatch '+r['dataset'])
    fits = rows('Native_Fit_Status')
    check(len(fits)==120 and {(r['model']+':'+r['iteration'],r['group']) for r in fits}=={(k,g) for k in keys for g in layers},'Fit coverage')
    check(rows('Residual_TimeBins_10ns') and len(rows('T0_Applied_Provenance'))==576,'Empty time or T0 table')
def collect():
    check(not out.exists(),'Test6_200K_T2D.zip already exists. No overwrite.')
    hashes = {}
    identities = set()
    with tempfile.TemporaryDirectory(dir='.') as temp:
        target = Path(temp)/out.name
        with zipfile.ZipFile(target,'w',zipfile.ZIP_DEFLATED,compresslevel=5) as dst:
            def put(n,b):
                check(n not in hashes and '..' not in PurePosixPath(n).parts and not n.startswith('/') and '\\' not in n,'Unsafe or duplicate member '+n)
                hashes[n]=sha(b)
                dst.writestr(n,b)
            for case in cases:
                print('Checking',case,flush=True)
                with zipfile.ZipFile(case+'_Results.zip') as src:
                    names = src.namelist()
                    check(len(set(names))==len(names),'Duplicate ZIP members')
                    raw = src.read('EXPORT_MANIFEST.json')
                    meta = json.loads(raw)
                    check(meta['version']==case and int(meta['source_records_used'])==200000,'Case or event mismatch')
                    put(case+'/EXPORT_MANIFEST.json',raw)
                    tables = {}
                    needed = set()
                    saved = set()
                    for inf in src.infolist():
                        n = inf.filename
                        p = PurePosixPath(n)
                        if not n.startswith(('Presentation/','Evidence/','Native_Suite/')) or p.suffix.lower() not in ('.csv','.tsv','.json'):
                            continue
                        if inf.file_size>4*1024**2 and not n.startswith('Presentation/') and '/Fit/' not in n:
                            continue
                        b = src.read(inf)
                        entry = meta['files'][n]
                        check(len(b)==entry['bytes'] and sha(b)==entry['sha256'],'Manifest mismatch '+n)
                        saved.add(entry['sha256'])
                        put(case+'/'+n,b)
                        if n=='Evidence/Source_Identity.json':
                            identity=json.loads(b)
                            check(identity['sha256']==meta['source_sha256'] and int(identity['used_records'])==200000,'Source identity')
                            pair=(identity['sha256'],identity['prefix_sha256'])
                            check(all(len(h)==64 and int(h,16)>=0 for h in pair),'Malformed identity')
                            identities.add(pair)
                        if n.startswith('Presentation/') and p.suffix=='.tsv':
                            check(p.name not in tables,'Ambiguous table '+n)
                            tables[p.name]=b
                        if n.endswith('/Fit/COMPLETE.json') and n.startswith('Native_Suite/'):
                            receipt=json.loads(b)
                            needed.update([receipt['slices_sha256'],receipt['t2d_sha256']])
                    check(case+'/Evidence/Source_Identity.json' in hashes and len(identities)==1,'Missing or inconsistent source or prefix')
                    validate(tables)
                    check(needed<=saved,'Missing referenced slice or T2D file')
                    print('PASS 16 datasets, 128 layer totals, 120 layer fit statuses',flush=True)
            put('SHA256SUMS.txt',''.join(h+'  '+n+'\n' for n,h in sorted(hashes.items())).encode())
        with zipfile.ZipFile(target) as z:
            check(len(z.namelist())==len(hashes) and all(sha(z.read(n))==h for n,h in hashes.items()),'Output readback failed')
        os.link(target,out)
    print('VERIFIED',out,out.stat().st_size,'bytes')
    with out.open('rb') as f:
        h=hashlib.sha256()
        for block in iter(lambda:f.read(1048576),b''):
            h.update(block)
        print(h.hexdigest(),out)
if __name__=='__main__':
    try:
        collect()
    except Exception as e:
        sys.exit('STOP: '+repr(e))
