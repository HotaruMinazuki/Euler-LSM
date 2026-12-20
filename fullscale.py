"""Paired sustained full-history benchmark. Run from the project directory.

Uses the original version operations and analytic oracle from external_bench.
Data is placed only in new private temporary directories. A completed sample
is persisted before these are released, so interruption between engines is OK.
"""
import argparse
import json
import os
import platform
import random
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

if __name__=="__main__":
    # The workload is local. Prevent network use before loading the engine.
    def offline(event, args):
        if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
            raise PermissionError("local benchmark does not use network or subprocesses")
    sys.addaudithook(offline)
    if sys.flags.isolated:
        sys.path.insert(0,str(Path(__file__).resolve().parent))
        if os.environ.get("EULER_LMDB_PATH"):
            sys.path.append(os.environ["EULER_LMDB_PATH"])

import lmdb
from external_bench import run, memory, operation, answer
from bench import pct

GiB = 1024**3
ns = time.perf_counter_ns


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def save(file, data):
    stage = file.with_suffix(".part")
    stage.write_text(json.dumps(data,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    os.replace(stage,file)


def log(folder, name, event, **data):
    entry = dict(time=stamp(),backend=name,event=event,**data)
    with (folder/"progress.jsonl").open("a",encoding="utf8") as stream:
        stream.write(json.dumps(entry)+"\n")
    print(json.dumps(entry),flush=True)


def usage(db, name):
    if name=="lmdb":
        s=db.env.stat()
        pages=s["branch_pages"]+s["leaf_pages"]+s["overflow_pages"]
        return dict(active_bytes=pages*s["psize"],active_pages=pages,page_size=s["psize"],
                    high_water_pages=db.env.info()["last_pgno"]+1,entries=s["entries"])
    dbh=db.db
    total,free,size=[dbh.execute("PRAGMA "+k).fetchone()[0]
                     for k in ("page_count","freelist_count","page_size")]
    return dict(active_bytes=(total-free)*size,active_pages=total-free,page_size=size,
                high_water_pages=total,free_pages=free)


def ensure_space(path, reserve, extra=0):
    remain=shutil.disk_usage(path).free
    if remain < reserve+extra:
        raise OSError("volume reserve reached")
    return remain


def check_one(s, v, k, kind, cfg, times):
    if kind=="get":
        start=ns()
        actual=s.get(v,k)
        times[kind].append(ns()-start)
        expected=answer(v,k,cfg.lanes,cfg.domain)
        count=int(actual is not None)
    else:
        lo,hi=(0,cfg.domain-1) if kind=="full" else (k,min(k+8,cfg.domain-1))
        start=ns()
        actual=s.range(v,lo,hi)
        times[kind].append(ns()-start)
        expected=[(x,y) for x in range(lo,hi+1)
                  if (y:=answer(v,x,cfg.lanes,cfg.domain)) is not None]
        count=len(actual)
    if actual!=expected:
        raise ValueError(("oracle mismatch",v,k,kind,actual,expected))
    return count


def percentiles(t):
    y=sorted(t)
    return {**pct(t),"p99_us":round(y[(len(t)*99-1)//100]/1000,2),
            "calls":len(t),"total_ns":sum(t)}


def execute(target,name,cfg,ram,folder):
    reserve=cfg.reserve_mib*2**20
    start_time=stamp()
    wall=ns()
    peak=0
    commits=[]
    log(folder,name,"open",free=ensure_space(target.parent,reserve,
        cfg.map_mib*2**20 if name=="lmdb" else 0))
    with run(target,name,cfg,ram) as s:
        report_at=0
        interval=262144
        for j in range(1,cfg.n+1,cfg.group):
            end=min(cfg.n,j+cfg.group-1)
            batch=[operation(i,cfg.lanes,cfg.domain) for i in range(j,end+1)]
            start=ns()
            ids=s.write(batch)
            commits.append(ns()-start)
            if ids!=list(range(j,end+1)):
                raise RuntimeError("nonconsecutive IDs")
            if len(commits)%16==1 or end==cfg.n:
                free=ensure_space(target.parent,reserve)
                peak=max(peak,sum(s.sizes().values()))
            if end>=report_at or end==cfg.n:
                log(folder,name,"progress",done=end,n=cfg.n,
                    elapsed_s=round((ns()-wall)/1e9,3),free=free,
                    active_bytes=usage(s,name)["active_bytes"])
                report_at=(end//interval+1)*interval
        start=ns()
        if s.checkpoint()[0]:
            raise RuntimeError("failed to sync")
        sync=ns()-start
        before=usage(s,name)
        files=s.sizes()
        peak=max(peak,sum(files.values()))
        logical_reads_writes=[s.tree.reads,s.tree.writes]
    write_wall=ns()-wall
    log(folder,name,"reopen",**before)
    rng=random.Random(cfg.seed)
    queries=[(rng.randint(1,cfg.n),rng.randrange(cfg.domain),("full","get","short","get")[j%4])
             for j in range(cfg.queries)]
    metrics={}
    t=ns()
    with run(target,name,cfg,ram) as s:
        reopen=ns()-t
        for phase in ("first","repeat"):
            times={k:[] for k in ("get","short","full")}
            records=0
            for v,k,kind in queries:
                records+=check_one(s,v,k,kind,cfg,times)
            metrics[phase]={k:percentiles(t) for k,t in times.items()}
            metrics[phase]["records"]=records
            log(folder,name,phase,checked=cfg.queries,records=records)
        log(folder,name,"audit_start")
        t=ns()
        counts=s.audit()
        audit=ns()-t
        after=usage(s,name)
        if before!=after or counts["versions"]!=cfg.n:
            raise RuntimeError("storage changed on recovery")
    return dict(backend=name,start=start_time,finish=stamp(),versions=cfg.n,
                checked=2*cfg.queries,queries=metrics,files=files,
                sampled_peak=peak,storage=before,logical_reads_writes=logical_reads_writes,
                audit_counts=counts,audit_s=round(audit/1e9,4),reopen_ms=round(reopen/1e6,3),
                writes_per_s=round(cfg.n*1e9/(sum(commits)+sync),2),
                wall_writes_per_s=round(cfg.n*1e9/write_wall,2),
                write_wall_s=round(write_wall/1e9,3),sync_ms=round(sync/1e6,3),
                commit=percentiles(commits),exceeds_ram=before["active_bytes"]>ram)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--root",type=Path,default=Path("."))
    p.add_argument("--smoke",action="store_true")
    cfg=p.parse_args()
    cfg.n=32768 if cfg.smoke else 40_000_000
    cfg.lanes=64
    cfg.domain=128
    cfg.epoch=64
    cfg.fanout=32
    cfg.cache=32768
    cfg.group=1024
    cfg.seed=4099
    cfg.map_mib=128 if cfg.smoke else 36864
    cfg.reserve_mib=1024 if cfg.smoke else 10240
    cfg.queries=512 if cfg.smoke else 32768
    cfg.out.mkdir(exist_ok=False,parents=True)
    ram=memory()
    order=["cow","lmdb","euler"]
    random.Random(cfg.seed).shuffle(order)
    params={k:v for k,v in vars(cfg).items() if k not in ("root","out")}
    report=dict(config=params,started=stamp(),physical_ram=ram,order=order,system=platform.system(),
                sqlite=sqlite3.sqlite_version,lmdb=lmdb.__version__,liblmdb=lmdb.version(),
                python=platform.python_version(),initial_free=shutil.disk_usage(cfg.root).free,
                samples=[],status="running")
    file=cfg.out/"results.json"
    save(file,report)
    for name in order:
        with tempfile.TemporaryDirectory(dir=cfg.root,prefix="bench-"+name+"-") as folder:
            sample=execute(Path(folder)/"data.db",name,cfg,ram,cfg.out)
            report["samples"].append(sample)
            save(file,report)
        log(cfg.out,name,"released",free=shutil.disk_usage(cfg.root).free)
    report["finished"]=stamp()
    report["status"]="smoke" if cfg.smoke else (
        "PASS" if all(s["exceeds_ram"] for s in report["samples"]) else "below_ram")
    save(file,report)
    if report["status"]=="below_ram":
        raise SystemExit("Not all active footprints exceeded RAM")


if __name__=="__main__":
    main()
