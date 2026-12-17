"""Measure a supplied HIPO and check a new 200K event map. No source filtering."""
from collections import Counter
import gzip
import hashlib
import os
from pathlib import Path
import re
import subprocess

DEFAULT = "rec_clas_022522.evio.00000-00009.NoDup400K.hipo"
EVENTS = 200000
HEADER = ("source_record_0based\trun\tevent\ttimestamp\ttag\tinput_adc_rows\tkept_adc_rows"
          "\tsource_event_sha256\tskim_event_sha256\tother_banks_sha256"
          "\tsource_waveform_rows\tskim_waveform_rows")
SHA = re.compile("[0-9a-f]{64}")


def locations(base, name):
    base=Path(base)
    if (not name or Path(name).name!=name or not name.lower().endswith(".hipo")
            or not name.isprintable() or "\\" in name):
        raise ValueError("Use a HIPO basename in the run directory")
    out=base if name==DEFAULT else base/("AHDC_Test6_200K_Offsets_v1_input_"+hashlib.sha256(name.encode()).hexdigest()[:20])
    if out.is_symlink():
        raise ValueError("Linked work directory")
    return base/name,out


def bind(q, name):
    src, out=locations(Path(q["input_hipo"]).parent,name)
    q["input_hipo"]=q["runtime"]["input_hipo"]=str(src)
    q["work_directory"]=str(out/Path(q["work_directory"]).name)


def probe(runtime, count):
    p=Path(runtime["input_hipo"])
    if not p.is_file() or p.is_symlink():
        raise ValueError("Supply an existing HIPO in the run directory. Missing or linked file " + str(p))
    base=Path(runtime["coatjava"])/"lib"
    cp=os.pathsep.join(str(x) for x in (base/"clas/coat-libs-14.2.0.jar",base/"clas/*",base/"utils/*"))
    cmd=[str(runtime["java"]),"-Xmx1g","-cp",cp,str(Path(__file__).resolve().with_name("InputInfo.java")),str(p),str(count)]
    proc=subprocess.run(cmd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    rows=[line.split() for line in proc.stdout.splitlines() if line.startswith("TEST6_INPUT ")]
    if proc.returncode or len(rows)!=1 or len(rows[0])!=4:
        raise ValueError("Native HIPO read failed for "+str(p)+"\n"+proc.stdout[-2000:])
    _, total, n, value=rows[0]
    if int(total)<EVENTS or int(n)!=count or (count and not SHA.fullmatch(value)):
        raise ValueError(f"The first {EVENTS:,} events are required. Native count = {total}")
    return int(total),value


def validate_map(path):
    """Stream the full Events.tsv.gz written and reread by Skim.groovy."""
    ordered = hashlib.sha256()
    contents = hashlib.sha256()
    tags = Counter()
    count = 0
    with gzip.open(path, "rb") as rows:
        header = rows.readline()
        if header.rstrip(b"\r\n") != HEADER.encode("ascii"):
            raise ValueError("Unexpected native Events.tsv.gz header")
        contents.update(header)
        for line in rows:
            fields = line.decode("ascii").rstrip("\r\n").split("\t")
            if len(fields) != 12 or fields[0] != str(count):
                raise ValueError("Missing or out-of-order source row at ordinal " + str(count))
            if not re.fullmatch("-?[0-9]+", fields[4]):
                raise ValueError("Unexpected event tag at ordinal " + str(count))
            if not all(SHA.fullmatch(value) for value in fields[7:10]):
                raise ValueError("Malformed native event hash at ordinal " + str(count))
            tags[fields[4]] += 1
            # Digest of the complete ordered source events: lowercase ASCII hex + LF.
            ordered.update((fields[7] + "\n").encode("ascii"))
            contents.update(line)
            count += 1
    if count != EVENTS or sum(tags.values()) != EVENTS:
        raise ValueError(f"Input map counts differ: {count} events, tags {dict(tags)}")
    return {
        "records": count, "first_ordinal": 0, "last_ordinal": count - 1,
        "entries_by_event_tag": dict(tags),
        "ordered_source_event_sha256": ordered.hexdigest(),
        "uncompressed_map_sha256": contents.hexdigest(),
    }
