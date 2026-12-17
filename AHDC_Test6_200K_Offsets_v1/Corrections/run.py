#!/usr/bin/env python3
"""Test6: isolated source corrections and paired, read-back-verified recooks.
Standard-library orchestration only. All HIPO/calibration/reconstruction calls
are native COATJAVA or official CCDB calls. --status never launches a process.
"""
import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import traceback
import zipfile

PACK = Path(__file__).resolve().parent
NAME = 'AHDC_Test6_400K_Correction_Test_v1'
INPUT = 'rec_clas_022522.evio.00000-00009.NoDup400K.hipo'
PREFIX = '501a8f43644fb4334da25ecc9622e9b35ac47374d35cbc9c9b4064f9bd13d136'
JARS = {
    'coat-libs-14.2.0.jar': 'a127cabd3242066fc49c764592e6538491a934ca95e96a2fd74b2f97de0fdeb7',
    'clas12detector-alert-14.2.0.jar': '6bf55c4755234c8b71b37039c75820c849c1476e367c797ab8799034734905ac',
    'groovy-4.0.20.jar': '5f546d6c808853bb55914e50c693ab1bd8d60705bd69cd906d2535b9ab2f4803',
    'groovy-json-4.0.20.jar': '1e39afb3cd7f0cdcaa4a04d0e2bb9a1b3d1e12d388d7db94837c0aa80b5c78cd',
}


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def process_start(pid):
    try:
        text=(Path('/proc')/str(pid)/'stat').read_text()
        return text.rsplit(') ',1)[1].split()[19]
    except (OSError,IndexError):
        return None


def say(message):
    print(utc() + '  ' + message, flush=True)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    with temp.open('w', encoding='utf-8') as f:
        json.dump(value, f, indent=2, allow_nan=False)
        f.write('\n')
    os.replace(temp, path)


def read(path):
    with Path(path).open(encoding='utf-8') as f:
        return json.load(f)


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def first_file(candidates, label):
    for p in candidates:
        if p and Path(p).is_file():
            return Path(p).resolve()
    raise RuntimeError(label + ' not found. Use the documented explicit path option.')


def runtime(config):
    candidates = [config.get('runtime'), os.environ.get('CLAS12DIR'),
        '/scigroup/cvmfs/hallb/clas12/sw/noarch/clara/5.0.2_14.2.0/plugins/clas12',
        '/u/scigroup/cvmfs/hallb/clas12/sw/noarch/clara/5.0.2_14.2.0/plugins/clas12']
    root = next((Path(p).resolve() for p in candidates if p and (Path(p)/'lib/clas/coat-libs-14.2.0.jar').is_file()), None)
    require(root is not None, 'Official COATJAVA14.2.0 runtime not found; use --runtime PATH')
    java = first_file([config.get('java'),
        '/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/almalinux9-gcc11/jdk/21.0.2/bin/java',
        '/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/linux-64/jdk/21.0.2/bin/java',
        str(Path(os.environ['JAVA_HOME'])/'bin/java') if os.environ.get('JAVA_HOME') else None,
        shutil.which('java')], 'Java21')
    glib = [config.get('groovy_lib'), '/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/noarch/groovy/4.0.20/lib']
    glib = next((Path(p).resolve() for p in glib if p and (Path(p)/'groovy-4.0.20.jar').is_file()), None)
    require(glib is not None, 'Groovy4.0.20 not found; use --groovy-lib PATH')
    core = [root/'lib/clas/coat-libs-14.2.0.jar', root/'lib/services/clas12detector-alert-14.2.0.jar',
            glib/'groovy-4.0.20.jar', glib/'groovy-json-4.0.20.jar']
    for p in core:
        require(p.is_file() and digest(p) == JARS[p.name], 'Pinned native runtime differs: ' + str(p))
    jars = core[:2] + sorted(p.resolve() for p in (root/'lib').rglob('*.jar') if p.resolve() not in [x.resolve() for x in core[:2]]) + core[2:]
    require(len(jars) == len(set(jars)), 'Duplicate runtime JAR paths')
    return {'root': root, 'java': java, 'groovy_lib': glib, 'jars': jars, 'core': core,
            'classpath': os.pathsep.join(map(str, jars))}


def verify_pack():
    manifest = read(PACK/'SHA256.json')
    for name, expected in manifest.items():
        p = (PACK/name).resolve()
        require(PACK in p.parents and p.is_file(), 'Invalid/missing pack path ' + name)
        require(digest(p) == expected, 'Pack file changed: ' + name)
    return digest(PACK/'SHA256.json')


class Work:
    def __init__(self, config):
        self.q = config
        self.path = Path(config['work']).resolve()
        self.state = {'status': 'RUNNING', 'phase': 'preflight', 'host': socket.getfqdn(),
                      'pid': os.getpid(), 'pid_start_ticks': process_start(os.getpid()), 'started_utc': utc(), 'work_directory': str(self.path)}
        self.rt = None
        self.env = os.environ.copy()
        self.env.pop('CLASSPATH', None)
        self.env['PYTHONDONTWRITEBYTECODE'] = '1'
        self.env['PYTHONUNBUFFERED'] = '1'

    def update(self, phase, **values):
        self.state.update(values)
        self.state.update(phase=phase, updated_utc=utc())
        save(self.path/'Status.json', self.state)

    def execute(self, label, command, logfile, env=None, expect_failure=False, timeout_seconds=None):
        logfile = Path(logfile)
        logfile.parent.mkdir(parents=True, exist_ok=True)
        self.update(label, active_log=str(logfile))
        say('START ' + label + ' | ' + str(logfile))
        save(logfile.with_suffix(logfile.suffix+'.command.json'), command)
        start = time.monotonic()
        with logfile.open('w', encoding='utf-8') as log:
            child = subprocess.Popen(command, cwd=str(self.q['run_directory']), env=env or self.env,
                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            self.update(label, child_pid=child.pid)
            try:
                last = time.monotonic()
                while child.poll() is None:
                    if timeout_seconds is not None and time.monotonic()-start > timeout_seconds:
                        raise TimeoutError(label+' exceeded its controlled-test timeout')
                    time.sleep(0.5)
                    if time.monotonic()-last >= 30:
                        say('RUNNING ' + label + ' | ' + str(round(time.monotonic()-start)) + ' s')
                        self.update(label)
                        last = time.monotonic()
            except BaseException:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait()
                raise
        code = child.returncode
        self.state.pop('child_pid', None)
        if (code == 0) == expect_failure:
            lines = logfile.read_text(errors='replace').splitlines()[-30:]
            raise RuntimeError(label + ': unexpected exit ' + str(code) + '\n' + '\n'.join(lines))
        say('END ' + label + ' | exit=' + str(code))
        return code

    def groovy(self, label, script, args, out, corrected=False, env=None, expect_failure=False, timeout_seconds=None):
        cp = self.rt['classpath']
        if corrected:
            cp = str(self.path/'classes') + os.pathsep + cp
        command = [str(self.rt['java']), '-Xmx6g', '-Djava.awt.headless=true', '-Duser.timezone=America/New_York',
                   '-cp', cp, 'groovy.ui.GroovyMain', str(script), *map(str, args)]
        return self.execute(label, command, out, env, expect_failure, timeout_seconds)

    def preflight(self):
        identity = verify_pack()
        self.rt = runtime(self.q)
        self.env['CLAS12DIR'] = str(self.rt['root'])
        self.env['COATJAVA'] = str(self.rt['root'])
        self.execute('java_version', [str(self.rt['java']), '-version'], self.path/'checks/Java.log')
        version_text = (self.path/'checks/Java.log').read_text()
        require('version "21.' in version_text or 'openjdk 21.' in version_text, 'This pack requires Java21, matching the audited major version')
        inventory = {str(p): {'bytes': p.stat().st_size, 'sha256': digest(p)} for p in self.rt['jars']}
        save(self.path/'Runtime.json', {'java': str(self.rt['java']), 'coatjava': str(self.rt['root']),
            'classpath': list(map(str,self.rt['jars'])), 'jars': inventory, 'pack_manifest_sha256': identity})
        self.runtime_inventory = inventory
        self.data_inventory = {}
        for relative, info in read(PACK/'Official_Data_Files.json').items():
            asset=self.rt['root']/relative
            require(asset.is_file() and asset.stat().st_size==info['bytes'] and digest(asset)==info['sha256'],
                'Official model/field-map/schema asset differs: '+str(asset))
            self.data_inventory[str(asset)]=info
        save(self.path/'Runtime_Data.json',self.data_inventory)
        source_roots = [PACK/'reconstruction/patched', PACK/'fitting/src', PACK/'pipeline/patched_sources']
        sources = sorted(p for root in source_roots for p in root.rglob('*.java'))
        require(len(sources) == 14, 'Expected exactly14 explicit patched Java source files')
        classes = self.path/'classes';classes.mkdir()
        command = [str(self.rt['java']), '-m', 'jdk.compiler/com.sun.tools.javac.Main', '-source', '21', '-target', '21',
                   '-encoding', 'UTF-8', '-cp', self.rt['classpath'], '-d', str(classes), *map(str,sources)]
        self.execute('compile_private_classes', command, self.path/'checks/Compile.log', timeout_seconds=300)
        save(self.path/'Compiled_Classes.json', {str(p.relative_to(classes)):digest(p) for p in sorted(classes.rglob('*.class'))})
        self.origin_specs()

    def origin_specs(self):
        spec = read(PACK/'Official_Runtime.json')
        originals = {}
        core = {p.name: p for p in self.rt['core']}
        for name, info in spec['classes'].items():
            originals[name] = {'sha256': info['sha256'], 'origin': core[info['jar']].as_uri()}
        extra_classes = ['org.jlab.service.ahdc.AHDCEngine','org.jlab.service.atof.ATOFEngine',
            'org.jlab.service.alert.ALERTEngine','org.jlab.clas.swimtools.MagFieldsEngine',
            'org.jlab.clas.reco.ReconstructionEngine','org.jlab.detector.calib.utils.DatabaseConstantProvider',
            'org.jlab.detector.calib.utils.ConstantsManager']
        for name in extra_classes:
            member=name.replace('.','/')+'.class'
            for jar in self.rt['core'][:2]:
                with zipfile.ZipFile(jar) as z:
                    if member in z.namelist():
                        originals[name]={'sha256':hashlib.sha256(z.read(member)).hexdigest(),'origin':jar.as_uri()}
                        break
            require(name in originals,'Native engine class missing: '+name)
        fixed = json.loads(json.dumps(originals))
        classes = self.path/'classes'
        for p in classes.rglob('*.class'):
            name = str(p.relative_to(classes))[:-6].replace(os.sep,'.')
            fixed[name] = {'sha256':digest(p), 'origin': classes.as_uri()+'/'}
        save(self.path/'Native_Class_Spec.json', originals)
        save(self.path/'Corrected_Class_Spec.json', fixed)

    def checks(self):
        checkdir = self.path/'checks'
        for mode in ['native','corrected']:
            corrected = mode=='corrected'
            origin_request=checkdir/(mode+'_origin_request.json')
            save(origin_request,{'origin_spec':str(self.path/('Corrected_Class_Spec.json' if corrected else 'Native_Class_Spec.json')),
                'output_file':str(checkdir/(mode+'_class_origins.json'))})
            self.groovy(mode+'_class_origins',PACK/'native/NativeTask.groovy',['origin-check',origin_request],
                checkdir/(mode+'_Class_Origins.log'),corrected,timeout_seconds=300)
            for label,script,args in [
                ('reconstruction',PACK/'reconstruction/RunReconstructionCorrectionChecks.groovy',[mode,checkdir/(mode+'_reconstruction.json')]),
                ('fitting',PACK/'fitting/FittingRegression.groovy',[mode,checkdir/(mode+'_fitting.json')]),
                ('pipeline',PACK/'pipeline/PipelineCorrectionChecks.groovy',[PACK/'pipeline',mode,checkdir/(mode+'_pipeline.json')])]:
                self.groovy(mode+'_'+label,script,args,checkdir/(mode+'_'+label+'.log'),corrected,timeout_seconds=300)
        for mode in ['native','corrected']:
            reconstruction=read(checkdir/(mode+'_reconstruction.json'))
            require(len(reconstruction['checks'])==13 and all(x['controls_pass'] and x['status']==('PASS' if mode=='corrected' else 'FAIL') for x in reconstruction['checks']), 'Reconstruction regression failed')
            require(read(checkdir/(mode+'_fitting.json'))['all_expected'], 'Fitting regression failed')
            require(read(checkdir/(mode+'_pipeline.json'))['all_expected_results'], 'Pipeline regression failed')
        a,b=[read(checkdir/(m+'_fitting.json')) for m in ['native','corrected']]
        require(a['unchanged_observations']==b['unchanged_observations'], 'Unclassified fitting observations changed')
        a,b=[read(checkdir/(m+'_pipeline.json')) for m in ['native','corrected']]
        aa={x['id']:x for x in a['checks']};bb={x['id']:x for x in b['checks']}
        for k in ['PROJECTION_SINGLE_TRACK_GEOMETRY','PIPE_HIT_CALIBRATION_CONTROL','WAVEFORM_SHORT_SENTINEL']:
            require(aa[k]['observed']==bb[k]['observed'],'Native control changed: '+k)
        io = checkdir/'io';io.mkdir()
        req=io/'Request.json';save(req,{'runtime':str(self.rt['root']),'output_dir':str(io)})
        self.groovy('io_contracts',PACK/'native/NativeTask.groovy',['io-check',req],checkdir/'IO.log')
        require(read(io/'IO_Checks.json')['all_passed'],'I/O self-test failed')
        for n,fail in [(4,False),(5,True)]:
            directory=checkdir/('prefix_'+str(n));directory.mkdir()
            q={'input':str(io/'Prefix_fixture.hipo'),'output_dir':str(directory),'events':n,'run':22522}
            req=directory/'Request.json';save(req,q)
            self.groovy('prefix_fixture_'+str(n),PACK/'native/NativeTask.groovy',['audit',req],directory/'Audit.log',expect_failure=fail)
            report=read(directory/'Source_Identity.json')
            require(report['scanned_events']==n and report['byte_identical_extra_copies']==(1 if fail else 0),'Prefix duplicate contract failed')
        self.groovy('combined_edge_controls',PACK/'reconstruction/ReviewEdgeChecks.groovy',
            [checkdir/'Combined_Edge_Checks.json'],checkdir/'Combined_Edge.log',True,timeout_seconds=300)
        require(read(checkdir/'Combined_Edge_Checks.json')['all_pass'],'Combined edge control failed')
        self.groovy('comparison_contracts',PACK/'comparison/ComparisonFixtureQA.groovy',
            [PACK/'comparison/CompareRecooks.groovy',self.rt['root']/'etc/bankdefs/hipo4',checkdir/'comparison_fixture'],
            checkdir/'Comparison_Fixture.log',timeout_seconds=300)
        require(read(checkdir/'comparison_fixture/QA.json')['all_pass'],'Comparison fixture failed')
        self.groovy('driver_failure_contracts',PACK/'reconstruction/DriverContractChecks.groovy',
            [PACK/'native/NativeTask.groovy',self.rt['root'],checkdir/'driver_fixture'],
            checkdir/'Driver_Fixture.log',timeout_seconds=300)
        require(read(checkdir/'driver_fixture/Driver_Contract_Results.json')['all_passed'],'Driver fixture failed')
        self.execute('calibration_helper_contracts',[sys.executable,'-B',str(PACK/'calibration/TestSnapshotHelper.py'),'--out',str(checkdir/'Calibration_Helper.json')],
            checkdir/'Calibration_Helper.log',timeout_seconds=300)
        # Source provenance and every native class origin are verified at recook startup as well.
        save(checkdir/'Regression_Summary.json',{'all_passed':True,'native_defects_reproduced':27,
            'corrected_contracts_passed':27,'unchanged_observations':2,'input_prefix_fixture_tests':2,
            'scope':'Controlled fixtures. These numbers are not detector-event incidences or recovered-track counts.'})

    def audit_source(self):
        out=self.path/'input_audit';out.mkdir()
        q={'input':self.q['input'],'output_dir':str(out),'events':self.q['events'],'run':22522}
        if Path(self.q['input']).name==INPUT and self.q['events']==400000:
            q['expected_prefix_sha256']=PREFIX
        req=out/'Request.json';save(req,q)
        self.groovy('fresh_unique_prefix',PACK/'native/NativeTask.groovy',['audit',req],out/'Audit.log')
        a=read(out/'Source_Identity.json')
        require(a['status']=='UNIQUE_PREFIX_VERIFIED' and a['byte_identical_extra_copies']==0,'Prefix is not verified unique')
        return a

    def calibration(self):
        out=self.path/'calibration'
        command=[sys.executable,str(PACK/'calibration/PrepareSnapshot.py'),'--out',str(out)]
        if self.q.get('ccdb'):
            command += ['--ccdb',self.q['ccdb']]
        if self.q.get('ccdb_exporter'):
            command += ['--exporter',self.q['ccdb_exporter']]
        self.execute('fresh_private_calibration_snapshot',command,self.path/'Calibration.log')
        snapshot=read(out/'Snapshot.json')
        require(snapshot['status']=='SNAPSHOT_VERIFIED','Calibration snapshot not verified')
        require(digest(snapshot['database'])==snapshot['database_sha256'],'Snapshot receipt/database hash mismatch')
        return snapshot

    def recook(self, mode, snapshot, events=None, source_identity=None):
        events = self.q['events'] if events is None else events
        source_identity = source_identity or self.path/'input_audit/Source_Identity.json'
        corrected_mode = mode.startswith('corrected')
        require(digest(snapshot['database'])==snapshot['database_sha256'],'Private snapshot changed before '+mode)
        for path, info in self.data_inventory.items():
            require(digest(path)==info['sha256'],'Runtime model/map/schema changed before '+mode+': '+path)
        out=self.path/mode;out.mkdir()
        env=self.env.copy();env['CCDB_CONNECTION']='sqlite:///'+str(Path(snapshot['database']).resolve())
        q={'input':self.q['input'],'events':events,'run':22522,'mode':mode,
            'output_dir':str(out),'output_hipo':str(out/('Test6_'+mode+'_'+str(events)+'.hipo')),
            'source_identity':str(source_identity),'runtime':str(self.rt['root']),
            'database':snapshot['database'],'variation':snapshot['variation'],
            'production_timestamp':snapshot['production_timestamp'],'ahdc_timestamp':snapshot['ahdc_active_timestamp'],
            'expected_t0_table':snapshot['expected_t0_table'],'expected_t2d_table':snapshot['expected_t2d_table'],
            'origin_spec':str(self.path/('Corrected_Class_Spec.json' if corrected_mode else 'Native_Class_Spec.json'))}
        if mode=='corrected':q['reference_tables']=str(self.path/'native/Loaded_Tables')
        req=out/'Request.json';save(req,q)
        self.groovy(mode+'_recook',PACK/'native/NativeTask.groovy',['cook',req],out/'Reconstruction.log',corrected_mode,env)
        report=read(out/'Recook.json')
        require(report['status']=='VERIFIED_RECOOK' and report['events']==events,'Recook incomplete')
        return report

    def smoke(self, snapshot):
        # Catch actual engine/model/geometry failures before spending time on both full recooks.
        n=min(1000,self.q['events'])
        out=self.path/'smoke_input';out.mkdir()
        request=out/'Request.json'
        save(request,{'input':self.q['input'],'events':n,'run':22522,'output_dir':str(out)})
        self.groovy('live_smoke_prefix',PACK/'native/NativeTask.groovy',['audit',request],out/'Audit.log')
        self.recook('corrected_smoke',snapshot,n,out/'Source_Identity.json')

    def compare(self, native, corrected):
        out=self.path/'comparison'
        self.groovy('paired_output_comparison',PACK/'comparison/CompareRecooks.groovy',
            [native['output'],corrected['output'],self.q['events'],out],self.path/'Comparison.log')
        require((out/'COMPLETE').is_file(),'Paired comparison did not finish')

    def finish(self):
        # Installed runtime and private constants must remain unchanged.
        for name,info in self.runtime_inventory.items():
            require(digest(name)==info['sha256'],'Installed runtime changed during run: '+name)
        for path,info in self.data_inventory.items():
            require(digest(path)==info['sha256'],'Runtime model/map/schema changed: '+path)
        verify_pack()
        results=self.path.parent/(self.path.name.removesuffix('_work')+'_Results.zip')
        require(not results.exists(),'Results archive already exists')
        save(self.path/'Verified_Results.json',{'status':'PAIRED_OUTPUTS_VERIFIED',
            'events_per_arm':self.q['events'],'prefix_unique':True,'native_and_corrected_readback':True,
            'comparison':str(self.path/'comparison/comparison.json'),'all_local_and_farm_gates_passed':True,
            'verified_utc':utc(),'pack':NAME,'no_duplicates_removed':True,'nonfinite_values_retained':True})
        readme=(PACK/'RESULTS_README.txt').read_text()
        (self.path/'RESULTS_README.txt').write_text(readme)
        included=[]
        for p in sorted(self.path.rglob('*')):
            if not p.is_file():continue
            rel=p.relative_to(self.path)
            if p.suffix=='.hipo' or '.hipo.' in p.name or 'classes' in rel.parts or p.name.endswith('.sqlite') or p.name.endswith('.tsv.gz') and p.name.startswith('Event_Index'):
                continue
            if p.name.endswith('.log'):
                # Full engine logs stay on farm. Retain recent context for uploads.
                if p.stat().st_size>2*1024*1024:
                    continue
            if p.stat().st_size>30*1024*1024:
                continue
            if p.name.endswith('.lock') or p.suffix=='.tmp' or p.name=='Status.json':continue
            included.append(p)
        # Always include a short tail of potentially large engine logs.
        for label in ['native','corrected']:
            log=self.path/label/'Reconstruction.log'
            if log.is_file():
                import collections
                with log.open(errors='replace') as f:tail=''.join(collections.deque(f,maxlen=400))
                tailfile=self.path/label/'Reconstruction_Log_Tail.txt';tailfile.write_text(tail);included.append(tailfile)
        manifest={str(p.relative_to(self.path)):{'bytes':p.stat().st_size,'sha256':digest(p)} for p in included}
        save(self.path/'UPLOAD_MANIFEST.json',manifest);included.append(self.path/'UPLOAD_MANIFEST.json')
        partial=results.with_name(results.name+'.partial')
        with zipfile.ZipFile(partial,'w',zipfile.ZIP_DEFLATED,compresslevel=6,allowZip64=True) as z:
            for p in sorted(set(included)):
                z.write(p,str(p.relative_to(self.path)))
        with zipfile.ZipFile(partial) as z:require(z.testzip() is None,'Results ZIP verification failed')
        os.replace(partial,results)
        self.update('complete',status='COMPLETE',results_zip=str(results),results_sha256=digest(results))
        say('COMPLETE VERIFIED_PAIRED_RECOOKS | '+str(results))

    def run(self):
        self.preflight();self.checks()
        if self.q.get('checks_only'):
            self.update('checks_complete',status='CHECKS_COMPLETE')
            say('CHECKS COMPLETE: 27 controlled corrections; no detector recook performed')
            return
        self.audit_source()
        snapshot=self.calibration()
        frozen_hash=digest(snapshot['database'])
        self.smoke(snapshot)
        native=self.recook('native',snapshot)
        corrected=self.recook('corrected',snapshot)
        require(digest(snapshot['database'])==frozen_hash,'Private CCDB changed between runs')
        self.compare(native,corrected)
        self.finish()


def worker(request):
    config=read(request);work=Work(config)
    with (work.path/'worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            work.run()
        except BaseException as exc:
            work.update(work.state.get('phase','unknown'),status='FAILED',error=str(exc),failed_utc=utc())
            save(work.path/'Failure.json',{'error':str(exc),'traceback':traceback.format_exc(),
                'phase':work.state.get('phase'),'complete':False,
                'action':'Keep logs and partial evidence. No partial HIPO is a verified correction output.'})
            say('FAILED | '+str(exc));traceback.print_exc();return 1
    return 0


def status(path):
    path=Path(path).resolve();f=path/'Status.json'
    if not f.exists():
        print('No status file at '+str(f));print('--status reads only; no work was started.');return
    s=read(f)
    for k in ['status','phase','host','pid','updated_utc','active_log','error','results_zip']:
        if k in s:print(k+': '+str(s[k]))
    if s.get('status') in ['COMPLETE','CHECKS_COMPLETE','FAILED']:
        print('Worker: finished ('+s['status']+')')
    elif s.get('host')==socket.getfqdn() and s.get('pid'):
        now=process_start(s['pid'])
        active='yes' if now is not None and now==s.get('pid_start_ticks') else 'no or unavailable'
        print('Original worker process still exists: '+active)
    else:print('Worker activity: check on '+str(s.get('host','recorded host')))
    for name in ['native','corrected']:
        p=path/name/'Progress.json'
        if p.is_file():
            r=read(p);print(name+': '+str(r['events'])+' / '+str(r['requested'])+' events; last reconstruction update '+r['updated_utc'])
    print('--status reads state only; it never starts or resumes work.')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    action=p.add_mutually_exclusive_group(required=True)
    action.add_argument('--start',action='store_true',help='Start detached paired farm test in a new work directory')
    action.add_argument('--status',action='store_true',help='Read status only')
    action.add_argument('--checks',action='store_true',help='Compile and run controlled tests in the foreground, without detector recooks')
    action.add_argument('--_worker',help=argparse.SUPPRESS)
    p.add_argument('--work',type=Path)
    p.add_argument('--input',type=Path,default=Path(INPUT))
    p.add_argument('--events',type=int,default=400000)
    p.add_argument('--runtime');p.add_argument('--java');p.add_argument('--groovy-lib')
    p.add_argument('--ccdb');p.add_argument('--ccdb-exporter')
    a=p.parse_args()
    require(sys.version_info >= (3,9),'Python3.9 or newer is required; set TEST6_PYTHON to an existing compatible interpreter.')
    if a._worker:return worker(a._worker)
    work=(a.work or Path(NAME+'_work')).resolve()
    if a.status:status(work);return 0
    require(0<a.events<=2147483647,'Event count outside native signed-int reader limit')
    if not a.checks:require(a.input.resolve().is_file(),'Input file not found: '+str(a.input.resolve()))
    require(not work.exists(),'Work directory already exists: '+str(work)+'; use --status. A separate --work path is required for a new run.')
    verify_pack()
    work.mkdir(parents=False)
    q={'input':str(a.input.resolve()),'events':a.events,'work':str(work),'run_directory':str(Path.cwd()),
        'checks_only':a.checks,'runtime':a.runtime,'java':a.java,'groovy_lib':a.groovy_lib,
        'ccdb':a.ccdb,'ccdb_exporter':a.ccdb_exporter,'created_utc':utc()}
    request=work/'Launch.json';save(request,q)
    save(work/'Status.json',{'status':'STARTING','phase':'launch','host':socket.getfqdn(),
        'work_directory':str(work),'updated_utc':utc()})
    if a.checks:return worker(request)
    with (work/'worker.log').open('w') as log:
        process=subprocess.Popen([sys.executable,'-B',str(PACK/'run.py'),'--_worker',str(request)],
            stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,cwd=str(Path.cwd()),start_new_session=True)
    print('Started detached Test6 worker PID '+str(process.pid))
    print('Log: '+str(work/'worker.log'))
    print('Input: first '+str(a.events)+' events of '+str(a.input.resolve()))
    print('No duplicate removal; original input and installed runtime remain unchanged.')
    return 0


if __name__=='__main__':
    try:sys.exit(main() or 0)
    except Exception as exc:print('ERROR: '+str(exc),file=sys.stderr);sys.exit(1)
