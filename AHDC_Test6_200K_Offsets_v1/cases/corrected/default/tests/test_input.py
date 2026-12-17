"""Source checks using tiny synthetic tables and no farm paths."""
import gzip
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import input_info as n
import run


class CheckPrefix(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "Events.tsv.gz"

    def validate(self, order, tags, value="c"*64):
        with gzip.open(self.path, "wt") as stream:
            print(n.HEADER, file=stream)
            for i, tag in zip(order, tags):
                print(i,22522,10+i,15+i,tag,1,1,str(i)*64,"b"*64,value,0,0,file=stream,sep="\t")
        with patch.object(n,"EVENTS",2):
            return n.validate_map(self.path)

    def test_header_tag_and_order(self):
        record = self.validate([0,1],[0,1])
        self.assertEqual(record["ordered_source_event_sha256"],
                         hashlib.sha256(("0"*64+"\n"+"1"*64+"\n").encode()).hexdigest())
        self.assertEqual(record["entries_by_event_tag"],{"0":1,"1":1})
        self.assertEqual(record["last_ordinal"],1)
        for seq,tags,d in [([1,0],[0,0],"c"*64),([0],[1],"a"*64),([0,1],["invalid",0],"a"*64),
                           ([0,1],[0,0],"bad"),([0,0],[0,1],"1"*64)]:
            with self.assertRaises(ValueError):
                self.validate(seq,tags,d)

    def test_basename_and_isolation(self):
        self.assertEqual(n.locations(self.root,n.DEFAULT),(self.root/n.DEFAULT,self.root))
        for name in ("../file.hipo","/test.hipo","one.zip","bad\nname.hipo",""):
            with self.assertRaises(ValueError):n.locations(self.root,name)
        q=run.load_configuration()
        n.bind(q,"second file.hipo")
        self.assertEqual(q["input_hipo"],q["runtime"]["input_hipo"])
        self.assertNotEqual(Path(q["work_directory"]).parent,Path(q["input_hipo"]).parent)
        self.assertEqual(Path(q["input_hipo"]).name,"second file.hipo")

    def test_missing_and_short(self):
        file=self.root/"input.hipo"
        cfg=dict(input_hipo=str(file),java="java",coatjava=str(self.root))
        with self.assertRaises(ValueError):n.probe(cfg,0)
        file.write_bytes(b"synthetic")
        with patch.object(n.subprocess,"run") as invoke:
            invoke.return_value.returncode=0
            invoke.return_value.stdout="TEST6_INPUT 199999 0 -\n"
            with self.assertRaisesRegex(ValueError,"199999"):n.probe(cfg,0)
            invoke.return_value.stdout="TEST6_INPUT 200000 0 -\n"
            self.assertEqual(n.probe(cfg,0),(200000,"-"))

    def test_exact_window_and_larger_file(self):
        from test_runner import skim_report
        q,r=skim_report()
        for total in (200000,637024,637047,1233585):
            q["source_records"]=total
            r.update(source_total_records=total,source_records_outside_window=total-200000,
                     source_prefix_selection_applied=total>200000)
            run.validate_skim_report(r,q)
            r["source_prefix_selection_applied"]=total==200000
            with self.assertRaises(RuntimeError):
                run.validate_skim_report(r,q)

    def test_runtime_study(self):
        q=run.load_configuration()
        self.assertEqual((q["source_records"],q["records"],q["source_bytes"]),(None,200000,None))
        self.assertEqual(Path(q["input_hipo"]).name,n.DEFAULT)
        cli=run.helpers().native_cli
        workflow=run.HERE / run.WORKFLOW_REL
        cli.verify_manifest(workflow)
        info=cli.engine_identity(workflow,"ordinary")
        self.assertEqual((info["SOURCE_RECORDS"],info["VERSION"]),(n.EVENTS,q["name"]))
        self.assertEqual(info["STUDY"]["iterations_per_branch"],5)
