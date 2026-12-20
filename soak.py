"""Bounded-oracle endurance test for the Euler epoch backend."""
import argparse
import json
import random
import shutil
import tempfile
from pathlib import Path
from time import perf_counter
from euler import Store

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--batches", type=int, default=2048)
    p.add_argument("--out", default="reports/soak.json")
    args = p.parse_args()
    seed = 78103
    rng = random.Random(seed)
    archive = [(0,{})]
    current, state = archive[0]
    start = perf_counter()
    peak = verified = reopens = 0
    with tempfile.TemporaryDirectory(dir=".") as folder:
        path = Path(folder)/"soak.db"
        cfg = dict(cache_kib=128,epoch=64,fanout=32)
        for group in range(0,args.batches,128):
            with Store(path,**cfg) as db:
                reopens += 1
                for i in range(group,min(group+128,args.batches)):
                    if i % 11 == 3:
                        current,state = rng.choice(archive)
                    after = state.copy()
                    batch = []
                    for j in range(64):
                        key = rng.randrange(512)
                        value = None if rng.randrange(4)==0 else rng.randrange(-2**62,2**62)
                        batch.append((-1 if j else current,key,value))
                        if value is None:
                            after.pop(key,None)
                        else:
                            after[key] = value
                    current = db.write(batch)[-1]
                    state = after
                    if current != (i+1)*64:
                        raise RuntimeError("unexpected version")
                    if len(archive)<64:
                        archive.append((current,state))
                    elif rng.randrange(8)==0:
                        archive[rng.randrange(1,64)] = (current,state)
                    for v,expected in ((current,state),rng.choice(archive)):
                        if db.range(v)!=sorted(expected.items()):
                            raise RuntimeError(("snapshot mismatch",v))
                        verified += 1
                    peak = max(peak,sum(db.sizes().values()))
                    if i%64==0 and shutil.disk_usage(folder).free < 768*1024*1024:
                        raise OSError("insufficient free space to continue the soak run")
                print(db.head(),peak,flush=True)
        with Store(path,**cfg) as db:
            counts = db.audit()
            for v,expected in archive:
                if db.range(v)!=sorted(expected.items()):
                    raise RuntimeError(("reopen mismatch",v))
                verified += 1
            if db.checkpoint()[0]:
                raise RuntimeError("busy checkpoint")
            output = dict(seed=seed,config=cfg,versions=db.head(),reopens=reopens,
                          full_scans_verified=verified,seconds=round(perf_counter()-start,3),
                          counts=counts,peak_sample_bytes=peak,files=db.sizes())
            Path(args.out).write_text(json.dumps(output,indent=2)+"\n",encoding="utf8")

if __name__ == "__main__":
    main()
