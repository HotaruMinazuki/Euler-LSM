"""Tests on disposable database files only. Never touches a supplied user DB."""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from euler import Store

ROOT = Path(__file__).resolve().parents[1]


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.root = Path(self.d.name)
        self.path = self.root/"base.db"
        with Store(self.path, epoch=16, fanout=8, cache_kib=32) as db:
            db.write([(0 if i==0 else -1,i,i) for i in range(64)])
            self.assertEqual(db.checkpoint()[0],0)

    def crash(self, point):
        program = """
from euler import Store
import os,sys
def failpoint(name):
    if name==sys.argv[2]:
        os._exit(81)
with Store(sys.argv[1],epoch=16,fanout=8,cache_kib=32,fault=failpoint) as s:
    s.db.execute("PRAGMA wal_autocheckpoint=0")
    s.write([(64 if j==0 else -1, j%111, -j) for j in range(2048)])
"""
        self.assertEqual(subprocess.run([sys.executable,"-c",program,str(self.path),point],
                                        cwd=ROOT, timeout=60).returncode,81)
        wal = Path(str(self.path)+"-wal")
        self.assertGreater(wal.stat().st_size,32+4096*2)
        return wal.read_bytes()

    def verify_state(self, path, committed):
        with Store(path,epoch=16,fanout=8,cache_kib=32) as db:
            last = 64+2048 if committed else 64
            self.assertEqual(db.head(),last)
            self.assertEqual(db.range(64), [(i,i) for i in range(64)])
            if committed:
                want = {j%111:-j for j in range(2048)}
                self.assertEqual(db.range(last),sorted(want.items()))
            db.audit(deep=True)
            self.assertEqual(db.put(64,32,-99),last+1)

    def test_dirty_cache_spill_before_commit(self):
        self.crash("precommit")
        self.verify_state(self.path,False)

    def test_truncated_wal_on_disposable_copies(self):
        image = self.crash("committed")
        page_size = int.from_bytes(image[8:12],"big")
        for cutoff in (0, 12, 32, 43, 32+24+page_size, len(image)//2,
                       len(image)-page_size, len(image)-1, len(image)):
            with self.subTest(cutoff=cutoff):
                other = self.root/("partial"+str(cutoff)+".db")
                shutil.copyfile(self.path,other)
                Path(str(other)+"-wal").write_bytes(image[:cutoff])
                self.verify_state(other,cutoff==len(image))

    def test_multi_process_writers_while_read_snapshot_open(self):
        def launch(i):
            result = subprocess.run([sys.executable,"-c", """
from euler import Store
import sys
with Store(sys.argv[1],epoch=16,fanout=8,cache_kib=32) as s:
    for j in range(32):
        k = 1000+int(sys.argv[2])*32+j
        v = s.put(64,k,-k)
        print(v,k)
""",str(self.path),str(i)],capture_output=True,text=True,timeout=60,cwd=ROOT,check=True)
            return [tuple(map(int,r.split())) for r in result.stdout.splitlines()]
        with Store(self.path,epoch=16,fanout=8) as db:
            with db.stream(64) as active:
                self.assertEqual(next(active),(0,0))
                with ThreadPoolExecutor(4) as ex:
                    pairs = sorted(pair for group in ex.map(launch,range(4)) for pair in group)
                self.assertEqual(db.head(),64)
                self.assertEqual(len(list(active)),63)
            self.assertEqual([v for v,_ in pairs],list(range(65,193)))
            for v,k in pairs:
                self.assertEqual(db.get(v,k),-k)
            db.audit(deep=True)

    def test_full_database_rollback(self):
        with Store(self.path,epoch=16,fanout=8,cache_kib=32) as db:
            pages = db.db.execute("PRAGMA page_count").fetchone()[0]
            cap = db.db.execute(f"PRAGMA max_page_count={pages+1}").fetchone()[0]
            self.assertEqual(cap,pages+1)
            with self.assertRaises(sqlite3.OperationalError) as err:
                db.write([(64 if j==0 else -1, j, -j) for j in range(2048)])
            self.assertEqual(err.exception.sqlite_errorcode,sqlite3.SQLITE_FULL)
            self.assertEqual(db.head(),64)
        self.verify_state(self.path,False)

if __name__ == "__main__":
    unittest.main()
