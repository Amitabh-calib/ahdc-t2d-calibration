#!/usr/bin/env python3
"""Create a fresh, private CCDB snapshot for the two Test6 reconstruction arms.

Requires Python >=3.9, the installed JLab exporter, official ccdb 1.99.7,
mysqldump (or mariadb-dump), awk and sqlite3. Native CCDB commands are the only
operations that add calibration assignments. The live database is only read.
"""
import argparse
import ast
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

CCDB_SHA = '321bbd29fe15e4cdf8fce097218b5be923309b5231bde76c8414a53649393e74'
DEFAULT_CCDB = '/cvmfs/jlab.opensciencegrid.org/hallb/clas12/sw/almalinux9-gcc11/local/ccdb/1.99.7/bin/ccdb'
DEFAULT_EXPORTER = '/group/clas12/packages/local/bin/clas12-ccdb-mysql2sqlite.py'
RUN = 22522
VARIATION = 'rgl_spring2025'
PRODUCTION = '09/11/2026-10:00:00'
ZONE = 'America/New_York'
T2D = '/calibration/alert/ahdc/time_to_distance_wire'
T0 = '/calibration/alert/ahdc/time_offsets'
AHDC_OTHER = [T0, '/calibration/alert/ahdc/raw_hit_cuts', '/calibration/alert/ahdc/gains',
              '/calibration/alert/ahdc/time_over_threshold']
GEOMETRY = ['/geometry/alert/ahdc/layer_alignment', '/geometry/alert/ahdc/wire_alignment']
ATOF = ['/calibration/alert/atof/effective_velocity', '/calibration/alert/atof/time_walk',
        '/calibration/alert/atof/attenuation', '/calibration/alert/atof/time_offsets']
MAGFIELDS = ['/geometry/shifts/solenoid']
TABLE_INDICES = {'/geometry/alert/ahdc/layer_alignment':2,
                 '/calibration/alert/atof/time_walk':4,
                 '/calibration/alert/atof/time_offsets':4}
T2D_COLUMNS = ['sector','layer','component','p1_int','p1_slope','p2_int','p2_slope',
               'p3_int','p3_slope','t1_x0','t1_width','t2_x0','t2_width','z0','z1','z2','extra1','extra2','chi2ndf']
T0_COLUMNS = ['sector','layer','component','t0','dt0','extra1','extra2','chi2ndf']
COUNTS = {11:47,21:56,22:56,31:72,32:72,41:87,42:87,51:99}
WIRE_KEYS = {(1, layer, wire) for layer, count in COUNTS.items() for wire in range(1,count+1)}

def require(condition, message):
    if not condition:
        raise RuntimeError(message)

def sha(path):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(4*1024*1024), b''):
            value.update(block)
    return value.hexdigest()

def json_write(path, value):
    with Path(path).open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2, allow_nan=False)
        stream.write('\n')

def decimal(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation as error:
        raise RuntimeError('Nonnumeric native CCDB field: ' + repr(value)) from error
    require(result.is_finite(), 'Nonfinite native CCDB field: ' + repr(value))
    return result

def parse_table(text, columns=None, wire_table=False, indices=3):
    rows = {}
    width = len(columns) if columns else None
    for number, line in enumerate(text.splitlines(),1):
        tokens = line.split()
        if not tokens or tokens[0].startswith('#'):
            continue
        if width is None:
            width = len(tokens)
        require(len(tokens) == width and width > indices, 'Unexpected CCDB row width on line '+str(number))
        values = tuple(decimal(token) for token in tokens)
        require(all(v == v.to_integral_value() for v in values[:indices]), 'Noninteger CCDB index')
        key = tuple(int(v) for v in values[:indices])
        require(key not in rows, 'Repeated CCDB index '+str(key))
        rows[key] = tuple(tokens)
    require(rows, 'Native CCDB dump is empty')
    if wire_table:
        require(set(rows) == WIRE_KEYS, 'Expected exactly the 576 physical AHDC wire keys')
    return rows

def same_payload(left, right):
    return left.keys() == right.keys() and all(
        len(left[k]) == len(right[k]) and
        all(decimal(a) == decimal(b) for a,b in zip(left[k],right[k])) for k in left)

def t2d_width10(source):
    require(set(source) == WIRE_KEYS, 'T2D source does not cover 576 wires')
    index = T2D_COLUMNS.index('t2_width')
    result = {}
    for key,row in source.items():
        require(len(row) == len(T2D_COLUMNS), 'T2D source column count changed')
        values = list(row)
        values[index] = '10'
        require(all(values[j] == row[j] for j in range(len(row)) if j != index),
                'Unexpected non-width source change')
        result[key] = tuple(values)
    return result

def write_payload(path, rows, columns=None):
    with Path(path).open('x', encoding='utf-8') as stream:
        if columns:
            stream.write('# '+' '.join(columns)+'\n')
        for key in sorted(rows):
            stream.write(' '.join(rows[key])+'\n')

def write_tsv(path, rows, columns):
    with Path(path).open('x', encoding='utf-8') as stream:
        stream.write('\t'.join(columns)+'\n')
        for key in sorted(rows):
            stream.write('\t'.join(rows[key])+'\n')

def production_time():
    # This matches DatabaseConstantProvider.setTimeStamp, which uses MM/dd/yyyy.
    wall = datetime.strptime(PRODUCTION, '%m/%d/%Y-%H:%M:%S')
    return wall.replace(tzinfo=ZoneInfo(ZONE))

def future_cutoff(now=None):
    now = now or datetime.now(timezone.utc)
    require(now.tzinfo is not None, 'Cutoff clock must include a timezone')
    candidate = now.astimezone(timezone.utc).replace(microsecond=0) + timedelta(seconds=121)
    zone = ZoneInfo(ZONE)
    for _ in range(2881):
        wall = candidate.astimezone(zone).replace(tzinfo=None)
        instants = {wall.replace(tzinfo=zone,fold=fold).astimezone(timezone.utc) for fold in (0,1)}
        instants = {x for x in instants if x.astimezone(zone).replace(tzinfo=None) == wall}
        if len(instants) == 1:
            return candidate.astimezone(zone)
        candidate += timedelta(minutes=1)
    raise RuntimeError('Could not choose an unambiguous native-readable cutoff')

def parse_exporter(path):
    """Read the installed exporter's command as data, with no eval/shell."""
    tree = ast.parse(Path(path).read_text(), filename='installed_JLab_exporter')
    values = [node.value for node in tree.body if isinstance(node,ast.Assign)
              and any(isinstance(t,ast.Name) and t.id=='cmd' for t in node.targets)]
    require(len(values)==1, 'Installed exporter format changed: expected one cmd assignment')
    value = values[0]
    require(isinstance(value,ast.BinOp) and isinstance(value.op,ast.Add) and
            isinstance(value.left,ast.Constant) and isinstance(value.left.value,str) and
            isinstance(value.right,ast.Attribute) and value.right.attr=='outfile' and
            isinstance(value.right.value,ast.Name) and value.right.value.id=='args',
            'Installed exporter command structure changed; no export started')
    lexer = shlex.shlex(value.left.value.replace('\\\n',''),posix=True,punctuation_chars='|')
    lexer.whitespace_split = True
    pieces = [[]]
    for token in lexer:
        if token=='|':
            pieces.append([])
        else:
            pieces[-1].append(token)
    require(len(pieces)==3, 'Expected official mysqldump | awk | sqlite3 pipeline')
    dump, convert, target = pieces
    require(dump and dump[0] in ('mysqldump','mariadb-dump') and dump[-1]=='clas12' and
            len(convert)==2 and convert[0] in ('awk','gawk','mawk') and target==['sqlite3'],
            'Unsupported installed exporter pipeline')
    required = {'--skip-tz-utc','--compatible=ansi','--skip-extended-insert','--compact'}
    require(required.issubset(dump), 'Native exporter conversion/time options changed')
    allowed = required | {'--single-transaction','--quick','--skip-lock-tables'}
    host=user=password=None
    command=[dump[0]]
    i=1
    while i<len(dump)-1:
        token=dump[i]
        if token in allowed:
            command.append(token); i+=1; continue
        if token in ('-h','--host','-u','--user'):
            require(i+1<len(dump)-1,'Incomplete exporter connection option')
            key='host' if token in ('-h','--host') else 'user'
            val=dump[i+1]; i+=2
        else:
            require(token not in ('-p','--password'), 'Interactive exporter password is unsupported')
            found=None
            for short,long,key in [('-h','--host=','host'),('-u','--user=','user'),('-p','--password=','password')]:
                if token.startswith(long): found=(key,token[len(long):]);break
                if token.startswith(short) and not token.startswith('--') and len(token)>2:
                    found=(key,token[2:]);break
            require(found is not None, 'Unrecognized exporter option; no export started')
            key,val=found;i+=1
        if key=='host':host=val
        elif key=='user':user=val
        else:password=val
    require(host=='clasdb.jlab.org' and user, 'Exporter must select the official clas12 source')
    # Read-only mysqldump operation. Credentials are never added to logs or argv.
    command += ['--host='+host,'--user='+user,'--single-transaction','--quick','--skip-lock-tables','clas12']
    program=convert[1]
    original_program_sha=hashlib.sha256(program.encode()).hexdigest()
    marker='    gsub( /AUTO_INCREMENT'
    fix='    gsub(/current_timestamp[(][)]|CURRENT_TIMESTAMP[(][)]/, "CURRENT_TIMESTAMP")\n'
    require(program.count(marker)==1, 'Cannot identify supported official schema-conversion block')
    applied=fix not in program
    if applied:program=program.replace(marker,fix+marker)
    return command,convert[0],program,password,{'host':host,'database':'clas12','user':user,
        'schema_timestamp_syntax_fix':applied,'original_conversion_sha256':original_program_sha,
        'sql_payload_row_edits':False}

def stop(process):
    if process.poll() is None:
        process.terminate()
        try:process.wait(timeout=5)
        except subprocess.TimeoutExpired:process.kill();process.wait()

def sqlite_check(path):
    with Path(path).open('rb') as stream:
        require(stream.read(16)==b'SQLite format 3\0','Export did not create a SQLite file')
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)) as db:
        require(db.execute('PRAGMA integrity_check').fetchall()==[('ok',)],'SQLite integrity check failed')
        require(not db.execute('PRAGMA foreign_key_check').fetchmany(1),'SQLite foreign-key check failed')
        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require({'assignments','constantSets'}.issubset(tables),'Required CCDB tables are missing')
        counts={name:db.execute('SELECT COUNT(*) FROM "'+name+'"').fetchone()[0]
                for name in ('assignments','constantSets')}
        require(all(counts.values()),'Native CCDB assignment tables are empty')
        return counts

def export_clone(exporter, target, logdir, environment):
    command,awk,program,password,receipt=parse_exporter(exporter)
    tools={name:shutil.which(name) for name in (command[0],awk,'sqlite3')}
    require(all(tools.values()),'Missing exporter tools: '+str([k for k,v in tools.items() if not v]))
    command[0]=tools[command[0]]
    env=environment.copy()
    if password is not None:env['MYSQL_PWD']=password
    children=[];codes={};began=time.monotonic()
    try:
        with ExitStack() as stack:
            logs={name:stack.enter_context((logdir/(name+'.log')).open('xb'))
                  for name in ('Export_Dump','Export_Conversion','Export_Import','Export_Output')}
            p1=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=logs['Export_Dump'],env=env)
            children.append(p1)
            p2=subprocess.Popen([tools[awk],program],stdin=p1.stdout,stdout=subprocess.PIPE,stderr=logs['Export_Conversion'],env=env)
            children.append(p2);p1.stdout.close()
            p3=subprocess.Popen([tools['sqlite3'],'-bail',str(target)],stdin=p2.stdout,stdout=logs['Export_Output'],stderr=logs['Export_Import'],env=env)
            children.append(p3);p2.stdout.close()
            while p3.poll() is None:
                try:p3.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    print('CCDB export: %.0f s, %.1f MiB private SQLite'%(time.monotonic()-began,
                        (target.stat().st_size if target.exists() else 0)/1024**2),flush=True)
            if p3.returncode:
                stop(p2);stop(p1)
            codes={'mysqldump':p1.wait(),'awk':p2.wait(),'sqlite3':p3.returncode}
    finally:
        for child in reversed(children):stop(child)
        json_write(logdir/'Export_Exit_Codes.json',codes)
    require(len(codes)==3 and not any(codes.values()),'Export failed; see per-stage logs')
    receipt.update(exporter_path=str(exporter),exporter_sha256=sha(exporter),
        tools={name:{'path':path,'sha256':sha(path)} for name,path in tools.items()},
        conversion_sha256=hashlib.sha256(program.encode()).hexdigest(),counts=sqlite_check(target))
    json_write(logdir/'Export_Provenance.json',receipt)
    return receipt

def ccdb_environment(cli, user, database=None):
    env=os.environ.copy()
    for key in ('CCDB_DATABASE','CCDB_RUN','CCDB_VARIATION','CCDB_TIME','CCDB_TIMESTAMP','MYSQL_PWD'):
        env.pop(key,None)
    ccdb_home=cli.parent.parent
    env.update(CCDB_HOME=str(ccdb_home),CCDB_USER=user,TZ=ZONE,PYTHONDONTWRITEBYTECODE='1')
    for key,folder in [('PATH','bin'),('PYTHONPATH','python'),('LD_LIBRARY_PATH','lib')]:
        value=str(ccdb_home/folder)
        if key=='PYTHONPATH':
            # Match the official CCDB environment.bash; do not substitute the
            # orchestrator's Python interpreter or install packages.
            value+=os.pathsep+str(ccdb_home/'python/ccdb/ccdb_pyllapi')
        env[key]=value+(os.pathsep+env[key] if env.get(key) else '')
    if database is not None:env['CCDB_CONNECTION']='sqlite:///'+str(database.resolve())
    else:env.pop('CCDB_CONNECTION',None)
    return env

def ccdb_runtime_probe(cli, user, logs):
    """Exercise the installed entry point before exporting a large database.

    Only interpreter resolution and the basic official package import are
    checked here. No CLI help command, internal ConsoleContext export, or
    in-memory database behavior is assumed. Actual clone/add/dump readbacks
    remain the definitive calibration gates.
    """
    env=ccdb_environment(cli,user)
    with cli.open('rb') as stream:
        first=stream.readline(4096).decode('utf-8',errors='replace').strip()
    require(first.startswith('#!'),'Audited CCDB entry point lacks an interpretable shebang')
    words=shlex.split(first[2:])
    require(words,'Empty CCDB entry-point shebang')
    if Path(words[0]).name=='env':
        words=words[1:]
        if words and words[0]=='-S':words=words[1:]
        require(words and not words[0].startswith('-') and '=' not in words[0],
                'Unsupported CCDB env shebang; inspect the unchanged installed entry point')
        interpreter=shutil.which(words[0],path=env.get('PATH'))
    else:
        interpreter=words[0] if os.path.isfile(words[0]) else None
    require(interpreter is not None,'CCDB shebang interpreter is absent: '+first)
    imported={}
    if 'python' in Path(interpreter).name.lower():
        # Syntax deliberately supports either native Python2 or Python3; this
        # probes the interpreter chosen by the unchanged shebang, not ours.
        code=('import json,sys,inspect,ccdb; '
              'print(json.dumps({"python":sys.executable,"version":sys.version,'
              '"package_file":inspect.getfile(ccdb)}))')
        command=[str(interpreter),*words[1:],'-c',code]
        result=subprocess.run(command,env=env,cwd=str(cli.parent),stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,errors='replace',timeout=30)
        (logs/'CCDB_Python_Imports.log').write_text(result.stdout+'\n'+result.stderr)
        require(result.returncode==0,'Installed CCDB Python imports failed; see CCDB_Python_Imports.log')
        try:imported=json.loads(result.stdout.strip().splitlines()[-1])
        except (ValueError,IndexError) as error:
            raise RuntimeError('Native CCDB import probe did not return provenance JSON') from error
        home=cli.parent.parent.resolve()
        for field in ('package_file',):
            module=Path(imported[field]).resolve(strict=True)
            require(home in module.parents,'CCDB Python module came from outside the selected official installation: '+str(module))
            imported[field+'_sha256']=sha(module)
    receipt={'status':'OFFICIAL_CCDB_IMPORT_PASS','entrypoint':str(cli),'entrypoint_sha256':sha(cli),
        'actual_shebang':first,'resolved_shebang_interpreter':str(Path(interpreter).resolve()),
        'interpreter_sha256':sha(interpreter),'CCDB_HOME':env['CCDB_HOME'],
        'scope':'Native interpreter and basic official package import only; no CLI/database command or detector result.',
        'orchestrator_python':sys.executable,'orchestrator_python_version':sys.version,
        'native_python_imports':imported,
        'substituted_ccdb_interpreter':False,'installed_dependencies':False}
    json_write(logs/'CCDB_Runtime_Probe.json',receipt)
    return receipt

class PrivateCCDB:
    def __init__(self, cli, user, db, logs):
        self.cli,self.db,self.logs=cli,db.resolve(),logs
        self.env=ccdb_environment(cli,user,self.db)
        self.counter=0
    def run(self, arguments, label, allow_error=False):
        require(self.db.is_file(),'Private CCDB file is missing')
        self.counter+=1
        cmd=[str(self.cli),'--no-color','-c','sqlite:///'+str(self.db),*map(str,arguments)]
        result=subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                              text=True,errors='replace',env=self.env)
        logfile=self.logs/('%03d_%s.log'%(self.counter,label))
        with logfile.open('x') as stream:
            stream.write('PRIVATE SQLITE COMMAND: '+shlex.join(cmd)+'\n\n'+result.stdout)
        if not allow_error:require(result.returncode==0,'Official CCDB failed; see '+str(logfile))
        return result.stdout,result.returncode
    def dump(self, table, moment, label, variation=VARIATION):
        request='%s:%s:%s'%(table,RUN,variation)
        if moment:request+=':'+moment
        text,_=self.run(['dump','-nc',request],label)
        columns=T2D_COLUMNS if table==T2D else T0_COLUMNS if table==T0 else None
        return parse_table(text,columns,table in [T2D,T0],TABLE_INDICES.get(table,3))
    def add(self, table, payload, label):
        self.run(['add',table,'-v',VARIATION,'-r','%d-%d'%(RUN,RUN),str(payload)],label)

def prepare(args):
    output=args.out.resolve()
    require(not output.exists(),'Output directory already exists; choose a new directory')
    cli=args.ccdb.resolve(strict=True);exporter=args.exporter.resolve(strict=True)
    require(os.access(cli,os.X_OK),'Official ccdb executable is not executable')
    require(sha(cli)==CCDB_SHA,'Official ccdb entry point differs from the audited 1.99.7 runtime')
    require(args.user and not any(c.isspace() for c in args.user),'Invalid private CCDB author')
    production=production_time()
    require(production.isoformat()=='2026-09-11T10:00:00-04:00','Production timestamp interpretation changed')
    output.mkdir(parents=True)
    logs=output/'logs';logs.mkdir()
    tables=output/'tables';tables.mkdir()
    cli_probe=ccdb_runtime_probe(cli,args.user,logs)
    db=output/'Snapshot.partial.sqlite'
    export=export_clone(exporter,db,logs,ccdb_environment(cli,args.user))
    native=PrivateCCDB(cli,args.user,db,logs)
    historical=production.strftime('%Y-%m-%d_%H-%M-%S')
    source={table:native.dump(table,historical,'Production_'+table.rsplit('/',1)[-1])
            for table in [T2D]+AHDC_OTHER}
    expected=t2d_width10(source[T2D])
    current_geometry={table:native.dump(table,'','Geometry_'+table.rsplit('/',1)[-1],variation='default')
                      for table in GEOMETRY}
    # ATOF retains the production-time reader context in the integrating runner.
    other_engine_tables={table:native.dump(table,historical,'Other_Engine_'+table.rsplit('/',1)[-1])
                         for table in ATOF+MAGFIELDS}
    for table,rows in source.items():
        columns=T2D_COLUMNS if table==T2D else T0_COLUMNS if table==T0 else None
        write_payload(tables/('Production_'+table.rsplit('/',1)[-1]+'.txt'),rows,columns)
    for table,rows in current_geometry.items():
        write_payload(tables/('Default_Current_'+table.rsplit('/',1)[-1]+'.txt'),rows)
    for table,rows in other_engine_tables.items():
        write_payload(tables/('Other_Engine_Production_'+table.rsplit('/',1)[-1]+'.txt'),rows)
    importfile=tables/'T2D_Width10_Import.txt';write_payload(importfile,expected,T2D_COLUMNS)
    user_text,user_code=native.run(['user','--create',args.user],'Create_Private_Author',allow_error=True)
    require(user_code==0 or ('already' in user_text.lower() and 'exist' in user_text.lower()),
            'Could not create or verify the private CCDB author; see log')
    native.add(T2D,importfile,'Add_T2D_Width10')
    active=future_cutoff();moment=active.strftime('%Y-%m-%d_%H-%M-%S')
    preserved=[]
    for table in AHDC_OTHER:
        current=native.dump(table,moment,'Before_Preserve_'+table.rsplit('/',1)[-1])
        if not same_payload(source[table],current):
            payload=tables/('Preserve_Production_'+table.rsplit('/',1)[-1]+'.txt')
            write_payload(payload,source[table],T0_COLUMNS if table==T0 else None)
            native.add(table,payload,'Preserve_Production_'+table.rsplit('/',1)[-1])
            preserved.append(table)
    active=future_cutoff();moment=active.strftime('%Y-%m-%d_%H-%M-%S')
    actual=native.dump(T2D,moment,'Verify_Active_T2D')
    require(same_payload(expected,actual),'T2D readback changed a coefficient or lacks exact t2_width=10')
    write_payload(tables/'Actual_T2D_Width10.txt',actual,T2D_COLUMNS)
    for table in AHDC_OTHER:
        actual=native.dump(table,moment,'Verify_Active_'+table.rsplit('/',1)[-1])
        require(same_payload(source[table],actual),'Production AHDC payload changed: '+table)
        write_payload(tables/('Actual_'+table.rsplit('/',1)[-1]+'.txt'),actual,T0_COLUMNS if table==T0 else None)
    for table,expected_rows in source.items():
        actual=native.dump(table,historical,'Verify_Historical_'+table.rsplit('/',1)[-1])
        require(same_payload(expected_rows,actual),'Historical assignment payload changed: '+table)
    for table,expected_rows in current_geometry.items():
        actual=native.dump(table,'','Verify_Geometry_'+table.rsplit('/',1)[-1],variation='default')
        require(same_payload(expected_rows,actual),'Unrequested native current/default geometry change')
    for table,expected_rows in other_engine_tables.items():
        actual=native.dump(table,historical,'Verify_Other_Engine_'+table.rsplit('/',1)[-1])
        require(same_payload(expected_rows,actual),'Unrequested production other-engine change')
    counts=sqlite_check(db)
    expected_t0=tables/'Expected_TimeOffsets.tsv'
    expected_t2d=tables/'Expected_T2D_Width10.tsv'
    write_tsv(expected_t0,source[T0],T0_COLUMNS)
    write_tsv(expected_t2d,expected,T2D_COLUMNS)
    final=output/'Snapshot.sqlite'
    db.rename(final);final.chmod(0o444)
    final_sha=sha(final)
    receipt={'status':'SNAPSHOT_VERIFIED','run':RUN,'variation':VARIATION,'database':str(final),
        'database_sha256':final_sha,'connection':'sqlite:///'+str(final),
        'production_timestamp':PRODUCTION,'production_iso':production.isoformat(),
        'production_utc':production.astimezone(timezone.utc).isoformat(),
        'ahdc_active_timestamp':active.strftime('%m/%d/%Y-%H:%M:%S'),
        'atof_alert_timestamp':PRODUCTION,'timezone':ZONE,
        't0_policy':'All eight production CCDB columns on all 576 wires; no external T0 file',
        't2d_policy':'Only t2_width becomes exactly 10 ns on all 576 wires; exact numeric readback',
        'geometry_policy':'Unchanged native current-time/default-variation lookup in same frozen SQLite; no assignments added',
        'production_preservation_assignments':preserved,'only_changed_calibration_values':{T2D:['t2_width']},
        'expected_t0_table':str(expected_t0),'expected_t2d_table':str(expected_t2d),
        'expected_t0_sha256':sha(expected_t0),'expected_t2d_sha256':sha(expected_t2d),
        'same_snapshot_required_for_both_arms':True,'central_database_writes':False,'sqlite_row_edits':False,
        'sqlite_counts':counts,'official_ccdb':str(cli),'official_ccdb_sha256':CCDB_SHA,
        'official_ccdb_runtime_probe':cli_probe,
        'exporter_sha256':export['exporter_sha256'],
        'required_environment':{'CCDB_CONNECTION':'sqlite:///'+str(final),'TZ':ZONE},
        'required_jvm_timezone_option':'-Duser.timezone='+ZONE,
        'engine_context':{'MAGFIELDS':{'variation':VARIATION,'timestamp':PRODUCTION},
                          'AHDC':{'variation':VARIATION,'timestamp':active.strftime('%m/%d/%Y-%H:%M:%S')},
                          'ATOF':{'variation':VARIATION,'timestamp':PRODUCTION},
                          'ALERT':{'variation':VARIATION,'timestamp':PRODUCTION}},
        'table_files_sha256':{str(p.relative_to(output)):sha(p) for p in sorted(tables.iterdir()) if p.is_file()}}
    json_write(output/'Snapshot.json',receipt)
    print('SNAPSHOT_VERIFIED: same read-only private SQLite for both arms; 576 exact width10 rows and unchanged production T0.',flush=True)
    print('Snapshot config: '+str(output/'Snapshot.json'),flush=True)
    return receipt

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--ccdb',type=Path,default=Path(DEFAULT_CCDB))
    p.add_argument('--exporter',type=Path,default=Path(DEFAULT_EXPORTER))
    p.add_argument('--user',default='amitabh')
    args=p.parse_args()
    try:prepare(args)
    except Exception as error:
        print('STOPPED: '+str(error),file=sys.stderr,flush=True)
        raise

if __name__=='__main__':main()
