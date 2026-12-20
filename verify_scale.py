"""Audit recorded results and progress checkpoints independently of DB files."""
import argparse
import json
import math
import random
from pathlib import Path

GIB = 1 << 30


def require(value, what):
    if not value:
        raise ValueError(what)


def expected_records(cfg):
    # Reconstruct each sampled chain as sets of surviving residues, without using
    # the timed runner's answer(v,key,lanes,domain) formula.
    g = random.Random(cfg["seed"])
    n, lanes, domain = (cfg[k] for k in ("n","lanes","domain"))
    total = 0
    for i in range(cfg["queries"]):
        v = g.randint(1,n)
        k = g.randrange(domain)
        step = (v-1)//lanes
        cycle, last = divmod(step,domain)
        if cycle%3 == 0:
            left,right=0,last
        elif cycle%3 == 1:
            left,right=0,domain-1
        else:
            left,right=last+1,domain-1
        if i%2 == 1:
            total += int(left<=k<=right)
        elif i%4 == 2:
            total += max(0,min(k+8,right)-max(k,left)+1)
        else:
            total += max(0,right-left+1)
    return total


def verify(folder, smoke=False):
    d=json.loads((folder/"results.json").read_text(encoding="utf8"))
    c=d["config"]
    require(c["smoke"]==smoke and d["status"]==("smoke" if smoke else "PASS"),"status")
    require(c["n"]==(32768 if smoke else 40_000_000),"scale")
    expect_names=["cow","lmdb","euler"]
    random.Random(c["seed"]).shuffle(expect_names)
    require(d["order"]==expect_names==[x["backend"] for x in d["samples"]],"engine order")
    log=[json.loads(line) for line in (folder/"progress.jsonl").read_text(encoding="utf8").splitlines()]
    require([x["backend"] for x in log if x["event"]=="open"]==expect_names,"opens")
    require([x["backend"] for x in log if x["event"]=="released"]==expect_names,"releases")
    records=expected_records(c)
    ram=d["physical_ram"]
    total_queries=0
    crossings={}
    for s in d["samples"]:
        name=s["backend"]
        entries=[x for x in log if x["backend"]==name]
        ev=[x["event"] for x in entries if x["event"]!="progress"]
        require(ev==["open","reopen","first","repeat","audit_start","released"],"sequence")
        progress=[x for x in entries if x["event"]=="progress"]
        steps=[x["done"] for x in progress]
        require(steps==sorted(set(steps)) and steps[-1]==c["n"],"write checkpoints")
        require(min(x["free"] for x in progress)>=c["reserve_mib"]*(1<<20),"reserve")
        footprint=s["storage"]
        used=footprint["active_bytes"]
        require(used==footprint["active_pages"]*footprint["page_size"],"page accounting")
        require(used<=s["files"]["main"],"volume length")
        require((used>ram)==s["exceeds_ram"] and (smoke or used>ram),"RAM threshold")
        require([x["active_bytes"] for x in entries if x["event"]=="reopen"]==[used],"reopen")
        crossings[name]=next((x["done"] for x in progress if x["active_bytes"]>ram),None)
        require(smoke or crossings[name] is not None,"crossing")
        counts=s["audit_counts"]
        require(counts["versions"]==s["versions"]==c["n"],"version count")
        require(counts["nodes"]>0,"empty tree")
        if name=="lmdb":
            require(footprint["entries"]==1+c["n"]+counts["nodes"],"LMDB metadata")
            require(footprint["active_pages"]<=footprint["high_water_pages"],"LMDB occupied")
        else:
            require(footprint["active_pages"]+footprint["free_pages"]==
                    footprint["high_water_pages"],"SQLite occupied")
            require(s["files"]["-wal"]==0,"incomplete checkpoint")
            require(counts["intervals"]==(c["n"] if name=="euler" else 0),"interval count")
        require(s["commit"]["calls"]==math.ceil(c["n"]/c["group"]),"batches")
        rate=1e9*c["n"]/(s["commit"]["total_ns"]+s["sync_ms"]*1e6)
        require(abs(rate-s["writes_per_s"])<0.1,"throughput")
        checked=0
        for phase in ("first","repeat"):
            metrics=s["queries"][phase]
            require(metrics["records"]==records,"oracle cardinality")
            for kind,portion in (("get",2),("short",4),("full",4)):
                block=metrics[kind]
                require(block["calls"]==c["queries"]//portion,"query count")
                require(0<=block["median_us"]<=block["p95_us"]<=block["p99_us"],"percentiles")
                checked+=block["calls"]
        require(checked==s["checked"],"checked responses")
        total_queries+=checked
    return dict(status="SMOKE" if smoke else "PASS",physical_ram=ram,
                first_recorded_versions_above_ram=crossings,
                checked=total_queries,expected_records_per_pass=records,
                minimum_sampled_free_bytes=min(x["free"] for x in log if "free" in x))


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("folder",type=Path)
    p.add_argument("--smoke",action="store_true")
    args=p.parse_args()
    print(json.dumps(verify(args.folder,args.smoke),indent=2))
