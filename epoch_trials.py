"""Durable, offline SSD trials with a planned close/reopen every five workload cycles.

Each invocation does one self-contained operation: init, write one tranche,
read one sample, summarize or release a finished database. Never starts a
daemon. The test directories are local to the current checkout. Use a new
trial directory if any recorded checkpoint differs from the database.
"""
import sys
import os
from pathlib import Path

def offline(event,args):
    if event.startswith("socket.") or event in ("subprocess.Popen","os.system"):
        raise PermissionError("offline trial")

if __name__=="__main__":
    sys.addaudithook(offline)
    if sys.flags.isolated:
        sys.path.insert(0,str(Path(__file__).resolve().parent))
        if os.environ.get("EULER_LMDB_PATH"):
            sys.path.append(os.environ["EULER_LMDB_PATH"])

import argparse
import json
import random
import sqlite3
import lmdb
import platform
import shutil
from datetime import datetime
from types import SimpleNamespace
from fullscale import run, memory, stamp, ns, ensure_space, usage, save, check_one, percentiles, operation
from external_bench import answer

ROOT=Path(__file__).resolve().parent
MIB=2**20
N=40_000_000
GROUP=1024
TRANCHE=64*128*3*5
NAMES=("cow","euler","lmdb")


def check(ok,what):
    if not ok:
        raise RuntimeError(what)


def write_piece(s,name,cfg,lo,hi,folder):
    if name=="lmdb":
        with s.env.begin() as tx:
            previous,old_nodes,_=s._meta(tx)
    else:
        previous=s.head()
        old_nodes=s.db.execute("select coalesce(max(id),0) from nodes").fetchone()[0]
    check(previous==lo,("unexpected start",previous,lo))
    times=[]
    peak=0
    for j in range(lo+1,hi+1,cfg.group):
        last=min(hi,j+cfg.group-1)
        ops=[operation(v,cfg.lanes,cfg.domain) for v in range(j,last+1)]
        start=ns()
        ids=s.write(ops)
        times.append(ns()-start)
        check(ids==list(range(j,last+1)),"nonconsecutive IDs")
        if len(times)%16==1 or last==hi:
            ensure_space(folder,cfg.reserve_mib*MIB)
            peak=max(peak,sum(s.sizes().values()))
    start=ns()
    check(s.checkpoint()[0]==0,"checkpoint busy")
    sync=ns()-start
    end_state=usage(s,name)
    if name=="lmdb":
        with s.env.begin() as tx:
            head,nodes,_=s._meta(tx)
            check(head==hi and tx.stat()["entries"]==1+hi+nodes,"lmdb entry count")
            new_nodes=nodes-old_nodes
    else:
        db=s.db
        check(s.head()==hi,"wrong SQL head")
        c=db.execute("select count(*) from versions where id>? and id<=?", (lo,hi)).fetchone()[0]
        check(c==hi-lo,"incomplete version range")
        new_nodes=db.execute("select count(*) from nodes where id>?",(old_nodes,)).fetchone()[0]
        if name=="euler":
            count=db.execute("select count(*) from intervals where seg>=? and seg<?",
                             (lo//cfg.epoch,hi//cfg.epoch)).fetchone()[0]
            check(count==hi-lo,"incomplete epoch")
    return dict(start=lo,end=hi,commit_ns=times,sync_ns=sync,
                sampled_peak=peak,storage=end_state,new_nodes=new_nodes,
                tree_io=[s.tree.reads,s.tree.writes])


def probe(s,name,cfg,lo,hi):
    # Query unrelated old and current versions after every close/reopen.
    rng=random.Random(1+lo)
    versions=[lo+1,hi-1,hi]+[rng.randint(1,hi) for _ in range(5)]
    for v in versions:
        got=s.range(v,0,cfg.domain-1)
        want=[(k,val) for k in range(cfg.domain)
              if (val:=answer(v,k,cfg.lanes,cfg.domain)) is not None]
        check(got==want,("recovery mismatch",name,v))
    return len(versions)


def requests(cfg,i):
    rng=random.Random(cfg.seed+65537*i)
    return [(rng.randint(1,cfg.n),rng.randrange(cfg.domain),
             ("full","get","short","get")[j%4]) for j in range(cfg.questions)]


def sample(s,cfg,i):
    work=requests(cfg,i)
    result={}
    for phase in ("first","repeat"):
        t={k:[] for k in ("get","full","short")}
        total=sum(check_one(s,v,k,kind,cfg,t) for v,k,kind in work)
        result[phase]=dict(times=t,records=total)
    return result


def read(p):
    return json.loads(p.read_text(encoding="utf8"))


def append(p,r):
    with p.open("a",encoding="utf8") as f:
        f.write(json.dumps(r,separators=(",",":"))+"\n")
        f.flush()
        os.fsync(f.fileno())


def launch(label,smoke):
    check(label.isalnum() and label.isascii(),"bad run label")
    root=ROOT/"out"/label
    target=ROOT/"reports"/label
    root.mkdir(exist_ok=False,parents=True)
    target.mkdir(exist_ok=False,parents=True)
    cfg=dict(smoke=smoke,n=32768 if smoke else N,epoch=64,lanes=64,fanout=32,
             domain=128,group=GROUP,cache=32768,map_mib=128 if smoke else 36864,
             tranche=16384 if smoke else TRANCHE,questions=128 if smoke else 4096,
             samples=2 if smoke else 8,seed=4099,reserve_mib=1024 if smoke else 10240)
    free=ensure_space(root,cfg["reserve_mib"]*MIB,cfg["map_mib"]*MIB)
    save(target/"plan.json",dict(label=label,config=cfg,started=stamp(),
                order=list(NAMES),ram=memory(),initial_free=free,system=platform.system(),
                python=platform.python_version(),sqlite=sqlite3.sqlite_version,
                lmdb=lmdb.__version__,liblmdb=lmdb.version()))
    for name in NAMES:
        save(target/(name+".json"),dict(backend=name,phase="write",written=0,read_passes=0))
    print("initialized",label,flush=True)


def advance(label,name):
    check(label.isalnum() and label.isascii(),"bad run label")
    folder=ROOT/"out"/label
    target=ROOT/"reports"/label
    plan=read(target/"plan.json")
    cfg=SimpleNamespace(**plan["config"])
    check(plan["label"]==label and plan["ram"]==memory(),"changed host")
    for prev in NAMES[:NAMES.index(name)]:
        check(read(target/(prev+".json"))["phase"]=="done","another DB incomplete")
    stage=target/(name+".json")
    state=read(stage)
    path=folder/(name+".db")
    check(state["backend"]==name and not path.is_symlink(),"invalid path")
    phase=state["phase"]
    if phase=="done":
        print("done",name)
        return
    check(phase in ("write","probe"),"not runnable")
    lo=state["written"]
    check((lo==0 and not path.exists()) or (lo>0 and path.exists()),"unexpected files")
    free=ensure_space(folder,cfg.reserve_mib*MIB,cfg.map_mib*MIB if name=="lmdb" and lo==0 else 0)
    t=ns()
    when=stamp()
    with run(path,name,cfg,plan["ram"]) as s:
        opened=ns()-t
        if phase=="write":
            hi=min(lo+cfg.tranche,cfg.n)
            rec=write_piece(s,name,cfg,lo,hi,folder)
        else:
            check(usage(s,name)==state["storage"],"changed database")
            idx=state["read_passes"]
            rec=sample(s,cfg,idx)
            rec["sample"]=idx
        close_time=ns()
    closed=ns()-close_time
    if phase=="write":
        start=ns()
        with run(path,name,cfg,plan["ram"]) as s:
            check(usage(s,name)==rec["storage"],"reopened footprint")
            rec["recovery_queries"]=probe(s,name,cfg,lo,hi)
        rec["recovery_ns"]=ns()-start
        state["written"]=hi
        state["storage"]=rec["storage"]
        if hi==cfg.n:
            state["phase"]="probe"
    else:
        state["read_passes"]+=1
        if state["read_passes"]==cfg.samples:
            state["phase"]="checked"
    rec.update(phase=phase,at=when,finished=stamp(),open_ns=opened,close_ns=closed,
               session_ns=ns()-t,free_before=free,free_after=shutil.disk_usage(folder).free)
    append(target/(name+".jsonl"),rec)
    save(stage,state)
    print(state["phase"],name,state["written"],state["read_passes"],
          state["storage"]["active_bytes"],rec["finished"],flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("label")
    parser.add_argument("action",choices=["init","smoke",*NAMES])
    a=parser.parse_args()
    if a.action in ("init","smoke"):
        launch(a.label,a.action=="smoke")
    else:
        advance(a.label,a.action)
