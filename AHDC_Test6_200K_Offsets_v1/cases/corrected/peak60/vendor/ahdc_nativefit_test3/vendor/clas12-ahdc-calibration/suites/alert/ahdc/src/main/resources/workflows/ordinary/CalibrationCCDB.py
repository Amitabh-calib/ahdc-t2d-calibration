#!/usr/bin/env python3
"""Private study-configured AHDC t0/T2D assignments using official `ccdb`.

Only standard-library I/O and official ccdb dump/add commands are used. CCDB's
internal SQLite tables are never accessed or modified by this script.
"""
import argparse
import csv
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

CCDB = Path('/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/almalinux9-gcc11/local/ccdb/1.99.7/bin/ccdb')
CLI_HASH = '321bbd29fe15e4cdf8fce097218b5be923309b5231bde76c8414a53649393e74'
TABLE = '/calibration/alert/ahdc/time_to_distance_wire'
sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
_support_spec=importlib.util.spec_from_file_location('diagnostic_support', HERE/'DiagnosticSupport.py')
_support=importlib.util.module_from_spec(_support_spec); _support_spec.loader.exec_module(_support)
_study_spec = importlib.util.spec_from_file_location('calibration_study_config', HERE / 'StudyConfig.py')
_study_module = importlib.util.module_from_spec(_study_spec)
_study_spec.loader.exec_module(_study_module)
_t0_spec = importlib.util.spec_from_file_location('calibration_t0_support', HERE / 'T0Support.py')
_t0 = importlib.util.module_from_spec(_t0_spec)
_t0_spec.loader.exec_module(_t0)
STUDY = _study_module.load_study(HERE / 'Study.json')
STUDY_SHA256 = _study_module.study_digest(STUDY)
VAR = STUDY['ccdb_variation']
RUN = STUDY['run']
CALIBRATION_TIMEZONE = STUDY['calibration_timezone']
PRODUCTION_TIME_LITERAL = STUDY['production_time_literal']
PRODUCTION_TIME = datetime.strptime(PRODUCTION_TIME_LITERAL, '%m/%d/%Y-%H:%M:%S').strftime('%Y-%m-%d_%H-%M-%S')
COLS = ('sector','layer','component','p1_int','p1_slope','p2_int','p2_slope',
        'p3_int','p3_slope','t1_x0','t1_width','t2_x0','t2_width',
        'z0','z1','z2','extra1','extra2','chi2ndf')
FREE = ('p2_int','p2_slope','p3_int','p3_slope','t2_x0')
OTHER_AHDC_TABLES = ('/calibration/alert/ahdc/time_offsets',
                     '/calibration/alert/ahdc/raw_hit_cuts',
                     '/calibration/alert/ahdc/gains',
                     '/calibration/alert/ahdc/time_over_threshold')


def need(ok, what):
    if not ok: raise RuntimeError(what)


def study_context():
    return {'study_sha256':STUDY_SHA256,'run':RUN,'variation':VAR,
            'production_time_literal':PRODUCTION_TIME_LITERAL,
            'calibration_timezone':CALIBRATION_TIMEZONE,
            **_t0.context(_t0.load_bundle(HERE, RUN))}


def sha256(path):
    h=hashlib.sha256()
    with open(path,'rb') as stream:
        for block in iter(lambda:stream.read(4*1024*1024),b''): h.update(block)
    return h.hexdigest()


def write_json(path, value):
    path = Path(path)
    need(not path.exists(), 'Do not overwrite receipt: '+str(path))
    path.write_text(json.dumps(value,indent=2,allow_nan=False)+'\n')


def ccdb_run(db, arguments, logfile, *, can_fail=False):
    need(CCDB.is_file() and os.access(CCDB,os.X_OK), 'Official ccdb executable unavailable: '+str(CCDB))
    need(sha256(CCDB)==CLI_HASH, 'Official ccdb executable changed; inspect before running')
    db=Path(db).resolve()
    need(db.is_file(),'Private database missing: '+str(db))
    env=os.environ.copy()
    env.update(CCDB_CONNECTION='sqlite:///'+str(db),
               CCDB_USER='amitabh', TZ=CALIBRATION_TIMEZONE)
    for key in ('CCDB_DATABASE','CCDB_RUN','CCDB_VARIATION','CCDB_TIME','CCDB_TIMESTAMP'):
        env.pop(key,None)
    cmd=[str(CCDB),'--no-color','-c','sqlite:///'+str(db),*map(str,arguments)]
    result=subprocess.run(cmd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT,text=True,errors='replace',check=False,pass_fds=_support.inherited_fds())
    Path(logfile).write_text('COMMAND (local SQLite only): '+ ' '.join(cmd)+'\n\n'+result.stdout)
    if not can_fail: need(result.returncode==0,'Official ccdb command failed; see '+str(logfile))
    return result.stdout, result.returncode


def number(x):
    try: d=Decimal(x)
    except InvalidOperation: raise RuntimeError('Non-numeric CCDB value: '+repr(x))
    need(d.is_finite(), 'Nonfinite CCDB value: '+repr(x))
    return d


def layer_key(row):
    return tuple(int(row[k]) for k in COLS[:3])


def validate(rows):
    need(len(rows)==576, 'Expected 576 AHDC T2D rows, got '+str(len(rows)))
    keys=[]
    for row in rows:
        need(set(row)==set(COLS),'Unexpected table columns in CCDB row')
        for c in COLS: number(row[c])
        for c in COLS[:3]: need(number(row[c])==int(number(row[c])), 'Invalid detector index '+c)
        keys.append(layer_key(row))
    need(len(set(keys))==576,'Duplicate AHDC T2D detector rows')
    group_counts={}
    for row in rows: group_counts[int(row['layer'])]=group_counts.get(int(row['layer']),0)+1
    need(group_counts=={11:47,21:56,22:56,31:72,32:72,41:87,42:87,51:99},
         'AHDC T2D wire geometry differs from the verified 576-wire table: '+str(group_counts))
    need(all(int(r['sector'])==1 for r in rows),'Unexpected AHDC T2D sector')
    expected={(1,layer,wire) for layer,count in _t0.RUN22522_COUNTS.items()
              for wire in range(1,count+1)}
    if RUN==22522:
        need(set(keys)==expected, 'Run 22522 T2D components differ from verified physical wire keys')
    return sorted(rows,key=layer_key)


def dump(db, moment, outdir, label):
    # JLab documents `ccdb dump -nc <path>:<run>:<variation>:<timestamp>`.
    request='{}:{}:{}:{}'.format(TABLE,RUN,VAR,moment)
    output,_=ccdb_run(db,['dump','-nc',request],Path(outdir)/(label+'.log'))
    rows=[]
    for line in output.splitlines():
        line=line.strip()
        if not line or line.startswith('#'): continue
        fields=line.split()
        need(len(fields)==len(COLS),'Official ccdb dump was not a 19-column table; inspect '+label+'.log: '+line[:180])
        rows.append(dict(zip(COLS,fields)))
    return validate(rows)


def close(expected,observed):
    a,b=number(expected),number(observed)
    # CCDB may format numeric text on export; compare numeric payload, not printing.
    return abs(a-b)<=Decimal('1e-11')*(Decimal(1)+max(abs(a),abs(b)))


def compare(expected,actual,label):
    a={layer_key(r):r for r in validate(expected)}
    b={layer_key(r):r for r in validate(actual)}
    need(a.keys()==b.keys(),label+' geometry changed')
    for k in a:
        for c in COLS:
            need(close(a[k][c],b[k][c]), f'{label} difference at {k}, {c}: {a[k][c]} vs {b[k][c]}')


def native_other_table(db,table,moment,outdir,label):
    """Use the official CCDB reader; compare rows independent of text formatting."""
    name=table.rsplit('/',1)[-1]
    query=f'{table}:{RUN}:{VAR}:{moment}'
    output,_=ccdb_run(db,['dump','-nc',query],Path(outdir)/(label+'_'+name+'.log'))
    values={}
    for line in output.splitlines():
        tokens=line.split()
        if not tokens or tokens[0].startswith('#'):
            continue
        need(len(tokens)>=4, 'Short native AHDC constants row: '+table)
        nums=tuple(number(x) for x in tokens)
        need(all(x==x.to_integral_value() for x in nums[:3]), 'Noninteger native AHDC index: '+table)
        indices=tuple(int(x) for x in nums[:3])
        need(indices not in values, 'Duplicate native AHDC constants key: '+table)
        values[indices]=nums
    need(len(values)>0, 'Empty native AHDC table: '+table)
    return values


def same_native_payload(expected, actual):
    return expected.keys()==actual.keys() and all(
        len(expected[key])==len(actual[key]) and all(close(a,b) for a,b in zip(expected[key],actual[key]))
        for key in expected)


def compare_native_payload(expected, actual, label):
    need(same_native_payload(expected,actual), label+' keyed numeric payload differs')


def dump_t0(db, moment, outdir, label, t2d_keys):
    query=f'{_t0.TABLE}:{RUN}:{VAR}:{moment}'
    output,_=ccdb_run(db,['dump','-nc',query],Path(outdir)/(label+'.log'))
    return _t0.parse_text(output,expected_keys=t2d_keys,run=RUN)


def write_native_import(path, table, values):
    """Save an unchanged production payload for official private CCDB add."""
    path=Path(path)
    need(not path.exists(),'Refusing to overwrite '+str(path))
    need(values,'Cannot preserve an empty production table: '+table)
    with path.open('w') as stream:
        stream.write('# Exact production numeric payload: '+table+'\n')
        for key in sorted(values):
            stream.write(' '.join(str(x) for x in values[key])+'\n')


def preserve_other_production_payloads(db, production, moment, outdir):
    """Freeze unrelated AHDC payloads using official private assignments only.

    A fresh live clone may contain newer assignments than the production
    cutoff. Advancing AHDC time to see our t0/T2D must not select those values.
    Copy only differing payloads; never mutate assignments or the central DB.
    """
    preserved=[]
    for path,expected in production.items():
        candidate=native_other_table(db,path,moment,outdir,'BeforeFreeze')
        if not same_native_payload(expected,candidate):
            name=path.rsplit('/',1)[-1]
            imported=Path(outdir)/('Preserve_Production_'+name+'.txt')
            write_native_import(imported,path,expected)
            print('Preserving production payload by official private assignment:',path,flush=True)
            ccdb_run(db,['add',path,'-v',VAR,'-r',f'{RUN}-{RUN}',str(imported)],
                     Path(outdir)/('CCDB_Preserve_Production_'+name+'.log'))
            preserved.append({'table':path,'rows':len(expected),'import_file':str(imported),
                              'import_sha256':sha256(imported),
                              'reason':'Fresh clone has a different payload at the candidate cutoff'})
    return preserved


def other_tables_at_production(db,moment,outdir):
    """Verify unrelated AHDC constants; time_offsets has its separate authorized check."""
    for path in OTHER_AHDC_TABLES:
        if path==_t0.TABLE: continue
        production=native_other_table(db,path,PRODUCTION_TIME,outdir,'OtherProduction')
        candidate=native_other_table(db,path,moment,outdir,'OtherCandidate')
        compare_native_payload(production,candidate,'Unrequested AHDC calibration change: '+path)
    print('OTHER AHDC TABLES PASS: non-t0/non-T2D payloads match production',flush=True)


def table_to_tsv(path,rows):
    path=Path(path)
    need(not path.exists(),'Refusing to overwrite: '+str(path))
    with path.open('w',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=COLS,delimiter='\t',lineterminator='\n')
        writer.writeheader()
        writer.writerows(validate(rows))


def read_tsv(path):
    with Path(path).open(newline='') as stream:
        reader=csv.DictReader(stream,delimiter='\t')
        need(tuple(reader.fieldnames)==COLS,'Incorrect plan TSV columns')
        return validate(list(reader))


def write_ccdb_import(path, rows, label):
    path=Path(path)
    need(not path.exists(),'Refusing overwrite: '+str(path))
    with path.open('w') as stream:
        stream.write('# '+' '.join(COLS)+'\n')
        for row in validate(rows):
            stream.write(' '.join(row[c] for c in COLS)+'\n')


def apply(request,initial=False):
    q=json.loads(Path(request).read_text())
    need(all(q.get(key)==value for key,value in study_context().items()),
         'Calibration request differs from immutable Study.json run/context')
    source=Path(q['source_db']).resolve()
    output=Path(q['output_db']).resolve()
    tab=Path(q['output_table' if initial else 'plan_table']).resolve()
    outdir=Path(q['output_dir']).resolve()
    need(source.is_file() and outdir.is_dir(),'Missing source DB or output directory')
    need(not output.exists(),'Refusing to overwrite private candidate SQLite '+str(output))
    source_hash=sha256(source)
    bundle=_t0.load_bundle(HERE,RUN)
    # Each iteration reads only its own prior SQLite, not another branch or any
    # previously fitted database. First iteration reads the new live clone.
    source_cutoff=PRODUCTION_TIME if initial else q['source_cutoff']
    if not initial:
        # Convert verified run-local native-engine date format for official CLI.
        source_cutoff=datetime.strptime(source_cutoff,'%m/%d/%Y-%H:%M:%S').strftime('%Y-%m-%d_%H-%M-%S')
    baseline=dump(source,source_cutoff,outdir,'Source_Readback')
    t2d_keys={layer_key(row) for row in baseline}
    production_t0=dump_t0(source,PRODUCTION_TIME,outdir,'Production_TimeOffsets',t2d_keys)
    if initial:
        # User-authorized fallback is the CURRENT lookup in the new, unmodified
        # clone, not the historical production t0 and not a later branch table.
        policy_spec=importlib.util.spec_from_file_location('test6_fallback_policy',HERE/'RuntimePolicy.py')
        runtime_policy=importlib.util.module_from_spec(policy_spec); policy_spec.loader.exec_module(runtime_policy)
        fallback_time=datetime.strptime(runtime_policy.frozen_fallback_cutoff(HERE),'%m/%d/%Y-%H:%M:%S').replace(tzinfo=ZoneInfo(CALIBRATION_TIMEZONE))
        fallback_moment=fallback_time.strftime('%Y-%m-%d_%H-%M-%S')
        fallback_rows=dump_t0(source,fallback_moment,outdir,'FreshClone_Current_TimeOffsets',t2d_keys)
        fallback_path=outdir/'Frozen_Fallback_TimeOffsets.tsv'
        _t0.write_tsv(fallback_path,fallback_rows)
        fallback_info={
            'frozen_t0_fallback_table':str(fallback_path),
            'frozen_t0_fallback_sha256':sha256(fallback_path),
            'frozen_t0_fallback_cutoff':fallback_time.strftime('%m/%d/%Y-%H:%M:%S'),
            'frozen_t0_fallback_source_db_sha256':source_hash,
        }
        write_json(outdir/'Frozen_Fallback_Context.json',{
            **study_context(),**fallback_info,'source_db':str(source),
            'lookup':'current run/variation lookup in fresh unmodified SQLite clone',
            'lookup_precedes_private_assignments':True})
    else:
        fallback_names=('frozen_t0_fallback_table','frozen_t0_fallback_sha256',
                        'frozen_t0_fallback_cutoff','frozen_t0_fallback_source_db_sha256')
        need(all(q.get(name) for name in fallback_names),'Missing frozen initial t0 fallback identity')
        fallback_info={name:q[name] for name in fallback_names}
        fallback_path=Path(fallback_info['frozen_t0_fallback_table']).resolve()
        need(fallback_path.is_file() and not fallback_path.is_symlink()
             and sha256(fallback_path)==fallback_info['frozen_t0_fallback_sha256'],
             'Frozen initial fresh-clone t0 table changed or is missing')
        need(len(str(fallback_info['frozen_t0_fallback_source_db_sha256']))==64,
             'Invalid frozen fresh-clone database identity')
        datetime.strptime(fallback_info['frozen_t0_fallback_cutoff'],'%m/%d/%Y-%H:%M:%S')
        fallback_rows=_t0.read_tsv(fallback_path,expected_keys=t2d_keys,run=RUN)
    expected_t0,t0_audit=_t0.merge_t0(production_t0,bundle['rows'],fallback_rows,
                                    bundle['config'],t2d_keys)
    if not initial:
        inherited_t0=dump_t0(source,source_cutoff,outdir,'Inherited_TimeOffsets',t2d_keys)
        _t0.compare(expected_t0,inherited_t0,'Inherited initial uploaded/frozen t0')
    expected_t0_path=outdir/'Expected_TimeOffsets.tsv'
    _t0.write_tsv(expected_t0_path,expected_t0)
    write_json(outdir/'T0_Application_Provenance.json',{
        **study_context(),**fallback_info,**t0_audit,
        'input_file':bundle['input_path'],
        'only_time_offsets_column_allowed_to_change':'t0',
        'reference_for_non_t0_columns':'production cutoff',
        'new_t0_assignment_this_stage':initial})
    production_other={path:native_other_table(source,path,PRODUCTION_TIME,outdir,'OriginalProduction')
                      for path in OTHER_AHDC_TABLES if path!=_t0.TABLE}
    if initial:
        expected=[]
        for old in baseline:
            r=dict(old)
            r['t2_width']='10.0'
            expected.append(r)
        table_to_tsv(tab,expected)
        for before,after in zip(validate(baseline),validate(expected)):
            for c in COLS:
                if c!='t2_width': need(before[c]==after[c], 'Unexpected initial calibration change: '+c)
    else:
        previous=read_tsv(q['source_table'])
        compare(previous,baseline,'Current-branch source calibration')
        expected=read_tsv(tab)
        before={layer_key(r):r for r in baseline}
        for r in expected:
            k=layer_key(r)
            for c in COLS:
                if c not in FREE: need(close(r[c],before[k][c]),'Unapproved calibration change: '+c)
            need(number(r['t2_width'])==10,'t2_width changed from 10 ns')
    need(all(number(row['t2_width'])==10 for row in expected),'T2D width not 10 ns in complete candidate')
    # Only official ccdb CLI writes calibration data. Copy source to private
    # output; original fresh/previous databases remain unchanged.
    shutil.copy2(source,output)
    output.chmod(0o600)
    importfile=outdir/'CCDB_Import.txt'
    write_ccdb_import(importfile,expected,'INITIAL_10NS' if initial else 'ITERATION_NATIVE_VALID')
    if initial:
        # Exact official-CCDB user-creation step from successful Run 021489 V4.
        # Create the author ONLY in this new private SQLite, never in live CCDB.
        message,_=ccdb_run(output,['user','--create','amitabh'],
                           outdir/'CCDB_User_Create.log')
        need('amitabh was created.' in message,
             'Official private CCDB user creation was not confirmed; see CCDB_User_Create.log')
        t0_import=outdir/'CCDB_T0_Import.txt'
        _t0.write_import(t0_import,expected_t0)
        ccdb_run(output,['add',_t0.TABLE,'-v',VAR,'-r',f'{RUN}-{RUN}',str(t0_import)],
                 outdir/'CCDB_Add_TimeOffsets.log')
    # Later iterations copy the preceding verified candidate, which already has
    # this private author. No repeated user creation or central DB writes.
    ccdb_run(output,['add',TABLE,'-v',VAR,'-r',f'{RUN}-{RUN}',str(importfile)],
             outdir/'CCDB_Add.log')
    # The preceding study implementation used the local time
    # AFTER a successful `ccdb add` plus a positive margin for CCDB readback.
    # The official CLI may print an assignment ID/date, but do not depend on
    # parsing human-readable terminal output as an API. The full 576-row native
    # readback below is the acceptance check for this chosen cutoff.
    active=_support.safe_future_cutoff(CALIBRATION_TIMEZONE)
    timestamp=active.strftime('%Y-%m-%d_%H-%M-%S')
    preserved=preserve_other_production_payloads(output,production_other,timestamp,outdir)
    if preserved:
        active=_support.safe_future_cutoff(CALIBRATION_TIMEZONE)
        timestamp=active.strftime('%Y-%m-%d_%H-%M-%S')
    readback=dump(output,timestamp,outdir,'Candidate_Readback')
    compare(expected,readback,'Official private assignment readback')
    actual_t0=dump_t0(output,timestamp,outdir,'Actual_TimeOffsets',t2d_keys)
    _t0.compare(expected_t0,actual_t0,'Actual candidate time-offset readback')
    actual_t0_path=outdir/'Actual_TimeOffsets.tsv'
    _t0.write_tsv(actual_t0_path,actual_t0)
    other_tables_at_production(output,timestamp,outdir)
    historical=dump(output,PRODUCTION_TIME,outdir,'Historical_Readback')
    compare(baseline if initial else dump(source,PRODUCTION_TIME,outdir,'Historical_Source'),historical,
            'Unchanged production-time payload')
    historical_t0=dump_t0(output,PRODUCTION_TIME,outdir,'Historical_TimeOffsets',t2d_keys)
    _t0.compare(production_t0,historical_t0,'Unchanged historical production t0')
    for path,expected_other in production_other.items():
        historical_other=native_other_table(output,path,PRODUCTION_TIME,outdir,'HistoricalOther')
        compare_native_payload(expected_other,historical_other,'Unchanged historical '+path)
    need(source_hash==sha256(source),'Fresh/prior source SQLite changed during private ccdb add')
    values={
        'status':'SQLITE_APPLY_PASS',**study_context(),
        'rows':len(readback),'t2_width_10ns':True,
        'source_sha256':source_hash,'candidate_sha256':sha256(output),'table_sha256':sha256(tab),
        'active_cutoff':active.strftime('%m/%d/%Y-%H:%M:%S'),
        'assignment_time':'determined by official ccdb add; active time verified by native readback',
        'private_database':str(output),'official_cli':str(CCDB),
        'central_database_write':False,'sqlite_internal_table_edits':False,
        # The legacy global assertion is no longer true: initial10 also applies t0.
        'only_t2_width_modified':False,
        't2d_table_only_t2_width_modified':initial,
        't2d_only_modified':not initial,
        'authorized_payload_changes':({TABLE:['t2_width'],_t0.TABLE:['t0']} if initial
                                      else {TABLE:list(FREE)}),
        't0_payload_verified':True,'t0_assignment_this_stage':initial,
        'actual_t0_table':str(actual_t0_path),'actual_t0_sha256':sha256(actual_t0_path),
        'expected_t0_table':str(expected_t0_path),'expected_t0_sha256':sha256(expected_t0_path),
        't0_supplied_rows':t0_audit['supplied_rows'],'t0_missing_rows':t0_audit['missing_rows'],
        't0_missing_keys':t0_audit['missing_keys'],'t0_missing_policy':t0_audit['missing_policy'],
        't0_changed_rows_vs_production':t0_audit['changed_t0_rows_vs_production'],
        't0_non_t0_columns_preserved':True,
        't0_provenance':str(outdir/'T0_Application_Provenance.json'),
        't0_provenance_sha256':sha256(outdir/'T0_Application_Provenance.json'),
        'production_payload_preservation_assignments':preserved,
        'non_t0_non_t2d_payloads_unchanged':True,
        'historical_production_payloads_unchanged':True,
        **fallback_info,
    }
    write_json(outdir/('INITIAL10_COMPLETE.json' if initial else 'CALIBRATION_COMPLETE.json'),values)
    print('PASS: private official CCDB assignments and complete keyed t0/T2D readbacks',output,flush=True)


def check():
    need(CCDB.is_file() and os.access(CCDB,os.X_OK),'Official JLab ccdb CLI not found')
    need(sha256(CCDB)==CLI_HASH,'Pinned official ccdb executable hash differs')
    need(len(COLS)==19,'Expected 19 CCDB columns')
    bundle=_t0.load_bundle(HERE,RUN)
    print('CHECK PASS: official pinned ccdb CLI and frozen uploaded t0; no database read or write',
          'supplied rows='+str(len(bundle['rows'])),flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['check','initial10','apply'])
    parser.add_argument('request',nargs='?')
    args=parser.parse_args()
    try:
        if args.action=='check': check()
        else:
            need(args.request is not None,'Missing request JSON')
            check()
            apply(args.request,initial=(args.action=='initial10'))
    except Exception as e:
        print('STOPPED: '+str(e),file=sys.stderr)
        raise
