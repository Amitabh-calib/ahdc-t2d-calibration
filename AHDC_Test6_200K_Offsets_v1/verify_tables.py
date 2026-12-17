#!/usr/bin/env python3
"""Read the supplied and prior tables; verify relative shifts without writing tables."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
MISSING = {(1,11,46), (1,21,55), (1,22,56), (1,32,5), (1,41,61)}
COUNTS = {11:47,21:56,22:56,31:72,32:72,41:87,42:87,51:99}
GEOMETRY = {(1,layer,wire) for layer,n in COUNTS.items() for wire in range(1,n+1)}
CASES = (
    ('T0(Peak-60).txt', 'T0_inelastic2.txt', Decimal('-10'),
     'f38601bbcd6c0e40a5ace429fcc870773b59303d292b129bbdb408848f318f6b',
     'f768a9de39f20b915bb5e55548880e53b7f96cc904c72c298c71e25188ac27db'),
    ('T0(75P-40).txt', 'T0_inelastic2_75percent.txt', Decimal('-5'),
     '15ce15802a8c64b14a899edc43b792176411e76fbc28f47895c593bd9cb74b96',
     '994051b566513d543218fdd3b4ae48da85f68ebdac10b12282edf703bc16d6c1'),
)


def need(ok, text):
    if not ok:
        raise ValueError(text)


def rows(path, expected_sha):
    data = path.read_bytes()
    need(hashlib.sha256(data).hexdigest() == expected_sha, 'Table checksum differs: ' + path.name)
    result = []
    keys = set()
    for line in data.decode('utf-8').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        fields = line.split()
        need(len(fields) == 8, 'Eight columns required: ' + path.name)
        values = [Decimal(x) for x in fields]
        need(all(x.is_finite() for x in values), 'Nonfinite table value')
        need(all(x == x.to_integral_value() for x in values[:3]), 'Noninteger wire key')
        key = tuple(int(x) for x in values[:3])
        need(key in GEOMETRY and key not in keys, 'Unknown or duplicate wire key')
        keys.add(key)
        result.append((key,fields))
    need(GEOMETRY-keys == MISSING and len(result) == 571, 'Unexpected missing-wire set')
    return result


def verify(directory=HERE):
    directory = Path(directory)
    report = []
    for attached, old, change, new_sha, old_sha in CASES:
        new = rows(directory/'Inputs'/attached, new_sha)
        prior = rows(directory/'Verification/T0_Tables/Reference_Inputs'/old, old_sha)
        for (key,n),(oldkey,p) in zip(new,prior):
            need(key == oldkey, 'Wire order differs')
            need(Decimal(n[3])-Decimal(p[3]) == change, 'Wrong relative subtraction at ' + str(key))
            need(n[:3]+n[4:] == p[:3]+p[4:], 'A non-T0 column differs at ' + str(key))
        report.append({'file':attached,'checked_rows':len(new),'relative_change_ns':str(change),
                       'all_rows_passed':True,'original_bytes_preserved':True})
    return {'status':'PASS','tables':report,'missing_keys':sorted(MISSING),
            'absolute_offset_from_unshifted_measurements_verified':False,
            'note':'Relative changes from the original Test5 tables are verified. User-supplied absolute labels are retained.',
            'calibration_tables_written':False}


if __name__ == '__main__':
    print(json.dumps(verify(),indent=2))
