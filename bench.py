"""Paired file-backed workload. The oracle and DB consumer run outside each timing."""
import argparse
import json
import platform
import random
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from euler import Store, LIMIT, OFFSET

CLOCK = time.perf_counter_ns


def workload(seed, n, mode):
    rng = random.Random(seed)
    ops, states, queries = [], [{}], []
    for i in range(n):
        p = i
        if mode == "fork" and i and rng.random() < .33:
            p = rng.randrange(i+1)
        k = rng.randrange(160)
        val = rng.randrange(-OFFSET, OFFSET) if rng.random() < .8 else None
        if mode == "hot":
            k %= 8
        if mode == "erase":
            p = i
            k = i % 192
            val = None if i % 384 >= 192 else i
        s = states[p].copy()
        if val is None:
            s.pop(k,None)
        else:
            s[k] = val
        states.append(s)
        ops.append((p,k,val))
    for i in range(384):
        v = rng.randrange(n+1)
        k = rng.randrange(160)
        if i % 2:
            queries.append((v,k,None,states[v].get(k)))
        else:
            lo, hi = (0,LIMIT) if i % 4 == 0 else (k,k+10)
            queries.append((v,lo,hi,sorted((a,b) for a,b in states[v].items() if lo<=a<=hi)))
    return ops, queries


def pct(xs):
    ys = sorted(xs)
    return {"median_us": round(statistics.median(ys)/1000,2),
            "p95_us": round(ys[(95*len(ys)-1)//100]/1000,2)}


def run(path, backend, ops, queries, cfg):
    engine = Store
    if backend == "lmdb":
        from lmdb_adapter import LmdbStore
        engine = LmdbStore
    settings = dict(epoch=cfg.epoch, fanout=cfg.fanout, cache_kib=cfg.cache, backend=backend)
    commits, gets, ranges = [], [], []
    peak = 0
    with engine(path, **settings) as db:
        for start in range(0,len(ops),cfg.group):
            batch = ops[start:start+cfg.group]
            t = CLOCK()
            ids = db.write(batch)
            commits.append(CLOCK()-t)
            if ids != list(range(start+1,start+len(batch)+1)):
                raise ValueError("bad assigned IDs")
            peak = max(peak,sum(db.sizes().values()))
        nodes = (db.tree.reads,db.tree.writes)
        t = CLOCK()
        if db.checkpoint()[0]:
            raise RuntimeError("busy checkpoint")
        checkpoint = CLOCK()-t
        sizes = db.sizes()
    t = CLOCK()
    with engine(path, **settings) as db:
        reopen = CLOCK()-t
        for v,lo,hi,expected in queries:
            start = CLOCK()
            if hi is None:
                out = db.get(v,lo)
                gets.append(CLOCK()-start)
            else:
                out = db.range(v,lo,hi)
                ranges.append(CLOCK()-start)
            if out != expected:
                raise ValueError((backend,v,lo,hi))
        counts = db.audit()
    return dict(backend=backend, writes=len(ops), groups=len(commits),
                write_per_s=round(len(ops)*1e9/sum(commits),1),
                checkpoint_inclusive_per_s=round(len(ops)*1e9/(sum(commits)+checkpoint),1),
                group=pct(commits), get=pct(gets), range=pct(ranges),
                sampled_peak_bytes=peak, main_bytes=sizes["main"], rows=counts,
                reopen_ms=round(reopen/1e6,3), checkpoint_ms=round(checkpoint/1e6,3),
                logical_tree_reads_writes=nodes, answers_checked=len(queries))


def main():
    p = argparse.ArgumentParser()
    for opt, default in (("n",1024),("epoch",32),("fanout",24),("cache",256),
                         ("group",16),("seeds",3)):
        p.add_argument("--"+opt,type=int,default=default)
    p.add_argument("--out",default="reports/bench.json")
    p.add_argument("--modes",default="fork,chain,erase,hot")
    p.add_argument("--backends",default="euler,tour,cow,sqlite")
    cfg = p.parse_args()
    report = dict(config=vars(cfg), python=platform.python_version(),
                  os=platform.system(), sqlite=sqlite3.sqlite_version, samples=[])
    if "lmdb" in cfg.backends.split(","):
        import lmdb
        report["lmdb"] = lmdb.__version__
        report["liblmdb"] = lmdb.version()
    for seed in range(731,731+cfg.seeds):
        for mode in cfg.modes.split(","):
            work = workload(seed,cfg.n,mode)
            order = cfg.backends.split(",")
            random.Random(seed*17+len(mode)).shuffle(order)
            for backend in order:
                with tempfile.TemporaryDirectory(dir=".") as d:
                    row = run(Path(d)/"bench.db",backend,*work,cfg)
                row.update(mode=mode,seed=seed)
                report["samples"].append(row)
                print(mode,seed,backend,row["write_per_s"],flush=True)
                Path(cfg.out).write_text(json.dumps(report,indent=2)+"\n",encoding="utf8")

if __name__ == "__main__":
    main()
