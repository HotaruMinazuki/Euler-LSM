"""File-backed, fully persistent KV engine. No third-party dependencies.

Use one Store per worker. Versions are immutable integers, 0 is empty.
Changes are (parent, uint64 key, int64 value or None). A batch may refer
to earlier entries by ID; use parent=-1 to chain to the preceding entry.
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from pages import Pages

OFFSET = 1 << 63
LIMIT = (1 << 64) - 1
APP = 0x45554C31
FORMAT = 1

SCHEMA = [
    "CREATE TABLE config(epoch INTEGER, fanout INTEGER, backend TEXT)",
    """CREATE TABLE versions(
       id INTEGER PRIMARY KEY, parent INTEGER NOT NULL, k INTEGER NOT NULL,
       val INTEGER, base INTEGER NOT NULL, tick INTEGER NOT NULL, memo INTEGER,
       CHECK(parent>=0 AND parent<id))""",
    "CREATE TABLE nodes(id INTEGER PRIMARY KEY,body BLOB NOT NULL)",
    """CREATE TABLE intervals(
       seg INTEGER,k INTEGER,born INTEGER,stop INTEGER NOT NULL,val INTEGER,
       PRIMARY KEY(seg,k,born),CHECK(born<stop)) WITHOUT ROWID""",
    """CREATE TABLE tour(
       id INTEGER PRIMARY KEY, entry INTEGER NOT NULL, leave INTEGER NOT NULL,
       CHECK(entry<leave))""",
    "CREATE INDEX by_key ON versions(k,id DESC)",
    """CREATE TABLE snapshots(
       v INTEGER,k INTEGER,val INTEGER NOT NULL,PRIMARY KEY(v,k)) WITHOUT ROWID""",
]


def number(x, lo, hi):
    if type(x) is not int or not lo <= x <= hi:
        raise ValueError("integer outside API domain")
    return x


def encode(k):
    return number(k, 0, LIMIT) - OFFSET


def compile_forest(batch):
    """Emit entry times and half-open assignment intervals for one epoch.

    tick is local to one epoch. On leaving a subtree, restore the previous
    *assignment*, distinguishing a tombstone from no overlay at all.
    """
    children, edit = {}, {}
    first = batch[0][0]
    for v, p, k, val in batch:
        children.setdefault(p if p >= first else 0, []).append(v)
        edit[v] = (k, val)
    active, ticks, runs = {}, [], []
    todo = [(v, False, None) for v in reversed(children[0])]
    clock = 0
    while todo:
        v, leave, saved = todo.pop()
        k, val = edit[v]
        old = active.pop(k, None)
        if old is not None and old[0] < clock:
            runs.append((k, old[0], clock, old[1]))
        if leave:
            if saved is not None:
                active[k] = (clock, saved[1])
        else:
            todo.append((v, True, old))
            todo.extend((u, False, None) for u in reversed(children.get(v, ())))
            active[k] = (clock, val)
            ticks.append((clock, v))
            clock += 1
    if active or clock != len(batch):
        raise RuntimeError("invalid epoch forest")
    return ticks, sorted(runs)


class Store:
    def __init__(self, path, *, epoch=128, fanout=48, backend="euler",
                 cache_kib=1024, timeout=30, fault=None):
        number(epoch, 1, 65536)
        number(fanout, 4, 240)
        number(cache_kib, 32, 2**26)
        if backend not in ("euler", "tour", "cow", "sqlite"):
            raise ValueError("unknown backend")
        self.path = str(Path(path).resolve())
        self.epoch, self.fanout, self.backend = epoch, fanout, backend
        self.fault = fault or (lambda event: None)
        self.db = db = sqlite3.connect(self.path, isolation_level=None, timeout=timeout)
        try:
            if db.execute("PRAGMA application_id").fetchone()[0] not in (0, APP):
                raise ValueError("foreign database")
            if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise OSError("WAL unavailable")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA mmap_size=0")
            db.execute(f"PRAGMA cache_size=-{cache_kib}")
            db.execute("PRAGMA wal_autocheckpoint=256")
            with self._tx(True):
                if db.execute("PRAGMA application_id").fetchone()[0] == 0:
                    if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                        raise ValueError("nonempty foreign database")
                    for statement in SCHEMA:
                        db.execute(statement)
                    db.execute("INSERT INTO config VALUES(?,?,?)", (epoch, fanout, backend))
                    db.execute(f"PRAGMA application_id={APP}")
                    db.execute(f"PRAGMA user_version={FORMAT}")
                if db.execute("PRAGMA user_version").fetchone()[0] != FORMAT:
                    raise ValueError("incompatible format")
                if db.execute("SELECT * FROM config").fetchall() != [(epoch, fanout, backend)]:
                    raise ValueError("configuration mismatch")
            self.tree = Pages(db, fanout)
        except BaseException:
            db.close()
            raise

    @contextmanager
    def _tx(self, write=False):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def head(self):
        return self.db.execute("SELECT coalesce(max(id),0) FROM versions").fetchone()[0]

    def _version(self, v):
        number(v, 0, OFFSET-1)
        if not v:
            return (0, 0, None, 0, -1, 0)
        row = self.db.execute(
            "SELECT parent,k,val,base,tick,memo FROM versions WHERE id=?", (v,)).fetchone()
        if row is None:
            raise KeyError(v)
        return row

    def clone(self, v):
        # Contract assumes a known legal handle. Validation on access.
        return number(v, 0, OFFSET-1)

    def _patch(self, v, lo, hi):
        if not v:
            return {}
        p, k, val, base, tick, _ = self._version(v)
        seg = (v-1)//self.epoch
        if tick >= 0:
            return dict(self.db.execute(
                """SELECT k,val FROM intervals WHERE seg=? AND k BETWEEN ? AND ?
                   AND born<=? AND ?<stop ORDER BY k""", (seg, lo, hi, tick, tick)))
        changes = {}
        while True:
            if lo <= k <= hi:
                changes.setdefault(k, val)
            if p <= self.epoch*seg:
                break
            p, k, val, _, _, _ = self._version(p)
        return changes

    def _promote(self, v, row):
        if row[5] is not None:
            return row[5]
        root = row[3]
        # Drop only transient path copies created in this one promotion.
        boundary = self.db.execute("SELECT coalesce(max(id),0) FROM nodes").fetchone()[0]
        for k, val in sorted(self._patch(v, -OFFSET, OFFSET-1).items()):
            root = self.tree.change(root, k, val)
        keep = set()
        todo = [root]
        while todo:
            ref = todo.pop()
            if ref <= boundary or ref in keep:
                continue
            keep.add(ref)
            level, edges = self.tree.read(ref)
            if level:
                todo.extend(p for _, p in edges)
        garbage = [r for r in self.db.execute(
            "SELECT id FROM nodes WHERE id>?", (boundary,)) if r[0] not in keep]
        self.db.executemany("DELETE FROM nodes WHERE id=?", garbage)
        self.db.execute("UPDATE versions SET memo=? WHERE id=?", (root, v))
        self.fault("promote")
        return root

    def _seal(self, last):
        batch = self.db.execute("SELECT id,parent,k,val FROM versions WHERE id>? AND id<=?"
                                " ORDER BY id", (last-self.epoch, last)).fetchall()
        ticks, runs = compile_forest(batch)
        seg = (last-1)//self.epoch
        self.db.executemany("INSERT INTO intervals VALUES(?,?,?,?,?)",
                            ((seg, *r) for r in runs))
        self.fault("intervals")
        self.db.executemany("UPDATE versions SET tick=? WHERE id=?", ticks)
        self.fault("seal")

    def write(self, changes):
        """One durable group commit. Bad input rolls back the whole batch."""
        ids = []
        with self._tx(True):
            v = self.head()
            for parent, key, val in changes:
                if type(parent) is int and parent == -1 and ids:
                    parent = ids[-1]
                k = encode(key)
                if val is not None:
                    number(val, -OFFSET, OFFSET-1)
                if type(parent) is not int or not 0 <= parent <= v:
                    raise KeyError(parent)
                v += 1
                row = self._version(parent)
                base = 0
                if self.backend == "tour":
                    pivot = self._entry(parent)
                    self.db.execute("""UPDATE tour
                        SET entry=entry+CASE WHEN entry>? THEN 2 ELSE 0 END,
                            leave=leave+2 WHERE leave>?""", (pivot,pivot))
                    self.db.execute("INSERT INTO tour VALUES(?,?,?)",(v,pivot+1,pivot+2))
                elif self.backend == "sqlite":
                    self.db.execute(
                        "INSERT INTO snapshots SELECT ?,k,val FROM snapshots WHERE v=? AND k!=?",
                        (v, parent, k))
                    if val is not None:
                        self.db.execute("INSERT INTO snapshots VALUES(?,?,?)", (v, k, val))
                elif self.backend == "cow":
                    base = self.tree.change(row[3], k, val)
                elif parent and (parent-1)//self.epoch == (v-1)//self.epoch:
                    base = row[3]
                else:
                    base = self._promote(parent, row)
                self.db.execute("INSERT INTO versions VALUES(?,?,?,?,?,-1,NULL)",
                                (v, parent, k, val, base))
                ids.append(v)
                self.fault("append")
                if self.backend == "euler" and v % self.epoch == 0:
                    self._seal(v)
            self.fault("precommit")
        self.fault("committed")
        return ids

    def put(self, parent, key, value):
        number(value, -OFFSET, OFFSET-1)
        return self.write([(parent, key, value)])[0]

    def delete(self, parent, key):
        return self.write([(parent, key, None)])[0]

    def _entry(self, v):
        if not v:
            return 0
        return self.db.execute("SELECT entry FROM tour WHERE id=?", (v,)).fetchone()[0]

    def _scan(self, v, lo, hi):
        row = self._version(v)
        if lo > hi or v == 0:
            return
        if self.backend == "tour":
            t = self._entry(v)
            prev = None
            for k, val in self.db.execute(
                """SELECT x.k,x.val FROM versions x JOIN tour t ON t.id=x.id
                   WHERE x.k BETWEEN ? AND ? AND t.entry<=? AND ?<t.leave
                   ORDER BY x.k, x.id DESC""", (lo,hi,t,t)):
                if k != prev and val is not None:
                    yield k+OFFSET, val
                prev = k
            return
        if self.backend == "sqlite":
            for k, val in self.db.execute(
                "SELECT k,val FROM snapshots WHERE v=? AND k BETWEEN ? AND ? ORDER BY k",
                (v, lo, hi)):
                yield k+OFFSET, val
            return
        root = row[3]
        patch = {}
        if self.backend == "euler":
            if row[5] is not None:
                root = row[5]
            else:
                patch = self._patch(v, lo, hi)
        edits = iter(sorted(patch.items()))
        change = next(edits, None)
        for k, val in self.tree.scan(root, lo, hi):
            while change and change[0] < k:
                if change[1] is not None:
                    yield change[0]+OFFSET, change[1]
                change = next(edits, None)
            if change and change[0] == k:
                val = change[1]
                change = next(edits, None)
            if val is not None:
                yield k+OFFSET, val
        if change and change[1] is not None:
            yield change[0]+OFFSET, change[1]
        for k, val in edits:
            if val is not None:
                yield k+OFFSET, val

    @contextmanager
    def stream(self, v, lo=0, hi=LIMIT):
        """Consume this iterator inside the context, using a dedicated connection."""
        with self._tx():
            it = self._scan(v, encode(lo), encode(hi))
            try:
                yield it
            finally:
                it.close()

    def range(self, v, lo=0, hi=LIMIT):
        with self.stream(v, lo, hi) as it:
            return list(it)

    def get(self, v, key):
        with self.stream(v, key, key) as it:
            pair = next(it, None)
            return None if pair is None else pair[1]

    def checkpoint(self):
        return self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()

    def sizes(self):
        result = {}
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                result[suffix or "main"] = os.stat(self.path+suffix).st_size
            except FileNotFoundError:
                result[suffix] = 0
        return result

    def audit(self, *, deep=False):
        with self._tx():
            if self.db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("SQLite structural error")
            counts = {table: self.db.execute("SELECT count(*) FROM "+table).fetchone()[0]
                      for table in ("versions", "intervals", "nodes", "snapshots", "tour")}
            if self.backend == "tour" and counts["versions"] != counts["tour"]:
                raise RuntimeError("tour count")
            if counts["versions"] != self.head():
                raise RuntimeError("noncontiguous version IDs")
            if self.backend == "euler":
                sealed = self.head()//self.epoch*self.epoch
                if self.db.execute(
                    "SELECT 1 FROM versions WHERE (id<=?) != (tick>=0) LIMIT 1",
                    (sealed,)).fetchone():
                    raise RuntimeError("partial seal")
                if deep:
                    for first in range(1, sealed+1, self.epoch):
                        batch = self.db.execute(
                            "SELECT id,parent,k,val FROM versions WHERE id>=? AND id<? ORDER BY id",
                            (first, first+self.epoch)).fetchall()
                        ticks, runs = compile_forest(batch)
                        stored = self.db.execute(
                            "SELECT k,born,stop,val FROM intervals WHERE seg=? ORDER BY k,born",
                            ((first-1)//self.epoch,)).fetchall()
                        actual = self.db.execute(
                            "SELECT tick,id FROM versions WHERE id>=? AND id<? ORDER BY tick",
                            (first, first+self.epoch)).fetchall()
                        if stored != runs or ticks != actual:
                            raise RuntimeError("invalid Euler index")
            if deep:
                for ref, in self.db.execute(
                    "SELECT base FROM versions UNION SELECT memo FROM versions WHERE memo IS NOT NULL"):
                    self.tree.audit(ref)
            return counts
