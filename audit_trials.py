"""Verify per-stage journals, compute aggregate timing and optionally remove owned scratch DB."""
import argparse
import json
import math
import random
import shutil
from pathlib import Path
from datetime import datetime

HERE=Path(__file__).resolve().parent
KINDS=("get","short","full")
PHASES=("first","repeat")
NAMES=("cow","euler","lmdb")


def must(ok, msg):
    if not ok:
        raise ValueError(msg)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def save(path,obj):
    tmp=path.with_suffix(".new")
    tmp.write_text(json.dumps(obj,indent=2)+"\n",encoding="utf8")
    tmp.replace(path)


def count_answers(cfg,index):
    # An independent closed form. The key domain is a prefix after insertion
    # from empty, the entire domain on replacement, then a shrinking suffix.
    rng=random.Random(cfg["seed"]+65537*index)
    total=0
    d=cfg["domain"]
    for j in range(cfg["questions"]):
        v=rng.randint(1,cfg["n"])
        key=rng.randrange(d)
        cycle,position=divmod((v-1)//cfg["lanes"],d)
        left,right=[(0,position),(0,d-1),(position+1,d-1)][cycle%3]
        if j%2:
            total+=int(left<=key<=right)
        elif j%4==2:
            total+=max(0,min(key+8,right)-max(key,left)+1)
        else:
            total+=right-left+1
    return total


def distribution(ns):
    xs=sorted(ns)
    m=len(xs)
    must(m>0 and xs[0]>0,"invalid durations")
    return dict(calls=m,total_ns=sum(xs),
                p50_us=round((xs[(m-1)//2]+xs[m//2])/2000,2),
                p95_us=round(xs[(95*m-1)//100]/1000,2),
                p99_us=round(xs[(99*m-1)//100]/1000,2))


def analyze(folder,name):
    plan=read(folder/"plan.json")
    cfg=plan["config"]
    state=read(folder/(name+".json"))
    must(plan["order"]==list(NAMES) and state["backend"]==name,"backend")
    must(state["phase"] in ("checked","done"),"engine not finished")
    n=cfg["n"]
    must(n==(32768 if cfg["smoke"] else 40_000_000),"scale")
    must(state["written"]==n and state["read_passes"]==cfg["samples"],"incomplete experiment")
    data=[json.loads(line) for line in (folder/(name+".jsonl")).read_text(encoding="utf8").splitlines()]
    w=math.ceil(n/cfg["tranche"])
    must(len(data)==w+cfg["samples"],"unexpected section count")
    writes=data[:w]
    probes=data[w:]
    limit=cfg["reserve_mib"]*2**20
    for j,r in enumerate(writes):
        start=j*cfg["tranche"]
        end=min(n,start+cfg["tranche"])
        must(r["phase"]=="write" and r["start"]==start and r["end"]==end,"coverage")
        must(len(r["commit_ns"])==math.ceil((end-start)/cfg["group"]),"batch count")
        must(r["recovery_queries"]==8 and r["new_nodes"]>=0,"reopen count")
        must(min(r["free_before"],r["free_after"])>=limit,"volume reserve")
        b=r["storage"]
        must(b["active_bytes"]==b["active_pages"]*b["page_size"],"page bytes")
        must(b["active_pages"]<=b["high_water_pages"],"unused pages")
        if name!="lmdb":
            must(b["active_pages"]+b["free_pages"]==b["high_water_pages"],"SQLite freelist")
        must(r["session_ns"]>=sum(r["commit_ns"])+r["sync_ns"],"time accounting")
    storage=writes[-1]["storage"]
    must(storage==state["storage"],"checkpoint footprint mismatch")
    active=storage["active_bytes"]
    must(cfg["smoke"] or active>plan["ram"],"below RAM threshold")
    nodes=sum(r["new_nodes"] for r in writes)
    if name=="lmdb":
        must(1+n+nodes==storage["entries"],"LMDB entry count")
    total=0
    for j,r in enumerate(probes):
        must(r["phase"]=="probe" and r["sample"]==j,"wrong sample")
        expected=count_answers(cfg,j)
        total+=expected
        for phase in PHASES:
            must(expected==r[phase]["records"],"incorrect result size")
            for k,frac in zip(KINDS,(2,4,4)):
                must(len(r[phase]["times"][k])==cfg["questions"]//frac,"timing count")
    stats={ph:{k:distribution([x for r in probes for x in r[ph]["times"][k]])
               for k in KINDS} for ph in PHASES}
    batch=distribution([t for r in writes for t in r["commit_ns"]])
    landed=batch["total_ns"]+sum(r["sync_ns"] for r in writes)
    wall=sum(r["session_ns"] for r in writes)
    reopen=sum(r["open_ns"]+r["close_ns"] for r in writes)
    return dict(backend=name,status="smoke" if cfg["smoke"] else "PASS",
                versions=n,storage=storage,ram=plan["ram"],new_nodes=nodes,
                first_reading_above_ram=next((r["end"] for r in writes
                                             if r["storage"]["active_bytes"]>plan["ram"]),None),
                threshold_ratio=round(active/plan["ram"],4),start=data[0]["at"],end=data[-1]["finished"],
                commit=batch,write_plus_sync_ns=landed,write_per_s=round(1e9*n/landed,2),
                write_session_per_s=round(n*1e9/wall,2),write_session_ns=wall,
                initial_open_and_close_ns=reopen,recovery_ns=sum(r["recovery_ns"] for r in writes),
                recovered_full_ranges=8*w,write_sessions=w,
                queries=stats,checked=2*cfg["questions"]*cfg["samples"],
                records_per_pass=total,minimum_sampled_free=min(r["free_after"] for r in data),
                peak_sampled_file_size=max(r["sampled_peak"] for r in writes))


def release(folder,name,summary):
    """Release only files in the named local benchmark directory after verification."""
    label=folder.name
    must(label.isascii() and label.isalnum(),"invalid label")
    must(folder.resolve()==HERE/"reports"/label,"outside report directory")
    must(read(folder/"plan.json")["label"]==label,"wrong label")
    path=HERE/"out"/label/(name+".db")
    must(path.resolve()==path and not path.is_symlink(),"unexpected database path")
    state=read(folder/(name+".json"))
    must(state["phase"]=="checked","not a completed scratch database")
    if name=="lmdb":
        must({p.name for p in path.iterdir()}=={"lock.mdb","data.mdb"},"unexpected files")
        files=[path/"data.mdb",path/"lock.mdb"]
    else:
        files=[path]
        must(all(not Path(str(path)+suffix).exists() for suffix in
                 ("-wal","-shm","-journal")),"database open")
    must(all(p.resolve()==p and p.is_file() and not p.is_symlink() for p in files),
         "unexpected links or files")
    must(files[0].stat().st_size>=summary["storage"]["active_bytes"],"wrong DB length")
    for p in files:
        p.unlink()
    if name=="lmdb":
        path.rmdir()
    state.update(phase="done",released=True,free_after_release=shutil.disk_usage(path.parent).free)
    save(folder/(name+".json"),state)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    parser.add_argument("backend",choices=[*NAMES,"all"])
    parser.add_argument("--release",action="store_true",help="release this checked, closed benchmark DB")
    a=parser.parse_args()
    if a.backend=="all":
        must(not a.release,"release must identify a single backend")
        results=[analyze(a.folder,k) for k in NAMES]
        for r in results:
            must(read(a.folder/(r["backend"]+".summary.json"))==r,"summary differs")
        print("Verified all three journals")
    else:
        r=analyze(a.folder,a.backend)
        save(a.folder/(a.backend+".summary.json"),r)
        if a.release:
            release(a.folder,a.backend,r)
        print(json.dumps({k:r[k] for k in ("backend","status","versions","storage",
                    "first_reading_above_ram","write_per_s","checked","records_per_pass")}))
