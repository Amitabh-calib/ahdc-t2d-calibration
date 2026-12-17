"""Test6 sharing, retry and isolation. No detector measurements."""
import concurrent.futures
from pathlib import Path
import json
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from test_runner import skim_report
import run


class TestFreshInputs(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.source = self.root / run.SOURCE_NAME
        self.source.write_bytes(b"TEST ONLY, NOT DETECTOR DATA")
        self.shared = self.root / run.SHARED_NAME
        self.check = dict(source_path=str(self.source),source_stat=run.stat_identity(self.source),
                          runtime_identity={}, setup_identity={"input_sha256":run.sha(self.source), "prefix_sha256":"a"*64})
        self.counts = []
        self.clone = self.shared / "Inputs/ReferenceCCDB/attempt_001/Clone"
        self.db = self.clone / "CCDB_fresh_mock.sqlite"

    def process(self, name):
        w = run.Worker.__new__(run.Worker)
        w.work = self.root / name
        w.work.mkdir(exist_ok=True)
        w.q = run.load_configuration()
        w.q["source_records"]=637024
        w.input_prefix=lambda:(637024,"a"*64)
        w.q["source_bytes"] = self.source.stat().st_size
        w.q["runtime"]["input_hipo"] = w.q["input_hipo"] = str(self.source)
        w.fd = 3
        w.runtime = SimpleNamespace(input_hipo=self.source,coatjava=self.root,groovy_lib=self.root,java=self.root/"java")
        w.update = Mock()
        w.h = run.helpers()
        def clone(root, cfg, fd):
            self.assertEqual(root, self.shared)
            if not self.db.exists():
                self.counts.append("clone")
                self.clone.mkdir(parents=True)
                self.db.write_bytes(b"synthetic sqlite")
                snap = self.clone / "Snapshot.json"
                run.atomic_json(snap,{"fixture":True})
                run.atomic_json(root/"Inputs/ReferenceCCDB/COMPLETE.json",
                    dict(database_sha256=run.sha(self.db),snapshot=str(snap.relative_to(root/"Inputs/ReferenceCCDB"))))
            return self.db
        w.h.verified_reference_clone = clone
        w.h.clean_env = Mock(return_value={})
        w.h.hash_with_progress = lambda path, kind: self.counts.append("hash") or run.sha(path)
        def native(cmd,*args):
            self.counts.append("skim")
            req = run.read_json(cmd[-1])
            self.assertEqual((req["records"],req["expected_source_records"]),(200000,637024))
            output = Path(req["output_hipo"])
            self.assertEqual(output.name, run.SKIM_NAME)
            self.assertEqual(req["source"], str(self.source))
            output.write_bytes(b"synthetic skim")
            for name in ("Events.tsv.gz","ADC_Row_Map.tsv.gz"):
                (output.parent/name).write_bytes(b"synthetic map")
            _,data = skim_report()
            data.update(source_hipo=str(self.source),source_bytes=w.q["source_bytes"],
                        skim_bytes=output.stat().st_size,skim_sha256=run.sha(output))
            run.atomic_json(output.parent / "Skim.json",data)
        w.run_command = native
        return w

    def test_concurrent_new_input_then_resume(self):
        # Name and count checks for the real map have their own tests.
        from unittest.mock import patch
        original = run.module
        def mod(path,key):
            if Path(path).name=="input_info.py":
                return SimpleNamespace(validate_map=lambda p: {"fixture":run.sha(p),"ordered_source_event_sha256":"a"*64})
            return original(path,key)
        workers=[self.process(str(i)) for i in range(3)]
        barrier=threading.Barrier(3)
        def start(w):
            barrier.wait(timeout=10)
            return w.prepare_shared(self.check)
        with patch.object(run,'module',mod), concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            results=list(pool.map(start,workers))
            self.assertEqual(results,[results[0]]*3)
            self.assertEqual(self.counts,["hash","clone","skim"])
            for worker in workers:
                self.assertEqual(run.read_json(worker.work/"Inputs/SourceWire/COMPLETE.json"),results[0][0])
                self.assertEqual(run.sha(worker.work/"Event_Audit.json"),run.sha(self.shared/"Event_Audit.json"))
                self.assertEqual(worker.prepare_shared(self.check),results[0])
            self.assertEqual(self.counts,["hash","clone","skim"])
            self.assertEqual(self.db.stat().st_mode & 0o222,0)
            with self.assertRaisesRegex(RuntimeError,"binding"):
                workers[0].prepare_shared(dict(self.check,runtime_identity={"changed":True}))
            (self.shared/"Inputs/SourceWire/attempt_001/Events.tsv.gz").write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError,"evidence changed"):
                workers[0].prepare_shared(self.check)

    def test_refuse_unbound_shared_data(self):
        w = self.process("case")
        self.shared.mkdir()
        (self.shared/"old_map.tsv").write_text("unrelated")
        with self.assertRaisesRegex(RuntimeError,"Unrecognized"):
            w.prepare_shared(self.check)
        self.assertEqual(self.counts, [])

    def test_skim_template_cannot_be_used(self):
        w=self.process("case")
        w.shared=self.shared
        fake=self.shared/"Inputs/SourceWire"/run.SKIM_NAME
        fake.parent.mkdir(parents=True)
        fake.write_bytes(b"X")
        with self.assertRaisesRegex(RuntimeError,"Unbound native"):
            w.suite(dict(output=run.SKIM_NAME,output_sha256="0"*64,output_bytes=1),self.db)

    def test_wrong_fresh_prefix_rejected(self):
        from unittest.mock import patch
        w=self.process("wrong")
        wrong=SimpleNamespace(validate_map=lambda _:dict(ordered_source_event_sha256="f"*64))
        with patch.object(run,'module',return_value=wrong), self.assertRaisesRegex(RuntimeError,"native map differs"):
            w.prepare_shared(self.check)
        self.assertFalse((self.shared/"Event_Audit.json").exists())
    def test_wrong_measured_total(self):
        w=self.process("changed")
        w.input_prefix=lambda:(637023,"a"*64)
        with self.assertRaisesRegex(RuntimeError,"source count changed"):
            w.prepare_shared(self.check)
        self.assertEqual(self.counts,["hash"])
