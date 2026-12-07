#!/usr/bin/env python3
"""peb_make_job.py -- turn the sizer's best run into a complete job (report, viewer, status, openBIM handoff).

  python peb_make_job.py REPO SIZER_JOB_DIR ROUTE OUT_JOBS_ROOT

SIZER_JOB_DIR = WORK/<job> from peb_resize_job.py.  The job is rebuilt from ROUTE/run (cfg.py, rag, load plan) with
ROUTE/best/variant.json, through peb_autosize.frame_worker, with the native report on, into OUT_JOBS_ROOT/<job>.
It checks that member D/C is identical to the sizer's best run.  The rebuilt folder carries variant.json: it is the
design (the sized members, catalogue picks and connection parameters are applied from it at run time).
"""
import json
import os
import shutil
import subprocess
import sys


def child(repo, run_dir):
    sys.path.insert(0, os.path.join(repo, "steel_engine"))
    import peb_autosize as PA
    PA._install_run_paths(run_dir)
    import engine3d as E, plot_model as PM, static_model as SM, pipeline as P
    keep = (PM.figures, E.export_model, SM.export_static_model, P.design_and_report)

    def design_and_report(name, cfg, do_report=True, **kw):
        PM.figures, E.export_model, SM.export_static_model = keep[:3]   # undo the sizer's report-off stubs
        return keep[3](name, cfg, do_report=True, **kw)
    P.design_and_report = design_and_report
    r = PA.frame_worker(run_dir)
    print(json.dumps({"ok": r.get("ok"), "status": r.get("design_status"), "exc": r.get("exception")}, default=str)[:3000])


def main(repo, src, route, out_root):
    name = os.path.basename(os.path.normpath(src))
    run, best = os.path.join(src, route, "run"), os.path.join(src, route, "best")
    dst = os.path.abspath(os.path.join(out_root, name))
    if os.path.exists(dst):
        shutil.rmtree(dst)
    shutil.copytree(run, dst, ignore=shutil.ignore_patterns("design", "result.json", "worker_stdout.txt",
                                                            "frame_child.log", "variant.json"))
    shutil.copy2(os.path.join(best, "variant.json"), os.path.join(dst, "variant.json"))
    rc = subprocess.call([sys.executable, os.path.abspath(__file__), "--child", os.path.abspath(repo), dst], cwd=dst)
    a = json.load(open(os.path.join(dst, "design", "calc_package.json")))
    b = json.load(open(os.path.join(best, "calc_package.json")))
    same = [(m["id"], m.get("DC")) for m in a["members"]] == [(m["id"], m.get("DC")) for m in b["members"]]
    t = (a.get("peb") or {}).get("tonnage") or {}
    print("REBUILT", name, "rc", rc, "| member D/C identical to best:", same, "| kg/m2", json.dumps(t.get("kg_per_m2")))
    for f in ("report.html", "viewer_3d.html", "STATUS.engine.md", "design/openbim_handoff.json"):
        print("  ", f, os.path.isfile(os.path.join(dst, f)))
    sys.exit(0 if (rc == 0 and same) else 1)


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help") or (sys.argv[1] != "--child" and len(sys.argv) < 5):
        print(__doc__)
        sys.exit(0 if len(sys.argv) > 1 and sys.argv[1] in ("-h", "--help") else 2)
    if sys.argv[1] == "--child":
        child(sys.argv[2], os.path.abspath(sys.argv[3]))
    else:
        main(*sys.argv[1:5])
