"""Reproduce the segmented SSD test, one local Python process per piece.

Use a new label. The default is a small smoke test. --full requests 120M
total updates. Only this run's verified scratch databases are released.
"""
from pathlib import Path
import argparse
import os
import json
import subprocess
import sys
import lmdb

HERE=Path(__file__).resolve().parent
BACKENDS=("cow","euler","lmdb")


def call(*args):
    env=os.environ.copy()
    env["EULER_LMDB_PATH"]=str(Path(lmdb.__file__).resolve().parent.parent)
    subprocess.run([sys.executable,"-I","-S","-B","-u",*map(str,args)],cwd=HERE,
                   check=True,env=env)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("label")
    ap.add_argument("--full",action="store_true",help="40 million updates per engine")
    a=ap.parse_args()
    if not a.label.isascii() or not a.label.isalnum():
        ap.error("use a fresh alphanumeric label")
    folder=HERE/"reports"/a.label
    if folder.exists() or (HERE/"out"/a.label).exists():
        ap.error("a new directory is required")
    call("epoch_trials.py",a.label,"init" if a.full else "smoke")
    if sys.platform=="win32":
        from drive_info import info
        (folder/"device.json").write_text(json.dumps(info(HERE/"out"),indent=2)+"\n",encoding="utf8")
    for b in BACKENDS:
        while True:
            data=json.loads((folder/(b+".json")).read_text(encoding="utf8"))
            if data["phase"]=="checked":
                break
            if data["phase"] not in ("write","probe"):
                raise RuntimeError("unexpected stage")
            call("epoch_trials.py",a.label,b)
        call("audit_trials.py",folder,b,"--release")
    call("audit_trials.py",folder,"all")


if __name__=="__main__":
    main()
