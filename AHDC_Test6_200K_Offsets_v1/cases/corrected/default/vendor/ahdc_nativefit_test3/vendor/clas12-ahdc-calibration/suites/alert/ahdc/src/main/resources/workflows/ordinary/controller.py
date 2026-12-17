#!/usr/bin/env python3
import argparse, contextlib, csv, fcntl, hashlib, importlib.util, json, os, shlex, shutil, socket, subprocess, sys, traceback, zipfile, signal, uuid
from datetime import datetime, timezone
from pathlib import Path

HERE=Path(__file__).resolve().parent
_support_spec=importlib.util.spec_from_file_location('diagnostic_support', HERE/'DiagnosticSupport.py')
_support=importlib.util.module_from_spec(_support_spec); _support_spec.loader.exec_module(_support)
MODE='ordinary'
sys.dont_write_bytecode=True
_study_spec=importlib.util.spec_from_file_location('frozen_study_config_'+MODE,HERE/'StudyConfig.py')
_study_module=importlib.util.module_from_spec(_study_spec); _study_spec.loader.exec_module(_study_module)
load_study=_study_module.load_study; study_digest=_study_module.study_digest
STUDY=load_study(HERE/'Study.json')
if STUDY['residual_mode']!=MODE: raise RuntimeError('Study residual mode differs from this workflow')
STUDY_SHA256=study_digest(STUDY)
RUN=STUDY['run']
SOURCE_RECORDS=STUDY['source_records']
CCDB_VARIATION=STUDY['ccdb_variation']
PRODUCTION_TIME_LITERAL=STUDY['production_time_literal']
CALIBRATION_TIMEZONE=STUDY['calibration_timezone']
VERSION='AHDC_Test6_200K_Corrected_T0_Default_v1'
INSTALL_NAME='ahdc_three_branches_ordinary'
LAST_NAME=VERSION+'_Last.json'
MODELS=('GAUSSIAN_PSF','GAUSSIAN_DIRECT','CAUCHY')
ITERATIONS=STUDY['iterations_per_branch']
FIT_DISTANCE='doca - residual'
SELECTION_DISTANCE='doca - residual'
RESIDUAL_FIELD='AHDC::hits.residual'
ACTIVE_WORKER_LOCK_FD=None
sys.dont_write_bytecode=True
ROOT_NAME='NativeFit_Test6_200K_Corrected_T0_Default'
JAVA=Path('/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/almalinux9-gcc11/jdk/21.0.2/bin/java')
GROOVY_LIB=Path('/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/noarch/groovy/4.0.20/lib')
RUNTIME=Path('/scigroup/cvmfs/hallb/clas12/sw/noarch/clara/5.0.2_14.2.0/plugins/clas12')
WIRE_SKIM=STUDY['input_filename']
WIRE_SKIM_BYTES=STUDY['input_bytes']
WIRE_SKIM_SHA256=STUDY['input_sha256']
GROUP_LAYER={'SL1_L1':11,'SL2_L1':21,'SL2_L2':22,'SL3_L1':31,'SL3_L2':32,'SL4_L1':41,'SL4_L2':42,'SL5_L1':51}
TABLE_COLS=['sector','layer','component','p1_int','p1_slope','p2_int','p2_slope','p3_int','p3_slope','t1_x0','t1_width','t2_x0','t2_width','z0','z1','z2','extra1','extra2','chi2ndf']
FREE=['p2_int','p2_slope','p3_int','p3_slope','t2_x0']
EXPORTER='/group/clas12/packages/local/bin/clas12-ccdb-mysql2sqlite.py'

def need(ok,msg):
    if not ok: raise RuntimeError(msg)
def now(): return datetime.now(timezone.utc).isoformat()
def study_context():
    return {'study_sha256':STUDY_SHA256,'run':RUN,'variation':CCDB_VARIATION,
            'production_time_literal':PRODUCTION_TIME_LITERAL,
            'calibration_timezone':CALIBRATION_TIMEZONE,
            't0_input_sha256':sha(HERE/'T0_Input.txt'),
            't0_config_sha256':sha(HERE/'T0_Config.json')}
T0_FIELDS=('actual_t0_table','actual_t0_sha256','expected_t0_table','expected_t0_sha256',
           't0_provenance','t0_provenance_sha256',
           't0_payload_verified','t0_supplied_rows','t0_missing_rows','t0_missing_keys','t0_missing_policy',
           't0_changed_rows_vs_production')
def t0_fields(receipt):
    need(all(k in receipt for k in T0_FIELDS),'Missing frozen t0 provenance in calibration receipt')
    need(receipt['t0_payload_verified'] is True and receipt['t0_missing_policy']=='production_ccdb'
         and receipt['t0_supplied_rows']==receipt['t0_missing_rows']==receipt['t0_changed_rows_vs_production']==0
         and receipt['t0_missing_keys']==[],
         'Expected all 576 original production CCDB offsets, no replacements')
    for pathkey,hashkey in (('actual_t0_table','actual_t0_sha256'),('expected_t0_table','expected_t0_sha256'),
                            ('t0_provenance','t0_provenance_sha256')):
        need(Path(receipt[pathkey]).is_file() and sha(receipt[pathkey])==receipt[hashkey],
             'Frozen t0 table changed: '+pathkey)
    audit=read_json(receipt['t0_provenance'])
    rows=audit['row_provenance']
    need(len(rows)==576 and all(row['source']=='production_ccdb' and
         row['production_t0']==row['applied_t0'] for row in rows),'Default T0 provenance mismatch')
    return {k:receipt[k] for k in T0_FIELDS}

def verify_context(value,label):
    need(all(value.get(key)==expected for key,expected in study_context().items()),
         label+' study/run/calibration context differs')

def sha(p):
    h=hashlib.sha256()
    with open(p,'rb') as f:
        for b in iter(lambda:f.read(4*1024*1024),b''): h.update(b)
    return h.hexdigest()
def write_json(p,d):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True); t=p.with_name(p.name+'.tmp.'+str(os.getpid())); t.write_text(json.dumps(d,indent=2,allow_nan=False)+'\n'); t.replace(p)
def read_json(p): return json.loads(Path(p).read_text())
def root():
    if HERE.name=='Code' and (HERE.parent/'Suite.json').is_file():
        r=HERE.parent.parent
    else:
        r=HERE.parent
        need(HERE.name==INSTALL_NAME, 'Install as NativeFit_Test6_200K_Corrected_T0_Default/'+INSTALL_NAME)
    need(r.name==ROOT_NAME, 'Install under '+ROOT_NAME)
    return r.resolve()
def runtime_check():
    need(JAVA.is_file() and GROOVY_LIB.is_dir() and RUNTIME.is_dir(),'Pinned Java/Groovy/COATJAVA runtime unavailable')
    for rel in ['lib/clas/coat-libs-14.2.0.jar','lib/services/clas12detector-alert-14.2.0.jar','etc/bankdefs/hipo4/alert.json','etc/data/nnet/rg-l/model_AHDC_GNN','etc/data/magfield/Symm_solenoid_r601_phi1_z1201_13June2018.dat','etc/data/magfield/Full_torus_r251_phi181_z251_25Jan2021.dat']:
        need((RUNTIME/rel).exists(),'Missing runtime artifact '+rel)
def classpath():
    base = os.pathsep.join([str(RUNTIME/'lib/clas/*'),str(RUNTIME/'lib/services/*'),str(RUNTIME/'lib/utils/*'),str(GROOVY_LIB/'*')])
    spec = importlib.util.spec_from_file_location('test6_iterative_runtime_policy', HERE/'RuntimePolicy.py')
    policy = importlib.util.module_from_spec(spec); spec.loader.exec_module(policy)
    return policy.classpath(HERE, base, RUNTIME, JAVA)
def env_for(db=None,cache=None):
    e=os.environ.copy()
    for k in ('CLASSPATH','JAVA_TOOL_OPTIONS','_JAVA_OPTIONS','JDK_JAVA_OPTIONS','CCDB_DATABASE','CCDB_USER','CCDB_PASS','CCDB_PASSWORD','PYTORCH_LIBRARY_PATH','PYTORCH_VERSION','PYTORCH_FLAVOR','DJL_DEFAULT_ENGINE'):
        e.pop(k,None)
    e.update(CLAS12DIR=str(RUNTIME),COATJAVA=str(RUNTIME),COATJAVA_HOME=str(RUNTIME),TZ=CALIBRATION_TIMEZONE,DJL_OFFLINE='true')
    if cache:
        Path(cache).mkdir(parents=True,exist_ok=True); e['DJL_CACHE_DIR']=str(cache); e['ENGINE_CACHE_DIR']=str(cache)
    if db: e['CCDB_CONNECTION']='sqlite:///'+str(Path(db).resolve())
    return e
def groovy_cmd(script,*args,db=None,xmx='6g'):
    cmd=[str(JAVA),'-Xmx'+xmx,'-Djava.awt.headless=true','-Duser.timezone='+CALIBRATION_TIMEZONE]
    if db: cmd.append('-DCCDB_CONNECTION=sqlite:///'+str(Path(db).resolve()))
    spec = importlib.util.spec_from_file_location('test6_stage_runtime_policy', HERE/'RuntimePolicy.py')
    policy = importlib.util.module_from_spec(spec); spec.loader.exec_module(policy)
    stage = policy.groovy_stage_arguments(HERE, script, args, RUNTIME, JAVA)
    return cmd+['-cp',classpath(),'groovy.ui.GroovyMain']+stage
def run_cmd(cmd,cwd,log,env=None):
    """Run one native stage; forward coordinator TERM to its child process group."""
    Path(log).parent.mkdir(parents=True,exist_ok=True)
    with open(log,'w') as f:
        p=subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=f,
                           stderr=subprocess.STDOUT,cwd=cwd,
                           env=env or os.environ.copy(),start_new_session=True,
                           pass_fds=_support.inherited_fds(ACTIVE_WORKER_LOCK_FD))
        old_term=signal.getsignal(signal.SIGTERM)
        def stop_child(signum,frame):
            if p.poll() is None:
                try: os.killpg(p.pid,signal.SIGTERM)
                except ProcessLookupError: pass
            raise RuntimeError('Native stage interrupted by signal '+str(signum)+'; see '+str(log))
        signal.signal(signal.SIGTERM,stop_child)
        try: code=p.wait()
        finally:
            signal.signal(signal.SIGTERM,old_term)
            if p.poll() is None:
                try: os.killpg(p.pid,signal.SIGTERM)
                except ProcessLookupError: pass
                try: p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    try: os.killpg(p.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    p.wait()
    need(code==0,'Command failed; see '+str(log))
def next_attempt(stage):
    stage=Path(stage); stage.mkdir(parents=True,exist_ok=True); nums=[]
    for p in stage.glob('attempt_*'):
        try: nums.append(int(p.name.split('_')[1]))
        except: pass
    a=stage/f'attempt_{(max(nums) if nums else 0)+1:03d}'; a.mkdir(); return a
def stage_complete(stage):
    p=Path(stage)/'COMPLETE.json'
    if not p.is_file(): return None
    result=read_json(p); verify_context(result,'Completed stage')
    return result
def mark_complete(stage,data):
    # Freeze compact completed-attempt evidence for independent read-only exports.
    # Reconstruction/fit calculations and HIPO/SQLite identities are unchanged.
    stage=Path(stage); data=dict(data)
    if stage.name in ('StartingCalibration','Fit','Calibration','Recook','CommonBaseline') and data.get('attempt'):
        attempt=Path(data['attempt']).resolve()
        compact=[]
        for path in sorted(attempt.iterdir()):
            if path.is_file() and not path.is_symlink() and (path.suffix.lower() in ('.json','.csv','.tsv','.txt','.log','.png','.pdf') or path.name.endswith(('.tsv.gz','.csv.gz'))):
                compact.append(path)
        tables=attempt/'Native_Tables'
        if tables.is_dir():
            compact.extend(path for path in sorted(tables.rglob('*')) if path.is_file() and not path.is_symlink())
        data['compact_evidence_sha256']={str(path.relative_to(attempt)):sha(path) for path in compact}
    write_json(stage/'COMPLETE.json',{**data,**study_context(),'status':'COMPLETE','completed':now()})
def log_stage(branch_root,name,**extra):
    write_json(Path(branch_root)/'BranchState.json',dict(stage=name,time=now(),pid=os.getpid(),host=socket.getfqdn(),target_total_iterations=ITERATIONS,**study_context(),**extra)); print('STAGE',name,extra.get('iteration',''),flush=True)
def verify_package(directory=None):
    directory=Path(directory or HERE).resolve()
    p=directory/'SHA256.json'; need(p.is_file(),'Package SHA256.json missing'); manifest=read_json(p)
    need(isinstance(manifest,dict) and all(k in manifest for k in
         ('controller.py','Count.groovy','counts.py','FitStage.groovy','DistanceAudit.py','VerifyUnchangedCuts.py','Reconstruct.groovy','CalibrationCCDB.py','T0Support.py','T0_Input.txt','T0_Config.json','Test4_Baseline_Reference.tsv','Clone_Fresh_CCDB.py','StudyConfig.py','Study.json','run.sh')),
         'Incomplete package manifest')
    for rel,digest in manifest.items():
        target=(directory/rel).resolve()
        need(directory in target.parents and target.is_file() and sha(target)==digest,'Package file changed: '+rel)
    return manifest

def same_path(a,b): return Path(a).resolve()==Path(b).resolve()
def inside(path,parent):
    path=Path(path).resolve(); parent=Path(parent).resolve()
    need(parent in path.parents, 'Path outside expected stage: '+str(path))
    return path

def resolve_suite(argument=None):
    if argument: suite=Path(argument).expanduser().resolve()
    elif HERE.name=='Code' and (HERE.parent/'Suite.json').is_file(): suite=HERE.parent
    else:
        last=root()/LAST_NAME
        need(last.is_file(),'No ordinary-residual suite yet; use --run first or specify --suite')
        record=read_json(last); need(record.get('version')==VERSION,'Wrong launch record version')
        suite=Path(record['suite']).resolve()
    need(suite.is_dir(),'Suite directory missing: '+str(suite))
    return suite

def verify_suite(suite):
    suite=Path(suite).resolve(); state=read_json(suite/'Suite.json'); policy=state.get('policy',{})
    verify_context(state,'Suite')
    need(state.get('study')==STUDY and study_digest(load_study(suite/'Code/Study.json'))==STUDY_SHA256,
         'Suite immutable Study.json differs from this configured study')
    need(state.get('version')==VERSION, 'This is not an ordinary-residual suite from this package; old runs cannot be resumed here')
    need(state.get('fit_distance')==FIT_DISTANCE and policy.get('fit_distance')==FIT_DISTANCE,
         'Suite fit distance definition differs')
    need(policy.get('selection_validation_distance')==SELECTION_DISTANCE,
         'Suite selection validation definition differs')
    need(policy.get('residual_exact_zero_excluded') is True and policy.get('fit_residual_field')==RESIDUAL_FIELD,
         'Suite must select and fit the same ordinary residual, excluding its exact zeros')
    need(policy.get('iterations')==ITERATIONS and policy.get('models')==list(MODELS),
         'Suite model/iteration policy differs')
    need(state.get('source_prefix_records')==SOURCE_RECORDS and state.get('wire_skim_sha256')==WIRE_SKIM_SHA256
         and state.get('wire_skim_bytes')==WIRE_SKIM_BYTES and same_path(state['wire_skim'],suite.parent/WIRE_SKIM), 'Suite wire source differs')
    need(suite.parent.name==ROOT_NAME,'Suite must be under '+ROOT_NAME)
    need(policy.get('t0_source')=='production_ccdb' and policy.get('t0_label')=='T0 default',
         'Expected the Test 6 T0 default study')
    need(policy.get('t2_width_fixed_ns')==10 and policy.get('native_valid_slice_only_to_t2d') is True
         and policy.get('native_valid_finite_t2d_only_to_recook') is True
         and policy.get('problematic_valid_intervention') is False and policy.get('nonfinite_replacements')==0,
         'Suite native fit policy differs')
    verify_package(suite/'Code')
    need(sha(suite/'Code/SHA256.json')==state.get('code_manifest_sha256'),'Frozen suite code manifest differs')
    return state

def require_snapshot(suite):
    need(same_path(HERE,Path(suite)/"Code"),"Workers must execute this suite's frozen Code/controller.py")
    verify_suite(suite)

def try_lock(path,create=True):
    path=Path(path)
    if create: path.parent.mkdir(parents=True,exist_ok=True)
    elif not path.is_file(): return None
    handle=open(path,'a+' if create else 'rb')
    try: fcntl.flock(handle,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close(); return None
    return handle

def lock_busy(path):
    if not Path(path).is_file(): return False
    handle=try_lock(path,False)
    if handle is None: return True
    handle.close(); return False

@contextlib.contextmanager
def launch_lock(directory,blocking=False):
    path=Path(directory)/(VERSION+'_Launch.lock')
    if blocking:
        handle=open(path,'a+'); fcntl.flock(handle,fcntl.LOCK_EX)
    else: handle=try_lock(path)
    need(handle is not None,'Another ordinary-residual launch/resume command is active')
    try: yield
    finally: handle.close()

def worker_lock(path,descriptor=None):
    if descriptor is None:
        handle=try_lock(path)
        need(handle is not None,'Worker already active: '+str(path))
        return handle
    handle=os.fdopen(descriptor,'a+')
    need(os.fstat(handle.fileno()).st_ino==os.stat(path).st_ino and
         os.fstat(handle.fileno()).st_dev==os.stat(path).st_dev,'Wrong inherited worker lock')
    return handle

def analysis_identity(analysis):
    directory=Path(analysis)
    files={name:sha(directory/name) for name in
           ('selected_hits.tsv.gz','selected_tracks.tsv.gz','selected_track_associated_hits.tsv.gz',
            'selected_hit_indices.tsv.gz','Selection.json','Counts.json','DistanceAudit.json')}
    selection=read_json(directory/'Selection.json'); audit=read_json(directory/'DistanceAudit.json')
    counts=read_json(directory/'Counts.json')
    need(counts.get('expected_run')==RUN and counts.get('source_records')==SOURCE_RECORDS,
         'Selected analysis run or source-record count differs from Study.json')
    need(selection.get('distance')==FIT_DISTANCE and selection.get('selection_validation_distance')==SELECTION_DISTANCE,
         'Fit input does not select and fit the ordinary-residual distance')
    need(selection.get('residual_exact_zero_excluded') is True and selection.get('fit_residual_field')==RESIDUAL_FIELD,
         'Fit input must exclude exact-zero ordinary residuals')
    need(audit.get('status')=='DISTANCE_AUDIT_PASS' and audit.get('distance')==FIT_DISTANCE
         and audit.get('selection_validation_distance')==SELECTION_DISTANCE
         and audit.get('residual_exact_zero_excluded') is True and audit.get('fit_residual_field')==RESIDUAL_FIELD,
         'Ordinary-residual distance/selection audit is missing or did not pass')
    need(audit.get('selected_hits_sha256')==files['selected_hits.tsv.gz']
         and audit.get('selected_tracks_sha256')==files['selected_tracks.tsv.gz']
         and audit.get('selected_counts_match') is True and audit.get('selected_data_files_unchanged') is True
         and audit.get('rows_removed')==0,'Distance audit does not match the unchanged selected files')
    sealed=audit.get('completed_analysis_files_sha256')
    need(isinstance(sealed,dict) and all(name in sealed for name in files if name!='DistanceAudit.json'),
         'Distance audit lacks the completed associated-hit/selection content seal')
    for relative,digest in sealed.items():
        need(sha(inside(directory/relative,directory))==digest,'Completed analysis evidence changed: '+relative)
    return files

def verify_source(r):
    """The Study.json-identified wire skim is the ONLY detector-data input.

    No previously created SQLite, fitted results or baseline-reconstruction HIPO
    is read or required here.
    """
    wire=r/WIRE_SKIM
    need(wire.is_file() and wire.stat().st_size==WIRE_SKIM_BYTES,
         'Missing or changed study wire skim: '+str(wire))
    need(sha(wire)==WIRE_SKIM_SHA256,'Wire-skim SHA256 differs from immutable Study.json')
    return wire

def check_native(r):
    verify_package(); runtime_check(); verify_source(r)
    tmp=r/('.ahdc_three_branches_ordinary_check_'+uuid.uuid4().hex); tmp.mkdir()
    need(Path(EXPORTER).is_file(), 'Installed official CCDB exporter missing: '+EXPORTER)
    run_cmd([sys.executable,str(HERE/'VerifyUnchangedCuts.py'),'--self-test','--report',str(tmp/'UnchangedCuts.json')],r,tmp/'UnchangedCuts.log',env_for())
    run_cmd(groovy_cmd(HERE/'Count.groovy','--self-test',tmp/'CountSelfTest'),r,tmp/'Count.log',env_for())
    run_cmd([sys.executable,str(HERE/'DistanceAudit.py'),'--self-test'],r,tmp/'DistanceAudit.log',env_for())
    run_cmd(groovy_cmd(HERE/'FitStage.groovy','--self-test'),r,tmp/'FitStage.log',env_for())
    run_cmd([sys.executable,str(HERE/'CalibrationCCDB.py'),'check'],r,tmp/'CalibrationCCDB.log',env_for())
    run_cmd(groovy_cmd(HERE/'Reconstruct.groovy','--self-test',tmp/'RecookSelfTest'),r,tmp/'Reconstruct.log',env_for(cache=tmp/'Cache'))
    write_json(tmp/'CHECK_COMPLETE.json',{'status':'CHECK_PASS',**study_context(),'time':now(),'logs':['UnchangedCuts.log','Count.log','DistanceAudit.log','FitStage.log','CalibrationCCDB.log','Reconstruct.log']})
    print('CHECK PASS: package hashes, study-identified wire skim, ordinary-residual selection boundaries and unchanged other cuts, native residual bank readback and distance audit, native Gaussian/Cauchy synthetic fit API probes, official CCDB executable, and recook HIPO self-test. Evidence retained at '+str(tmp),flush=True)

def init_suite(r):
    check_native(r)
    wire=verify_source(r)
    stamp=datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    suite=r/f'{VERSION}_{stamp}_Results'
    suite.mkdir()
    shutil.copytree(HERE,suite/'Code',ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    write_json(suite/'Suite.json',{
        'version':VERSION,'status':'CREATED_AWAITING_FRESH_CLONE','fit_distance':FIT_DISTANCE,
        'study':STUDY,**study_context(),
        'code_manifest_sha256':sha(suite/'Code/SHA256.json'),
        'created':now(),'host':socket.getfqdn(),'wire_skim':str(wire),
        'source_prefix_records':SOURCE_RECORDS,'wire_skim_sha256':WIRE_SKIM_SHA256,'wire_skim_bytes':WIRE_SKIM_BYTES,
        'fresh_clone_source':'live clasdb.jlab.org / clas12 via installed CLAS12 CCDB exporter',
        'no_previous_sqlite_input':True,
        'policy':{'models':list(MODELS),'iterations':ITERATIONS,
                  'fit_distance':FIT_DISTANCE,'selection_validation_distance':SELECTION_DISTANCE,
                  'fit_residual_field':RESIDUAL_FIELD,'residual_exact_zero_excluded':True,
                  't0_label':'T0 default','t0_source':'production_ccdb','t0_reference_only':True,
                  't2_width_fixed_ns':10,'native_valid_slice_only_to_t2d':True,
                  'psf_handoff':'public GROOT mean and sigma graph points with original native isFitValid()',
                  'native_valid_finite_t2d_only_to_recook':True,
                  'problematic_valid_intervention':False,
                  'nonfinite_replacements':0,
                  'reconstruction_source_every_iteration':'same Study.json-identified wire-skim HIPO'}})
    return suite

def run_fresh_clone(suite,r):
    stage=suite/'FreshClone'; c=stage_complete(stage)
    if c:
        need(Path(c['sqlite']).is_file() and sha(c['sqlite'])==c['sqlite_sha256'],
             'Completed fresh clone changed'); return c
    # If a previous run completed the official export but was interrupted
    # before writing COMPLETE.json, reuse that exact integrity-checked clone.
    for old in sorted(stage.glob('attempt_*'),reverse=True) if stage.exists() else []:
        snapshots=list(old.glob('Clone/CCDB_clone_*/Snapshot.json'))
        databases=list(old.glob('Clone/CCDB_fresh_*.sqlite'))
        if len(snapshots)==1 and len(databases)==1:
            info=read_json(snapshots[0]); db=databases[0]
            if info.get('status')=='created_integrity_checked' and db.is_file() and info.get('sqlite_sha256')==sha(db):
                mark_complete(stage,{'attempt':str(old),'sqlite':str(db),
                                     'sqlite_sha256':sha(db),'snapshot':str(snapshots[0]),
                                     'source_type':'NEW_LIVE_MYSQL_DUMP','prior_sqlite_used':False})
                return read_json(stage/'COMPLETE.json')
    attempt=next_attempt(stage); clone_dir=attempt/'Clone'; clone_dir.mkdir()
    run_cmd([sys.executable,str(suite/'Code/Clone_Fresh_CCDB.py'),
             '--directory',str(clone_dir),'--exporter',EXPORTER],
            r,attempt/'Clone.log',env_for())
    databases=list(clone_dir.glob('CCDB_fresh_*.sqlite'))
    snapshots=list(clone_dir.glob('CCDB_clone_*/Snapshot.json'))
    need(len(databases)==1 and len(snapshots)==1,'Fresh clone output missing or ambiguous')
    info=read_json(snapshots[0]); db=databases[0]
    need(info.get('status')=='created_integrity_checked' and
         info.get('source_type')=='new_live_mysql_dump' and
         info.get('existing_sqlite_input') is None and
         info.get('sqlite_sha256')==sha(db),
         'Fresh live clone provenance/integrity check failed')
    mark_complete(stage,{'attempt':str(attempt),'sqlite':str(db),
                         'sqlite_sha256':sha(db),'snapshot':str(snapshots[0]),
                         'source_type':'NEW_LIVE_MYSQL_DUMP','prior_sqlite_used':False})
    print('FRESH CCDB CLONE COMPLETE:',db,flush=True)
    return read_json(stage/'COMPLETE.json')

def verify_test4_starting_table(path):
    """Compare the entire native starting payload, regardless of printing and row order."""
    from decimal import Decimal
    def keyed(tsv):
        rows=read_tsv(tsv)
        need(len(rows)==576 and all(set(t)==set(TABLE_COLS) for t in rows),
             'Expected 576 complete T2D wire rows')
        entries={tuple(Decimal(t[col]) for col in TABLE_COLS[:3]):
                 tuple(Decimal(t[col]) for col in TABLE_COLS[3:]) for t in rows}
        need(len(entries)==576 and all(Decimal(t['t2_width'])==10 for t in rows),
             'Duplicate wire or incorrect t2_width in the starting table')
        return entries
    need(keyed(path)==keyed(HERE/'Test4_Baseline_Reference.tsv'),
         'Starting T2D differs from the Regular and 75% Test 4 baselines')
    print('BASELINE CHECK PASS  /  all 576 T2D rows match both earlier Test 4 baselines',flush=True)

def run_starting_calibration(suite,r,clone):
    stage=suite/'StartingCalibration'; c=stage_complete(stage)
    if c:
        need(Path(c['sqlite']).is_file() and sha(c['sqlite'])==c['sqlite_sha256']
             and Path(c['table']).is_file() and sha(c['table'])==c['table_sha256'],
             'Completed 10ns starting calibration changed')
        verify_test4_starting_table(c['table']); t0_fields(c); return c
    attempt=next((a for a in sorted(stage.glob('attempt_*'),reverse=True)
                  if (a/'INITIAL10_COMPLETE.json').is_file()),None) if stage.exists() else None
    recovery=attempt is not None
    if attempt is None: attempt=next_attempt(stage)
    output=attempt/'Starting_10ns.sqlite'
    tab=attempt/'Starting_10ns.tsv'
    req={**study_context(),'source_db':clone['sqlite'],'output_db':str(output),
         'output_table':str(tab),'output_dir':str(attempt)}
    if recovery:
        need(read_json(attempt/'Request.json')==req,'Starting-calibration recovery request differs')
    else:
        write_json(attempt/'Request.json',req)
        run_cmd([sys.executable,str(suite/'Code/CalibrationCCDB.py'),'initial10',str(attempt/'Request.json')],
                r,attempt/'Apply.log',env_for())
    done=read_json(attempt/'INITIAL10_COMPLETE.json'); verify_context(done,'Starting calibration receipt')
    need(done.get('status')=='SQLITE_APPLY_PASS' and
         done.get('t2_width_10ns') is True and
         done.get('only_t2_width_modified') is True and
         done.get('t2d_table_only_t2_width_modified') is True and
         done.get('t0_payload_verified') is True and
         done.get('active_cutoff') and done.get('rows')==576,
         'Official CCDB add/readback for 10ns starting calibration failed')
    need(done['candidate_sha256']==sha(output) and done['table_sha256']==sha(tab),
         'Completed starting calibration output changed')
    need(done['source_sha256']==clone['sqlite_sha256'],
         'Starting calibration did not use fresh cloned database')
    verify_test4_starting_table(tab)
    output.chmod(0o444)
    mark_complete(stage,{'attempt':str(attempt),'sqlite':str(output),
                         'sqlite_sha256':sha(output),'table':str(tab),
                         'table_sha256':sha(tab),'active_cutoff':done['active_cutoff'],
                         'fresh_clone_sha256':clone['sqlite_sha256'],**t0_fields(done)})
    print('STARTING 10 NS CALIBRATION VERIFIED:',output,flush=True)
    return read_json(stage/'COMPLETE.json')


def read_tsv(p):
    with open(p,newline='') as f: return list(csv.DictReader(f,delimiter='\t'))
def write_tsv(p,rows):
    need(rows,'No plan rows'); p=Path(p); p.parent.mkdir(parents=True,exist_ok=True)
    with open(p,'w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=TABLE_COLS,delimiter='\t',lineterminator='\n'); w.writeheader(); w.writerows([{k:r[k] for k in TABLE_COLS} for r in rows])
def build_plan(source_table,t2d_csv,plan_tsv,status_csv):
    src=read_tsv(source_table); need(len(src)==576,'Source calibration table is not 576 rows')
    with open(t2d_csv,newline='') as f: trows=list(csv.DictReader(f))
    need(len(trows)==8,'T2D result must contain eight layer rows'); tm={r['group']:r for r in trows}; need(set(tm)==set(GROUP_LAYER),'T2D layer set differs')
    out=[]; status=[]
    for row in src:
        r=dict(row); group=next(g for g,l in GROUP_LAYER.items() if int(row['layer'])==l); t=tm[group]; usable=t['usable_for_recook'].lower()=='true'; native=t['native_valid'].lower()=='true'
        need(not usable or (native and t['fixed_unchanged'].lower()=='true' and t['all_returned_parameters_finite'].lower()=='true'),
             'Unsafe T2D handoff: only native-VALID finite fits with unchanged fixed parameters may be applied: '+group)
        if usable:
            for p in FREE:
                v=float(t[p]); need(v==v and abs(v)!=float('inf'),'Nonfinite T2D parameter '+group+' '+p); r[p]=repr(v)
            action='APPLY_NATIVE_VALID_FINITE'
        else: action='RETAIN_PREVIOUS_CALIBRATION'
        need(float(r['t2_width'])==10.0,'Plan t2_width changed')
        out.append(r); status.append({'group':group,'layer':row['layer'],'component':row['component'],'native_valid':native,'usable_for_recook':usable,'action':action})
    write_tsv(plan_tsv,out)
    with open(status_csv,'w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(status[0])); w.writeheader(); w.writerows(status)
    return {'valid_layers':sum(tm[g]['usable_for_recook'].lower()=='true' for g in tm),'invalid_or_nonfinite_layers':sum(tm[g]['usable_for_recook'].lower()!='true' for g in tm)}


def verify_slice_points(attempt,model):
    """Check native VALID and the recorded T2D graph points against the fitted widths.
    This read-only check never rejects a single point or changes the fit.
    """
    need(model in MODELS,'Unknown native method')
    import math
    directory=Path(attempt)
    expected={}
    with (directory/'Slices.csv').open(newline='') as f:
        for row in csv.DictReader(f):
            need(row['model']==model,'Native model mismatch in Slices.csv')
            if row['usable_for_t2d'].lower()!='true':
                continue
            key=(row['group'],int(row['bin']))
            need(row.get('native_valid','').lower()=='true','Accepted slice lacks native VALID: '+str(key))
            width=abs(float(row['width_signed_mm']))
            need(math.isfinite(width) and width>0 and width==float(row['width_abs_mm'])==float(row['t2d_error_mm']),
                 'Native slice did not supply its fitted absolute width as T2D y error: '+str(key))
            need(key not in expected,'Duplicate usable native slice: '+str(key))
            expected[key]=(float(row['time_ns']),float(row['center_mm']),width)
    n=len(expected)
    with (directory/'T2D_Points.csv').open(newline='') as f:
        for row in csv.DictReader(f):
            key=(row['group'],int(row['bin']))
            point=(float(row['time_ns']),float(row['center_mm']),float(row['t2d_error_mm']))
            need(row['model']==model and key in expected and expected.pop(key)==point,
                 'Slice point differs from the fitted time, center or absolute width: '+str(key))
    need(not expected and n==read_json(directory/'FIT_COMPLETE.json')['usable_slices_for_t2d'],
         'Graph points and usable slice count differ')
    print('CAUCHY WIDTH CHECK PASS' if model=='CAUCHY' else 'GAUSSIAN WIDTH CHECK PASS',model,n,'native VALID points with T2D y error =', 'abs(gamma)' if model=='CAUCHY' else 'abs(sigma)',flush=True)

def run_fit(branch_root,iteration,model,input_analysis,seed_db,seed_table,code,r):
    stage=Path(branch_root)/f'Iter{iteration}/Fit'; stage.mkdir(parents=True,exist_ok=True)
    identity={**study_context(),'model':model,'iteration':iteration,'distance':FIT_DISTANCE,
              'selection_validation_distance':SELECTION_DISTANCE,
              'fit_residual_field':RESIDUAL_FIELD,'residual_exact_zero_excluded':True,
              'analysis_dir':str(Path(input_analysis['hits']).parent.resolve()),
              'analysis_sha256':analysis_identity(Path(input_analysis['hits']).parent),
              'seed_db':str(Path(seed_db).resolve()),'seed_db_sha256':sha(seed_db),
              'seed_table':str(Path(seed_table).resolve()),'seed_table_sha256':sha(seed_table)}
    pin=stage/'Inputs.json'
    if pin.is_file(): need(read_json(pin)==identity,'Previously pinned fit inputs changed: '+str(stage))
    else: write_json(pin,identity)
    c=stage_complete(stage)
    if c:
        attempt=inside(c['attempt'],stage); request=read_json(attempt/'Request.json')
        verify_context(request,'Completed fit request')
        need(c.get('inputs_sha256')==sha(pin),'Completed fit input identity changed')
        need(request.get('distance')==FIT_DISTANCE and request.get('selection_validation_distance')==SELECTION_DISTANCE
             and request.get('fit_residual_field')==RESIDUAL_FIELD and request.get('residual_exact_zero_excluded') is True
             and request.get('iteration')==iteration and request.get('model')==model,
             'Completed fit request definition/model/iteration differs')
        for key in ('selected_hits','selected_tracks','selection_json','counts_json','distance_audit_json'):
            expected={'selected_hits':'hits','selected_tracks':'tracks','selection_json':'selection','counts_json':'counts','distance_audit_json':'distance_audit'}[key]
            need(same_path(request[key],input_analysis[expected]),'Cached fit uses a different preceding sample')
        need(same_path(request['seed_db'],seed_db) and same_path(request['seed_table'],seed_table),'Cached fit seed differs')
        need(inside(c['t2d_csv'],attempt).is_file() and sha(c['t2d_csv'])==c['t2d_sha256'],'Completed fit checkpoint changed')
        need(inside(c['slices_csv'],attempt).is_file() and sha(c['slices_csv'])==c['slices_sha256'],'Completed slice checkpoint changed')
        verify_slice_points(attempt,model)
        return c
    attempt=next_attempt(stage)
    req={**study_context(),'model':model,'iteration':iteration,'distance':FIT_DISTANCE,
         'selection_validation_distance':SELECTION_DISTANCE,'output_dir':str(attempt),
         'fit_residual_field':RESIDUAL_FIELD,'residual_exact_zero_excluded':True,
         'selected_hits':str(input_analysis['hits']),'selected_tracks':str(input_analysis['tracks']),
         'selection_json':str(input_analysis['selection']),'counts_json':str(input_analysis['counts']),
         'distance_audit_json':str(input_analysis['distance_audit']),
         'distance_audit':str(input_analysis['distance_audit']),'distance_definition':FIT_DISTANCE,
         'seed_table':str(seed_table),'seed_db':str(seed_db),'inputs_sha256':sha(pin)}
    write_json(attempt/'Request.json',req)
    run_cmd(groovy_cmd(Path(code)/'FitStage.groovy',attempt/'Request.json'),r,attempt/'NativeFit.log',env_for())
    fc=read_json(attempt/'FIT_COMPLETE.json')
    need(fc.get('status')=='FIT_COMPLETE' and fc.get('model')==model
         and fc.get('distance')==FIT_DISTANCE and fc.get('selection_validation_distance')==SELECTION_DISTANCE
         and fc.get('ordinary_residual_field')==RESIDUAL_FIELD and fc.get('residual_exact_zero_excluded') is True,
         'Native fit did not complete with the required ordinary distance and exact-zero exclusion')
    t2=attempt/'T2D.csv'; sl=attempt/'Slices.csv'; need(t2.is_file() and sl.is_file(),'Fit outputs missing')
    verify_slice_points(attempt,model)
    data={'attempt':str(attempt),'t2d_csv':str(t2),'slices_csv':str(sl),'t2d_sha256':sha(t2),'slices_sha256':sha(sl),
          'inputs_sha256':sha(pin),'distance':FIT_DISTANCE,
          'native_valid_slices':fc['native_valid_slices'],'usable_slices_for_t2d':fc['usable_slices_for_t2d'],
          'native_valid_t2d':fc['native_valid_t2d'],'usable_t2d_for_recook':fc['usable_t2d_for_recook']}
    mark_complete(stage,data); return read_json(stage/'COMPLETE.json')

def run_calibration(branch_root,iteration,fit_cp,source_db,source_table,source_cutoff,code,r):
    stage=branch_root/f'Iter{iteration}/Calibration'; c=stage_complete(stage)
    if c:
        attempt=inside(c['attempt'],stage); request=read_json(attempt/'Request.json')
        verify_context(request,'Cached calibration request')
        need(same_path(request['source_db'],source_db) and same_path(request['source_table'],source_table)
             and request['source_cutoff']==source_cutoff and request.get('fit_t2d_sha256')==fit_cp['t2d_sha256'],
             'Cached calibration does not follow its own preceding sample/fit')
        need(Path(c['sqlite']).is_file() and sha(c['sqlite'])==c['sqlite_sha256'],'Completed calibration checkpoint changed')
        need(sha(c['table'])==c['table_sha256'],'Completed calibration table checkpoint changed'); t0_fields(c); return c
    attempt=next_attempt(stage); plan=attempt/'Plan_All576.tsv'; status=attempt/'Plan_Status.csv'; stats=build_plan(source_table,fit_cp['t2d_csv'],plan,status)
    # Invalid native T2D layers retain their preceding calibration, including an all-invalid result.
    # The prescribed five-cycle sequence is not stopped by an extra all-layers-validity gate.
    initial=read_json(branch_root.parent/'StartingCalibration/COMPLETE.json')
    verify_context(initial,'Frozen initial calibration'); t0_fields(initial)
    outdb=attempt/f'Iter{iteration}.sqlite'; req={**study_context(),'source_db':str(source_db),'source_table':str(source_table),'source_cutoff':str(source_cutoff),'plan_table':str(plan),'output_db':str(outdb),'output_dir':str(attempt),'fit_t2d_sha256':fit_cp['t2d_sha256']}; write_json(attempt/'Request.json',req)
    run_cmd([sys.executable,str(code/'CalibrationCCDB.py'),'apply',str(attempt/'Request.json')],r,attempt/'Apply.log',env_for())
    rec=read_json(attempt/'CALIBRATION_COMPLETE.json'); verify_context(rec,'Calibration receipt'); need(rec.get('status')=='SQLITE_APPLY_PASS' and rec.get('t2_width_10ns') is True and rec.get('active_cutoff'),'Calibration application failed'); outdb.chmod(0o444)
    data={'attempt':str(attempt),'sqlite':str(outdb),'sqlite_sha256':sha(outdb),'table':str(plan),'table_sha256':sha(plan),'status_csv':str(status),'active_cutoff':rec['active_cutoff'],**stats,**t0_fields(rec)}; mark_complete(stage,data); return read_json(stage/'COMPLETE.json')

def verify_count_attempt(count_attempt,source):
    count_attempt=Path(count_attempt)
    marker=read_json(count_attempt/'ANALYSIS_COMPLETE.json')
    request=read_json(count_attempt/'Count_Request.json')
    verify_context(marker,'Completed export/analysis'); verify_context(request,'Completed count request')
    need(marker.get('status')=='ANALYSIS_COMPLETE' and same_path(marker['source'],source)
         and marker['source_sha256']==sha(source),'Completed count source content changed')
    need(same_path(request['source'],source) and request['expected_records']==SOURCE_RECORDS
         and request['expected_run']==RUN,'Completed count request differs')
    for rel,digest in marker['evidence_sha256'].items():
        need(sha(inside(count_attempt/rel,count_attempt))==digest,'Completed count evidence changed: '+rel)
    identity=analysis_identity(count_attempt/'Analysis')
    need(identity==marker['analysis_sha256'],'Completed analysis content changed')
    report=read_json(count_attempt/'Analysis/Counts.json')
    need(report.get('complete') is True and report.get('accounting_pass') is True
         and report.get('source_records')==SOURCE_RECORDS,'Completed count accounting failed')
    return report,count_attempt


def verify_count_export(count_attempt,source):
    count_attempt=Path(count_attempt); export=count_attempt/'Export'
    request=read_json(count_attempt/'Count_Request.json'); receipt=read_json(export/'Export.json')
    verify_context(request,'Retained native count request')
    need(same_path(request['source'],source) and request['expected_records']==SOURCE_RECORDS
         and request['expected_run']==RUN,'Retained export request differs')
    need(receipt.get('status')=='COUNT_EXPORT_COMPLETE' and receipt.get('complete_source_read') is True
         and receipt.get('records_requested')==SOURCE_RECORDS and same_path(receipt['source'],source)
         and receipt.get('source_sha256')==sha(source),'Completed native export source/coverage changed')
    need(isinstance(receipt.get('files'),dict) and receipt['files'],'Missing native export file seals')
    for relative,item in receipt['files'].items():
        path=inside(export/relative,export)
        need(path.stat().st_size==item['bytes'] and sha(path)==item['sha256'],
             'Completed native export changed: '+relative)
    return receipt


def run_count(source,recook_attempt,db,code,r):
    # Native export and selected analysis each survive a parent publication gap.
    count_root=Path(recook_attempt)/'CountAttempts'
    old_attempts=sorted(count_root.glob('attempt_*'),reverse=True)
    for old in old_attempts:
        if (old/'ANALYSIS_COMPLETE.json').is_file():
            return verify_count_attempt(old,source)
    count_attempt=next((a for a in old_attempts if (a/'Export/Export.json').is_file()),None)
    if count_attempt is None:
        count_attempt=next_attempt(count_root); export=count_attempt/'Export'; export.mkdir()
        req={'source':str(source),'output_dir':str(export),'expected_records':SOURCE_RECORDS,'expected_run':RUN,**study_context()}
        write_json(count_attempt/'Count_Request.json',req)
        run_cmd(groovy_cmd(code/'Count.groovy',count_attempt/'Count_Request.json',db=db),r,count_attempt/'Count.log',env_for(db,count_attempt/'NativeCache'))
    export=count_attempt/'Export'; analysis=count_attempt/'Analysis'
    verify_count_export(count_attempt,source)
    completed_analysis=(analysis/'DistanceAudit.json').is_file() and read_json(analysis/'DistanceAudit.json').get('status')=='DISTANCE_AUDIT_PASS'
    if not completed_analysis:
        if analysis.exists():
            preserved=next_attempt(count_attempt/'UnfinishedAnalyses')
            analysis.rename(preserved/'Analysis')
        spec=importlib.util.spec_from_file_location('native_counts',code/'counts.py'); mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        report=mod.audit(export/'Hits.tsv.gz',export/'Tracks.tsv.gz',export/'Events.tsv.gz',analysis,source_records=SOURCE_RECORDS,verify_reference=False,windows=(SOURCE_RECORDS,),expected_run=RUN)
        need(report.get('complete') is True and report.get('accounting_pass') is True,'Full-cut recount failed')
        spec=importlib.util.spec_from_file_location('ordinary_distance_audit',Path(code)/'DistanceAudit.py')
        distance_mod=importlib.util.module_from_spec(spec); spec.loader.exec_module(distance_mod)
        distance_mod.audit_selected(analysis)
    identity=analysis_identity(analysis)
    evidence={str(p.relative_to(count_attempt)):sha(p) for parent in (export,analysis)
              for p in sorted(parent.rglob('*')) if p.is_file()}
    evidence['Count_Request.json']=sha(count_attempt/'Count_Request.json')
    write_json(count_attempt/'ANALYSIS_COMPLETE.json',{'status':'ANALYSIS_COMPLETE',**study_context(),
               'source':str(source),'source_sha256':sha(source),'analysis_sha256':identity,
               'evidence_sha256':evidence,'completed':now()})
    return verify_count_attempt(count_attempt,source)

def verify_reconstruction_attempt(attempt,cal_cp,wire,with_count=False):
    attempt=Path(attempt); t0_fields(cal_cp)
    recon=read_json(attempt/'RECON_COMPLETE.json'); request=read_json(attempt/'Reconstruct_Request.json')
    native=read_json(attempt/'Recook.json'); hipo=inside(recon['hipo'],attempt)
    for value,label in ((recon,'Reconstruction checkpoint'),(request,'Reconstruction request'),(native,'Native reconstruction receipt')):
        verify_context(value,label)
    need(recon.get('status')=='RECON_COMPLETE' and hipo.is_file() and hipo.stat().st_size==recon['bytes']
         and sha(hipo)==recon['sha256'],'Checkpointed native HIPO missing/changed')
    need(same_path(request['input'],wire) and same_path(request['database'],cal_cp['sqlite'])
         and same_path(request['expected_t2d_table'],cal_cp['table']) and request['ahdc_timestamp']==cal_cp['active_cutoff']
         and same_path(request['expected_t0_table'],cal_cp['expected_t0_table'])
         and request['expected_t0_sha256']==cal_cp['expected_t0_sha256']
         and request['run']==RUN and request['variation']==CCDB_VARIATION
         and request['other_timestamp']==PRODUCTION_TIME_LITERAL and request['expected_events']==SOURCE_RECORDS,
         'Checkpointed reconstruction uses different input/calibration')
    need(native.get('status')=='RECOOK_NATIVE_READBACK_PASS'
         and all(native.get(k)==SOURCE_RECORDS for k in ('input_events','output_events','readback_events'))
         and same_path(native['input'],wire) and native.get('output_sha256')==recon['sha256']
         and native.get('output_bytes')==recon['bytes'] and native.get('reopened_payloads_match_event_index') is True
         and native.get('expected_t0_verified') is True,
         'Incomplete native reconstruction readback')
    if not with_count: return hipo,None,None
    count=read_json(attempt/'COUNT_COMPLETE.json'); count_attempt=inside(count['count_attempt'],attempt/'CountAttempts')
    analysis=inside(count['analysis_dir'],count_attempt)
    need(same_path(analysis,count_attempt/'Analysis'),'Recount analysis path differs')
    count_request=read_json(count_attempt/'Count_Request.json'); export=read_json(count_attempt/'Export/Export.json')
    verify_context(count,'Count completion'); verify_context(count_request,'Count request')
    need(count.get('status')=='COUNT_COMPLETE' and same_path(count_request['source'],hipo)
         and count_request['expected_records']==SOURCE_RECORDS and count_request['expected_run']==RUN
         and same_path(export['source'],hipo) and export.get('status')=='COUNT_EXPORT_COMPLETE'
         and export.get('complete_source_read') is True and export.get('records_requested')==SOURCE_RECORDS,
         'Recount source/coverage differs')
    report=read_json(analysis/'Counts.json')
    need(report.get('complete') is True and report.get('accounting_pass') is True
         and report.get('source_records')==SOURCE_RECORDS and len(report.get('windows',[]))==1,
         'Full-cut recount accounting differs')
    window=report['windows'][0]
    need(window.get('source_records')==SOURCE_RECORDS and all(count[k]==window[k] for k in
         ('selected_events','selected_tracks','selected_hits')), 'Recount selected counts differ')
    identity=analysis_identity(analysis)
    need(identity==count.get('analysis_sha256'),'Recount files changed after completion')
    return hipo,count,identity

def seal_native_reconstruction(attempt,filename,cal_cp,wire):
    attempt=Path(attempt); native=read_json(attempt/'Recook.json'); request=read_json(attempt/'Reconstruct_Request.json')
    verify_context(native,'Native completion recovery'); verify_context(request,'Native request recovery')
    need(native.get('status')=='RECOOK_NATIVE_READBACK_PASS'
         and all(native.get(k)==SOURCE_RECORDS for k in ('input_events','output_events','readback_events'))
         and native.get('reopened_payloads_match_event_index') is True,'Cannot recover incomplete native readback')
    need(same_path(request['input'],wire) and same_path(native['input'],wire)
         and same_path(request['database'],cal_cp['sqlite']) and same_path(request['expected_t2d_table'],cal_cp['table'])
         and request['ahdc_timestamp']==cal_cp['active_cutoff'] and request['expected_events']==SOURCE_RECORDS
         and request['other_timestamp']==PRODUCTION_TIME_LITERAL
         and same_path(request['expected_t0_table'],cal_cp['expected_t0_table'])
         and request['expected_t0_sha256']==cal_cp['expected_t0_sha256']
         and native.get('expected_t0_verified') is True,'Native recovery request/calibration differs')
    hipo=attempt/filename; partial=attempt/(filename+'.partial')
    need(same_path(request['output_hipo'],partial) and same_path(native['staging_output'],partial),
         'Native recovery output path differs')
    need(hipo.exists()!=partial.exists(),'Native recovery requires exactly one checked output')
    candidate=hipo if hipo.exists() else partial
    need(candidate.is_file() and not candidate.is_symlink() and candidate.stat().st_size==native.get('output_bytes')
         and sha(candidate)==native.get('output_sha256'),'Native completed output content differs')
    if candidate==partial: partial.replace(hipo)
    hipo.chmod(0o444)
    write_json(attempt/'RECON_COMPLETE.json',{'status':'RECON_COMPLETE',**study_context(),'hipo':str(hipo),
               'bytes':native['output_bytes'],'sha256':native['output_sha256'],
               'AHDC_hit_rows':native.get('AHDC_hit_rows'),'AHDC_kftrack_rows':native.get('AHDC_kftrack_rows'),'completed':now()})


def run_reconstruction(stage,filename,cal_cp,wire,code,r,purpose=None):
    stage=Path(stage); c=stage_complete(stage)
    if c:
        attempt=inside(c['attempt'],stage)
        hipo,count,identity=verify_reconstruction_attempt(attempt,cal_cp,wire,True)
        need(same_path(c['hipo'],hipo) and c['hipo_sha256']==sha(hipo) and c['hipo_bytes']==hipo.stat().st_size
             and same_path(c['sqlite'],cal_cp['sqlite']) and same_path(c['analysis_dir'],count['analysis_dir'])
             and c.get('analysis_sha256')==identity, 'Completed reconstruction checkpoint differs')
        return c
    # A reconstructed HIPO survives failed recounts. Also recover the narrow
    # crash gap after COUNT_COMPLETE but before the final stage COMPLETE.
    attempts=sorted(stage.glob('attempt_*')) if stage.exists() else []
    attempt=next((a for a in reversed(attempts) if (a/'RECON_COMPLETE.json').is_file()),None)
    if attempt is None:
        for old in reversed(attempts):
            if (old/'Recook.json').is_file():
                seal_native_reconstruction(old,filename,cal_cp,wire); attempt=old; break
    if attempt is None: attempt=next_attempt(stage)
    hipo=attempt/filename; partial=attempt/(filename+'.partial')
    if not (attempt/'RECON_COMPLETE.json').is_file():
        need(not hipo.exists() and not partial.exists(),'Uncheckpointed reconstruction HIPO exists')
        req={'input':str(wire),'output_hipo':str(partial),'output_dir':str(attempt),'runtime':str(RUNTIME),
             'database':str(cal_cp['sqlite']),**study_context(),'study_file':str(Path(code)/'Study.json'),
             'ahdc_timestamp':cal_cp['active_cutoff'],'other_timestamp':PRODUCTION_TIME_LITERAL,
             'expected_t2d_table':str(cal_cp['table']),'expected_events':SOURCE_RECORDS,
             'expected_t0_table':str(cal_cp['expected_t0_table']),'expected_t0_sha256':cal_cp['expected_t0_sha256']}
        baseline=Path(code).parent/'CommonBaseline/COMPLETE.json'
        if baseline.is_file():
            old=read_json(baseline)
            req['reference_native_tables']=str(Path(old['attempt'])/'Native_Tables')
        t0_fields(cal_cp)
        write_json(attempt/'Reconstruct_Request.json',req)
        run_cmd(groovy_cmd(Path(code)/'Reconstruct.groovy',attempt/'Reconstruct_Request.json',db=cal_cp['sqlite'],xmx='6g'),
                r,attempt/'Native.log',env_for(cal_cp['sqlite'],attempt/'NativeCache'))
        seal_native_reconstruction(attempt,filename,cal_cp,wire)
    hipo,_,_=verify_reconstruction_attempt(attempt,cal_cp,wire,False)
    if not (attempt/'COUNT_COMPLETE.json').is_file():
        report,count_attempt=run_count(hipo,attempt,cal_cp['sqlite'],code,r); selected=report['windows'][0]
        identity=analysis_identity(count_attempt/'Analysis')
        write_json(attempt/'COUNT_COMPLETE.json',{'status':'COUNT_COMPLETE',**study_context(),'count_attempt':str(count_attempt),
                   'analysis_dir':str(count_attempt/'Analysis'),'analysis_sha256':identity,
                   'selected_events':selected['selected_events'],'selected_tracks':selected['selected_tracks'],
                   'selected_hits':selected['selected_hits'],'completed':now()})
    hipo,count,identity=verify_reconstruction_attempt(attempt,cal_cp,wire,True)
    data={'attempt':str(attempt),'hipo':str(hipo),'hipo_bytes':hipo.stat().st_size,'hipo_sha256':sha(hipo),
          'analysis_dir':count['analysis_dir'],'analysis_sha256':identity,'sqlite':str(cal_cp['sqlite'])}
    for key in ('selected_events','selected_tracks','selected_hits'): data[key]=count[key]
    if purpose: data['purpose']=purpose
    mark_complete(stage,data); return read_json(stage/'COMPLETE.json')

def run_recook(branch_root,iteration,cal_cp,wire,code,r,model):
    return run_reconstruction(Path(branch_root)/f'Iter{iteration}/Recook',
           f'Run{RUN:06d}_{SOURCE_RECORDS}_{model}_Recook{iteration}.hipo',cal_cp,wire,code,r)

def run_common_baseline(suite,r):
    suite=Path(suite); state=read_json(suite/'Suite.json'); start=read_json(suite/'StartingCalibration/COMPLETE.json')
    verify_test4_starting_table(start['table'])
    return run_reconstruction(suite/'CommonBaseline',f'Run{RUN:06d}_{SOURCE_RECORDS}_10ns_Baseline.hipo',start,
           Path(state['wire_skim']),suite/'Code',r,'common 10 ns starting reconstruction, not Fit1 or Recook1')

def analysis_paths(recook_cp):
    a=Path(recook_cp['analysis_dir']); return {'hits':a/'selected_hits.tsv.gz','tracks':a/'selected_tracks.tsv.gz','selection':a/'Selection.json','counts':a/'Counts.json','distance_audit':a/'DistanceAudit.json','audit':a/'DistanceAudit.json'}
def package_metadata(branch_root,r,model,partial=False):
    branch_root=Path(branch_root); suite=branch_root.parent
    label='PARTIAL' if partial else 'Results'
    stamp=datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')
    name=f'{suite.name.removesuffix("_Results")}_{model}_{label}_{stamp}.zip'
    dest=Path(r)/name
    entries=list(branch_root.rglob('*'))+list((suite/'Code').rglob('*'))
    entries.extend([suite/'Suite.json',suite/'CoordinatorState.json'])
    for stage in ('FreshClone','StartingCalibration'):
        entries.extend((suite/stage).rglob('*'))
    if model!='COMMON':
        entries.append(suite/'CommonBaseline/COMPLETE.json')
        for pattern in ('attempt_*/COUNT_COMPLETE.json','attempt_*/RECON_COMPLETE.json',
                        'attempt_*/CountAttempts/attempt_*/Analysis/Selection.json',
                        'attempt_*/CountAttempts/attempt_*/Analysis/Counts.json',
                        'attempt_*/CountAttempts/attempt_*/Analysis/DistanceAudit.json'):
            entries.extend((suite/'CommonBaseline').glob(pattern))
    omitted=[]
    with zipfile.ZipFile(dest,'x',zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for path in sorted(set(entries)):
            if not path.is_file() or path.suffix.lower() in ('.hipo','.sqlite','.partial','.lock','.pyc'): continue
            if path.stat().st_size>64*1024*1024:
                omitted.append({'path':path.relative_to(suite).as_posix(),'bytes':path.stat().st_size,
                                'reason':'over_64_MiB_retained_on_ifarm'})
                continue
            archive.write(path,path.relative_to(suite).as_posix())
        archive.writestr('Archive_Info.json',json.dumps({'version':VERSION,'suite':str(suite),'model':model,**study_context(),'study':STUDY,
                         'partial':partial,'target_total_iterations':ITERATIONS,'fit_distance':FIT_DISTANCE,
                         'created':now(),'HIPO_and_SQLite_retained_on_ifarm':True,'large_files_omitted':omitted},indent=2)+'\n')
    return dest

def package_safely(branch,r,model,partial=False):
    try:
        archive=package_metadata(branch,r,model,partial)
        write_json(Path(branch)/('Archive_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')+'.json'),
                   {'archive':str(archive),'partial':partial,'created':now()})
        print('RESULTS ZIP:',archive,flush=True)
        return archive
    except Exception as error:
        write_json(Path(branch)/('PackagingFailure_'+datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S_%f')+'.json'),
                   {'error':str(error),'iteration_checkpoints_retained':True,'time':now()})
        print('PACKAGING FAILED; completed stage checkpoints are retained:',error,flush=True)
        return None

def branch_worker(suite,model,lock_fd=None):
    global ACTIVE_WORKER_LOCK_FD
    suite=Path(suite).resolve(); require_snapshot(suite); r=suite.parent; code=suite/'Code'; branch=suite/model
    need(model in MODELS,'Unknown branch'); branch.mkdir(exist_ok=True)
    held=worker_lock(branch/'Branch.lock',lock_fd); ACTIVE_WORKER_LOCK_FD=held.fileno()
    try:
        runtime_check(); wire=verify_source(r)
        old_fail=branch/'BRANCH_FAILED.json'
        if old_fail.is_file():
            history=branch/'FailureHistory'; history.mkdir(exist_ok=True)
            old_fail.replace(history/('BRANCH_FAILED_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json'))
        need((suite/'CommonBaseline/COMPLETE.json').is_file(),'Common baseline must finish before branch fitting')
        require_crosscase_baseline(suite)
        start=read_json(suite/'StartingCalibration/COMPLETE.json')
        need(sha(start['sqlite'])==start['sqlite_sha256'] and sha(start['table'])==start['table_sha256'],
             'Starting calibration changed')
        previous_cal=start; previous_recook=run_common_baseline(suite,r); results=[]
        for iteration in range(1,ITERATIONS+1):
            log_stage(branch,'FIT',iteration=iteration)
            fit=run_fit(branch,iteration,model,analysis_paths(previous_recook),
                        Path(previous_cal['sqlite']),Path(previous_cal['table']),code,r)
            log_stage(branch,'CALIBRATION',iteration=iteration)
            calibration=run_calibration(branch,iteration,fit,Path(previous_cal['sqlite']),
                                        Path(previous_cal['table']),previous_cal['active_cutoff'],code,r)
            log_stage(branch,'RECOOK',iteration=iteration)
            recook=run_recook(branch,iteration,calibration,wire,code,r,model)
            results.append({'iteration':iteration,'fit':fit,'calibration':calibration,'recook':recook})
            previous_cal,previous_recook=calibration,recook
            log_stage(branch,'ITERATION_COMPLETE',iteration=iteration)
        final={'status':'BRANCH_COMPLETE','version':VERSION,'model':model,'distance':FIT_DISTANCE,**study_context(),
               'completed_through_iteration':ITERATIONS,'iterations':results,
               'policy':{'native_invalid_direct_slices':'retained_not_used_in_T2D',
                         'psf_slices':'public_GROOT_graph_pair_and_native_isFitValid_finite_nonzero_width',
                         'invalid_T2D':'retained_previous_calibration_used_in_recook',
                         'problematic_native_VALID':'not_intervened',
                         'nonfinite':'retained_in_evidence_not_used_numerically_and_never_replaced'},'completed':now()}
        write_json(branch/'BRANCH_COMPLETE.json',final)
        package_safely(branch,r,model,False)
        log_stage(branch,'COMPLETE',iteration=ITERATIONS); print(model,'BRANCH COMPLETE',flush=True)
    except BaseException as error:
        write_json(branch/'BRANCH_FAILED.json',{'status':'FAILED_EVIDENCE_RETAINED','error':str(error),
                   'type':type(error).__name__,'traceback':traceback.format_exc(),'time':now()})
        package_safely(branch,r,model,True)
        log_stage(branch,'FAILED',error=str(error)); traceback.print_exc(); raise
    finally:
        ACTIVE_WORKER_LOCK_FD=None; held.close()

def require_crosscase_baseline(suite):
    code=Path(suite)/'Code'
    spec=importlib.util.spec_from_file_location('test6_baseline_pairing',code/'BaselinePairing.py')
    pairing=importlib.util.module_from_spec(spec); spec.loader.exec_module(pairing)
    return pairing.wait_for_baseline_comparison(code,poll_seconds=10)

def launch_workers(suite,models):
    suite=Path(suite); verify_suite(suite); records=[]
    write_json(suite/'CoordinatorState.json',{'stage':'BASELINE_CALIBRATION_COMPARISON','time':now()})
    require_crosscase_baseline(suite)
    for model in models:
        need(model in MODELS,'Unknown branch'); branch=suite/model; branch.mkdir(exist_ok=True)
        if (branch/'BRANCH_COMPLETE.json').is_file():
            done=read_json(branch/'BRANCH_COMPLETE.json'); verify_context(done,'Branch completion')
            need(done.get('version')==VERSION and done.get('distance')==FIT_DISTANCE
                 and done.get('completed_through_iteration')==ITERATIONS,'Wrong branch completion identity')
            print(model,'already complete; not relaunched'); continue
        held=try_lock(branch/'Branch.lock')
        if held is None:
            print(model,'worker already active; not relaunched',flush=True); continue
        try:
            log=branch/'Branch.log'
            with open(log,'a') as stream:
                command=['/usr/bin/nohup',sys.executable,'-u',str(suite/'Code/controller.py'),
                         '--branch-worker',model,'--suite',str(suite),'--worker-lock-fd',str(held.fileno())]
                process=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,
                         cwd=suite.parent,start_new_session=True,pass_fds=(held.fileno(),))
            record={'model':model,'pid':process.pid,'host':socket.getfqdn(),'log':str(log),'branch':str(branch),'launched':now()}
            write_json(branch/('Launch_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json'),record)
            records.append(record); print('STARTED',model,'pid',process.pid,flush=True)
            print('  tail -n 30 -F '+shlex.quote(str(log)),flush=True)
        finally: held.close()
    return records

def coordinator_worker(suite,lock_fd=None):
    global ACTIVE_WORKER_LOCK_FD
    suite=Path(suite).resolve(); require_snapshot(suite); r=suite.parent
    held=worker_lock(suite/'Coordinator.lock',lock_fd); ACTIVE_WORKER_LOCK_FD=held.fileno()
    try:
        old_fail=suite/'COORDINATOR_FAILED.json'
        if old_fail.is_file():
            history=suite/'FailureHistory'; history.mkdir(exist_ok=True)
            old_fail.replace(history/('COORDINATOR_FAILED_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f')+'.json'))
        runtime_check(); verify_source(r); log=suite/'CoordinatorState.json'
        write_json(log,{'stage':'FRESH_CCDB_CLONE','time':now()})
        fresh=run_fresh_clone(suite,r)
        write_json(log,{'stage':'STARTING_10NS_CALIBRATION','time':now()})
        run_starting_calibration(suite,r,fresh)
        write_json(log,{'stage':'COMMON_BASELINE_RECOOK','time':now()})
        common=run_common_baseline(suite,r)
        package_safely(suite/'CommonBaseline',r,'COMMON',False)
        write_json(log,{'stage':'LAUNCH_BRANCHES','time':now(),'common_baseline':common})
        with launch_lock(r,blocking=True): jobs=launch_workers(suite,MODELS)
        write_json(log,{'stage':'BRANCHES_LAUNCHED','time':now(),'jobs':jobs,'common_baseline':common})
        print(f'10 ns BASELINE COMPLETE; three independent {ITERATIONS}-cycle branches launched under nohup.',flush=True)
    except BaseException as error:
        write_json(suite/'COORDINATOR_FAILED.json',{'status':'FAILED_EVIDENCE_RETAINED','error':str(error),
                   'type':type(error).__name__,'traceback':traceback.format_exc(),'time':now()})
        traceback.print_exc(); raise
    finally:
        ACTIVE_WORKER_LOCK_FD=None; held.close()

def launch_coordinator(suite):
    suite=Path(suite); verify_suite(suite)
    held=try_lock(suite/'Coordinator.lock')
    if held is None:
        print('Coordinator already active; not relaunched',flush=True); return None
    try:
        log=suite/'Coordinator.log'
        with open(log,'a') as stream:
            process=subprocess.Popen(['/usr/bin/nohup',sys.executable,'-u',str(suite/'Code/controller.py'),
                     '--coordinator-worker','--suite',str(suite),'--worker-lock-fd',str(held.fileno())],
                     stdin=subprocess.DEVNULL,stdout=stream,stderr=subprocess.STDOUT,cwd=suite.parent,
                     start_new_session=True,pass_fds=(held.fileno(),))
        state={'version':VERSION,'fit_distance':FIT_DISTANCE,'suite':str(suite),'host':socket.getfqdn(),**study_context(),
               'time':now(),'coordinator_pid':process.pid,'coordinator_log':str(log)}
        write_json(suite.parent/LAST_NAME,state)
        print('STARTED COORDINATOR pid',process.pid,flush=True)
        print('  tail -n 40 -F '+shlex.quote(str(log)),flush=True)
        return state
    finally: held.close()

def suite_active(suite):
    suite=Path(suite)
    return lock_busy(suite/'Coordinator.lock') or any(lock_busy(suite/model/'Branch.lock') for model in MODELS)

def launch():
    r=root()
    with launch_lock(r):
        last=r/LAST_NAME
        if last.is_file():
            previous=resolve_suite(); verify_suite(previous)
            need(not suite_active(previous),'An ordinary-residual suite is active; use --status or --resume instead of --run')
            need(all((previous/model/'BRANCH_COMPLETE.json').is_file() for model in MODELS),
                 'An ordinary-residual suite is unfinished; use --resume, not --run: '+str(previous))
        suite=init_suite(r); launch_coordinator(suite)
    print(f'Fresh clone, one common 10 ns baseline, then {ITERATIONS} fit/recook cycles per branch. Use --status or --resume.',flush=True)

def resume(branch=None,suite_argument=None):
    r=root(); suite=resolve_suite(suite_argument); verify_suite(suite)
    need(same_path(suite.parent,r),'Suite is outside this installation root')
    runtime_check(); verify_source(r)
    with launch_lock(r):
        if lock_busy(suite/'Coordinator.lock'):
            print('Coordinator is active; no duplicate work launched.',flush=True); return
        if not (suite/'CommonBaseline/COMPLETE.json').is_file():
            need(branch is None,'Common baseline is incomplete; resume without --branch')
            launch_coordinator(suite); print('Coordinator resumed from complete checkpoints.',flush=True); return
        jobs=launch_workers(suite,[branch] if branch else MODELS)
        print('Resume uses verified completed checkpoints; new workers:',len(jobs),flush=True)

def package_completed(suite_argument=None):
    suite=resolve_suite(suite_argument); verify_suite(suite)
    with launch_lock(suite.parent):
        need(not suite_active(suite),'Wait until active workers finish before packaging')
        need((suite/'CommonBaseline/COMPLETE.json').is_file(),'Common baseline is incomplete')
        for model in MODELS:
            receipt=suite/model/'BRANCH_COMPLETE.json'
            need(receipt.is_file(),'Branch is incomplete: '+model)
            done=read_json(receipt); verify_context(done,'Branch completion')
            need(done.get('version')==VERSION and done.get('distance')==FIT_DISTANCE
                 and done.get('completed_through_iteration')==ITERATIONS,'Wrong branch completion identity: '+model)
        archives=[]
        for model,directory in [('COMMON',suite/'CommonBaseline')]+[(model,suite/model) for model in MODELS]:
            archive=package_safely(directory,suite.parent,model,False)
            need(archive is not None,'Packaging failed; see PackagingFailure receipt. Re-run --package to retry.')
            archives.append(str(archive))
    print('PACKAGING COMPLETE:',len(archives),'new result ZIPs; source results were retained.',flush=True)
    return archives

def current_logs(suite,model):
    branch=Path(suite)/model; state_path=branch/'BranchState.json'
    state=read_json(state_path) if state_path.is_file() else {}; result=[]
    iteration=state.get('iteration'); stage=state.get('stage')
    if iteration and stage in ('FIT','CALIBRATION','RECOOK'):
        directory=branch/f'Iter{iteration}'/{'FIT':'Fit','CALIBRATION':'Calibration','RECOOK':'Recook'}[stage]
        attempts=sorted(directory.glob('attempt_*'))
        if attempts:
            attempt=attempts[-1]; path=attempt/{'FIT':'NativeFit.log','CALIBRATION':'Apply.log','RECOOK':'Native.log'}[stage]
            if path.is_file(): result.append(path)
            counts=sorted((attempt/'CountAttempts').glob('attempt_*'))
            if counts and (counts[-1]/'Count.log').is_file(): result.append(counts[-1]/'Count.log')
    return result

def status(suite_argument=None):
    # Read-only: no directory, checkpoint, lock file or job is created.
    suite=resolve_suite(suite_argument); verify_suite(suite)
    print('SUITE:',suite); print('STUDY:',STUDY['study_id']); print('RUN:',RUN); print('SOURCE RECORDS:',SOURCE_RECORDS); print('DISTANCE:',FIT_DISTANCE); print('TOTAL ITERATIONS:',ITERATIONS)
    coordinator=read_json(suite/'CoordinatorState.json') if (suite/'CoordinatorState.json').is_file() else {}
    print('COORDINATOR:',coordinator.get('stage','PENDING'),'ACTIVE' if lock_busy(suite/'Coordinator.lock') else 'idle')
    for stage in ('FreshClone','StartingCalibration','CommonBaseline'):
        print(stage+':', 'DONE' if (suite/stage/'COMPLETE.json').is_file() else 'pending')
    if (suite/'COORDINATOR_FAILED.json').is_file(): print('COORDINATOR FAILURE:',read_json(suite/'COORDINATOR_FAILED.json').get('error'))
    if (suite/'Coordinator.log').is_file(): print('COORDINATOR LOG: tail -n 30 -F '+shlex.quote(str(suite/'Coordinator.log')))
    baseline_attempts=sorted((suite/'CommonBaseline').glob('attempt_*'))
    if baseline_attempts and not (suite/'CommonBaseline/COMPLETE.json').is_file():
        attempt=baseline_attempts[-1]
        if (attempt/'Native.log').is_file(): print('BASELINE LOG: tail -n 20 -F '+shlex.quote(str(attempt/'Native.log')))
        counts=sorted((attempt/'CountAttempts').glob('attempt_*'))
        if counts and (counts[-1]/'Count.log').is_file(): print('BASELINE COUNT: tail -n 20 -F '+shlex.quote(str(counts[-1]/'Count.log')))
    watch=[]
    for model in MODELS:
        branch=suite/model; state=read_json(branch/'BranchState.json') if (branch/'BranchState.json').is_file() else {}
        print('\n'+model+':', 'ACTIVE' if lock_busy(branch/'Branch.lock') else 'idle',
              state.get('stage','PENDING'),('Iter'+str(state['iteration'])) if state.get('iteration') else '')
        if (branch/'BRANCH_FAILED.json').is_file(): print('  FAILURE:',read_json(branch/'BRANCH_FAILED.json').get('error'))
        for iteration in range(1,ITERATIONS+1):
            stages=[name+'='+('DONE' if (branch/f'Iter{iteration}'/name/'COMPLETE.json').is_file() else 'pending') for name in ('Fit','Calibration','Recook')]
            print('  Iter'+str(iteration)+': '+', '.join(stages))
        for logfile in current_logs(suite,model):
            print('WATCH LOG: tail -n 20 -F '+shlex.quote(str(logfile))); watch.append(logfile)
        if (branch/'Branch.log').is_file(): print('BRANCH LOG: tail -n 20 -F '+shlex.quote(str(branch/'Branch.log')))
    if watch: print('\nWATCH ALL CURRENT LOGS: tail -n 20 -F '+' '.join(shlex.quote(str(p)) for p in watch))
    print('\n--status only reports; it never starts or resumes a job.')

def main():
    parser=argparse.ArgumentParser(description='Three native fitting branches; Study.json configures run and iteration count; distance = doca - residual.')
    actions=parser.add_mutually_exclusive_group(required=True)
    actions.add_argument('--check',action='store_true'); actions.add_argument('--run',action='store_true')
    actions.add_argument('--status',action='store_true'); actions.add_argument('--resume',action='store_true')
    actions.add_argument('--package',action='store_true',help='Create new result ZIPs from completed stages; retry packaging without rerunning fits')
    actions.add_argument('--branch-worker',choices=MODELS); actions.add_argument('--coordinator-worker',action='store_true')
    parser.add_argument('--branch',choices=MODELS); parser.add_argument('--suite'); parser.add_argument('--worker-lock-fd',type=int)
    args=parser.parse_args()
    if args.branch and not args.resume: parser.error('--branch is only used with --resume')
    if args.suite and (args.run or args.check): parser.error('--suite is used with --status, --resume or --package; --run creates a new suite')
    if args.worker_lock_fd is not None and not (args.branch_worker or args.coordinator_worker): parser.error('--worker-lock-fd is internal to workers')
    if args.branch_worker:
        need(args.suite,'--branch-worker requires --suite'); branch_worker(args.suite,args.branch_worker,args.worker_lock_fd)
    elif args.coordinator_worker:
        need(args.suite,'--coordinator-worker requires --suite'); coordinator_worker(args.suite,args.worker_lock_fd)
    elif args.check: check_native(root())
    elif args.run: launch()
    elif args.resume: resume(args.branch,args.suite)
    elif args.status: status(args.suite)
    elif args.package: package_completed(args.suite)
if __name__=='__main__': main()
