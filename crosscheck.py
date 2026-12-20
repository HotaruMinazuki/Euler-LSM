"""Compare every reply of the compiled Lean candidate to all SQL-backed engines."""
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
from euler import Store, LIMIT, OFFSET


def trace(seed, count):
    rng = random.Random(seed)
    states = [{}]
    result = []
    for i in range(count):
        p = rng.choice((len(states)-1,rng.randrange(len(states)),0))
        k = rng.choice((0, LIMIT, rng.randrange(35), rng.randrange(64)))
        op = rng.choice("pppd")
        m = states[p].copy()
        if op == "p":
            x = rng.choice((OFFSET-1,-OFFSET,rng.randrange(-128,128)))
            m[k] = x
            args = (p,k,x)
        else:
            m.pop(k,None)
            args = (p,k)
        states.append(m)
        result.append((op,args,f"v {i+1}"))
        result.append(("c",(p,),f"v {p}"))
        for v in (p,i+1,rng.randrange(len(states))):
            s = states[v]
            result.append(("g",(v,k),"n" if k not in s else f"x {s[k]}"))
            lo,hi = rng.choice(((0,LIMIT),(k,k),(LIMIT,0),(1,20)))
            result.append(("r",(v,lo,hi),"r"+"".join(
                f" {a}={b}" for a,b in sorted(s.items()) if lo<=a<=hi)))
    return result


def apply(db,op,args):
    if op == "p":
        return "v "+str(db.put(*args))
    if op == "d":
        return "v "+str(db.delete(*args))
    if op == "c":
        return "v "+str(db.clone(*args))
    if op == "g":
        x = db.get(*args)
        return "n" if x is None else f"x {x}"
    return "r"+"".join(f" {k}={x}" for k,x in db.range(*args))


def main():
    exe = Path("formal/.lake/build/bin")/("trace.exe" if os.name=="nt" else "trace")
    engines = ["tour","euler","cow","sqlite"]
    policies = [[],["13","0"],["32","64"]]
    total = 0
    for seed in (109,191,881,911):
        rows = trace(seed,160)
        data = "".join(op+" "+" ".join(map(str,args))+"\n" for op,args,_ in rows)
        for policy in policies:
            p = subprocess.run([str(exe),*policy],input=data,text=True,capture_output=True,
                               check=True,timeout=120)
            actual = p.stdout.splitlines()
            if len(rows) != len(actual) or p.stderr:
                raise RuntimeError((len(rows),len(actual),p.stderr[:500]))
            for i,(_,_,answer) in enumerate(rows):
                if actual[i] != answer:
                    raise RuntimeError((seed,policy,i,answer,actual[i]))
        for name in engines:
            with tempfile.TemporaryDirectory(dir=".") as d:
                with Store(Path(d)/"trace.db",backend=name,epoch=13,fanout=6) as db:
                    for i,(op,args,answer) in enumerate(rows):
                        observed = apply(db,op,args)
                        if actual[i]!=answer or observed!=answer:
                            raise RuntimeError((seed,name,i,op,args,answer,actual[i],observed))
                    db.audit(deep=True)
        total += len(rows)
    result = dict(status="PASS",distinct_commands=total,lean_policies=policies,lean_replies=len(policies)*total,backends=engines,sql_replies=len(engines)*total)
    print(json.dumps(result))

if __name__ == "__main__":
    main()
