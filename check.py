"""One command to replay engine tests, Lean kernel checks and cross-checks."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
FORMAL = ROOT/"formal"
ALLOWED = {"propext", "Classical.choice", "Quot.sound"}
REQUIRED = {"historical","child","range_correct","reachable","end_to_end",
            "seal_preserves","snapshot_correct","epoch_range","epoch_reachable",
            "epoch_end_to_end"}


def invoke(args, cwd=ROOT, out=None):
    print(">", *args, flush=True)
    p = subprocess.run(args,cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                       encoding="utf8",errors="replace",env=dict(os.environ,PYTHONUTF8="1"))
    print(p.stdout,flush=True)
    if out is not None:
        out.write_text(p.stdout,encoding="utf8")
    p.check_returncode()
    return p.stdout


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--bench",action="store_true",help="also run small LMDB comparisons")
    p.add_argument("--save",type=Path,help="directory for new logs")
    cfg = p.parse_args()
    if cfg.save:
        cfg.save.mkdir(parents=True,exist_ok=True)
    def log(name):
        return cfg.save/name if cfg.save else None
    if not shutil.which("lake"):
        sys.exit("Lean 4.19.0 and lake are required on PATH")
    invoke([sys.executable,"-m","unittest","discover","-s","tests","-v"],out=log("test.log"))
    for f in FORMAL.glob("*.lean"):
        if re.search(r"\b(sorry|admit|axiom|unsafe|implemented_by)\b", f.read_text(encoding="utf8")):
            raise RuntimeError("unaudited declaration in "+f.name)
    invoke(["lake","build"],FORMAL,log("lake.log"))
    axioms = ""
    for src in ("Euler.lean","Epoch.lean"):
        axioms += invoke(["lake","env","lean",src],FORMAL)
    if cfg.save:
        log("axioms.log").write_text(axioms,encoding="utf8")
    found = set()
    for decl, names in re.findall(r"'Euler\.(\w+)' depends on axioms:\s*\[([^\]]*)\]",axioms):
        if set(names.split(", ")) - ALLOWED:
            raise RuntimeError("unexpected axiom in "+decl)
        found.add(decl)
    if REQUIRED-found:
        raise RuntimeError("missing axiom output for "+str(REQUIRED-found))
    output = invoke([sys.executable,"crosscheck.py"],out=log("crosscheck.json"))
    if json.loads(output)["status"]!="PASS":
        raise RuntimeError("cross-check failed")
    if cfg.bench:
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            dst=cfg.save or Path(d)
            invoke([sys.executable,"bench.py","--seeds","1","--n","384","--modes","chain,fork",
                    "--backends","euler,cow,sqlite,tour,lmdb","--out",str(dst/"smoke.json")])
            invoke([sys.executable,"external_bench.py","--n","8192","--map-mib","64",
                    "--out",str(dst/"smoke-external.json")])
    print("PASS: engine tests, Lean build, axiom audit, cross-language validation")


if __name__=="__main__":
    main()
