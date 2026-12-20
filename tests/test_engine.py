import itertools
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest

from euler import Store, LIMIT, OFFSET, compile_forest


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name)/"store.sqlite")

    def test_branch_delete_and_boundary(self):
        for epoch in (1, 3, 16):
            with Store(self.path+str(epoch), epoch=epoch, fanout=4) as s:
                x = s.put(0, LIMIT, -OFFSET)
                y = s.put(x, 0, OFFSET-1)
                z = s.delete(s.clone(x), LIMIT)
                b = s.delete(x, 0)
                self.assertEqual(s.range(y), [(0, OFFSET-1), (LIMIT, -OFFSET)])
                self.assertEqual(s.range(y, LIMIT, LIMIT), [(LIMIT, -OFFSET)])
                self.assertEqual(s.range(b), s.range(x))
                self.assertEqual(s.range(z), [])
                self.assertEqual(s.range(y, LIMIT, 0), [])
                self.assertEqual(s.get(0, 0), None)
                self.assertEqual(s.head(), 4)
                for bad in (-1, LIMIT+1, True, None, 0.0):
                    with self.assertRaises(ValueError):
                        s.put(x, bad, 1)
                for bad in (OFFSET, -OFFSET-1, True, None, 0.0):
                    with self.assertRaises(ValueError):
                        s.put(x, 9, bad)
                with self.assertRaises(KeyError):
                    s.range(99, 9, 8)
                with self.assertRaises(KeyError):
                    s.write([(y, 4, 5), (55, 3, 5)])
                self.assertEqual(s.head(), 4)
                s.audit(deep=True)

    def test_epoch_forest_exhaustive(self):
        # All ordered four-version forests, two keys and value/tombstone.
        n = 4
        choices = list(itertools.product((0, 1), (None, 7)))
        for parents in itertools.product(*(range(i) for i in range(1,n+1))):
            for changes in itertools.product(choices, repeat=n):
                batch = [(v, parents[v-1], *changes[v-1]) for v in range(1,n+1)]
                ticks, intervals = compile_forest(batch)
                self.assertLessEqual(len(intervals), 2*n)
                self.assertEqual(sorted(t for t, _ in ticks), list(range(n)))
                for t, v in ticks:
                    expected = {}
                    while v:
                        _, v, key, val = batch[v-1]
                        expected.setdefault(key, val)
                    rows = [(k, x) for k, l, h, x in intervals if l <= t < h]
                    self.assertEqual(sorted(rows), sorted(expected.items()))

    def test_oracle_forks_and_recovery(self):
        for backend in ("euler", "cow", "sqlite", "tour"):
            for epoch in (3, 17):
                path = self.path+backend+str(epoch)
                opts = dict(epoch=epoch, fanout=5, backend=backend)
                states = [{}]
                rng = random.Random(9327)
                for round_no in range(3):
                    with Store(path, **opts) as s:
                        for _ in range(197):
                            p = len(states)-1 if rng.random() < .8 else rng.randrange(len(states))
                            k = rng.choice((0, LIMIT, rng.randrange(64), rng.randrange(1<<64)))
                            val = rng.choice((None, rng.randrange(-OFFSET, OFFSET)))
                            m = states[p].copy()
                            if val is None:
                                m.pop(k, None)
                                v = s.delete(p, k)
                            else:
                                m[k] = val
                                v = s.put(p, k, val)
                            self.assertEqual(v,len(states))
                            states.append(m)
                            self.assertEqual(s.get(v,k), m.get(k))
                            self.assertEqual(s.range(p), sorted(states[p].items()))
                            old = rng.randrange(v+1)
                            lo, hi = sorted([rng.randrange(50), rng.randrange(80)])
                            expected = sorted((a,b) for a,b in states[old].items() if lo<=a<=hi)
                            self.assertEqual(s.range(old,lo,hi), expected)
                        s.audit(deep=True)
                        self.assertEqual(s.checkpoint()[0],0)
                with Store(path, **opts) as s:
                    for v, m in enumerate(states):
                        self.assertEqual(s.range(v), sorted(m.items()))
                with self.assertRaises(ValueError):
                    Store(path, epoch=epoch+1, fanout=5, backend=backend)

    def test_delete_shrink_rebranch(self):
        for order in (4, 7, 12):
            with Store(self.path+str(order), epoch=8, fanout=order, cache_kib=64) as s:
                keys = list(range(257))
                random.Random(99).shuffle(keys)
                start = s.write([(0 if i==0 else -1, k, k) for i,k in enumerate(keys)])[-1]
                last = s.write([(start if i==0 else -1,k,None) for i,k in enumerate(keys)])[-1]
                self.assertEqual(s.range(last), [])
                self.assertEqual(s.range(start), [(k,k) for k in range(257)])
                for k in range(32):
                    b = s.delete(start,k)
                    self.assertEqual(s.get(b,k), None)
                    self.assertEqual(s.get(start,k), k)
                s.audit(deep=True)
                with s.stream(start) as it:
                    self.assertEqual(next(it), (0,0))
                self.assertEqual(s.get(start, 100), 100)

    def test_abrupt_exit_at_publish_boundaries(self):
        script = """
from euler import Store
import os,sys
def fault(name):
    if name==sys.argv[2]:
        os._exit(77)
with Store(sys.argv[1], epoch=4, fanout=4, fault=fault) as s:
    s.write([(4,1,91),(-1,2,None),(-1,3,93),(-1,4,94)])
"""
        for name in ("append", "promote", "intervals", "seal", "precommit", "committed"):
            path = self.path+name
            with Store(path,epoch=4,fanout=4) as s:
                s.write([(0,1,1),(-1,2,2),(-1,3,3),(-1,4,4)])
            child = subprocess.run([sys.executable, "-c", script, path, name], timeout=20,
                                   cwd=Path(__file__).resolve().parents[1])
            self.assertEqual(child.returncode, 77)
            with Store(path,epoch=4,fanout=4) as s:
                self.assertEqual(s.head(), 8 if name=="committed" else 4)
                self.assertEqual(s.range(4), [(i,i) for i in range(1,5)])
                if name=="committed":
                    self.assertEqual(s.range(8), [(1,91),(3,93),(4,94)])
                self.assertEqual(s.put(4,0,73),9 if name=="committed" else 5)
                s.audit(deep=True)

    def test_writer_reader_locking(self):
        opts = dict(epoch=8, fanout=8)
        with Store(self.path, **opts) as s:
            s.write([(0,0,0),(-1,1,1)])
        barrier = threading.Barrier(6, timeout=30)
        def worker(i):
            with Store(self.path, **opts) as s:
                result = []
                barrier.wait()
                if i < 3:
                    for n in range(55):
                        k = 2+i*55+n
                        v = s.put(2,k,-k)
                        result.append((v,k))
                else:
                    for _ in range(240):
                        self.assertEqual(s.range(2),[(0,0),(1,1)])
                        v = s.head()
                        if v>2:
                            rows = s.range(v)
                            self.assertEqual(len(rows),3)
                            self.assertEqual(rows[-1][0],-rows[-1][1])
                return result
        with Store(self.path,**opts) as pinned, pinned.stream(2) as it:
            self.assertEqual(next(it), (0,0))
            with ThreadPoolExecutor(6) as pool:
                pairs = sorted(itertools.chain.from_iterable(pool.map(worker,range(6))))
            self.assertEqual(list(it), [(1,1)])
            self.assertEqual(pinned.head(), 2)
        self.assertEqual([v for v,_ in pairs],list(range(3,168)))
        with Store(self.path, **opts) as s:
            for v,k in pairs:
                self.assertEqual(s.get(v,k),-k)
            s.audit(deep=True)

if __name__ == "__main__":
    unittest.main()
