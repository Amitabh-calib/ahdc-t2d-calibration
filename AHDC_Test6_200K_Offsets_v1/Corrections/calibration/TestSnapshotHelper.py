#!/usr/bin/env python3
"""Pure helper checks; optional read-only validation of a real official SQLite.

This deliberately does not impersonate ccdb and does not claim a live export or
official assignment test. The farm execution performs those acceptance checks.
"""
import argparse
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import tempfile

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('snapshot_helper',HERE/'PrepareSnapshot.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--official-sqlite-fixture',type=Path)
    args=p.parse_args()
    checks=[]
    def check(name, function):
        function();checks.append({'id':name,'status':'PASS'})
    def truth(value):
        assert value
    def rejects(function):
        try:function()
        except (RuntimeError,ValueError):return
        raise AssertionError('Expected rejection')
    def rows_text():
        return '\n'.join(' '.join(map(str,key))+' '+' '.join(['1.2300']*9+['42.5']+['2.007']*6)
                         for key in sorted(m.WIRE_KEYS))+'\n'
    rows=m.parse_table(rows_text(),m.T2D_COLUMNS,True)
    check('EXACT_576_WIRE_KEYS',lambda:truth(set(rows)==m.WIRE_KEYS and len(rows)==576))
    changed=m.t2d_width10(rows)
    check('ONLY_T2_WIDTH_CHANGES',lambda:truth(all(
        r[12]=='10' and all(r[i]==rows[k][i] for i in range(19) if i!=12) for k,r in changed.items())))
    check('EXACT_READBACK_ACCEPTED',lambda:truth(m.same_payload(changed,m.parse_table(
        '\n'.join(' '.join(changed[k]) for k in sorted(changed)),m.T2D_COLUMNS,True))))
    corrupt={k:tuple(v) for k,v in changed.items()}
    first=min(corrupt);bad=list(corrupt[first]);bad[4]='1.2300000000000000000000000001';corrupt[first]=tuple(bad)
    check('EVEN_SMALL_NON_WIDTH_CHANGE_REJECTED',lambda:truth(not m.same_payload(changed,corrupt)))
    check('DUPLICATE_WIRE_REJECTED',lambda:rejects(lambda:m.parse_table(rows_text()+rows_text().splitlines()[0],m.T2D_COLUMNS,True)))
    check('MISSING_WIRE_REJECTED',lambda:rejects(lambda:m.parse_table('\n'.join(rows_text().splitlines()[1:]),m.T2D_COLUMNS,True)))
    check('NONFINITE_COEFFICIENT_REJECTED',lambda:rejects(lambda:m.parse_table(rows_text().replace('1.2300','NaN',1),m.T2D_COLUMNS,True)))
    check('TWO_INDEX_GEOMETRY',lambda:truth(set(m.parse_table('1 11 0.123 0.234\n1 21 -0.01 0.02\n',indices=2))=={(1,11),(1,21)}))
    check('FOUR_INDEX_ATOF',lambda:truth(set(m.parse_table('1 1 1 0 0.123\n1 1 1 1 0.456\n',indices=4))=={(1,1,1,0),(1,1,1,1)}))
    check('NATIVE_DATE_IS_SEPTEMBER_11',lambda:truth(m.production_time().isoformat()=='2026-09-11T10:00:00-04:00'
        and m.production_time().astimezone(timezone.utc).isoformat()=='2026-09-11T14:00:00+00:00'))
    for moment in [datetime(2026,11,1,5,59,0,tzinfo=timezone.utc),datetime(2026,3,8,6,59,0,tzinfo=timezone.utc)]:
        cutoff=m.future_cutoff(moment)
        check('UNAMBIGUOUS_FUTURE_CUTOFF_'+moment.strftime('%m%d'),lambda cutoff=cutoff,moment=moment:
              truth(cutoff.astimezone(timezone.utc)>moment))
    with tempfile.TemporaryDirectory(prefix='test6_exporter_contract_') as temp:
        path=Path(temp)/'exporter_fixture.py'
        program='BEGIN { }\n/CREATE TABLE/ {\n    gsub( /AUTO_INCREMENT/, "")\n    print\n}\n{print}\n'
        command='mysqldump --skip-tz-utc --compatible=ansi --skip-extended-insert --compact -h clasdb.jlab.org -u clas12reader -psynthetic_fixture_secret clas12 | awk '+__import__('shlex').quote(program)+' | sqlite3 '
        path.write_text('cmd = '+repr(command)+' + args.outfile\n')
        parsed=m.parse_exporter(path)
        check('EXPORTER_ARGS_PARSED_WITHOUT_SHELL',lambda:truth(parsed[0][0]=='mysqldump' and parsed[0][-1]=='clas12'
            and '--skip-tz-utc' in parsed[0] and 'synthetic_fixture_secret' not in str(parsed[0])
            and parsed[3]=='synthetic_fixture_secret' and parsed[4]['schema_timestamp_syntax_fix']))
        path.write_text(path.read_text().replace('clasdb.jlab.org','unapproved.invalid'))
        check('UNAPPROVED_EXPORT_SOURCE_REJECTED',lambda:rejects(lambda:m.parse_exporter(path)))
        path.write_text('cmd = "echo unsafe" + args.outfile\n')
        check('UNSUPPORTED_EXPORTER_REJECTED',lambda:rejects(lambda:m.parse_exporter(path)))
    result={'status':'HELPER_CHECKS_PASS','checks':checks,
        'not_tested_locally':['live MySQL export','official ccdb 1.99.7 add/dump','farm production table availability'],
        'scope':'Pure helper contracts. Synthetic exporter text validates parsing only, not exporter execution.'}
    if args.official_sqlite_fixture:
        fixture=args.official_sqlite_fixture.resolve(strict=True)
        before=m.sha(fixture)
        counts=m.sqlite_check(fixture)
        assert m.sha(fixture)==before
        result['official_sqlite_read_only_check']={'path':str(fixture),'sha256':before,'counts':counts,
            'modified':False,'production_source':False}
    args.out.parent.mkdir(parents=True,exist_ok=True)
    m.json_write(args.out,result)
    print('HELPER_CHECKS_PASS: %d checks; no production CCDB modified.'%len(checks))

if __name__=='__main__':main()
