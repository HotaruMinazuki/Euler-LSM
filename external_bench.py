"""Out-of-core capable paired benchmark with an analytic, constant-history oracle.

The default is a small validation run. --require-external fails the acceptance
check if any database's used length is <= physical RAM. No media type inferred.
"""
import argparse
import ctypes
import json
import os
import platform
import random
import shutil
import sqlite3
import struct
import tempfile
from pathlib import Path
from time import perf_counter_ns as ns

from bench import pct
from euler import Store


def memory():
    if os.name == "nt":
        status = ctypes.create_string_buffer(64)
        struct.pack_into("<I",status,0,64)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            raise OSError("RAM detection failed")
        return struct.unpack_from("<Q",status,8)[0]
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def operation(v, lanes, domain):
    turn = (v-1)//lanes
    return max(0,v-lanes), turn%domain, (None if turn//domain%3==2 else -v)


def answer(v, key, lanes, domain):
    turn = (v-1)//lanes
    delta = (turn-key)%domain
    earlier = v-delta*lanes
    return None if earlier<=0 else operation(earlier,lanes,domain)[2]


def run(target, name, cfg, ram_bytes):
    if name == "lmdb":
        from lmdb_adapter import LmdbStore
        engine = LmdbStore(target,fanout=cfg.fanout,map_mib=cfg.map_mib)
    else:
        engine = Store(target,epoch=cfg.epoch,fanout=cfg.fanout,backend=name,cache_kib=cfg.cache)
    return engine


def measure(target,name,cfg,ram_bytes):
    commits = 0
    peak = 0
    with run(target,name,cfg,ram_bytes) as s:
        for j in range(1,cfg.n+1,cfg.group):
            end = min(cfg.n,j+cfg.group-1)
            changes = [operation(v,cfg.lanes,cfg.domain) for v in range(j,end+1)]
            start = ns()
            ids = s.write(changes)
            commits += ns()-start
            if ids[0]!=j or ids[-1]!=end or len(ids)!=len(changes):
                raise RuntimeError("id mismatch")
            if ((j-1)//cfg.group)%64==0 or end==cfg.n:
                peak = max(peak,sum(s.sizes().values()))
                if shutil.disk_usage(target.parent).free < cfg.reserve_mib*2**20:
                    raise OSError("insufficient disk space to continue")
        start = ns()
        if s.checkpoint()[0]:
            raise OSError("busy checkpoint")
        sync = ns()-start
        files = s.sizes()
    rng = random.Random(cfg.seed)
    gets,scans = [],[]
    with run(target,name,cfg,ram_bytes) as s:
        for i in range(cfg.queries):
            v = rng.randint(1,cfg.n)
            key = rng.randrange(cfg.domain)
            if i%2:
                t = ns()
                actual = s.get(v,key)
                gets.append(ns()-t)
                want = answer(v,key,cfg.lanes,cfg.domain)
            else:
                l,r = (0,cfg.domain-1) if i%4==0 else (key,min(key+8,cfg.domain-1))
                t = ns()
                actual = s.range(v,l,r)
                scans.append(ns()-t)
                want = [(k,x) for k in range(l,r+1)
                        if (x:=answer(v,k,cfg.lanes,cfg.domain)) is not None]
            if actual!=want:
                raise ValueError((name,i,v,key,actual,want))
        counts = s.audit()
    used = counts.get("allocated_bytes",files["main"])
    return dict(backend=name,versions=cfg.n,answers=cfg.queries,
                writes_per_s=round(cfg.n*1e9/(commits+sync),2),
                sampled_peak_file_bytes=peak,files=files,counts=counts,
                used_bytes=used,exceeds_host_ram=used>ram_bytes,
                get=pct(gets),scan=pct(scans),sync_ms=round(sync/1e6,2))


def main():
    p = argparse.ArgumentParser()
    for k,default in dict(n=32768,domain=128,lanes=64,epoch=64,fanout=32,cache=128,
                          group=64,queries=1024,seed=4099,map_mib=256,reserve_mib=768).items():
        p.add_argument("--"+k.replace("_","-"),type=int,default=default)
    p.add_argument("--root",type=Path,default=Path("."))
    p.add_argument("--out",type=Path,default=Path("reports/external.json"))
    p.add_argument("--require-external",action="store_true")
    p.add_argument("--backends",default="cow,lmdb,euler")
    cfg = p.parse_args()
    if min(cfg.n,cfg.lanes,cfg.domain,cfg.group)<1 or cfg.queries<2:
        p.error("positive scale and at least two queries required")
    ram = memory()
    candidates = cfg.backends.split(",")
    size = shutil.disk_usage(cfg.root).free
    reserve = cfg.reserve_mib*2**20
    if size<reserve or ("lmdb" in candidates and size<reserve+cfg.map_mib*2**20):
        p.error("volume lacks reserve for configured map")
    if cfg.require_external and (size<=ram+reserve or
                                ("lmdb" in candidates and cfg.map_mib*2**20<=ram)):
        p.error("volume or map too small for a dataset larger than RAM")
    random.Random(cfg.seed).shuffle(candidates)
    data = dict(physical_ram=ram,sqlite=sqlite3.sqlite_version,system=platform.system(),
                config={k:v for k,v in vars(cfg).items() if k not in ("root","out")},
                samples=[])
    for name in candidates:
        with tempfile.TemporaryDirectory(dir=cfg.root) as folder:
            sample = measure(Path(folder)/"run.db",name,cfg,ram)
        print(json.dumps(sample),flush=True)
        data["samples"].append(sample)
        cfg.out.write_text(json.dumps(data,indent=2)+"\n",encoding="utf8")
    if cfg.require_external and not all(t["exceeds_host_ram"] for t in data["samples"]):
        raise SystemExit("Not all databases exceeded physical RAM")

if __name__=="__main__":
    main()
