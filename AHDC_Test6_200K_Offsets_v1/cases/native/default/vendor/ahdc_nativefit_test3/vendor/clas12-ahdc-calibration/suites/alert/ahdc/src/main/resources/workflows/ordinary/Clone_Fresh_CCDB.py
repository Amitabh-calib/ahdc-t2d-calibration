#!/usr/bin/env python3
"""Create a NEW central CLAS12 CCDB SQLite clone, with no run-specific settings.

Run on ifarm. Standard-library Python >= 3.8 plus the installed exporter,
mysqldump/mariadb-dump, awk and sqlite3 are required. No previous SQLite,
HIPO, fitting result, Java runtime or COATJAVA installation is an input.

This reads the installed exporter's command as data, preserves its SQL-to-
SQLite conversion, and adds the current_timestamp() syntax correction only
inside its existing field-definition conversion block. Each pipeline stage
must succeed. The final clone passes structural checks and is made read-only.
Run/variation/table-content validation is deliberately NOT done until the
new dataset is identified. Structural checks are NOT a full semantic audit.
"""
import argparse
import ast
from contextlib import ExitStack, closing
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time

HERE=Path(__file__).resolve().parent
_support_spec=importlib.util.spec_from_file_location('diagnostic_support', HERE/'DiagnosticSupport.py')
_support=importlib.util.module_from_spec(_support_spec); _support_spec.loader.exec_module(_support)

VERSION = "fresh-ccdb-1"
DEFAULT_EXPORTER = "/group/clas12/packages/local/bin/clas12-ccdb-mysql2sqlite.py"
SOURCE_HOST = "clasdb.jlab.org"
SOURCE_DATABASE = "clas12"


def utc():
    return datetime.now(timezone.utc).isoformat()


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    temp.replace(path)


def exporter_parts(path):
    """Parse a recognized installed exporter; never execute its shell wrapper."""
    try:
        tree = ast.parse(path.read_text(), filename="installed_CCDB_exporter")
    except (SyntaxError, UnicodeError) as exc:
        raise RuntimeError("Installed exporter cannot be parsed; review it before adapting.") from exc
    commands = [n.value for n in tree.body if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "cmd" for t in n.targets)]
    if len(commands) != 1:
        raise RuntimeError("Exporter format changed: expected one cmd assignment. No dump started.")
    node = commands[0]
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add)
            and isinstance(node.left, ast.Constant) and isinstance(node.left.value, str)
            and isinstance(node.right, ast.Attribute) and node.right.attr == "outfile"
            and isinstance(node.right.value, ast.Name) and node.right.value.id == "args"):
        raise RuntimeError("Exporter command format changed. No dump started; inspect the exporter.")
    template = node.left.value.replace("\\\n", "")
    lex = shlex.shlex(template, posix=True, punctuation_chars="|")
    lex.whitespace_split = True
    tokens = list(lex)
    bars = [i for i, token in enumerate(tokens) if token == "|"]
    if len(bars) != 2:
        raise RuntimeError("Expected exactly mysqldump | awk | sqlite3. No dump started.")
    dump, awk, tail = tokens[:bars[0]], tokens[bars[0]+1:bars[1]], tokens[bars[1]+1:]
    if not (dump and dump[0] in ("mysqldump", "mariadb-dump") and len(awk) == 2
            and awk[0] in ("awk", "gawk", "mawk") and tail == ["sqlite3"]):
        raise RuntimeError("Installed exporter pipeline differs from the supported format.")
    if dump[-1] != SOURCE_DATABASE:
        raise RuntimeError("Expected the full central clas12 database, with no table subset.")
    required = {"--skip-tz-utc", "--compatible=ansi", "--skip-extended-insert", "--compact"}
    if not required.issubset(dump):
        raise RuntimeError("Exporter conversion options changed. No dump started.")
    extra = ["--single-transaction", "--quick", "--skip-lock-tables"]
    allowed = required | set(extra)
    host, user, password = None, None, None
    kept = [dump[0]]
    i = 1
    while i < len(dump)-1:
        arg = dump[i]
        if arg in allowed:
            kept.append(arg); i += 1; continue
        if arg in ("-p", "--password"):
            raise RuntimeError("Interactive exporter password is unsupported. No dump started.")
        if arg in ("-h", "--host", "-u", "--user"):
            if i+1 >= len(dump)-1:
                raise RuntimeError("Incomplete connection option in exporter.")
            val = dump[i+1]
            if arg in ("-h", "--host"):
                host = val
            else:
                user = val
            kept.extend((arg, val)); i += 2; continue
        matched = False
        for short, long, key in (("-h", "--host=", "host"),
                                 ("-u", "--user=", "user"),
                                 ("-p", "--password=", "password")):
            if arg.startswith(long):
                val = arg[len(long):]
            elif arg.startswith(short) and not arg.startswith("--") and len(arg) > 2:
                val = arg[2:]
            else:
                continue
            if key == "host":
                host = val
            elif key == "user":
                user = val
            else:
                password = val
            if key != "password":
                kept.append(arg)
            matched = True
            break
        if not matched:
            raise RuntimeError("Unreviewed exporter option or table subset. No dump started.")
        i += 1
    if host != SOURCE_HOST or not user:
        raise RuntimeError("Exporter must explicitly select clasdb.jlab.org and a user.")
    # Append these options last to override default lock-table behaviour.
    kept = [arg for arg in kept if arg not in extra] + extra + [SOURCE_DATABASE]
    program = awk[1]
    marker = "    gsub( /AUTO_INCREMENT"
    fix = '    gsub(/current_timestamp[(][)]|CURRENT_TIMESTAMP[(][)]/, "CURRENT_TIMESTAMP")\n'
    if program.count(marker) != 1:
        raise RuntimeError("Cannot identify the supported AWK field-conversion block. No dump started.")
    fix_added = fix not in program
    if fix_added:
        program = program.replace(marker, fix + marker)
    return kept, awk[0], program, password, user, fix_added


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill(); process.wait()


def pipeline(command, awk_command, program, sqlite_command, partial, logs, env):
    """Check EVERY exit code; show heartbeat even when the database is quiet."""
    processes = []
    codes = {}
    start = time.monotonic()
    try:
        with ExitStack() as stack:
            dump_err = stack.enter_context((logs / "MySQL_Dump.log").open("xb"))
            awk_err = stack.enter_context((logs / "Conversion.log").open("xb"))
            sql_err = stack.enter_context((logs / "SQLite_Import.log").open("xb"))
            sql_out = stack.enter_context((logs / "SQLite_Output.log").open("xb"))
            p1 = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=dump_err, env=env, pass_fds=_support.inherited_fds())
            processes.append(p1)
            p2 = subprocess.Popen([awk_command, program], stdin=p1.stdout,
                                  stdout=subprocess.PIPE, stderr=awk_err, env=env, pass_fds=_support.inherited_fds())
            processes.append(p2); p1.stdout.close()
            p3 = subprocess.Popen([sqlite_command, "-bail", str(partial)], stdin=p2.stdout,
                                  stdout=sql_out, stderr=sql_err, env=env, pass_fds=_support.inherited_fds())
            processes.append(p3); p2.stdout.close()
            while True:
                try:
                    codes["sqlite3"] = p3.wait(timeout=30)
                    break
                except subprocess.TimeoutExpired:
                    size = partial.stat().st_size if partial.exists() else 0
                    print("Export heartbeat: {:.0f} s elapsed; partial SQLite {:.1f} MiB."
                          .format(time.monotonic()-start, size/1024**2), flush=True)
            if codes["sqlite3"] != 0:
                stop(p2); stop(p1)
            codes["awk"] = p2.wait()
            codes["mysqldump"] = p1.wait()
    finally:
        for process in reversed(processes):
            stop(process)
        write_json(logs / "Pipeline_Exit_Codes.json", codes)
    if len(codes) != 3 or any(codes.values()):
        raise RuntimeError("Export/conversion/import failed. Inspect the three stage logs; no final clone published.")


def inspect_sqlite(path):
    """Read-only structure checks, with no old row counts or run assumptions."""
    if not path.is_file() or path.stat().st_size < 100:
        raise RuntimeError("No usable SQLite file was created.")
    with path.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\x00":
            raise RuntimeError("Output does not have a SQLite database header.")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as c:
        integrity = c.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            raise RuntimeError("SQLite integrity_check failed: " + repr(integrity[:5]))
        fk = c.execute("PRAGMA foreign_key_check").fetchmany(10)
        if fk:
            raise RuntimeError("SQLite declared foreign-key check failed: " + repr(fk))
        names = [r[0] for r in c.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        counts = {}
        for name in names:
            quoted = '"' + name.replace('"', '""') + '"'
            counts[name] = c.execute("SELECT COUNT(*) FROM " + quoted).fetchone()[0]
            print("  {}: {} rows".format(name, counts[name]), flush=True)
    if not counts.get("assignments") or not counts.get("constantSets"):
        raise RuntimeError("Missing or empty CCDB assignments/constantSets tables.")
    return counts


def clone(directory, exporter):
    source_hash = sha256(exporter)
    command, awk, program, password, user, fix_added = exporter_parts(exporter)
    executable_info = {}
    for key, executable in (("dump", command[0]), ("awk", awk), ("sqlite3", "sqlite3")):
        found = shutil.which(executable)
        if not found:
            raise RuntimeError("Required program is not on PATH: " + executable)
        resolved = Path(found).resolve(strict=True)
        executable_info[key] = {"path": str(resolved), "sha256": sha256(resolved)}
    # Keep invoked entry-point paths (some programs inspect argv[0]); record resolved identities.
    command[0] = shutil.which(command[0])
    awk = shutil.which(awk)
    sqlite_command = shutil.which("sqlite3")
    directory.mkdir(parents=True, exist_ok=True)
    directory = directory.resolve(strict=True)
    with (directory / ".fresh_ccdb_clone.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another fresh CCDB clone is active in this directory.")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        db = directory / ("CCDB_fresh_" + stamp + ".sqlite")
        logs = directory / ("CCDB_clone_" + stamp)
        logs.mkdir()  # never overwrite an existing audit directory
        partial = logs / "CCDB.partial.sqlite"
        if db.exists():
            raise FileExistsError("Destination exists; no overwrite allowed.")
        meta = {
            "version": VERSION, "status": "exporting", "started_utc": utc(),
            "source_host": SOURCE_HOST, "source_database": SOURCE_DATABASE, "source_user": user,
            "source_type": "new_live_mysql_dump", "existing_sqlite_input": None,
            "exporter_path": str(exporter), "exporter_sha256": source_hash,
            "helper_sha256": sha256(Path(__file__)),
            "executables": executable_info, "dump_command_without_password": command,
            "password_handling": "Read from installed exporter into child environment; not saved in this record.",
            "timestamp_syntax_fix_added": fix_added,
            "free_bytes_at_start": shutil.disk_usage(directory).free,
            "run": None, "variation": None, "run_specific_validation": "pending_new_data",
            "validation_scope": "stage exit codes, SQLite integrity, declared foreign keys and populated core tables; not full value-by-value comparison",
            "consistency_limit": "single-transaction protects transactional tables; concurrent schema changes and nontransactional tables need separate consideration",
            "sqlite_path": str(db), "log_directory": str(logs),
        }
        write_json(logs / "Snapshot.json", meta)
        (logs / "Applied_Conversion.awk").write_text(program)
        shutil.copy2(Path(__file__), logs / "Clone_Fresh_CCDB.py")
        env = os.environ.copy()
        if password is not None:
            env["MYSQL_PWD"] = password
        print("Fresh clone source: {}/{}".format(SOURCE_HOST, SOURCE_DATABASE), flush=True)
        print("Destination: " + str(db), flush=True)
        print("Logs: " + str(logs), flush=True)
        print("No run number or variation selected; no old SQLite is read.", flush=True)
        try:
            pipeline(command, awk, program, sqlite_command, partial, logs, env)
            meta["export_finished_utc"] = utc()
            write_json(logs / "Snapshot.json", meta)
            print("Export pipeline passed. Checking SQLite integrity and table populations...", flush=True)
            meta["table_row_counts"] = inspect_sqlite(partial)
            if sha256(exporter) != source_hash:
                raise RuntimeError("Installed exporter changed during the clone; no final clone published.")
            for item in executable_info.values():
                if sha256(item["path"]) != item["sha256"]:
                    raise RuntimeError("A cloning executable changed during the operation.")
            meta["sqlite_sha256"] = sha256(partial)
            meta["sqlite_bytes"] = partial.stat().st_size
            partial.chmod(0o444)
            # Hard-link publication is no-clobber and atomic on the same filesystem.
            os.link(partial, db)
            partial.unlink()
            (logs / "SQLite_SHA256.txt").write_text(meta["sqlite_sha256"] + "  " + str(db) + "\n")
            meta.update(status="created_integrity_checked", finished_utc=utc())
            write_json(logs / "Snapshot.json", meta)
            print("PASS: fresh central CCDB clone created; structural checks passed.", flush=True)
            print("SQLite: " + str(db), flush=True)
            print("SHA256: " + meta["sqlite_sha256"], flush=True)
            print("Manifest: " + str(logs / "Snapshot.json"), flush=True)
            print("Run-specific calibration checks: PENDING new data and settings.", flush=True)
            print("No fitting, recooking, prior-run import, or central-database update performed.", flush=True)
            return db
        except BaseException as exc:
            meta.update(status="failed", failed_utc=utc(), error_type=type(exc).__name__, error=str(exc))
            write_json(logs / "Snapshot.json", meta)
            print("STOPPED. Diagnostic files retained at: " + str(logs), file=sys.stderr, flush=True)
            raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", required=True, type=Path,
                        help="New study directory; no run number is inferred from its name.")
    parser.add_argument("--exporter", type=Path, default=Path(DEFAULT_EXPORTER),
                        help="Installed CLAS12 full-database exporter, read but not executed.")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args()
    os.umask(0o077)
    # Ensure pipeline cleanup on a requested termination, without swallowing it.
    def interrupted(signum, frame):
        raise KeyboardInterrupt("Stopped by signal {}".format(signum))
    signal.signal(signal.SIGTERM, interrupted)
    try:
        exporter = args.exporter.expanduser().resolve(strict=True)
        clone(args.directory.expanduser(), exporter)
    except KeyboardInterrupt:
        print("Interrupted. No fitting or reconstruction was started.", file=sys.stderr)
        return 130
    except Exception as exc:
        print("STOPPED: " + str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
