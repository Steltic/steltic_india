#!/usr/bin/env python3
"""peb_resize_job.py -- size any PEB job folder for minimum steel with the published PEB sizer, on one route.

  python peb_resize_job.py REPO JOB_DIR WORK --route ndf --height-mm H --span-mm S --width-mm W [--max-runs 8]

REPO     the steltic_india clone (uses scripts/peb_resize_2026.run and steel_engine/peb_autosize)
JOB_DIR  the PEB job folder (cfg.py written the way the golds are: see the instruction note); it is not modified
WORK     a new folder for the sizer's runs; WORK/<job>/<route>/best is the passing design of least steel
--route  ndf (IS 800:2026 18.3.5, R 1.5), ductile (declared OMF/SMF/OCBF/SCBF, 18.3 R) or 2007
NDF geometry (18.3.5 / 18.13 inputs): apex height, frame span, smaller plan dimension, in mm; one storey, regular.
Writes WORK/<job>/<route>_row.json: kg/m2 by category, member sizes, governing check, history, waivers, re-detail.
"""
import argparse
import json
import os
import shutil
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("job_dir")
    ap.add_argument("work")
    ap.add_argument("--route", default="ndf", choices=["ndf", "ductile", "2007"])
    ap.add_argument("--height-mm", type=float, required=True)
    ap.add_argument("--span-mm", type=float, required=True)
    ap.add_argument("--width-mm", type=float, required=True)
    ap.add_argument("--max-runs", type=int, default=8)
    a = ap.parse_args()
    repo, job_dir = os.path.abspath(a.repo), os.path.abspath(a.job_dir)
    sys.path[:0] = [os.path.join(repo, "steel_engine"), os.path.join(repo, "scripts")]
    import peb_resize_2026 as R
    job = os.path.basename(os.path.normpath(job_dir))
    # the driver reads <jobs_root>/<job>: stage a copy so the job folder itself is never touched
    jobs_root = os.path.join(os.path.abspath(a.work), "_jobs_root")
    os.makedirs(jobs_root, exist_ok=True)
    stage = os.path.join(jobs_root, job)
    if os.path.exists(stage):
        shutil.rmtree(stage)
    shutil.copytree(job_dir, stage, ignore=shutil.ignore_patterns("delivery", "design", "figs", "__pycache__",
                                                                   "report.html", "viewer_3d.html"))
    R.NDF_GEOMETRY[job] = dict(storeys=1, regular=True, height_mm=a.height_mm, span_mm=a.span_mm,
                               width_mm=a.width_mm)
    ns = argparse.Namespace(jobs_root=jobs_root, work=os.path.abspath(a.work), max_runs=a.max_runs)
    row = R.run(job, a.route, ns)
    out = os.path.join(os.path.abspath(a.work), job, a.route + "_row.json")
    json.dump(row, open(out, "w"), indent=1, default=str)
    print("RESULT", json.dumps({"passed": row.get("passed"), "kg_m2": row.get("kg_m2"), "members": row.get("members"),
                                "governing": row.get("governing"), "error": row.get("error"),
                                "last_blocking": row.get("last_blocking")}, default=str))


if __name__ == "__main__":
    main()
