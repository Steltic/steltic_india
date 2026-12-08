"""peb_autosize.py -- PEB-LEVERS (2026-10): a deterministic auto-sizer for a PEB job, used by the lever study.

Given a PEB job folder (cfg.py written the way the PEB golds are: module-level section-label constants such as
COL_T = "TI300-1000X250X14X6", the declared connections in cfg['connections'], the declared purlins / girts in
cfg['peb_secondary']) and a set of cfg['peb_rules'] switches, find the lightest member plates and connection plates
for which the whole pipeline passes: every member and station check, every joint, the Section 12
checks, the analysis gates (sway, drift, beam deflection), lambda_cr >= 5 and the design_status authority.

How it works (all steps deterministic; no random numbers, sorted iteration, PYTHONHASHSEED 0 in every child run):

 1. secondary   -- REMOVED (owner decision 2026-12, D-T5 rewritten): the purlins and girts keep the section and spacing
                   the job declares and are designed by others (manufacturer load-span tables).  The sizer never runs
                   the CFS engine (steltic_CFS_india) or the job's secondary/ scripts; the job's declared
                   cfg['peb_secondary'] records are used as they are (positions = frame restraints, self-weight in
                   the dead load, nominal mass outside the designed take-off).  The keyword arguments of the old step
                   (cfs_root, resize_secondary, secondary_cache, free_flange, extra_pv) are accepted and ignored.
 2. full run    -- the job's cfg.py is executed with its section constants replaced (an AST rewrite of the top-level
                   assignments, so every quantity cfg.py derives from them follows), the connection plates patched, the
                   switches set; the HR pipeline runs without the report (pipeline.design_and_report(do_report=False))
                   in a child process, then india_seismic_gates.design_status is evaluated on the package.
 3. local sizing -- with the forces of the last full run frozen, each member group is resized by coordinate descent
                   over its plates (depth at each end, flange width and thickness, web thickness, from standard plate
                   sizes, within the fabrication limits) re-running the exact IS 800 member and station checks of
                   every element (design_pipeline.member_checks_is800 / peb_station_checks with the element inputs the
                   run dumped); the frame sway and lambda_cr are predicted from a virtual-work flexibility index of a
                   typical frame; the knee, apex and splice end plates, the column flange plate at the knee, the knee
                   stiffeners and the base shear keys are sized for the demand of the switch (1.2 Mp or the
                   deliverable moment; 1.2 Vd or the analysis base shear) with the same capacity functions the engine
                   uses (peb_checks / india_connections).  The objective is the steel mass (members + connections).
 4. verify      -- a full run of the proposal; a failure tightens the local margin of the group it belongs to and the
                   loop repeats from the last passing design.  Stops when a passing proposal no longer changes, or at
                   the iteration cap.

Mass: the designed take-off of the engine (peb_checks.tonnage; the purlins / girts by others are not in it).
The connection group of a resized job is the gold's declared
plate take-off corrected by the change of the itemised connection plates (end plates, knee flange plates, rib
stiffeners, knee stiffeners, base shear keys) computed here on one basis for the gold and the variant
(connection_items), so the plates the gold itemises by hand (gussets, cleats) keep their gold mass.

Limitations (stated in every study): base plates, anchors and base gussets keep the gold sizes (only shear keys are
resized); member depths keep the gold's taper layout (taper length, splice positions); the purlin / girt sections and
spacing and the fly-brace layout are not changed; the brace section is resized only where the job spec names it.

CLI (the worker entry points, used by the driver):
    python peb_autosize.py frame <run_dir>        # one full pipeline run of <run_dir>/variant.json
"""
from __future__ import annotations

import ast
import contextlib
import copy
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = os.path.dirname(HERE)
STEEL = 7.85e-6                     # kg/mm3
PY = sys.executable

# commercial plate thicknesses (assumption: IS 1730 is not in the corpus; the golds' own thicknesses are added)
PLATES_MM = (4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 25.0, 28.0, 32.0, 36.0, 40.0, 45.0, 50.0,
             56.0, 63.0)
FLANGE_W_MM = tuple(sorted(set(list(range(120, 401, 10)) + list(range(125, 401, 25)))))
DEPTH_STEP_MM = 25.0
BOLT_D_MM = (20, 24, 30, 36)
KEY_B_MM = (150.0, 200.0, 250.0, 300.0, 400.0, 500.0, 600.0, 800.0)
KEY_H_MM = (150.0, 200.0, 250.0, 300.0, 340.0, 400.0, 450.0)
LOG = []
# owner decision 2026-12 (D-T5 rewritten): the purlins and girts are positioned with the declared sections and designed
# by others -- the sizer has no secondary step and never runs the CFS engine
SECONDARY_BY_OTHERS = "by others (manufacturer load-span tables); declared sections kept"
# design_status reasons that need the report (not built in a sizing run): never a reason to reject a design
REPORT_ONLY_WAIVERS = (r"grounding record not available \(report not built\)",)

# ------------------------------------------------------------------------------ IS 800:2026 re-size (Dec 2026)
# Section 18 class rows the sizer screens (LocalModel._class26_consts) and the class each requires
CLASS26_ROWS = {"frame_member_class": "compact",        # 18.10.3.1 / .2 OMF: plastic or compact
                "smf_beam_class": "plastic",            # 18.11.3.1 SMF: plastic at a potential hinge (none declared)
                "smf_column_class": "plastic",
                "scbf_column_plastic": "plastic"}       # 18.8.4.1 SCBF columns
# design_status reasons of every 2026 run that do not depend on the design: the edition review notes
EDITION_2026_WAIVERS = (r"^Fourth-revision review is open",
                        r"^14\.1\.2\.1 prints a plus under the radical")
# Section 18 / connection rows 'not evaluated' for want of a detailing declaration (hinge positions, joint rigidity,
# bolt type, lateral support capacity, base clear height ...): the engineer's declarations, not a size; a sizing run
# reports them and does not size against them.  A member check that is not evaluated stays blocking.
DECLARATION_WAIVERS = (r"^capacity_design\.checks\.\S+ not evaluated$",
                       r"^connection '[^']*' / [^:]*: \S+: not evaluated")
GEOMETRY_VIOLATION = 100.0   # local evaluator: the violation of one group breaking a geometry / class rule
ANCHOR_MIN_2026 = 6        # IS 800:2026 14.4.3: slab bases transferring earthquake forces, at least six anchors
NDF_R = 1.5                # IS 800:2026 18.3.4


def raise_anchor_minimum(cfg, n_min=ANCHOR_MIN_2026):
    """IS 800:2026 14.4.3 (re-size rule "_anchor_min_2026"): every declared slab base (an 'anchors' record with an
    integer n_total, no stiffeners / gussets) gets at least n_min anchors; the tension anchors and the layout pitch are
    kept (conservative).  Returns [(path, old, new)] of the bases raised."""
    out, seen = [], set()

    def walk(o, path):
        if id(o) in seen:
            return
        seen.add(id(o))
        if isinstance(o, dict):
            a = o.get("anchors")
            if (isinstance(a, dict) and isinstance(a.get("n_total"), int) and a["n_total"] < n_min
                    and not o.get("stiffeners") and not o.get("gussets")):
                out.append((path, a["n_total"], n_min))
                a["n_total"] = n_min
            for k, v in o.items():
                walk(v, path + "/" + str(k))
        elif isinstance(o, list):
            for i, v in enumerate(o):
                walk(v, "%s[%d]" % (path, i))
    walk(cfg.get("connections"), "connections")
    return out


def declare_base_clear_height(cfg, hc_mm):
    """IS 800:2026 re-size (Dec 2026, rule "_base_hc_mm"): the physical clear height Hc of the SFRS column bases that
    declare none (IS 18168 9.3 fixed: 2.2 Ry Mpc / Hc; 9.4 pinned: 1.1 Ry Mpc / Hc; on the 2026 path a subdivided
    column cannot take a mesh interval for it).  hc_mm: a number for the fixed bases, or {'fixed': Hc,
    'lateral_pinned': Hc} (lateral_pinned: a pinned base keyed 'lateral_col:<section>').  Returns the base keys
    declared, with their Hc."""
    hc = hc_mm if isinstance(hc_mm, dict) else {"fixed": hc_mm}
    out = {}
    for k, b in ((cfg.get("connections") or {}).get("column_base") or {}).items():
        if not isinstance(b, dict) or b.get("Hc_mm") is not None:
            continue
        kind = "fixed" if b.get("fixed") else ("lateral_pinned" if str(k).startswith("lateral_col:") else None)
        if kind and hc.get(kind):
            b["Hc_mm"] = float(hc[kind])
            out[k] = b["Hc_mm"]
    return out


def declare_strut_support_stiffeners(cfg):
    """IS 800:2026 15.4.2.2(a) (re-size rule "_strut_support_stiffeners"): a declared secondary strut that is part of a
    frame line (the gable rafter acting as the roof-girder chord, IN_Ex1 / IN_Ex3) sits on the cap / end plates of its
    supporting columns; they are taken as its support stiffeners, the assumption the engine makes for the knee / apex
    plates of the frame members (flagged in the report).  A declared value is kept.  Returns the ids declared."""
    out = []
    for s_ in cfg.get("secondary_members") or []:
        if (isinstance(s_, dict) and str(s_.get("kind") or "").lower() == "strut" and s_.get("support_stiffeners") is None
                and str(s_.get("section") or "").upper().startswith(("WI", "TI"))):
            s_["support_stiffeners"] = True
            out.append(s_.get("id"))
    return out


CATALOGUE_RX = re.compile(r"^(CHS|SHS|RHS|WPB|NPB|ISMB|ISHB|ISWB|ISLB|ISMC|ISA)")


def _catalogue_family(label):
    import sections as S
    fam = re.match(r"[A-Z]+", label).group(0)
    return S.list_chs(fam) if fam in ("CHS",) else S.list_is808(fam)


def reselect_catalogue(run_dir, cfg_py, margin=0.95, log_fn=None):
    """IS 800:2026 re-size (Dec 2026): the catalogue members the auto-sizer does not size (braces, CHS / WPB struts,
    CHS gravity columns, declared secondary struts).  For every catalogue section with a member or secondary strut
    above D/C 1.0 in the run, the lightest section of its family (no smaller area or radius of gyration) for which
    the exact checks of every element / strut on that section, with the run's forces (members) or the job script's
    demands (struts), are found and within `margin`.  Only sections the job's cfg.py names in a top-level string
    constant can be overridden.  Returns ({constant: new section}, [notes])."""
    import design_pipeline as DP
    import sections as S
    d = os.path.join(run_dir, "design")
    pkg = json.load(open(os.path.join(d, "calc_package.json")))
    dump = json.load(open(os.path.join(d, "peb_element_inputs.json")))
    mcf = json.load(open(os.path.join(d, "member_combo_forces.json")))["elements"]
    snap = json.load(open(os.path.join(d, "cfg_snapshot.json")))
    cfg = snap.get("cfg") if isinstance(snap.get("cfg"), dict) else snap
    consts = {}
    for node in ast.parse(open(cfg_py, encoding="utf-8").read()).body:      # NAME = "x" and A, B = "x", "y"
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tg, val = node.targets[0], node.value
        pairs = ([(tg, val)] if isinstance(tg, ast.Name) else
                 list(zip(tg.elts, val.elts)) if isinstance(tg, ast.Tuple) and isinstance(val, ast.Tuple) else [])
        for t_, v_ in pairs:
            if isinstance(t_, ast.Name) and isinstance(v_, ast.Constant) and isinstance(v_.value, str):
                consts.setdefault(v_.value, []).append(t_.id)
    failing = set()
    for m in pkg.get("members") or []:
        lab = (m.get("inputs") or {}).get("section") or str(m.get("id", "")).split("-", 1)[-1]
        if isinstance(m.get("DC"), (int, float)) and m["DC"] > 1.0 and CATALOGUE_RX.match(lab):
            failing.add(lab)
    for m in pkg.get("secondary_members") or []:
        lab = str(m.get("section") or "")
        if isinstance(m.get("DC"), (int, float)) and m["DC"] > 1.0 and CATALOGUE_RX.match(lab):
            failing.add(lab)
    picks, notes = {}, []
    for lab in sorted(failing):
        if lab not in consts:
            notes.append("%s fails but no cfg.py constant names it: not re-selected" % lab)
            continue
        p0 = S.props(lab)
        els = [(t, e) for t, e in dump.items() if e["member"]["section"] == lab]
        struts = [s_ for s_ in cfg.get("secondary_members") or []
                  if s_.get("section") == lab and str(s_.get("kind") or "").lower() == "strut"]
        cands = []
        for c in _catalogue_family(lab):
            try:
                p = S.props(c)
            except Exception:
                continue
            if p["A"] >= p0["A"] - 1e-6 and min(p["rx"], p["ry"]) >= min(p0["rx"], p0["ry"]) - 1e-6 and c != lab:
                cands.append((p["A"], c))
        best = None
        for _, c in sorted(cands):
            ok = True
            for t, e in sorted(els, key=lambda te: -(te[1].get("dc") or 0.0)):
                recs = (mcf.get(str(t)) or {}).get("records") or {}
                r = DP.member_checks_is800(cfg, {"member": dict(e["member"], section=c), "kind": e["kind"],
                                                 "records": recs})
                if not r.get("found") or not isinstance(r.get("dc"), (int, float)) or r["dc"] > margin:
                    ok = False
                    break
            for s_ in struts if ok else []:
                r = DP.secondary_strut_checks(cfg, dict(s_, section=c))
                if not isinstance(r.get("DC"), (int, float)) or r["DC"] > margin:
                    ok = False
                    break
            if ok:
                best = c
                break
        if best:
            for k in consts[lab]:
                picks[k] = best
            notes.append("%s -> %s (%s; %d elements, %d struts at D/C <= %.2f)"
                         % (lab, best, "/".join(consts[lab]), len(els), len(struts), margin))
        else:
            notes.append("%s: no section of its family passes at D/C <= %.2f" % (lab, margin))
    for n in notes:
        (log_fn or log)("    catalogue: " + n)
    return picks, notes


def route_2026(spec, route, geometry=None):
    """(extra_overrides, cfg_patch, rules, waivers, note) of one IS 800:2026 seismic route of a PEB job.

    'ndf'     -- 18.3.5: the single-storey industrial frames of both directions designed as non-ductile frames, R 1.5
                 (18.3.4); 18.4-18.12 (class, material, detailing) do not apply.  geometry = the 18.13 / 18.3.5 inputs
                 (storeys, regular, height_mm, span_mm, width_mm, connection_strength_ratio).
    'ductile' -- the declared OMF / SMF / OCBF / SCBF systems with the 18.3 R of each direction (ruling R7); members
                 of SMF jobs in E250 B0 (18.11.1; 18.8.2.1 braces E250 B); the Section 18 class rows are screened by
                 the sizer (CLASS26_ROWS).
    Both: the 14.4.3 anchor minimum ("_anchor_min_2026"), the welded secondary struts' support stiffeners
    ("_strut_support_stiffeners", 15.4.2.2(a)), the edition notes and the declaration rows waived.
    '2007'    -- the same job re-sized under IS 800:2007 with the same engine (the comparison basis, Dec 2026): the
                 gold's declared systems and R (IS 1893 Table 9 / IS 18168), no 2026 rule; the declaration rows waived."""
    if route == "2007":
        return ({}, {"is800_edition": "2007"}, {}, DECLARATION_WAIVERS,
                "IS 800:2007, the gold's declared systems and R")
    patch = {"is800_edition": "2026"}
    ov, rules = {}, {"_anchor_min_2026": True, "_strut_support_stiffeners": True}
    waivers = EDITION_2026_WAIVERS + DECLARATION_WAIVERS
    if route == "ndf":
        for c in (spec["seismic"].get("R_consts") or {}):
            ov[c] = NDF_R
        patch.update({"system": "NDF", "system_x": "NDF", "system_y": "NDF", "apply_is18168": False,
                      "load_plan/seismic_summary/system": "NDF", "ndf": dict(geometry or {})})
        note = "IS 800:2026 18.3.5 non-ductile frames, R 1.5 (18.3.4) in both directions"
    elif route == "ductile":
        smf = "SMRF" in str(spec["seismic"].get("route") or "").upper()
        if smf:
            patch["steel_grade"] = "E250 B0"
        note = ("declared systems, 18.3 R per direction (R7); Section 18 class rows screened" +
                ("; members E250 B0 (18.11.1)" if smf else ""))
    else:
        raise ValueError("route must be 'ndf', 'ductile' or '2007'")
    return ov, patch, rules, waivers, note


def log(*a):
    s = " ".join(str(x) for x in a)
    LOG.append(s)
    print(s, flush=True)


# =================================================================================================== labels
def _fmt(v):
    v = float(v)
    return ("%d" % round(v)) if abs(v - round(v)) < 1e-6 else ("%g" % v)


def label(kind, dims):
    """dims: tapered (D0, D1, bf, tf, tw); welded (D, bf, tf, tw)."""
    if kind == "tapered":
        D0, D1, bf, tf, tw = dims
        return "TI%s-%sX%sX%sX%s" % tuple(_fmt(v) for v in (D0, D1, bf, tf, tw))
    D, bf, tf, tw = dims
    return "WI%sX%sX%sX%s" % tuple(_fmt(v) for v in (D, bf, tf, tw))


def parse(lab):
    import peb_build as PB
    p = PB.parse(lab)
    if p[0] == "tapered":
        return "tapered", list(p[1:])
    if p[0] == "welded":
        return "welded", list(p[1:])
    return "rolled", [lab]


DIMS = {"tapered": ("D0", "D1", "bf", "tf", "tw"), "welded": ("D", "bf", "tf", "tw")}


def dim(lab, name):
    k, d = parse(lab)
    return d[DIMS[k].index(name)]


def with_dim(lab, name, v):
    k, d = parse(lab)
    d = list(d)
    d[DIMS[k].index(name)] = float(v)
    return label(k, d)


def mass_kg_m(lab):
    """Mass per metre of a welded / tapered label (tapered: the mean web)."""
    k, d = parse(lab)
    if k == "tapered":
        D0, D1, bf, tf, tw = d
        return (2 * bf * tf + 0.5 * ((D0 - 2 * tf) + (D1 - 2 * tf)) * tw) * STEEL * 1000.0
    if k == "welded":
        D, bf, tf, tw = d
        return (2 * bf * tf + (D - 2 * tf) * tw) * STEEL * 1000.0
    import sections as S
    p = S.props(lab)
    return float(p.get("Mass_kg_m") or p["A"] * 7850e-6)


# =================================================================================================== cfg.py rewrite
def _literal(v):
    return ast.parse(repr(v), mode="eval").body


def override_source(src, overrides, path="cfg.py"):
    """Replace the values of top-level assignments NAME = ... (and NAME in a tuple assignment A, B = x, y) by the
    literals of `overrides`.  Every override must be found (KeyError otherwise)."""
    tree = ast.parse(src, filename=path)
    done = set()
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tg = node.targets[0]
        if isinstance(tg, ast.Name) and tg.id in overrides:
            node.value = _literal(overrides[tg.id])
            done.add(tg.id)
        elif isinstance(tg, ast.Tuple) and isinstance(node.value, ast.Tuple) and len(tg.elts) == len(node.value.elts):
            for k, el in enumerate(tg.elts):
                if isinstance(el, ast.Name) and el.id in overrides:
                    node.value.elts[k] = _literal(overrides[el.id])
                    done.add(el.id)
    miss = sorted(set(overrides) - done)
    if miss:
        raise KeyError("%s: no top-level assignment for %s" % (path, miss))
    ast.fix_missing_locations(tree)
    return tree


def exec_with_overrides(path, overrides, name="cfg_mod", inject=None):
    """Execute a job script with constant overrides; returns the module namespace (dict)."""
    import types
    src = open(path, encoding="utf-8").read()
    tree = override_source(src, overrides or {}, path)
    mod = types.ModuleType(name)
    mod.__file__ = os.path.abspath(path)
    mod.__dict__.update(inject or {})
    exec(compile(tree, os.path.abspath(path), "exec"), mod.__dict__)
    return mod


# =================================================================================================== run folders
_SKIP_FILES = {"report.html", "viewer_3d.html", "model_opensees.py", "model_static.py", "model.std", "run_stdout.txt",
               "run_summary.json", "STATUS.md", "STATUS.engine.md", "activity_log.jsonl", "load_plan.json",
               "cfg.pass1.py"}
_SKIP_DIRS = {"design", "figs", "units"}


def prepare_run_dir(job_dir, run_dir):
    """Copy job inputs and share local retrieval evidence where directory links are available."""
    os.makedirs(run_dir, exist_ok=True)
    for f in sorted(os.listdir(job_dir)):
        src, dst = os.path.join(job_dir, f), os.path.join(run_dir, f)
        if os.path.isdir(src):
            if f in _SKIP_DIRS:
                continue
            if f == "rag":
                if not os.path.lexists(dst):
                    try:
                        os.symlink(os.path.abspath(src), dst, target_is_directory=True)
                    except OSError as exc:
                        if getattr(exc, "winerror", None) != 1314:
                            raise
                        shutil.copytree(src, dst)
                elif os.path.isdir(dst) and not os.path.islink(dst):
                    shutil.copytree(src, dst, dirs_exist_ok=True)
                continue
            if f == "secondary":
                shutil.copytree(src, dst, dirs_exist_ok=True)
            continue
        if f in _SKIP_FILES:
            continue
        shutil.copy2(src, dst)
    for f in ("load_plan.json",):
        p = os.path.join(run_dir, f)
        if os.path.exists(p):
            os.remove(p)
    return run_dir


def _child_env(extra=None):
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["MPLBACKEND"] = "Agg"
    env.update(extra or {})
    return env


def run_child(args, cwd, timeout, env=None, log_path=None):
    t0 = time.time()
    with open(log_path or os.devnull, "w") as fo:
        r = subprocess.run(args, cwd=cwd, env=_child_env(env), stdout=fo, stderr=subprocess.STDOUT, timeout=timeout)
    return r.returncode, round(time.time() - t0, 1)


# =================================================================================================== connections
def plate_fy(t, grade):
    """IS 2062 (Part 1):2025 Table 3 yield stress of a plate of thickness t (engine checks fix C, 2026-11): the
    engine's one band function india_is800.fy_is2062 (<= 16 / > 16-40 / > 40-100 / > 100 mm; E250 250 / 240 / 230 /
    210, E350 350 / 330 / 320 / 290).  Until 2026-11 this helper copied the golds' old helpers, 250 / 350 MPa up to
    20 mm, and wrote fy 250 into the cfgs the full runs judge for 16-20 mm E250 plates (review PEB_REVIEW.md C).
    grade None: E250."""
    import india_is800 as I8
    return float(I8.fy_is2062(grade or "E250", float(t)))


def member_web_fy(sec, member_grade="E350"):
    """Review finding 6 (2026-11-06): the member web fy of a sizer end-plate proposal -- the IS 2062:2025 Table 3 band
    of the member's grade for its governing thickness (fy_is2062; E350, the PEB member grade, when not given), not a
    fixed 350 MPa."""
    import india_is800 as I8
    import sections as S
    p = S.props(sec)
    return float(I8.fy_is2062(member_grade or "E350", I8.governing_thickness_mm(p)))


def _floor1(x):
    """x rounded down to 0.1 mm (a strip width: never wider than the geometry gives)."""
    return math.floor(float(x) * 10.0 + 1e-6) / 10.0


def _ceil1(x):
    """x rounded up to 0.1 mm (a lever arm to the weld toe: never shorter than the geometry gives)."""
    return math.ceil(float(x) * 10.0 - 1e-6) / 10.0


def ep_dict(sec, *, t, d_bolt, n_out, n_in, pitch, b_plate, grade="10.9", plate_grade="E250", ext=60.0, weld=8.0,
            gauge=None, web_doubler=0.0, member_fy=None, doubler_grade="E250"):
    """The extended end plate of the PEB golds (their bolted_end_plate helper, identical arithmetic): n_out rows
    beyond the tension flange, n_in rows inside it (only rows in the tension half), be = min(pitch, b/2), lv to the
    weld toe, le = min(50, (b - g)/2), plate fy by thickness.  The web strip (rows inside the flange): the member web
    at member_fy (the band of the member, member_web_fy) and a web doubler at its own band (E250 unless declared),
    thickness-weighted, as the engine takes the knee web strip (PEB golds, 2026-11)."""
    import sections as S
    p = S.props(sec)
    if member_fy is None:
        member_fy = member_web_fy(sec)
    if web_doubler:
        member_fy = ((float(p["tw"]) * float(member_fy) + float(web_doubler) * plate_fy(float(web_doubler), doubler_grade))
                     / (float(p["tw"]) + float(web_doubler)))
    hf = p["d"] - p["tf"]
    g = gauge or (120.0 if d_bolt >= 30 else 110.0)
    lv = max(ext - p["tf"] / 2.0 - weld, g / 2.0 - p["tw"] / 2.0 - weld)
    rows = ([{"h_mm": round(hf + ext + k * pitch, 1), "n_pairs": 1} for k in range(n_out)] +
            [{"h_mm": round(hf - ext - k * pitch, 1), "n_pairs": 1} for k in range(n_in)
             if hf - ext - k * pitch >= hf / 2.0 - 1.0])
    return {"rows": rows, "d_mm": d_bolt, "grade": grade, "t_plate_mm": t, "fy_plate_MPa": plate_fy(t, plate_grade),
            "plate_grade": plate_grade, "be_mm": _floor1(min(pitch, b_plate / 2.0)), "lv_mm": _ceil1(lv),
            "le_mm": min(50.0, (b_plate - g) / 2.0), "pretensioned": True, "bolt_type": "HSFG",
            "web_t_mm": float(p["tw"]) + float(web_doubler), "web_fy_MPa": round(float(member_fy), 2), "hf_mm": hf}


def ep_height(sec, n_out, pitch, ext=60.0, edge=60.0):
    import sections as S
    p = S.props(sec)
    return p["d"] + 2.0 * (ext + (n_out - 1) * pitch + edge - p["tf"] / 2.0)


def shear_key(b, t, h, fy, fck, grout=50.0):
    """The cruciform shear key of the PEB golds (their shear_key_record helper, identical arithmetic)."""
    gm0 = 1.1
    bear = 0.45 * fck * b * (h - 25.0)
    shear = b * t * fy / (math.sqrt(3.0) * gm0)
    lever = grout + 25.0 + (h - 25.0) / 2.0
    bend = (t * b ** 2 / 4.0) * fy / gm0 / lever
    cap = min(bear, shear, bend)
    return {"capacity_N": round(cap, 0), "size": "cruciform 2 x %g x %g, %g deep" % (b, t, h),
            "mass_kg": round(2 * b * t * (h + grout) * STEEL, 1),
            "source": ("PEB-LEVERS auto-sized shear key: cruciform key of two IS 2062 E250 plates %g x %g mm (fy %g "
                       "MPa), %g mm into a grouted pocket under %g mm grout, fck %g MPa: min(bearing 0.45 fck b (h - 25) "
                       "= %.0f kN, plate shear b t fy/(sqrt3 gamma_m0) = %.0f kN, plate bending (t b^2/4) fy/gamma_m0 / "
                       "lever %.0f mm = %.0f kN) = %.0f kN" % (b, t, fy, h, grout, fck, bear / 1e3, shear / 1e3, lever,
                                                               bend / 1e3, cap / 1e3)),
            "cite": "IS 800:2007 7.4.1 (base shear transfer), 8.4.1, 8.2.1.2, 10.5.7.1.2 (CJP); IS 456:2000 34.4 bearing "
                    "0.45 fck (EOR assumption, outside the corpus); the key takes all base shear beyond friction",
            "_dims": [b, t, h]}


def _rows_split(ep):
    hf = float(ep.get("hf_mm") or 0.0)
    out = sorted(float(r["h_mm"]) for r in ep.get("rows") or [] if float(r["h_mm"]) > hf)
    inn = sorted((float(r["h_mm"]) for r in ep.get("rows") or [] if float(r["h_mm"]) < hf), reverse=True)
    return out, inn, hf


def ep_params(spec, sec):
    """Read the design parameters of a declared end-plate joint spec (the inverse of ep_dict)."""
    import sections as S
    ep = spec.get("end_plate") or {}
    p = S.props(sec)
    out, inn, hf = _rows_split(dict(ep, hf_mm=ep.get("hf_mm") or (p["d"] - p["tf"])))
    pitch = None
    if len(out) >= 2:
        pitch = out[1] - out[0]
    elif len(inn) >= 2:
        pitch = inn[0] - inn[1]
    pitch = pitch or 100.0
    rule = ("abs", round(pitch, 1))
    for k in range(2, 10):
        if abs((hf - 120.0) / k - pitch) < 0.6:
            rule = ("ratio", k)
            break
    g = spec.get("gauge_mm")
    b_plate = float(spec.get("plate_b_mm") or (p["bf"] + 50.0))
    return {"t": float(ep.get("t_plate_mm")), "d": int(ep.get("d_mm")), "grade": ep.get("grade", "10.9"),
            "plate_grade": ep.get("plate_grade") or "E250", "n_out": len(out), "n_in": len(inn), "pitch_rule": rule,
            "b_plate": b_plate, "web_doubler": round(float(ep.get("web_t_mm") or p["tw"]) - float(p["tw"]), 3),
            # the member's own web fy (the declared web_fy_MPa is the strip's, doubler included: ep_dict weights it)
            "member_fy": member_web_fy(sec), "gauge": float(g) if g else None}


def pitch_of(par, sec):
    import sections as S
    if par["pitch_rule"][0] == "ratio":
        p = S.props(sec)
        return (p["d"] - p["tf"] - 120.0) / par["pitch_rule"][1]
    return float(par["pitch_rule"][1])


def make_ep(par, sec):
    """The end plate of a joint's parameters, at the joint spec's declared gauge (spec gauge_mm, which the engine
    checks the strip geometry with: peb_checks.end_plate_geometry_limits); the bolt-size default (120 for M30 and
    above, 110 below) only when the spec declares none.  Fix 2026-12: the declared gauge was dropped unless
    gauge_fixed, so a knee re-sized from M30 to M24 carried lv at the 110 default while the engine took the declared
    120 and replaced lv (warehouse1, Ex2-Ex4 Gemini runs)."""
    return ep_dict(sec, t=par["t"], d_bolt=par["d"], n_out=par["n_out"], n_in=par["n_in"], pitch=pitch_of(par, sec),
                   b_plate=par["b_plate"], grade=par["grade"], plate_grade=par["plate_grade"],
                   web_doubler=par["web_doubler"], member_fy=par["member_fy"], gauge=par.get("gauge"))


def _bom_item(items, name):
    for x in items or []:
        if str(x.get("item") or "") == name:
            return x
    return None


def _parse_txhxl(size):
    m = re.match(r"\s*([\d.]+)\s*x\s*([\d.]+)\s*x\s*([\d.]+)", str(size or ""))
    return [float(v) for v in m.groups()] if m else None


def regen_bom_plates(items, *, ep_h, sec_face, col_face=None, t_cf=None):
    """The gold's itemised extra plates of a joint, regenerated for the new joint height / plates: rib stiffeners
    (height from the new extension), the knee-zone column flange plate (the new thickness and height); other items
    (web plates, gussets) are kept as cfg.py computed them."""
    import sections as S
    out = []
    pf = S.props(sec_face)
    for x in items or []:
        it = str(x.get("item") or "")
        if it == "extension rib stiffeners":
            t_, _h, _L = _parse_txhxl(x.get("size")) or (10.0, 0.0, 0.0)
            ext = ep_h / 2.0 - pf["d"] / 2.0
            L = 1.7 * ext
            out.append(dict(x, size="%.0f x %.0f x %.0f (t x h x L)" % (t_, ext, L),
                            kg_each=round(0.5 * ext * L * t_ * STEEL, 1)))
        elif it == "knee-zone column flange plates" and col_face:
            pc = S.props(col_face)
            if t_cf is None or t_cf <= pc["tf"] + 1e-9:
                continue                                  # no plate: the column's own flange
            h = ep_h + 100.0
            out.append(dict(x, part="column flange plate, replaces the %.0f mm flange (mass: the extra steel)" % pc["tf"],
                            size="%.0f x %.0f x %.0f" % (pc["bf"], t_cf, h),
                            kg_each=round(pc["bf"] * (t_cf - pc["tf"]) * h * STEEL, 1)))
        else:
            out.append(dict(x))
    return out


def _bom_kg(items):
    return sum(float(x.get("kg_each") or 0.0) * int(x.get("qty_per_joint") or 1) for x in items or [])


# ------------------------------------------------------------------------------- the connection design of a run
def _knee_key(conn):
    for key, spec in (conn.get("beam_column") or {}).items():
        if key != "default" and ((spec or {}).get("end_plate") or {}).get("rows"):
            return key
    return None


def base_slots(conn):
    """[(slot, key)] of the column_base specs in declaration order ('base#0', ...): cfg.py builds them in a fixed
    order, so the slot of a base keeps its name when its section key changes with the members."""
    return [("base#%d" % i, k) for i, k in enumerate((conn.get("column_base") or {}).keys())]


def read_conn_design(cfg, knee_col_face):
    """The connection design variables of a cfg (gold or patched): {slot: params}.  Slots: 'knee' (the beam_column
    spec with an end plate), 'knee_panel', 'splice:<key>' for the rafter_splice specs with an end plate (filled by
    read_conn_design_full, which knows the faces), 'base#<i>' for the column_base specs with a shear key."""
    import sections as S
    conn = cfg.get("connections") or {}
    out = {}
    kk = _knee_key(conn)
    if kk:
        spec = conn["beam_column"][kk]
        par = ep_params(spec, kk)
        par["t_cf"] = float(spec.get("column_flange_t_mm") or S.props(knee_col_face)["tf"]) if knee_col_face else None
        out["knee"] = par
    kp = conn.get("knee_panel") or {}
    if kp:
        out["knee_panel"] = {"diag_t": float((kp.get("diagonal_stiffener") or {}).get("t_mm") or 0.0),
                             "flange_t": float((kp.get("flange_stiffener") or {}).get("t_mm") or 0.0)}
    for key, spec in (conn.get("rafter_splice") or {}).items():
        if not isinstance(spec, dict) or not (spec.get("end_plate") or {}).get("rows"):
            continue
        out["splice:" + key] = None                        # filled per joint section by the caller (needs the face)
    for slot, key in base_slots(conn):
        spec = conn["column_base"][key]
        if isinstance(spec, dict) and spec.get("shear_key"):
            sk = spec["shear_key"]
            dims = sk.get("_dims") or _key_dims_from_size(sk.get("size"))
            out[slot] = {"key": dims, "fck": float(spec.get("fck_MPa") or 30.0),
                         "b_max": min(float(spec.get("B_mm") or 1e9), float(spec.get("L_mm") or 1e9))}
        pl = _plate_params(spec)
        if pl:
            # third wave: the base plate thickness and the anchor diameter are design variables too
            out.setdefault(slot, {"key": None, "fck": float(spec.get("fck_MPa") or 30.0),
                                  "b_max": min(float(spec.get("B_mm") or 1e9), float(spec.get("L_mm") or 1e9))})
            out[slot]["plate"] = pl
    return out


def _plate_params(spec):
    """{'t', 'd'} of a slab base (plate thickness, anchor diameter) or None (embedded / gusseted / no plate)."""
    if not isinstance(spec, dict) or not spec.get("t_plate_mm") or spec.get("stiffeners") or \
            str(spec.get("type") or "").lower() == "embedded":
        return None
    a = spec.get("anchors") if isinstance(spec.get("anchors"), dict) else {}
    return {"t": float(spec["t_plate_mm"]), "d": int(a["d_mm"]) if a.get("d_mm") else None}


def _key_dims_from_size(size):
    m = re.match(r"cruciform 2 x ([\d.]+) x ([\d.]+), ([\d.]+) deep", str(size or ""))
    return [float(v) for v in m.groups()] if m else None


def patch_connections(cfg, design, sections):
    """Apply a connection design {slot: params} to cfg['connections'] in place.  sections = {'knee_col_face':
    <column section at the knee>, 'splice_face': {key: section}} (the joint faces of THIS cfg)."""
    import sections as S
    conn = cfg.get("connections") or {}
    for slot, par in (design or {}).items():
        if par is None:
            continue
        if slot == "knee":
            face = _knee_key(conn)
            if not face:
                raise KeyError("patch_connections: no beam_column spec with an end plate (the knee)")
            spec = conn["beam_column"][face]
            t_old = float(spec["end_plate"]["t_plate_mm"])
            ep = make_ep(par, face)
            spec["end_plate"] = ep
            h = ep_height(face, par["n_out"], pitch_of(par, face))
            if par.get("t_cf") is not None:
                spec["column_flange_t_mm"] = par["t_cf"]
            sh = spec.get("shear")
            if isinstance(sh, dict):
                r = par["t"] / t_old
                sh["t_plate_mm"] = par["t"]
                sh["h_plate_mm"] = h
                sh["fy_plate_MPa"] = plate_fy(par["t"], sh.get("plate_grade") or par["plate_grade"])
                if isinstance(sh.get("block_shear_areas"), dict):
                    sh["block_shear_areas"] = {k: v * r for k, v in sh["block_shear_areas"].items()}
            spec["bom_plates"] = regen_bom_plates(spec.get("bom_plates"), ep_h=h, sec_face=face,
                                                  col_face=sections.get("knee_col_face"), t_cf=par.get("t_cf"))
            spec["peb_levers_design"] = dict(par, height_mm=round(h, 1))
        elif slot == "knee_panel":
            kp = conn.setdefault("knee_panel", {})
            if par.get("diag_t") and kp.get("diagonal_stiffener"):
                kp["diagonal_stiffener"]["t_mm"] = par["diag_t"]
                kp["diagonal_stiffener"]["fy_MPa"] = plate_fy(par["diag_t"], "E250")
            if par.get("flange_t") and kp.get("flange_stiffener"):
                kp["flange_stiffener"]["t_mm"] = par["flange_t"]
                kp["flange_stiffener"]["fy_MPa"] = plate_fy(par["flange_t"], "E250")
        elif slot.startswith("splice:"):
            key = slot.split(":", 1)[1]
            spec = (conn.get("rafter_splice") or {}).get(key)
            face = (sections.get("splice_face") or {}).get(key)
            if not spec or not face:
                continue
            ep = make_ep(par, face)
            spec["end_plate"] = ep
            h = ep_height(face, par["n_out"], pitch_of(par, face))
            spec["bom_plates"] = regen_bom_plates(spec.get("bom_plates"), ep_h=h, sec_face=face)
            spec["peb_levers_design"] = dict(par, height_mm=round(h, 1))
        elif slot.startswith("base#"):
            key = dict(base_slots(conn)).get(slot)
            spec = (conn.get("column_base") or {}).get(key) if key else None
            if not spec:
                continue
            if par.get("key"):
                b, t, h = par["key"]
                spec["shear_key"] = shear_key(b, t, h, plate_fy(t, "E250"), par.get("fck", 30.0))
            elif "key" in par:
                spec.pop("shear_key", None)
            if par.get("plan"):
                spec.update(par["plan"])
                spec["peb_levers_plan_widened"] = dict(par["plan"])
            if par.get("plate"):
                apply_plate(spec, par["plate"], cfg.get("plate_grade"))
    return cfg


BASE_WIDEN_STEP_MM = 20.0
BASE_WIDEN_MAX_MM = 200.0
# IS 456 concrete grades for the shear key's concrete bearing (the key record the sizer builds); plate bearing takes
# the engine's rule (india_connections.CONCRETE_GRADES_MPA)
FCK_GRADES_MPA = (30.0, 35.0, 40.0, 45.0, 50.0)


def widen_for_plate(cfg, spec, entries, key_dims=None, margin=1.0, floor=None):
    """IS 800:2026 re-size (Dec 2026): the smallest growth of both plan sides of a slab base (20 mm steps, up to
    200 mm) under which some plate thickness and anchor diameter pass (size_base_plate).  Returns ({'L_mm', 'B_mm'},
    {'t', 'd'}) or None."""
    if not isinstance(spec, dict) or not spec.get("B_mm") or not spec.get("L_mm"):
        return None
    L, B = float(spec["L_mm"]), float(spec["B_mm"])
    # the concrete grade rule is the engine's (india_connections.base_plate_design_biaxial raises fck up to M50 for
    # plate bearing before a bearing row fails): a plan that still fails needs a larger plate
    k = 1
    while k * BASE_WIDEN_STEP_MM <= BASE_WIDEN_MAX_MM + 1e-9:
        plan = {"L_mm": L + k * BASE_WIDEN_STEP_MM, "B_mm": B + k * BASE_WIDEN_STEP_MM}
        pl = size_base_plate(cfg, dict(spec, **plan), entries, key_dims=key_dims, margin=margin, floor=floor)
        if pl:
            return plan, pl
        k += 1
    return None


def bkeys_of(cfg):
    return dict(base_slots(cfg.get("connections") or {}))


def widen_for_key(cfg, base_key, need, fck, margin, floor=None):
    """IS 800:2026 re-size (Dec 2026): the smallest widening of a slab base's smaller plan side (20 mm steps, up to
    square) under which a catalogue shear key carries need.  Returns {'plan': {'B_mm' | 'L_mm': v}, 'b_max', 'key',
    'key_kg'} or None."""
    spec = ((cfg.get("connections") or {}).get("column_base") or {}).get(base_key) if base_key else None
    if not isinstance(spec, dict) or not spec.get("B_mm") or not spec.get("L_mm"):
        return None
    B, L = float(spec["B_mm"]), float(spec["L_mm"])
    side, lo, hi = ("B_mm", B, L) if B <= L else ("L_mm", L, B)
    fcks = [fck] + [f for f in FCK_GRADES_MPA if f > fck + 1e-9]
    for f in fcks[1:]:                       # the concrete grade first (no steel), then the plate width
        dims, kgk = size_key(need, f, margin=margin, b_max=lo, floor=floor)
        if dims != "none_fits":
            return {"plan": {"fck_MPa": f}, "b_max": lo, "key": dims, "key_kg": kgk, "fck": f}
    v = lo
    while v < hi - 1e-9:
        v = min(v + BASE_WIDEN_STEP_MM, hi)
        dims, kgk = size_key(need, fcks[-1], margin=margin, b_max=v, floor=floor)
        if dims != "none_fits":
            plan = {side: v}
            if fcks[-1] > fck:
                plan["fck_MPa"] = fcks[-1]
            return {"plan": plan, "b_max": v, "key": dims, "key_kg": kgk, "fck": fcks[-1]}
    return None


def apply_plate(spec, pl, plate_grade=None):
    """Third wave: set a base spec's plate thickness (IS 2062 Table 3 fy for it) and anchor diameter (IS 4000
    Table 2 thread stress area)."""
    import india_connections as C
    t = float(pl["t"])
    spec["t_plate_mm"] = t
    spec["fy_plate_MPa"] = plate_fy(t, spec.get("plate_grade") or plate_grade or "E250")
    a = spec.get("anchors")
    if isinstance(a, dict) and pl.get("d"):
        d = int(pl["d"])
        a["d_mm"] = d
        if d in C.IS4000_STRESS_AREA_MM2:
            a["Anb_mm2"] = C.IS4000_STRESS_AREA_MM2[d][1]
    return spec


# ------------------------------------------------------------------------------- itemised connection mass
def connection_items(cfg, counts, faces):
    """{item: kg} of the connection plates this module resizes, for the take-off correction (one basis for the gold
    and every variant).  counts = {'knee': n, 'splice:<key>': n, 'base#<i>': n}; faces = {'knee_col_face',
    'splice_face': {key: sec}}."""
    import sections as S
    conn = cfg.get("connections") or {}
    out = {}
    for key, spec in (conn.get("beam_column") or {}).items():
        ep = (spec or {}).get("end_plate") or {}
        if key == "default" or not ep.get("rows"):
            continue
        n = counts.get("knee", 0)
        par = ep_params(spec, key)
        h = ep_height(key, par["n_out"], pitch_of(par, key))
        b = float(spec.get("plate_b_mm") or (S.props(key)["bf"] + 50.0))
        out["knee end plates"] = n * b * float(ep["t_plate_mm"]) * h * STEEL
        out["knee extra plates"] = n * sum(float(x.get("kg_each") or 0) * int(x.get("qty_per_joint") or 1)
                                           for x in spec.get("bom_plates") or []
                                           if x.get("item") in ("extension rib stiffeners",
                                                                "knee-zone column flange plates"))
        kp = conn.get("knee_panel") or {}
        cf = faces.get("knee_col_face")
        if cf and kp:
            pc, pb = S.props(cf), S.props(key)
            fs, ds = kp.get("flange_stiffener") or {}, kp.get("diagonal_stiffener") or {}
            Lst = pc["d"] - 2 * pc["tf"]
            out["knee stiffeners"] = n * (2 * float(fs.get("n", 2)) * float(fs.get("b_mm", 0)) * float(fs.get("t_mm", 0))
                                          * Lst + float(ds.get("n", 2)) * float(ds.get("b_mm", 0)) *
                                          float(ds.get("t_mm", 0)) * math.hypot(pc["d"], pb["d"])) * STEEL
    for key, spec in (conn.get("rafter_splice") or {}).items():
        ep = (spec or {}).get("end_plate") or {}
        face = (faces.get("splice_face") or {}).get(key)
        if not ep.get("rows") or not face:
            continue
        n = counts.get("splice:" + key, 0)
        par = ep_params(spec, face)
        h = ep_height(face, par["n_out"], pitch_of(par, face))
        npl = 1 if key == "canopy_root" else 2
        b = float(spec.get("plate_b_mm") or (S.props(face)["bf"] + 50.0))
        out["%s end plates" % key] = n * npl * b * float(ep["t_plate_mm"]) * h * STEEL
        out["%s extra plates" % key] = n * sum(float(x.get("kg_each") or 0) * int(x.get("qty_per_joint") or 1)
                                               for x in spec.get("bom_plates") or []
                                               if x.get("item") == "extension rib stiffeners")
    for slot, key in base_slots(conn):
        spec = conn["column_base"][key]
        if not isinstance(spec, dict):
            continue
        n = counts.get(slot, 0)
        sk = spec.get("shear_key")
        if n:
            out["shear keys %s" % slot] = n * float((sk or {}).get("mass_kg") or 0.0)
        if n and spec.get("t_plate_mm") and spec.get("L_mm") and spec.get("B_mm"):
            # third wave: base plates are resized (base_plate_cases / size_base_plate)
            out["base plates %s" % slot] = n * float(spec["L_mm"]) * float(spec["B_mm"]) * float(spec["t_plate_mm"]) * STEEL
    return {k: round(v, 2) for k, v in out.items()}


# =================================================================================================== frame worker
def _install_run_paths(run_dir):
    for p in (HERE, ENGINE_ROOT, run_dir):
        if p not in sys.path:
            sys.path.insert(0, p)


def frame_worker(run_dir):
    """Child process: one full pipeline run of run_dir/variant.json; writes run_dir/result.json."""
    v = json.load(open(os.path.join(run_dir, "variant.json")))
    _install_run_paths(run_dir)
    os.chdir(run_dir)
    jobs_root, name = os.path.dirname(os.path.abspath(run_dir)), os.path.basename(os.path.abspath(run_dir))
    os.environ["STEEL_BUILDER_JOBS"] = jobs_root
    os.environ["STELTIC_HR_ROOT"] = ENGINE_ROOT
    t0 = time.time()
    res = {"run_dir": run_dir, "ok": False}
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            import engine3d as E
            E.activate_si_units()
            import peb_levers as PL
            for rl in v.get("rods") or []:
                PL.register_rod(rl)
            mod = exec_with_overrides(os.path.join(run_dir, "cfg.py"), v.get("overrides") or {})
            cfg = mod.cfg
            for k, val in (v.get("cfg_patch") or {}).items():
                _set_path(cfg, k, val)
            rules = dict(v.get("rules") or {})
            if rules.pop("_anchor_min_2026", None):
                res["anchors_raised"] = raise_anchor_minimum(cfg)
            if rules.pop("_strut_support_stiffeners", None):
                res["strut_support_stiffeners"] = declare_strut_support_stiffeners(cfg)
            hc_ = rules.pop("_base_hc_mm", None)
            if hc_:
                res["base_hc_declared"] = declare_base_clear_height(cfg, hc_)
            rules["_dump_element_inputs"] = True
            cfg["peb_rules"] = rules
            faces = joint_faces(mod.__dict__, cfg, v.get("job_spec") or {})
            if v.get("connections"):
                patch_connections(cfg, v["connections"], faces)
            cb = v.get("conn_mass_basis")
            if cb:
                # the gold's declared plate take-off, corrected by the change of the itemised (resized) plates
                items = calib_items(cb, connection_items(cfg, cb["counts"], faces))
                cfg["peb_connection_mass_kg"] = round(float(cb["gold_kg"]) + sum(items.values()) - float(cb["items_kg"]), 1)
                cfg["peb_connection_mass_basis"] = (
                    "PEB-LEVERS: the gold's declared plate take-off %.0f kg corrected by the auto-sized connection plates "
                    "(peb_autosize.connection_items: %.0f kg now against %.0f kg in the gold)"
                    % (float(cb["gold_kg"]), sum(items.values()), float(cb["items_kg"])))
            import pipeline as P
            import plot_model as PM
            import static_model as SM
            PM.figures = lambda *a, **k: "skipped (peb_autosize)"
            E.export_model = lambda *a, **k: "skipped (peb_autosize)"
            SM.export_static_model = lambda *a, **k: "skipped (peb_autosize)"
            out = P.design_and_report(name, cfg, do_report=False)
            res["pipeline"] = {k: out.get(k) for k in ("blocked", "error", "model_valid", "peb_rules_note")}
            pkg_path = os.path.join(run_dir, "design", "calc_package.json")
            pkg = json.load(open(pkg_path))
            import india_seismic_gates as G
            st = G.design_status(E.CFG[name], pkg, job_dir=run_dir)
            res["design_status"] = {"status": st["status"], "reasons": st["reasons"]}
            import peb_build as PB
            snap = PB.snapshot()
            counts = joint_counts(cfg, snap)
            res["counts"] = counts
            res["faces"] = faces
            res["connection_items"] = connection_items(cfg, counts, faces)
            res["connection_design"] = read_conn_design_full(cfg, faces)
            res["rafter_lines"] = {"%s,%s" % k: v for k, v in (snap.get("rafter_lines") or {}).items()}
            res["gravity_elements"] = sorted(int(t) for t in snap.get("gravity") or [])
            res["cfg_values"] = {"D_roof": cfg.get("D_roof"), "Lr": cfg.get("Lr"), "system": cfg.get("system"),
                                 "R_x": cfg.get("R_x"), "R_y": cfg.get("R_y"),
                                 "peb_connection_mass_kg": cfg.get("peb_connection_mass_kg"),
                                 "apply_is18168": cfg.get("apply_is18168")}
            res["ok"] = True
    except Exception:
        import traceback
        res["exception"] = traceback.format_exc()[-6000:]
    res["elapsed_s"] = round(time.time() - t0, 1)
    open(os.path.join(run_dir, "worker_stdout.txt"), "w").write(buf.getvalue()[-200000:])
    json.dump(res, open(os.path.join(run_dir, "result.json"), "w"), indent=1, default=str)
    return res


def calib_items(calib, items):
    """Third wave: the itemised plates of a variant on the basis of the calibration -- a calibration made before the
    base plates were itemised (the October study) has no 'base plates' items, so they are left out of the correction
    (the gold's declared take-off still holds them)."""
    if isinstance((calib or {}).get("items"), dict):
        return {k: v for k, v in items.items() if k in calib["items"]}
    return dict(items)


def _set_path(d, path, val):
    """cfg_patch key 'a/b/c' sets d['a']['b']['c']."""
    ks = path.split("/")
    for k in ks[:-1]:
        d = d.setdefault(k, {})
    d[ks[-1]] = val


def joint_faces(ns, cfg, spec):
    """The joint face sections of THIS cfg: the column section at the knee (job spec 'knee_column' names the
    column constant; its top section) and, per rafter_splice key, the face section of the joint it designs."""
    import peb_build as PB
    out = {"knee_col_face": None, "splice_face": {}}
    kc = spec.get("knee_column")
    if kc and kc in ns:
        out["knee_col_face"] = PB.section_at(ns[kc], 1.0)
    for key, const in (spec.get("splice_faces") or {}).items():
        lab = ns.get(const[0]) if isinstance(const, (list, tuple)) else ns.get(const)
        f = const[1] if isinstance(const, (list, tuple)) else 1.0
        if lab:
            out["splice_face"][key] = PB.section_at(lab, f)
    return out


def joint_counts(cfg, snap):
    """Joint counts of the built model (fixed geometry): knees (moment-connected column tops), splice nodes per
    rafter_splice spec key, bases per column_base spec key (the BOM assignment: role-keyed, then section, then
    'default')."""
    import peb_checks as PC
    counts = {}
    knees = [ch for ch in (snap.get("chains") or {}).values() if ch.get("kind") == "column" and not ch.get("releases")]
    counts["knee"] = len(knees)
    for nd, spl in (snap.get("splices") or {}).items():
        kind = spl.get("kind")
        if kind not in ("apex", "rafter_splice", "canopy_root"):
            continue
        sp, key = PC._spec(cfg, kind, [spl.get("sec_left"), spl.get("sec_right")])
        if sp:
            counts["splice:" + key] = counts.get("splice:" + key, 0) + 1
    conn = cfg.get("connections") or {}
    bases = []
    for t, e in (snap.get("elements") or {}).items():
        m = (snap.get("members") or {}).get(e["member"]) or {}
        if m.get("kind") == "column" and int(e["n1"]) // 100000 == 0:
            bases.append((t, e["section"], m))
    assigned = set()
    slot_of = {k: sl for sl, k in base_slots(conn)}
    specs = sorted((conn.get("column_base") or {}).items(),
                   key=lambda kv: (0 if ":" in kv[0] else (2 if kv[0] == "default" else 1)))
    for key, spec in specs:
        sec_k = key.split(":", 1)[1] if ":" in key else key
        hit = [b for b in bases if b[0] not in assigned and (key == "default" or b[1] == sec_k or
                                                              (":" in key and b[2].get("section") == sec_k))]
        assigned.update(b[0] for b in hit)
        if hit:
            counts[slot_of[key]] = len(hit)
    return counts


def read_conn_design_full(cfg, faces):
    """read_conn_design with the splice slots filled (needs the joint faces)."""
    d = read_conn_design(cfg, faces.get("knee_col_face"))
    conn = cfg.get("connections") or {}
    for slot in list(d):
        if slot.startswith("splice:"):
            key = slot.split(":", 1)[1]
            face = (faces.get("splice_face") or {}).get(key)
            if face:
                d[slot] = ep_params(conn["rafter_splice"][key], face)
            else:
                d.pop(slot)
    return d


# =================================================================================================== local model
def _eps(fy):
    return math.sqrt(250.0 / float(fy))


def fy_of(sec, grade):
    import india_is800 as I8
    import sections as S
    p = S.props(sec)
    m = I8.material_for_section(p, grade)
    # fix C: no grade -> the E250 band of the governing thickness (was 250 MPa whatever the thickness)
    return float(m.get("fy_MPa") or I8.fy_is2062("E250", I8.governing_thickness_mm(p) or 1.0))


LOCAL_RECORDS_K = 3


def local_records(recs, k=LOCAL_RECORDS_K):
    """The combinations the LOCAL model checks for one element (third wave, after engine fix A, 2026-11-06): the full
    run checks every combination (design_pipeline.member_check_records), which made each local evaluation 8 times
    slower; the local model is a proposal aid only (every proposal is verified by a full run), so it keeps a
    sign-aware subset -- the k largest and the k smallest of every signed record field (N, both end moments and the
    in-span moments of both axes, their free span moments, the in-span hogging minimum), the k largest |V| / |Vmaj| /
    |Vmin|, and the k largest of the combined proxy |N|/max|N| + |Mmaj|/max|Mmaj| + |Mmin|/max|Mmin| for each sign of
    the major-axis end moment -- so the governing hogging and sagging cases (engine fix A) and the compression that
    sets the web class (fix B) are both kept.  A miss is caught by the full run and fed back through the margins."""
    import static_model as SM
    if len(recs) <= 4 * k:
        return dict(recs)
    F = SM.REC_FIELDS
    keep = set()
    labs = list(recs)

    def val(l, f):
        r = recs[l]
        i = F.index(f)
        try:
            return float(r[i]) if len(r) > i and r[i] is not None else 0.0
        except (TypeError, ValueError):
            return 0.0
    for f in ("N", "Mmaj_i", "Mmaj_j", "Mmin_i", "Mmin_j", "Mmaj_sag_max", "Mmaj_span", "Mmin_span", "Mmaj_free",
              "Mmin_free", "Mmaj_hog_min"):
        if f not in F:
            continue
        vs = sorted(labs, key=lambda l: val(l, f))
        if any(val(l, f) for l in vs):
            keep |= set(vs[:k]) | set(vs[-k:])
    for f in ("V", "Vmaj", "Vmin"):
        if f in F:
            keep |= set(sorted(labs, key=lambda l: -abs(val(l, f)))[:k])
    mx = {f: max([abs(val(l, f)) for l in labs] or [0.0]) or 1.0 for f in ("N", "Mmaj", "Mmin")}
    for sgn in (1.0, -1.0):
        def score(l):
            mm = max(sgn * val(l, "Mmaj_i"), sgn * val(l, "Mmaj_j"), 0.0)
            return abs(val(l, "N")) / mx["N"] + mm / mx["Mmaj"] + abs(val(l, "Mmin")) / mx["Mmin"]
        keep |= set(sorted(labs, key=lambda l: -score(l))[:k])
    return {l: recs[l] for l in labs if l in keep}


class LocalModel:
    """The frozen-force model of one full run: exact member / station checks, the PEB knee and splice checks and the
    base shear keys for candidate sections, and the predicted sway / lambda_cr of a typical frame."""

    def __init__(self, run_dir, spec, x, rules):
        import peb_build as PB
        import sections as S
        import engine3d as E
        E.activate_si_units()
        self.run_dir, self.spec, self.x0, self.rules = run_dir, spec, dict(x["members"]), dict(rules)
        d = os.path.join(run_dir, "design")
        self.pkg = json.load(open(os.path.join(d, "calc_package.json")))
        self.dump = {int(k): v for k, v in json.load(open(os.path.join(d, "peb_element_inputs.json"))).items()}
        mcf = json.load(open(os.path.join(d, "member_combo_forces.json")))["elements"]
        self.res = json.load(open(os.path.join(run_dir, "result.json")))
        snap = json.load(open(os.path.join(d, "cfg_snapshot.json")))
        self.cfg = snap.get("cfg") if isinstance(snap.get("cfg"), dict) else snap
        self.cfg["peb_rules"] = {k: v for k, v in rules.items() if not k.startswith("_")}
        for lab in set(self.x0.values()):
            PB.ensure(lab)
        peb = self.pkg["peb"]
        self.members, self.chains = peb["members"], peb["chains"]
        for m in self.members.values():
            PB.ensure(m["section"]) if m.get("parse") in ("welded", "tapered") else None
        self.reg, self.envt = {}, {}
        for t, e in self.dump.items():
            mm = e["member"]
            self.reg[t] = (e["kind"], mm["section"], int(mm["node_i"]), int(mm["node_j"]))
        for k, e in mcf.items():
            t = int(k)
            self.envt[t] = {"records": e.get("records") or {}, "conn": e.get("conn_only_records") or {}}
            if t not in self.reg:
                self.reg[t] = (e["kind"], e["section"], None, None)
        self.recs = {}
        for t, e in self.dump.items():
            allr = self.envt.get(t, {}).get("records") or {}
            self.recs[t] = local_records({l: allr[l] for l in e["records"] if l in allr})
        # const -> members / elements; clusters (consts that share a chain)
        self.const_of_label = {}
        for c, lab in self.x0.items():
            if lab in self.const_of_label:
                raise ValueError("constants %s and %s share the label %s: tie them in the job spec"
                                 % (self.const_of_label[lab], c, lab))
            self.const_of_label[lab] = c
        self.mem_of_const = {c: sorted(mid for mid, m in self.members.items() if m["section"] == lab)
                             for c, lab in self.x0.items()}
        self.el_of_mem = {mid: [int(t) for t in m["elements"] if int(t) in self.dump] for mid, m in self.members.items()}
        self.cluster = {}
        for c in self.x0:
            chains = {self.members[mid]["chain"] for mid in self.mem_of_const[c]}
            cl = set()
            for ch in chains:
                for mid in (self.chains.get(ch) or {}).get("members") or []:
                    lab = self.members[mid]["section"]
                    if lab in self.const_of_label:
                        cl.add(self.const_of_label[lab])
            self.cluster[c] = tuple(sorted(cl | {c}))
        self._dc_cache = {}
        self._t2_cache = {}
        self._strut_cache = {}
        # PEB-LEVERS (second wave): declared secondary struts on a resized section (IN_Ex1 / IN_Ex3: the gable rafter
        # G_RAF is also the roof-girder chord, cfg['secondary_members'] kind 'strut') are checked with the candidate
        # section and the job script's own demands (they do not depend on the section)
        self.struts = [(self.const_of_label[s_["section"]], s_) for s_ in (self.cfg.get("secondary_members") or [])
                       if str(s_.get("kind") or "").lower() == "strut" and s_.get("section") in self.const_of_label]
        # PEB-LEVERS (second wave): the IS 800 12.11.3.2 strong-column / weak-beam rows of an SMRF run (IN_Ex2 /
        # IN_Ex4: the sizer lightened the columns against the rafters and every full run failed SCWB)
        self._scwb_cache = {}
        self.scwb = self._scwb_rows()
        self._pz_cache = {}
        self.pz = self._pz_rows()
        self.is18 = self._is18()
        self.class26 = self._class26_consts()
        self._geo_excess = {}
        self.knees = self._knee_joints()
        self.knee_shear0 = self._knee_shear0()
        self.base_info = self._bases()
        self.base_fit = self._base_fit()
        self.global0 = self._globals()
        self.F0 = self.flexibility(self.x0)
        self.Fd0 = None                     # third wave: the dado index of the run's design (flexibility_dado), lazily

    # ------------------------------------------------------------------ helpers
    def lab_of_member(self, mid, x):
        lab = self.members[mid]["section"]
        c = self.const_of_label.get(lab)
        return x[c] if c else lab

    def _class26_consts(self):
        """IS 800:2026 re-size (Dec 2026): {constituent: 'plastic' | 'compact'} of the constituents the last full run
        classed in a Section 18 class row (CLASS26_ROWS: 18.10.3 OMF members plastic or compact; 18.11.3.1 SMF
        members and 18.8.4.1 SCBF columns plastic -- compact passes an SMF row only with a declared hinge position,
        which a sizing run does not make).  Empty off the 2026 path and for a non-ductile frame (18.3.5 NDF: no class
        rule)."""
        from is800_edition import design_edition
        if design_edition(self.cfg) != "2026":
            return {}
        el2c = {}
        for c in self.x0:
            for mid in self.mem_of_const.get(c) or []:
                for t in self.el_of_mem.get(mid) or []:
                    el2c[str(t)] = c
        need = {}
        for r in ((self.pkg.get("capacity_design") or {}).get("section12") or {}).get("checks") or []:
            req = CLASS26_ROWS.get(r.get("id"))
            c = el2c.get(str(r.get("member") or "").lstrip("e")) if req else None
            if c is not None and need.get(c) != "plastic":
                need[c] = req
        if need:
            self._mcf_fields = json.load(open(os.path.join(self.run_dir, "design", "member_combo_forces.json")))["fields"]
        return need

    def _class26_of(self, c, p, fy, need=None, lab=None, grade=None):
        """The least favourable IS 800:2026 Table 2 class of section p over the earthquake records of constituent c,
        each member end with its concurrent N, Mz and My (india_is800_s12._seismic_class_2026, the full run's rule);
        None with no earthquake record.  With lab (and grade): each element is classed in its own section of lab (the
        section at the element's mid-length, as the full run models a tapered member), with its own records only --
        a tapered column's deep knee section is never judged with the base's axial-only record."""
        import india_is800_2026 as R26
        import peb_build as PB
        import sections as S
        sec_p = {}

        def props_of(t):
            if lab is None:
                return p, fy
            pe = (self.dump.get(t) or self.dump.get(str(t)) or {}).get("peb") or {}
            f0, f1 = pe.get("f") or (0.0, 1.0)
            s_ = PB.section_at(lab, 0.5 * (f0 + f1))
            if s_ not in sec_p:
                PB.ensure(s_)
                sec_p[s_] = (S.props(s_), fy_of(s_, grade))
            return sec_p[s_]
        order = {"plastic": 1, "compact": 2, "semi-compact": 3, "slender": 4}
        F = self._mcf_fields
        ix = {k: F.index(k) for k in ("N", "Mmaj_i", "Mmaj_j", "Mmin_i", "Mmin_j") if k in F}
        eq = self._eq_labels()
        seen, worst = set(), None
        lim_ix = None if need is None else (0 if need == "plastic" else 1)
        self._last_excess = 0.0
        for mid in self.mem_of_const.get(c) or []:
            for t in self.el_of_mem[mid]:
                p, fy = props_of(t)
                for lab_c, r in (self.envt.get(t, {}).get("records") or {}).items():
                    if lab_c not in eq:
                        continue
                    P = -float(r[ix["N"]])
                    for e in ("i", "j"):
                        mz = float(r[ix["Mmaj_" + e]]) if "Mmaj_" + e in ix else None
                        my = float(r[ix["Mmin_" + e]]) if "Mmin_" + e in ix else 0.0
                        key = (id(p), round(P, -2), round(mz or 0.0, -4), round(my, -4))
                        if key in seen:
                            continue
                        seen.add(key)
                        r26 = R26.section_class(p, fy, loading="bending", axial_only=False, P_N=P, Mz_Nmm=mz,
                                                My_Nmm=my)
                        cls = r26.get("section_class")
                        if order.get(cls, 0) > order.get(worst, 0):
                            worst = cls
                        if lim_ix is not None:
                            # the distance to the class required: sum over the plate elements of ratio / limit - 1
                            ex = sum(max(0.0, float(el["ratio"]) / float(el["limits"][lim_ix]) - 1.0)
                                     for el in r26.get("elements") or [] if el.get("ratio") and el.get("limits"))
                            self._last_excess = max(self._last_excess, ex)
        return worst

    def _is18(self):
        import peb_checks as PC
        s12 = self.s12_cfg()
        return PC._is18_smf(self.cfg, s12, self.cfg.get("system"))

    def s12_cfg(self):
        import india_seismic_gates as G
        cfg = self.cfg
        s = dict(cfg.get("section12_inputs") or {}, zone=G.zone_of(cfg), I=G.importance_of(cfg),
                 height_m=G.building_height_m(cfg), brace_config=cfg.get("brace_config"),
                 apply_is18168=cfg.get("apply_is18168"), eor_weld_exception=cfg.get("eor_weld_exception"),
                 is18168_table2=cfg.get("is18168_table2"))
        s.update({k: cfg[k] for k in ("occupancy", "scwb_pu_basis") if k in cfg})
        if cfg.get("ndf") and not s.get("ndf"):     # as design_pipeline.section12_cfg (fix 2026-12)
            s["ndf"] = cfg["ndf"]
        if cfg.get("peb_rules"):
            s["peb_rules"] = cfg["peb_rules"]
        return s

    # ------------------------------------------------------------------ members
    def buckling_section(self, chain_id, x):
        import peb_build as PB
        import sections as S
        ch = self.chains.get(chain_id) or {}
        cands = []
        for mid in ch.get("members") or []:
            lab = self.lab_of_member(mid, x)
            p = PB.parse(lab)
            if p[0] == "tapered":
                cands.append(PB.section_at(lab, 0.0 if p[1] <= p[2] else 1.0))
            else:
                cands.append(lab)
        for s_ in cands:
            PB.ensure(s_)                 # second wave: a station label of a candidate taper is registered first
        return min(cands, key=lambda s_: float(S.props(s_)["Ix"])) if cands else None

    def element_dc(self, t, x):
        import peb_build as PB
        import design_pipeline as DP
        e = self.dump[t]
        pe = e.get("peb") or {}
        mid = pe.get("member")
        lab = self.lab_of_member(mid, x)
        f0, f1 = pe.get("f") or (0.0, 1.0)
        mem = copy.deepcopy(e["member"])
        mem["section"] = PB.section_at(lab, 0.5 * (f0 + f1))
        m = self.members[mid]
        if m["kind"] in ("column", "rafter"):
            mem["buckling_section"] = self.buckling_section(m["chain"], x)
        else:
            p = PB.parse(lab)
            mem["buckling_section"] = PB.section_at(lab, 1.0 if (p[0] == "tapered" and p[1] > p[2]) else 0.0)
        recs = self.recs[t]
        res = DP.member_checks_is800(self.cfg, {"member": mem, "kind": e["kind"], "records": recs})
        si, sj = PB.section_at(lab, f0), PB.section_at(lab, f1)
        if PB.parse(lab)[0] == "tapered" and si != sj:
            res = DP.peb_station_checks(self.cfg, mem, e["kind"], recs, res, (si, sj))
        dc = res.get("dc")
        return 9.99 if dc is None else float(dc), res.get("governing_check")

    def cluster_dc(self, c, x):
        """Max member / station D/C over the elements of the cluster of constant c with the labels of x."""
        cl = self.cluster[c]
        key = (cl, tuple(x[k] for k in cl))
        if key in self._dc_cache:
            return self._dc_cache[key]
        best = (0.0, None)
        for k in cl:
            for mid in self.mem_of_const[k]:
                for t in self.el_of_mem[mid]:
                    dc, gov = self.element_dc(t, x)
                    if dc > best[0]:
                        best = (dc, "e%d %s" % (t, gov))
        self._dc_cache[key] = best
        return best

    def _scwb_rows(self):
        """[(row, joint node, [(kind 'c' | 'b', element tag, term)])] of the run's 12.11.3.2 SCWB rows with a value."""
        out = []
        for c in ((self.pkg.get("capacity_design") or {}).get("section12") or {}).get("checks") or []:
            if c.get("id") != "12.11.3.2_SCWB" or not isinstance(c.get("value"), (int, float)):
                continue
            m = re.match(r"J(\d+)", str(c.get("member") or ""))
            if not m:
                continue
            terms = []
            for kind, lst in (("c", c.get("columns") or []), ("b", c.get("beams") or [])):
                for tm in lst:
                    try:
                        t = int(str(tm.get("member")).lstrip("e"))
                    except ValueError:
                        t = None
                    if t is None or t not in self.dump:
                        terms = []
                        break
                    terms.append((kind, t, tm))
                if not terms:
                    break
            if terms and any(k == "c" for k, _, _ in terms) and any(k == "b" for k, _, _ in terms):
                out.append((c, int(m.group(1)), terms))
        return out

    def _pz_rows(self):
        """[(row, node, column tag, [beam tags], V_column_N)] of the run's SMRF 12.11.2.3 / 12.11.2.4 panel-zone rows
        (strong-axis joints), the members taken from the SCWB row of the same joint."""
        import india_is800_s12 as S12
        import peb_build as PB
        by_joint = {c.get("member"): (node, terms) for c, node, terms in self.scwb}
        out = []
        for c in ((self.pkg.get("capacity_design") or {}).get("section12") or {}).get("checks") or []:
            det = c.get("detail") or {}
            inp = det.get("inputs") or {}
            if c.get("id") != "12.11.2.3_panel_zone" or not det.get("found") or c.get("column_axis") != "major" \
                    or not inp.get("V_design_N") or c.get("member") not in by_joint:
                continue
            node, terms = by_joint[c["member"]]
            cols = [t for k, t, _ in terms if k == "c"]
            beams = [t for k, t, _ in terms if k == "b"]
            mps, d0, tf0 = [], None, None
            for t in beams:
                sec = self.face_section(t, node, self.x0)          # the section at the joint face (D-T7)
                PB.ensure(sec)
                m = {k: v for k, v in self.dump[t]["member"].items() if k not in ("fy_MPa", "fu_MPa")}
                m["section"] = sec
                pb = S12._props(m)
                mps.append(float(pb["Zx"]) * S12._fy(m, pb)[0])
                d0, tf0 = (pb["d"], pb["tf"]) if d0 is None else (d0, tf0)
            if not mps or abs(float(inp.get("d_beam_mm") or 0.0) - float(d0)) > 1.0:
                continue                 # the row's beam is not the one recorded in the SCWB row: leave it to the run
            vcol = max(S12.panel_zone_design_shear(mps, d0, tf0, 0.0) - float(inp["V_design_N"]), 0.0)
            out.append((c, node, cols[0], beams, vcol))
        return out

    def pz_dc(self, x):
        """Max panel-zone ratio (12.11.2.3 shear at the 12.11.2.2 moments, 12.11.2.4 individual web t >= (dp+bp)/90)
        over the run's SMRF strong-axis joints with the face sections of x; the run's doubler and column shear."""
        import india_is800 as I8
        import india_is800_s12 as S12
        import peb_build as PB
        best = (0.0, None)
        for c, node, tc, beams, vcol in self.pz:
            csec = self.face_section(tc, node, x)
            bsecs = tuple(self.face_section(t, node, x) for t in beams)
            key = (c.get("member"), csec) + bsecs
            if key not in self._pz_cache:
                mps, d0, tf0 = [], None, None
                for t, sec in zip(beams, bsecs):
                    PB.ensure(sec)
                    m = {k: v for k, v in self.dump[t]["member"].items() if k not in ("fy_MPa", "fu_MPa")}
                    m["section"] = sec
                    pb = S12._props(m)
                    mps.append(float(pb["Zx"]) * S12._fy(m, pb)[0])
                    d0, tf0 = (pb["d"], pb["tf"]) if d0 is None else (d0, tf0)
                PB.ensure(csec)
                mc = {k: v for k, v in self.dump[tc]["member"].items() if k not in ("fy_MPa", "fu_MPa")}
                mc["section"] = csec
                pc = S12._props(mc)
                fyc = S12._fy(mc, pc)[0]
                inp = (c.get("detail") or {}).get("inputs") or {}
                pz = I8.panel_zone_check(d_beam_mm=d0, V_design_N=S12.panel_zone_design_shear(mps, d0, tf0, vcol),
                                         fy_MPa=fyc, doubler_t_mm=float(inp.get("doubler_t_mm") or 0.0),
                                         doubler_grade=inp.get("doubler_grade"), doubler_fy_MPa=inp.get("doubler_fy_MPa"),
                                         continuity_plates=True, n_webs=1, d_col_mm=pc["d"], tw_mm=pc["tw"],
                                         bf_mm=pc["bf"], tf_mm=pc["tf"])
                dc = float(pz.get("dc") or 0.0)
                for pl in pz.get("plates") or []:
                    if pl.get("t_mm") and pl.get("t_min_mm"):
                        dc = max(dc, float(pl["t_min_mm"]) / float(pl["t_mm"]))
                self._pz_cache[key] = dc
            dc = self._pz_cache[key]
            if dc > best[0]:
                best = (dc, "IS 800 12.11.2.3 / 12.11.2.4 panel zone at %s" % c.get("member"))
        return best

    def face_section(self, t, node, x):
        """The section of element t at the joint node with the labels of x (D-T7: a tapered member enters the joint
        with its section at the joint face)."""
        import peb_build as PB
        e = self.dump[t]
        pe = e.get("peb") or {}
        mid = pe.get("member")
        if mid is None or mid not in self.members:
            return e["member"]["section"]
        lab = self.lab_of_member(mid, x)
        if PB.parse(lab)[0] != "tapered":
            return lab
        f0, f1 = pe.get("f") or (0.0, 1.0)
        return PB.section_at(lab, f0 if int(e["member"]["node_i"]) == int(node) else f1)

    def scwb_dc(self, x):
        """Max 1.2 / (sum Mpc / sum Mpb) over the run's SCWB joints with the labels of x (the engine's
        india_is800_s12 helpers: the column axial load of the run, Mpc reduced per 9.3.1.2, Mpb = Zp fy)."""
        import india_is800_s12 as S12
        import peb_build as PB
        best = (0.0, None)
        for c, node, terms in self.scwb:
            secs = tuple(self.face_section(t, node, x) for _, t, _ in terms)
            key = (c.get("member"),) + secs
            if key not in self._scwb_cache:
                sMpc = sMpb = 0.0
                for (kind, t, tm), sec in zip(terms, secs):
                    PB.ensure(sec)
                    m = {k: v for k, v in self.dump[t]["member"].items() if k not in ("fy_MPa", "fu_MPa")}
                    m["section"] = sec
                    p = S12._props(m)
                    fy, _ = S12._fy(m, p)
                    if kind == "c":
                        sMpc += S12._mpc_reduced(p, fy, tm.get("P_N"), tm.get("axis") or "z")[0]
                    else:
                        sMpb += float(p["Zx"]) * fy
                self._scwb_cache[key] = (1.2 / (sMpc / sMpb)) if (sMpc > 0 and sMpb > 0) else 9.99
            dc = self._scwb_cache[key]
            if dc > best[0]:
                best = (dc, "IS 800 12.11.3.2 SCWB at %s" % c.get("member"))
        return best

    def strut_dc(self, x):
        """Max D/C of the declared secondary struts that use a resized section, with the labels of x (the engine's
        design_pipeline.secondary_strut_checks).  Returns (dc, governing) -- (0, None) when there is none."""
        import design_pipeline as DP
        import peb_build as PB
        best = (0.0, None)
        for c, s_ in self.struts:
            lab = x.get(c, s_["section"])
            key = (s_.get("id"), lab)
            if key not in self._strut_cache:
                PB.ensure(lab)
                r = DP.secondary_strut_checks(self.cfg, dict(s_, section=lab))
                dc = r.get("DC")
                self._strut_cache[key] = 9.99 if dc is None else float(dc)
            dc = self._strut_cache[key]
            if dc > best[0]:
                best = (dc, "secondary strut %s (%s)" % (s_.get("id"), lab))
        return best

    def member_mass(self, x):
        out = 0.0
        for c, lab in x.items():
            for mid in self.mem_of_const.get(c) or []:
                out += mass_kg_m(lab) * float(self.members[mid]["L_mm"]) / 1000.0
        return out

    # ------------------------------------------------------------------ geometric rules (fabrication, route B)
    def geometry_ok(self, c, lab):
        """Fabrication limits and the section rules that are not member checks: flange outstand semi-compact (no
        slender flange: design choice), IS 800 8.6.1.1 (a) unstiffened web d/tw <= 200 eps, minimum web 4 mm,
        tf >= tw; under IS 18168 (route B, SMRF) the Table 2 limits (5.3) and 12.11.3.1 compact or plastic."""
        key = (c, lab)
        if key in self._t2_cache:
            return self._t2_cache[key]
        import peb_build as PB
        import sections as S
        import india_is800 as I8
        k, d = parse(lab)
        fab = self.spec.get("fab") or {}
        out = (True, None)
        if k in ("tapered", "welded"):
            bf, tf, tw = d[-3], d[-2], d[-1]
            Ds = d[:2] if k == "tapered" else d[:1]
            grade = self.cfg.get("steel_grade") or "E350"
            # fix C: the IS 2062 Table 3 band of each plate (was 350 up to 20 mm, 250 for any other grade)
            fyf, fyw = I8.fy_is2062(grade, tf), I8.fy_is2062(grade, tw)
            if tw < float(fab.get("tw_min", 4.0)) - 1e-9:
                out = (False, "web below the minimum")
            elif tf < tw:
                out = (False, "tf < tw")
            elif (bf / 2.0) / tf > 13.6 * _eps(fyf) + 1e-9:
                out = (False, "slender flange (b/tf > 13.6 eps)")
            elif any((D - 2 * tf) / tw > 200.0 * _eps(fyw) + 1e-9 for D in Ds):
                out = (False, "IS 800 8.6.1.1(a) d/tw > 200 eps")
            elif any(D > float(fab.get("D_max", 1500.0)) + 1e-9 or D < float(fab.get("D_min", 200.0)) - 1e-9 for D in Ds):
                out = (False, "depth outside the fabrication range")
            elif bf > float(fab.get("bf_max", 400.0)) + 1e-9 or bf < float(fab.get("bf_min", 120.0)) - 1e-9:
                out = (False, "flange width outside the fabrication range")
            elif self._base_outline_fails(c, lab):
                out = (False, self._base_outline_fails(c, lab))
            if out[0] and c in getattr(self, "base_fit", {}):
                # third wave: the column must sit inside its base plate with 15 mm each side for the welds (sizer rule)
                L_, B_, f_ = self.base_fit[c]
                sb = PB.section_at(lab, f_)
                PB.ensure(sb)
                pb_ = S.props(sb)
                # IS 800:2026 re-size (Dec 2026): a column no larger than the run's own design is accepted -- the
                # declared (as-built) column already sits on that plate (the IN_Ex1 WI400 gable column on 400 x 260)
                d0 = bf0 = 0.0
                if self.x0.get(c):
                    s0 = PB.section_at(self.x0[c], f_)
                    PB.ensure(s0)
                    d0, bf0 = float(S.props(s0)["d"]), float(S.props(s0)["bf"])
                if (float(pb_["d"]) > max(L_ - 30.0, d0) + 1e-9 or
                        float(pb_["bf"]) > max(B_ - 30.0, bf0) + 1e-9):
                    out = (False, "column %.0f x %.0f does not fit its %.0f x %.0f base plate" % (
                        pb_["d"], pb_["bf"], L_, B_))
            if out[0] and self.is18 and self.spec["members"][c].get("sfrs", True):
                import india_is18168 as I18
                import india_is800_s12 as S12
                comp = "column" if self.spec["members"][c].get("group") == "column" else "beam"
                secs = [PB.section_at(lab, f) for f in ((0.0, 1.0) if k == "tapered" else (0.0,))]
                for s_ in secs:
                    PB.ensure(s_)
                    p = S.props(s_)
                    fy = fy_of(s_, grade)
                    ry = S12._ry({"grade": grade}, p)[0]
                    Ca = self._Ca(c, s_, fy) if comp == "column" else None
                    # review R2-1: a column with no earthquake record has no Ca (never 0) -- the screen does not judge
                    # it; the full run reports the row not evaluated / not applicable
                    r = I18.table2_check(comp, p, fy, ry, Ca=Ca) if (comp != "column" or Ca is not None) else {}
                    if r.get("ok") is False:
                        out = (False, "IS 18168 Table 2 (%s %s)" % (comp, r.get("value")))
                        break
                    # review finding 7 (2026-11-06): the 12.11.3.1 screen classifies as the full run's Section 12 gate
                    # (india_is800_s12.table2_class_by_combination): D-T11 for the gates, the hinge state of each
                    # earthquake record
                    sc = None if self.class26 else self._class_with_N(c, p, fy)   # 2026: the screen below
                    if sc is not None and sc not in ("plastic", "compact"):
                        out = (False, "IS 800 12.11.3.1 %s not compact" % s_)
                        break
            if c in self.class26:
                # IS 800:2026 re-size (Dec 2026): 18.10.3 (OMF members plastic or compact), 18.11.3.1 / 18.8.4.1
                # (SMF members, SCBF columns plastic), as the full run classes them (_class26_of). The class distance
                # is also kept for a candidate a plate rule above already refuses (the gold's 6 mm web at d/tw 170
                # > 200 eps), so a thicker web that clears the rule and comes closer to compact scores as progress
                rule_excess = 0.0
                if out[1] == "slender flange (b/tf > 13.6 eps)":
                    rule_excess = (bf / 2.0) / tf / (13.6 * _eps(fyf)) - 1.0
                elif out[1] == "IS 800 8.6.1.1(a) d/tw > 200 eps":
                    rule_excess = max((D - 2 * tf) / tw for D in Ds) / (200.0 * _eps(fyw)) - 1.0
                grade = self.cfg.get("steel_grade") or "E350"
                need = ("plastic",) if self.class26[c] == "plastic" else ("plastic", "compact")
                sc = self._class26_of(c, None, None, need=need[-1], lab=lab, grade=grade)
                excess = self._last_excess
                bad = (lab, sc) if sc is not None and sc not in need else None
                if bad and out[0]:
                    out = (False, "IS 800:2026 Section 18 class: %s is %s (%s required)"
                           % (bad[0], bad[1], " or ".join(need)))
                if not out[0]:
                    # the distance to the class required (plate ratios over the limits), so the repair of an
                    # infeasible start sees partial progress (a web notch thicker), below one group's violation.
                    # A rule the plate ratios do not measure (tf < tw, minimum web, fabrication range, base fit)
                    # takes the full half-group penalty: a web thickened past its flange is no progress
                    ratio_rule = out[1].startswith(("IS 800:2026 Section 18 class", "slender flange", "IS 800 8.6.1.1"))
                    self._geo_excess[key] = (min(excess + max(rule_excess, 0.0), 0.49 * GEOMETRY_VIOLATION)
                                             if ratio_rule else 0.5 * GEOMETRY_VIOLATION)
        self._t2_cache[key] = out
        return out

    def _eq_labels(self):
        """Labels of the earthquake combinations (Table 4 EL rows and 12.2.3 rows: lateral_kind 'EQ') of the run."""
        if getattr(self, "_eq_lab", None) is None:
            self._eq_lab = {c.get("label") for c in (self.pkg.get("load_combinations") or [])
                            if isinstance(c, dict) and (str(c.get("lateral_kind") or "").upper() == "EQ"
                                                        or set(c.get("tags") or []) & {"is800_12_2_3", "is18168_5_5"})}
        return self._eq_lab

    def _class_with_N(self, c, p, fy):
        """The least favourable IS 800 Table 2 class of section p for the 12.11.3.1 screen, as the full run's Section 12
        gate (india_is800_s12.table2_class_by_combination, Steltic ruling D-T11 for the gates): over the earthquake
        records of constituent c only, each in the hinge state -- the 'generally' web rows with its N (tension + in
        the records); no earthquake record: None (not judged, review R2-1 -- never the N = 0 class)."""
        import india_is800 as I8
        order = {"plastic": 1, "compact": 2, "semi-compact": 3, "slender": 4}
        eq = self._eq_labels()
        worst = None
        for mid in self.mem_of_const.get(c) or []:
            for t in self.el_of_mem[mid]:
                for lab, r in (self.envt.get(t, {}).get("records") or {}).items():
                    if lab not in eq:
                        continue
                    P = -float(r[0])
                    cls = I8.section_class_table2(p, fy, P_N=P, welded=True, axial_only=False)["section_class"]
                    if order.get(cls, 0) > order.get(worst, 0):
                        worst = cls
        return worst

    def _Ca(self, c, sec, fy):
        """IS 18168 Table 2 (ii) Ca of the screen, as the full run (india_is800_s12._ca_governing, CA_EQ_BASIS): the
        largest |P| of the earthquake records of constituent c over Py / gamma_m0; None with no earthquake record
        (review R2-1: never 0)."""
        import sections as S
        eq = self._eq_labels()
        P, seen = 0.0, False
        for mid in self.mem_of_const.get(c) or []:
            for t in self.el_of_mem[mid]:
                for lab, r in (self.envt.get(t, {}).get("records") or {}).items():
                    if lab in eq:
                        P, seen = max(P, abs(float(r[0]))), True
        return P / (fy * float(S.props(sec)["A"]) / 1.10) if seen else None

    # ------------------------------------------------------------------ global predictors
    def _globals(self):
        pkg = self.pkg
        ws = pkg.get("wind_serviceability") or {}
        g = {}
        for dname in ("X", "Y"):
            r = ws.get(dname) or {}
            g["wind_" + dname] = max(float(r.get("ratio_top") or 0.0), float(r.get("ratio_storey") or 0.0))
            if r.get("ratio_dado") is not None:
                # third wave: the dado-top ratio has its own predictor (flexibility_dado): on a fixed-base frame the
                # column moves at the dado top with the stiffness of its lower part, not with the eave sway index
                g["dado_" + dname] = float(r["ratio_dado"])
        for row in pkg.get("drift_table") or []:
            k = "drift_" + str(row.get("dir"))
            g[k] = max(g.get(k, 0.0), float(row.get("dc") or 0.0))
        fs = (pkg.get("peb") or {}).get("frame_stability") or {}
        for dname in ("X", "Y"):
            r = fs.get(dname) or {}
            if r.get("lambda_cr"):
                g["lambda_" + dname] = float(r["lambda_cr"])
        bd = [float(r.get("ratio") or 0.0) for r in pkg.get("beam_deflection") or [] if isinstance(r, dict)]
        g["beam_defl"] = max(bd) if bd else 0.0
        cs = pkg.get("crane_sway") or {}
        if isinstance(cs, dict) and cs.get("ratio") is not None:
            g["crane_sway"] = float(cs["ratio"])
        # PEB-LEVERS (second wave): IS 875-3 9.1(b) -- below f1 = 1.0 Hz the engine asks for the 10.2 gust-factor
        # wind (dynamic_wind gate).  A job without a gust factor must reach f1 >= 1.0 Hz: the first transverse (Y)
        # mode is predicted from the frame flexibility (mass held: conservative for a lighter frame).  IN_Ex1: strict
        # 1.03 Hz; the market bundle went below 1 Hz on every lighter proposal, and the solar-ready variant (PV mass
        # added) starts below 1 Hz, so it is stiffened until it is above.
        md = (pkg.get("irregularity") or {}).get("modes") or {}
        ws_ = ((self.cfg.get("load_plan") or {}).get("wind_summary") or {}) if isinstance(self.cfg, dict) else {}
        if md.get("Ty") and not isinstance(ws_.get("gust_factor"), dict) \
                and float(md["Ty"]) >= float(md.get("Tx") or 0.0):
            g["freq_Y"] = 1.0 / float(md["Ty"])
        return g

    def _frame_columns(self, q):
        """Moment-connected columns of frame line q: [(member, chain, label constant member id)]."""
        out = []
        for mid, m in sorted(self.members.items()):
            if m["kind"] == "column" and list(m.get("line") or [])[:1] == [q]:
                ch = self.chains.get(m["chain"]) or {}
                if ch.get("releases") in ("J", "both"):
                    continue
                out.append((mid, m, ch))
        return out

    def _rafter_supports(self, q, plane):
        """Third wave (multi-span frames): (moment supports, pinned props) of the rafter line of frame line q -- plan
        positions of the rafter-line supports whose column is moment-connected (the eaves of a portal, the interior
        columns of a multi-span moment frame) and of the pinned props (IN_Ex2: CHS gravity columns)."""
        ln = (self.res.get("rafter_lines") or {}).get("%s,%s" % (plane, q))
        if not ln:
            return None
        tops = {}
        for ch in self.chains.values():
            if ch.get("kind") == "column" and ch.get("top") is not None:
                tops[int(ch["top"])] = ch
        mom, pin = set(), set()
        for a, nd in zip(ln.get("a_mm") or [], ln.get("nodes") or []):
            if nd not in (ln.get("supports") or []):
                continue
            ch = tops.get(int(nd))
            if ch is not None and ch.get("releases") in ("J", "both"):
                pin.add(float(a))
            else:
                mom.add(float(a))
        mom |= {float(ln["lo"]), float(ln["hi"])}
        return sorted(mom), sorted(pin - mom)

    @staticmethod
    def rafter_sway_weight(a, mom, pin):
        """Third wave: |m| of the rafter under a unit sway at plan position a.  Between two moment supports with no
        prop the moment is anti-symmetric (1 at each support, 0 at mid-span: the portal case, unchanged); where pinned
        props stand between them (a rafter continuous over gravity columns, IN_Ex2) the support moment decays to zero
        at the first prop -- before, the whole 96 m was weighted as one portal span, so the sizer saw the interior
        rafters as sway members and the full runs overshot the predicted sway."""
        i = max(k for k in range(len(mom)) if mom[k] <= a + 1e-6) if any(m_ <= a + 1e-6 for m_ in mom) else 0
        i = min(i, len(mom) - 2)
        s0, s1 = mom[i], mom[i + 1]
        props = [p_ for p_ in pin if s0 + 1e-6 < p_ < s1 - 1e-6]
        if not props:
            half = (s1 - s0) / 2.0
            return max(0.0, 1.0 - min(a - s0, s1 - a) / half) if half > 0 else 0.0
        if a <= props[0]:
            return max(0.0, 1.0 - (a - s0) / (props[0] - s0))
        if a >= props[-1]:
            return max(0.0, 1.0 - (s1 - a) / (s1 - props[-1]))
        return 0.0

    def flexibility(self, x):
        """Virtual-work flexibility index of the typical frame (spec 'frame_line'): sum of int m^2 / Ix ds over its
        columns (m = z/H, pinned bases; z/H - 1/2, fixed) and rafters (m = 1 at the eaves, 0 at mid-width; third
        wave: per span between moment-connected supports, decaying to 0 at the first pinned prop of a multi-span
        rafter, rafter_sway_weight).  Used as a ratio only (sway, drift, lambda_cr)."""
        import peb_build as PB
        import sections as S
        q = int(self.spec.get("frame_line", 1))
        fixed = str(self.spec.get("base", "pinned")) == "fixed"
        F = 0.0
        width = None
        for mid, m in sorted(self.members.items()):
            if m["kind"] == "rafter" and int(m.get("line", -1)) == q:
                width = max(width or 0.0, float(m.get("a1") or 0.0))
        sup = {}
        for mid, m, ch in self._frame_columns(q):
            lab = self.lab_of_member(mid, x)
            H = float(ch.get("L_mm") or 1.0)
            s0, s1 = float(m.get("s0") or 0.0), float(m.get("s1") or H)
            for k in range(8):
                f = (k + 0.5) / 8.0
                z = s0 + (s1 - s0) * f
                mm = (z / H - 0.5) if fixed else z / H
                F += mm * mm / float(S.props(PB.section_at(lab, f))["Ix"]) * (s1 - s0) / 8.0
        for mid, m in sorted(self.members.items()):
            if not (m["kind"] == "rafter" and int(m.get("line", -1)) == q and width):
                continue
            lab = self.lab_of_member(mid, x)
            pl = m.get("plane", 0)
            if pl not in sup:
                sup[pl] = self._rafter_supports(q, pl)
            a0, a1 = float(m.get("a0") or 0.0), float(m.get("a1") or 0.0)
            start_is_eave = m.get("eave_end") == "start"
            for k in range(8):
                f = (k + 0.5) / 8.0
                a = a0 + (a1 - a0) * f
                if sup[pl] and len(sup[pl][0]) >= 2:
                    mm = self.rafter_sway_weight(a, sup[pl][0], sup[pl][1])
                else:
                    dist = min(a, width - a)
                    mm = max(0.0, 1.0 - dist / (width / 2.0))
                ff = f if start_is_eave else 1.0 - f
                F += mm * mm / float(S.props(PB.section_at(lab, ff))["Ix"]) * abs(a1 - a0) / 8.0
        return F

    def flexibility_dado(self, x):
        """Third wave: index of the column displacement at the top of the brick dado (spec 'dado_height_mm' = a).  A
        fixed-base frame column: int_0^a (H/2 - z)(a - z) / Ix dz over the moment columns of the frame line (the sway
        moment of a fixed-base portal column, inflection at mid-height, times the moment of a unit load at the dado
        top on the column cantilevered from its base) -- the dado top moves with the stiffness of the column's lower
        part, so a stiffer rafter or upper column barely helps (IN_Ex2 H/150 + dado: the eave index stiffened the
        rafters and the full runs failed).  Pinned bases: the dado top follows the eave (the eave index)."""
        import peb_build as PB
        import sections as S
        a = float(self.spec.get("dado_height_mm") or 0.0)
        if a <= 0.0 or str(self.spec.get("base", "pinned")) != "fixed":
            return self.flexibility(x)
        q = int(self.spec.get("frame_line", 1))
        F = 0.0
        for mid, m, ch in self._frame_columns(q):
            lab = self.lab_of_member(mid, x)
            H = float(ch.get("L_mm") or 1.0)
            s0, s1 = float(m.get("s0") or 0.0), float(m.get("s1") or H)
            n = 16
            for k in range(n):
                f = (k + 0.5) / n
                z = s0 + (s1 - s0) * f
                if z >= a:
                    continue
                F += (H / 2.0 - z) * (a - z) / float(S.props(PB.section_at(lab, f))["Ix"]) * (s1 - s0) / n
        return F if F > 0.0 else self.flexibility(x)

    def predicted(self, x):
        r = self.flexibility(x) / self.F0 if self.F0 else 1.0
        g = self.global0
        out = {}
        for k, v in g.items():
            if k.startswith("dado_"):
                # third wave: the dado top by its own index (flexibility_dado), frames (Y) only
                if self.Fd0 is None:
                    self.Fd0 = self.flexibility_dado(self.x0)
                rd = self.flexibility_dado(x) / self.Fd0 if self.Fd0 else r
                out[k] = v * (rd if k.endswith("Y") else 1.0)
            elif k.startswith(("wind_", "drift_", "beam_defl", "crane_sway")):
                out[k] = v * (r if k.endswith("Y") or k in ("beam_defl", "crane_sway") else 1.0)
            elif k.startswith("lambda_"):
                out[k] = v / (r if k.endswith("Y") else 1.0)
            elif k.startswith("freq_"):
                out[k] = v / math.sqrt(r if k.endswith("Y") else 1.0)
        return out

    # ------------------------------------------------------------------ joints
    def _knee_joints(self):
        """The knees of the run: node, the rafter element and the column element at it (from the registry dump)."""
        out = []
        for c in self.pkg.get("connections") or []:
            if not str(c.get("id", "")).startswith("conn-peb-knee-"):
                continue
        tops = {}
        for t, e in self.dump.items():
            pe = e.get("peb") or {}
            if e["kind"] == "col" and pe:
                m = self.members.get(pe.get("member")) or {}
                ch = self.chains.get(m.get("chain")) or {}
                if not ch.get("releases") and int(e["member"]["node_j"]) == int(ch.get("top") or -1):
                    tops[int(ch["top"])] = t
        for nd, tc in sorted(tops.items()):
            tb = None
            for t, e in self.dump.items():
                pe = e.get("peb") or {}
                if e["kind"] == "beam" and pe and nd in (int(e["member"]["node_i"]), int(e["member"]["node_j"])):
                    m = self.members.get(pe.get("member")) or {}
                    if m.get("kind") == "rafter":
                        tb = t
                        break
            if tb is not None:
                out.append({"node": nd, "tc": tc, "tb": tb})
        return out

    def _knee_shear0(self):
        """(V, Mdem) of the run's 12.10.2.4 / 12.11.2.2 knee connection-shear rows (largest V) and the
        connection-moment demand of the same member."""
        ch = (self.pkg.get("capacity_design") or {}).get("section12", {}).get("checks") or []
        knee_beams = {"e%d" % k["tb"] for k in self.knees}
        V = [(c.get("value") or 0.0, c.get("member")) for c in ch if c.get("id") == "connection_shear"
             and c.get("member") in knee_beams and isinstance(c.get("value"), (int, float))]
        if not V:
            return None
        v, mem = max(V)
        M = [c.get("value") for c in ch if c.get("id") == "connection_moment" and c.get("member") == mem
             and isinstance(c.get("value"), (int, float))]
        return (float(v), float(M[0]) if M else None)

    def is18168_6_2_dc(self, x):
        """IS 18168 6.2 (route B rafters) for the labels x: peb_checks.is18168_6_2_records on a registry rebuilt from
        the run with the candidate sections at the element ends (the check reads only geometry and sections)."""
        if not self.is18:
            return 0.0, None
        key = tuple(sorted((c, x[c]) for c in x))
        if key in self._t2_cache:
            return self._t2_cache[key]
        import peb_build as PB
        import peb_checks as PC
        saved = dict(PB._REG)
        try:
            els = {}
            for t, e in self.dump.items():
                pe = e.get("peb")
                if not pe:
                    continue
                lab = self.lab_of_member(pe["member"], x)
                f0, f1 = pe["f"]
                els[int(t)] = dict(pe, sec_i=PB.section_at(lab, f0), sec_j=PB.section_at(lab, f1),
                                   section=PB.section_at(lab, 0.5 * (f0 + f1)))
            rl = {}
            for k, v in (self.res.get("rafter_lines") or {}).items():
                a, b = k.split(",")
                rl[(int(a), int(b))] = v
            PB._REG.clear()
            PB._REG.update(elements=els, members=self.members, chains=self.chains, splices={}, continuous=set(),
                           frame_nodes=set(), gravity=set(self.res.get("gravity_elements") or []), rafter_lines=rl)
            recs = PC.is18168_6_2_records(self.cfg, self.cfg.get("system"), self.s12_cfg())
        finally:
            PB._REG.clear()
            PB._REG.update(saved)
        out = (max([r.get("DC") or 0.0 for r in recs] or [0.0]), recs[0].get("governing_check") if recs else None)
        self._t2_cache[key] = out
        return out

    def face_sections(self, x):
        """(knee column face, knee rafter face) of the labels x (the first knee: all knees share the sections)."""
        import peb_build as PB
        if not self.knees:
            return None, None
        k = self.knees[0]
        ec, eb = self.dump[k["tc"]]["peb"], self.dump[k["tb"]]["peb"]
        labc, labb = self.lab_of_member(ec["member"], x), self.lab_of_member(eb["member"], x)
        fb = eb["f"][0] if int(self.dump[k["tb"]]["member"]["node_i"]) == k["node"] else eb["f"][1]
        return PB.section_at(labc, ec["f"][1]), PB.section_at(labb, fb)

    def _base_fit(self):
        """Third wave: {const: (L_mm, B_mm, f)} -- the smallest slab base plate under the columns of a resized constant
        and the station of its base element (a column deeper than its plate made the engine divide by zero, and a
        plate must extend beyond the column outline)."""
        conn = self.cfg.get("connections") or {}
        specs = sorted((conn.get("column_base") or {}).items(),
                       key=lambda kv: (0 if ":" in kv[0] else (2 if kv[0] == "default" else 1)))
        out, assigned = {}, set()
        for key, spec in specs:
            sec_k = key.split(":", 1)[1] if ":" in key else key
            for t in self.base_info:
                if t in assigned:
                    continue
                pe = self.dump[t].get("peb") or {}
                mlab = (self.members.get(pe.get("member")) or {}).get("section")
                if not (key == "default" or self.reg[t][1] == sec_k or (":" in key and mlab == sec_k)):
                    continue
                assigned.add(t)
                c = self.const_of_label.get(mlab)
                if not c or not _plate_params(spec) or not spec.get("L_mm") or not spec.get("B_mm"):
                    continue
                f = 0.5 * (pe["f"][0] + pe["f"][1]) if pe.get("f") else 0.0
                L, B = float(spec["L_mm"]), float(spec["B_mm"])
                if c not in out or (L, B) < out[c][:2]:
                    out[c] = (L, B, f)
        return out

    def _base_outline_fails(self, c, lab):
        """A column constituent whose base section does not fit its declared base plate (the full run's
        geometry_plate_outline gates: L >= 0.95 d and B >= 0.95 bf about the two axes, india_connections
        base_plate_design / _biaxial).  The sizer keeps the declared plates, so such a section cannot pass; it is
        screened out here instead of failing the next full run (2026-11-06).  Returns the reason or None."""
        import peb_build as PB
        import sections as S
        if c not in (self.spec.get("base_consts") or []):
            return None
        conn = self.cfg.get("connections") or {}
        specs = [v for v in (conn.get("column_base") or {}).values()
                 if isinstance(v, dict) and v.get("B_mm") and v.get("L_mm")]
        if not specs:
            return None
        # the declared plates the bases of this constituent can take (by the member's old section key, else all)
        els = {t for mid in self.mem_of_const.get(c) or [] for t in self.el_of_mem[mid]}
        for t in self.base_info:
            if t not in els:
                continue
            pe = self.dump[t].get("peb") or {}
            f0 = min(pe.get("f") or [0.0])
            sec_b = PB.section_at(lab, f0) if pe else lab
            PB.ensure(sec_b)
            p = S.props(sec_b)
            old = self.reg[t][1]
            mlab = (self.members.get(pe.get("member")) or {}).get("section")
            cand = [v for k, v in (conn.get("column_base") or {}).items() if isinstance(v, dict) and v.get("B_mm")
                    and v.get("L_mm") and (k.split(":", 1)[-1] in (old, mlab))] or specs
            B = max(float(v["B_mm"]) for v in cand)
            L = max(float(v["L_mm"]) for v in cand)
            if L < 0.95 * float(p["d"]) - 1e-6 or B < 0.95 * float(p["bf"]) - 1e-6:
                return ("base section %s outside the declared base plate %g x %g mm (L >= 0.95 d, B >= 0.95 bf)"
                        % (sec_b, B, L))
        return None

    def _bases(self):
        out = []
        for t, e in self.dump.items():
            if e["kind"] == "col" and int(e["member"]["node_i"]) // 100000 == 0:
                out.append(t)
        return sorted(out)


def _section_rename(conn, old, new):
    """Rename a section-keyed connection spec (beam_column / column_base / rafter_splice) after a section change."""
    for grp in ("beam_column", "column_base", "rafter_splice"):
        g = conn.get(grp) or {}
        for k in list(g):
            base = k.split(":", 1)[1] if ":" in k else k
            if base == old:
                nk = (k.split(":", 1)[0] + ":" + new) if ":" in k else new
                g[nk] = g.pop(k)


# =================================================================================================== local joints
def _rec(r):
    return list(r) + [0.0] * 13


def knee_demand(lm, x):
    """The worst knee of the run (knee_records scan): Mk = the largest moment at the rafter end over every
    combination (12.2.3 rows included), Vc the concurrent column shear, with the face sections of x."""
    csec, bsec = lm.face_sections(x)
    best = None
    for k in lm.knees:
        nd, tb, tc = k["node"], k["tb"], k["tc"]
        endb = "i" if lm.reg[tb][2] == nd else "j"
        Mk, lab_k, Vc = 0.0, None, 0.0
        for lab, r in (lm.envt[tb].get("records") or {}).items():
            r = _rec(r)
            M = abs(r[4] if endb == "i" else r[5])
            if M > Mk:
                Mk, lab_k = M, lab
                rc = _rec((lm.envt[tc].get("records") or {}).get(lab) or [])
                Vc = abs(rc[9] or rc[3])
        if best is None or Mk > best["Mk"]:
            best = {"Mk": Mk, "Vc": Vc, "combo": lab_k, "node": nd}
    if best:
        best.update(csec=csec, bsec=bsec)
    return best


def knee_rows(lm, cfg_c, dem, kspec, kp):
    """The four rows of peb_checks.knee_records for one knee (the same arithmetic): panel shear, column stiffeners,
    the end plate in both signs at the connection demand, the column flange T-stub.  Returns [(name, D, C)]."""
    import india_is800 as I8
    import peb_checks as PC
    import peb_levers as PL
    import sections as S
    csec, bsec = dem["csec"], dem["bsec"]
    pc, pb = S.props(csec), S.props(bsec)
    Mk, Vc = dem["Mk"], dem["Vc"]
    fyc = PC._fy_plate(csec, cfg_c)
    lever = pb["d"] - pb["tf"]
    # as peb_checks.knee_records (2026-12): the strip geometry the rows, plate width and gauge allow
    kep = PC.checked_end_plate(kspec.get("end_plate") or {}, bsec, kspec, cfg_c)[0]
    Mp_f = PC._mp(bsec, cfg_c)
    if lm.is18:
        import india_is800_s12 as S12
        ry = S12._ry({"grade": (cfg_c.get("grade_by_section") or {}).get(bsec) or cfg_c.get("steel_grade")}, pb)[0]
        fac = 1.1 * ry
    else:
        fac = 1.2
    Mconn = fac * Mp_f if kep.get("rows") else 0.0
    _Mc, _b, _on = PL.joint_demand(cfg_c, Mp_f, Mk, is18=lm.is18, system=cfg_c.get("system"), fac_default=fac)
    if _on and kep.get("rows"):
        Mconn = _Mc
    F = Mk / lever
    Vp = F - Vc
    Vweb = I8.shear_capacity(csec, fyc, axis="z", welded=True, stiffener_spacing_mm=pb["d"]).get("Vd_N") or 0.0
    ds = kp.get("diagonal_stiffener") or {}
    theta = math.atan2(pb["d"], pc["d"])
    A_d = float(ds.get("n", 2)) * float(ds.get("b_mm", 0.0)) * float(ds.get("t_mm", 0.0))
    V_d = A_d * float(PC._stiffener_fy(ds, cfg_c, "knee diagonal stiffener")) / 1.10 * math.cos(theta)
    dbl = float(kp.get("doubler_t_mm") or 0.0)
    fy_dbl = float(PC._stiffener_fy(kp, cfg_c, "knee web doubler", t_key="doubler_t_mm", fy_key="doubler_fy_MPa",
                                    grade_key="doubler_grade"))
    V_dbl = (pc["d"] - 2 * pc["tf"]) * dbl * fy_dbl / (math.sqrt(3.0) * 1.10)
    rows = [("knee panel shear", Vp, Vweb + V_d + V_dbl)]
    fs_ = kp.get("flange_stiffener") or {}
    A_f = float(fs_.get("n", 2)) * float(fs_.get("b_mm", 0.0)) * float(fs_.get("t_mm", 0.0))
    t_cfl = float(kspec.get("column_flange_t_mm") or pc["tf"])
    tw_c = float(pc["tw"]) + dbl
    b_web = pb["tf"] + 5.0 * (t_cfl + float(kp.get("weld_mm", 6.0)))
    cap_f = (A_f * float(PC._stiffener_fy(fs_, cfg_c, "knee flange stiffener"))
             + (float(pc["tw"]) * fyc + dbl * fy_dbl) * b_web) / 1.10           # fix C: as peb_checks.knee_records
    rows.append(("knee column stiffeners", max(Mk, Mconn) / lever, cap_f))
    if kep.get("rows"):
        sym = bool(kspec.get("symmetric"))
        lay = PC.end_plate_layout(kep, bsec, symmetric=sym)
        cap_p = (PC.end_plate_capacity(kep, cfg_c) or {}).get("capacity_Nmm")
        if sym:
            cap_r = cap_p
        else:
            cap_r = (PC.end_plate_capacity(kep, cfg_c, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm") \
                if lay["reverse_rows"] else None
        cap_ep = min(c_ for c_ in (cap_p, cap_r) if c_) if (cap_p and cap_r) else 0.0
        rows.append(("knee end plate, both signs", Mconn, cap_ep))
        g_cf = kspec.get("gauge_mm")
        lv_cf_g = ((float(g_cf) / 2.0 - pc["tw"] / 2.0 - float(kspec.get("column_weld_mm", 8.0)))
                   if g_cf else float(kep.get("lv_mm")))
        lv_cf = max(float(kspec.get("column_flange_lv_mm") or lv_cf_g), lv_cf_g)
        grade_c = (kspec.get("column_flange_grade") or (cfg_c.get("grade_by_section") or {}).get(csec)
                   or cfg_c.get("steel_grade"))
        cf = dict(PC.column_flange_strip(kep, pc, g_cf), t_plate_mm=t_cfl, fy_plate_MPa=fyc, lv_mm=lv_cf,
                  plate_grade=grade_c, web_t_mm=tw_c,
                  web_fy_MPa=(float(pc["tw"]) * fyc + dbl * fy_dbl) / tw_c, hf_mm=lay["hf_mm"])   # finding 5
        caps = [(PC.end_plate_capacity(cf, cfg_c) or {}).get("capacity_Nmm")]
        if not sym and lay["reverse_rows"]:
            caps.append((PC.end_plate_capacity(cf, cfg_c, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm"))
        caps = [c_ for c_ in caps if c_]
        rows.append(("knee column flange T-stub", Mconn, min(caps) if caps else 0.0))
        rows.append(("_Mconn", Mconn, None))
    return rows


def _ok(rows, margin):
    return all((C or 0.0) > 0 and D <= margin * C + 1e-6 for n, D, C in rows if C is not None and not n.startswith("_"))


def _knee_mass(par, kp_par, kspec, kp, bsec, csec):
    """kg per knee: end plate + knee-zone column flange plate (extra over the column flange) + rib stiffeners (if the
    gold has them) + column flange stiffeners + diagonal stiffener pair (connection_items basis)."""
    import sections as S
    pc, pb = S.props(csec), S.props(bsec)
    h = ep_height(bsec, par["n_out"], pitch_of(par, bsec))
    kg = par["b_plate"] * par["t"] * h * STEEL
    if par.get("t_cf") and par["t_cf"] > pc["tf"] + 1e-9 and _bom_item(kspec.get("bom_plates"), "knee-zone column flange plates"):
        kg += pc["bf"] * (par["t_cf"] - pc["tf"]) * (h + 100.0) * STEEL
    rib = _bom_item(kspec.get("bom_plates"), "extension rib stiffeners")
    if rib:
        t_ = (_parse_txhxl(rib.get("size")) or (10.0,))[0]
        ext = h / 2.0 - pb["d"] / 2.0
        kg += int(rib.get("qty_per_joint") or 1) * 0.5 * ext * 1.7 * ext * t_ * STEEL
    fs, ds = kp.get("flange_stiffener") or {}, kp.get("diagonal_stiffener") or {}
    kg += 2 * float(fs.get("n", 2)) * float(fs.get("b_mm", 0)) * float(kp_par.get("flange_t") or fs.get("t_mm", 0)) * \
        (pc["d"] - 2 * pc["tf"]) * STEEL
    kg += float(ds.get("n", 2)) * float(ds.get("b_mm", 0)) * float(kp_par.get("diag_t") or ds.get("t_mm", 0)) * \
        math.hypot(pc["d"], pb["d"]) * STEEL
    return kg


def size_knee(lm, x, par0, kp0, margin=1.0, t_min=None, diag_min=None):
    """Lightest knee (end plate t, bolt d, rows beyond the flange, knee-zone column flange plate, column flange
    stiffeners, diagonal stiffener) for the members x.  par0 / kp0: the current design (its b_plate, n_in, pitch rule,
    grades kept).  Returns (par, kp_par, kg_per_knee, rows) or None when nothing in the catalogue passes."""
    import sections as S
    dem = knee_demand(lm, x)
    if not dem:
        return None
    csec, bsec = dem["csec"], dem["bsec"]
    cfg_c = lm.cfg
    old_face = next((k for k, v in (cfg_c.get("connections") or {}).get("beam_column", {}).items()
                     if k != "default" and (v or {}).get("end_plate", {}).get("rows")), None)
    kspec0 = copy.deepcopy(cfg_c["connections"]["beam_column"][old_face])
    kp = copy.deepcopy((cfg_c.get("connections") or {}).get("knee_panel") or {})
    pc = S.props(csec)
    plates = [t for t in PLATES_MM if t >= 10.0]
    t_lo = max(10.0, float(t_min or 0.0))
    # 1) diagonal stiffener: the panel shear row only
    best_d = None
    for td in [t for t in PLATES_MM if t >= max(6.0, float(diag_min or 0.0)) - 1e-9]:   # diag_min: strengthen-only floor
        kp_t = copy.deepcopy(kp)
        if kp_t.get("diagonal_stiffener"):
            kp_t["diagonal_stiffener"]["t_mm"] = td
            kp_t["diagonal_stiffener"]["fy_MPa"] = plate_fy(td, "E250")
        r = knee_rows(lm, cfg_c, dem, dict(kspec0, end_plate={}), kp_t)
        if _ok([r[0]], margin):
            best_d = td
            break
        if not kp.get("diagonal_stiffener"):
            break
    if best_d is None and kp.get("diagonal_stiffener"):
        return None
    best = None
    tcf_list = [None] + [t for t in PLATES_MM if t > pc["tf"] + 1e-9]
    for d in BOLT_D_MM:
        for n_out in sorted({1, 2, int(par0["n_out"])}):
            par = dict(par0, d=d, n_out=n_out)
            # end plate: thinnest t that passes the end-plate row
            t_ok = None
            for t in plates:
                if t < t_lo:
                    continue
                par["t"] = t
                ks = dict(kspec0, end_plate=make_ep(par, bsec))
                r = knee_rows(lm, cfg_c, dem, ks, kp)
                if _ok([r[2]], margin):
                    t_ok = t
                    break
            if t_ok is None:
                continue
            par["t"] = t_ok
            ep = make_ep(par, bsec)
            # column flange plate and stiffeners
            for tcf in tcf_list:
                par["t_cf"] = tcf if tcf else float(pc["tf"])
                ks = dict(kspec0, end_plate=ep, column_flange_t_mm=par["t_cf"])
                r = knee_rows(lm, cfg_c, dem, ks, kp)
                if not _ok([r[3]], margin):
                    continue
                fl_ok = None
                for tf_ in [t for t in PLATES_MM if t >= 6.0]:
                    kp_t = copy.deepcopy(kp)
                    if kp_t.get("flange_stiffener"):
                        kp_t["flange_stiffener"]["t_mm"] = tf_
                        kp_t["flange_stiffener"]["fy_MPa"] = plate_fy(tf_, "E250")
                    if kp_t.get("diagonal_stiffener"):
                        kp_t["diagonal_stiffener"]["t_mm"] = best_d
                        kp_t["diagonal_stiffener"]["fy_MPa"] = plate_fy(best_d, "E250")
                    r2 = knee_rows(lm, cfg_c, dem, ks, kp_t)
                    if _ok(r2, margin) and _knee_shear_ok(lm, cfg_c, ks, bsec, r2, margin):
                        fl_ok = (tf_, r2, kp_t)
                        break
                    if not kp.get("flange_stiffener"):
                        break
                if fl_ok is None:
                    continue
                kp_par = {"diag_t": best_d, "flange_t": fl_ok[0]}
                kg = _knee_mass(par, kp_par, ks, kp, bsec, csec)
                key = (round(kg, 3), d, n_out, par["t"])
                if best is None or key < best[0]:
                    best = (key, dict(par), kp_par, kg, fl_ok[1])
                break                                          # thinner column flange plates were tried first
    if not best:
        return None
    return best[1], best[2], best[3], best[4]


def knee_fixed(lm, x, par, kp_par, margin=1.0):
    """(par, kp_par, kg per knee, rows) of one given knee design (end plate, knee-zone column flange plate, stiffener
    thicknesses) on the faces of the members x, or None when it does not pass.  A column flange thicker than the
    given knee-zone plate is taken as it is."""
    import sections as S
    dem = knee_demand(lm, x)
    if not dem or not par:
        return None
    csec, bsec = dem["csec"], dem["bsec"]
    cfg_c = lm.cfg
    old_face = next((k for k, v in (cfg_c.get("connections") or {}).get("beam_column", {}).items()
                     if k != "default" and (v or {}).get("end_plate", {}).get("rows")), None)
    kspec0 = copy.deepcopy(cfg_c["connections"]["beam_column"][old_face])
    kp = copy.deepcopy((cfg_c.get("connections") or {}).get("knee_panel") or {})
    pc = S.props(csec)
    par = dict(par)
    par["t_cf"] = max(float(par.get("t_cf") or 0.0), float(pc["tf"]))
    kp_par = dict(kp_par or {})
    kp_t = copy.deepcopy(kp)
    for k_, t_ in (("flange_stiffener", kp_par.get("flange_t")), ("diagonal_stiffener", kp_par.get("diag_t"))):
        if kp_t.get(k_) and t_:
            kp_t[k_]["t_mm"] = float(t_)
            kp_t[k_]["fy_MPa"] = plate_fy(float(t_), "E250")
    ks = dict(kspec0, end_plate=make_ep(par, bsec), column_flange_t_mm=par["t_cf"])
    r = knee_rows(lm, cfg_c, dem, ks, kp_t)
    if not (_ok(r, margin) and _knee_shear_ok(lm, cfg_c, ks, bsec, r, margin)):
        return None
    return par, kp_par, _knee_mass(par, kp_par, ks, kp, bsec, csec), r


def _knee_shear_ok(lm, cfg_c, kspec, bsec, rows, margin):
    """IS 800 12.10.2.4 / 12.11.2.2 connection shear of the knee: the run's demand scaled with the connection moment
    (never down: V = Vg + 2 Mdem / L', Vg unknown here), against the declared shear plate / bolts (t, h follow the end
    plate)."""
    import india_connections as C
    sh = copy.deepcopy(kspec.get("shear") or {})
    if not sh or not lm.knee_shear0:
        return True
    ep = kspec["end_plate"]
    t_old = float(sh.get("t_plate_mm") or ep["t_plate_mm"])
    r_ = float(ep["t_plate_mm"]) / t_old
    sh["t_plate_mm"] = float(ep["t_plate_mm"])
    sh["fy_plate_MPa"] = plate_fy(sh["t_plate_mm"], sh.get("plate_grade") or "E250")
    if isinstance(sh.get("block_shear_areas"), dict):
        sh["block_shear_areas"] = {k: v * r_ for k, v in sh["block_shear_areas"].items()}
    sh.pop("V_N", None)
    sh.setdefault("plate_grade", (kspec.get("plate_grade") or lm.cfg.get("plate_grade")))
    sh.setdefault("job_steel_grade", lm.cfg.get("steel_grade"))
    try:
        cap = C.fin_plate_shear_checks(V_N=1.0, **sh).get("capacity_N")
    except Exception:
        return True
    V0, M0 = lm.knee_shear0
    Mc = next((D for n, D, C_ in rows if n == "_Mconn"), M0)
    V = V0 * max(1.0, Mc / M0) if M0 else V0
    return bool(cap) and V <= margin * cap


def splice_demands(lm, x):
    """{spec key: demand record} for the rafter_splice specs with an end plate: the largest Mdem / Mdem_r of
    peb_checks.splice_records over the joints the spec designs, with the faces of x."""
    import peb_build as PB
    import peb_checks as PC
    import peb_levers as PL
    out = {}
    cfg = lm.cfg
    for nd_s, spl in sorted((lm.pkg["peb"].get("splices") or {}).items()):
        kind = spl.get("kind")
        if kind not in ("apex", "rafter_splice", "canopy_root"):
            continue
        nd = int(nd_s)
        secs = []
        for side, mid in zip(("sec_left", "sec_right"), (spl.get("members") or []) + [None]):
            old = spl.get(side)
            if mid is None or mid not in lm.members:
                secs.append(old)
                continue
            lab_old = lm.members[mid]["section"]
            lab_new = lm.lab_of_member(mid, x)
            f = 1.0 if PB.section_at(lab_old, 1.0) == old else 0.0
            secs.append(PB.section_at(lab_new, f))
        if len(secs) == 1:
            secs = [secs[0], secs[0]]
        sp, key = PC._spec(cfg, kind, [s_ for s_ in [spl.get("sec_left"), spl.get("sec_right")]])
        if not sp or not (sp.get("end_plate") or {}).get("rows"):
            continue
        sec_min = min(secs, key=lambda s_: PC._mp(s_, cfg))
        Mp = PC._mp(sec_min, cfg)
        f = PC._node_forces(lm.reg, lm.envt, nd)
        M_an = max([abs(v[0]) for v in f.values()] or [0.0])
        M_rev = PC.reverse_demand(lm.reg, lm.envt, nd)[0]
        is18 = lm.is18
        if kind == "canopy_root" or spl.get("gravity"):
            Md, Mr = M_an, M_rev
        elif kind == "apex":
            Md = max(1.2 * Mp, (1.8 if is18 else 1.0) * M_an)
            Mr = max(1.2 * Mp, (1.8 if is18 else 1.0) * M_rev)
            a, _b, on = PL.joint_demand(cfg, Mp, M_an, is18=is18, system=cfg.get("system"))
            if on:
                Md = max(a, M_an)
                Mr = max(PL.joint_demand(cfg, Mp, M_rev, is18=is18, system=cfg.get("system"))[0], M_rev)
        elif is18:
            Md, Mr = 1.8 * M_an, 1.8 * M_rev
        else:
            Md, Mr = M_an, M_rev
        r = out.setdefault(key, {"Md": 0.0, "Mr": 0.0, "sec_min": sec_min, "kind": kind, "spec": sp, "n": 0})
        if sp.get("column_section"):
            # second wave: a joint bolted to a column flange (the IN_Ex2 canopy-beam root) -- the column flange is
            # the other T-stub flange, so it follows the candidate column (peb_checks.splice_records' own row)
            c_ = lm.const_of_label.get(sp["column_section"])
            lab_c = x.get(c_, sp["column_section"]) if c_ else sp["column_section"]
            if PB.parse(lab_c)[0] == "tapered":
                lab_c = PB.section_at(lab_c, 1.0)
            PB.ensure(lab_c)
            r["col_sec"] = lab_c
        r["n"] += 1
        if Md >= r["Md"]:
            r["Md"], r["sec_min"] = Md, sec_min
        r["Mr"] = max(r["Mr"], Mr)
    return out


def size_splice(lm, key, dem, face, par0, margin=1.0, t_min=None):
    """Lightest end plate (t, bolt d, rows beyond the flange) of a rafter_splice spec for its demand."""
    best = None
    t_lo = max(10.0, float(t_min or 0.0))
    for d in BOLT_D_MM:
        for n_out in sorted({1, 2, int(par0["n_out"])}):
            par = dict(par0, d=d, n_out=n_out)
            for t in [t for t in PLATES_MM if t >= t_lo]:
                par["t"] = t
                r = splice_fixed(lm, key, dem, face, par, margin)
                if r:
                    k_ = (round(r[1], 3), d, n_out, t)
                    if best is None or k_ < best[0]:
                        best = (k_, dict(par), r[1], r[2])
                    break
    if not best:
        return None
    return best[1], best[2], best[3]


def splice_fixed(lm, key, dem, face, par, margin=1.0):
    """(par, kg, (Md, cap, Mr, cap_r)) of one given end-plate splice for its demand, or None when it does not pass."""
    import peb_checks as PC
    sp = dem["spec"]
    sym = bool(sp.get("symmetric"))
    ep = make_ep(par, face)
    cap = (PC.end_plate_capacity(ep, lm.cfg) or {}).get("capacity_Nmm") or 0.0
    lay = PC.end_plate_layout(ep, dem["sec_min"], symmetric=sym)
    if sym:
        cap_r = cap
    else:
        cap_r = (PC.end_plate_capacity(ep, lm.cfg, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm") \
            if lay["reverse_rows"] else 0.0
    if not (dem["Md"] <= margin * cap + 1e-6 and (dem["Mr"] <= 1.0 or dem["Mr"] <= margin * (cap_r or 0.0) + 1e-6)):
        return None
    if dem.get("col_sec"):
        # the column flange at the end-plate bolt rows (T-stub flange, both signs), as peb_checks.splice_records
        import sections as S
        csec_ = dem["col_sec"]
        pcol = S.props(csec_)
        t_cf = float(sp.get("column_flange_t_mm") or pcol["tf"])
        g_cf = sp.get("gauge_mm")
        lv_cf = float((float(g_cf) / 2.0 - pcol["tw"] / 2.0 - 8.0) if g_cf else ep.get("lv_mm"))
        grade_c = (sp.get("column_flange_grade") or (lm.cfg.get("grade_by_section") or {}).get(csec_)
                   or lm.cfg.get("steel_grade"))
        cf = dict(PC.column_flange_strip(ep, pcol, g_cf), t_plate_mm=t_cf, fy_plate_MPa=PC._fy_plate(csec_, lm.cfg),
                  lv_mm=lv_cf, plate_grade=grade_c,
                  web_t_mm=float(pcol["tw"]) + float(sp.get("column_web_doubler_mm") or 0.0),
                  web_fy_MPa=PC.column_web_strip_fy(pcol, PC._fy_plate(csec_, lm.cfg), sp.get("column_web_doubler_mm"),
                                                    lm.cfg), hf_mm=lay["hf_mm"])               # finding 5
        caps_cf = [(PC.end_plate_capacity(cf, lm.cfg) or {}).get("capacity_Nmm")]
        if not sym and lay["reverse_rows"]:
            caps_cf.append((PC.end_plate_capacity(cf, lm.cfg, rows=lay["reverse_rows"]) or {}).get("capacity_Nmm"))
        caps_cf = [c_ for c_ in caps_cf if c_]
        if not caps_cf or max(dem["Md"], dem["Mr"]) > margin * min(caps_cf) + 1e-6:
            return None
    h = ep_height(face, par["n_out"], pitch_of(par, face))
    npl = 1 if key == "canopy_root" else 2
    kg = npl * par["b_plate"] * par["t"] * h * STEEL
    rib = _bom_item(sp.get("bom_plates"), "extension rib stiffeners")
    if rib:
        import sections as S
        tr = (_parse_txhxl(rib.get("size")) or (10.0,))[0]
        ext = h / 2.0 - S.props(face)["d"] / 2.0
        kg += int(rib.get("qty_per_joint") or 1) * 0.5 * ext * 1.7 * ext * tr * STEEL
    return dict(par), kg, (dem["Md"], cap, dem["Mr"], cap_r)


def base_demands(lm, x, base_counts):
    """{column_base key: required shear-key capacity (N)} -- per case the base shear (the switch: max(case, 1.2 Vd
    of the base section about its frame axes) or the case alone; IS 18168 9.3 2.2 Ry Mpc / Hc on fixed SFRS bases in
    the seismic cases) less friction 0.45 P (compression), the largest over the bases of the key."""
    import india_is800 as I8
    import india_is800_s12 as S12
    import india_connection_design as CD
    import peb_build as PB
    import peb_levers as PL
    import sections as S
    cfg = lm.cfg
    from is800_edition import design_edition
    fourth = design_edition(cfg) == "2026"
    rule_an = not fourth and bool(PL.base_shear_note(cfg))
    conn = cfg.get("connections") or {}
    s12 = {}
    for c in (lm.pkg.get("capacity_design") or {}).get("section12", {}).get("checks") or []:
        if c.get("id") in ("12.12_base", "7.4_base"):
            s12[str(c.get("member"))] = c
    specs = sorted((conn.get("column_base") or {}).items(),
                   key=lambda kv: (0 if ":" in kv[0] else (2 if kv[0] == "default" else 1)))
    slot_of = {k: sl for sl, k in base_slots(conn)}
    out = {}
    assigned = set()
    for key, spec in specs:
        sec_k = key.split(":", 1)[1] if ":" in key else key
        for t in lm.base_info:
            if t in assigned:
                continue
            sec_old = lm.reg[t][1]
            pe = lm.dump[t].get("peb") or {}
            mlab_old = (lm.members.get(pe.get("member")) or {}).get("section")
            if not (key == "default" or sec_old == sec_k or (":" in key and mlab_old == sec_k)):
                continue
            assigned.add(t)
            if not (isinstance(spec, dict) and spec.get("shear_key")):
                continue
            row = s12.get("base-e%d" % t) or {}
            sfrs = bool(row.get("sfrs", row.get("id") == "12.12_base"))
            axes = row.get("frame_axes") or ["z"]
            lab_new = lm.lab_of_member(pe.get("member"), x) if pe else sec_old
            sec_new = PB.section_at(lab_new, pe["f"][0] * 0.5 + pe["f"][1] * 0.5) if pe else sec_old
            p = S.props(sec_new)
            fy = fy_of(sec_new, cfg.get("steel_grade"))
            vmin = 0.0
            if sfrs and not rule_an:
                vmin = max([1.2 * (I8.shear_capacity(p, fy, axis=ax).get("Vd_N") or 0.0) for ax in axes] or [0.0])
            fixed = bool(spec.get("fixed")) and sfrs
            use18 = sfrs and lm.is18
            # Use the same height basis as the full run. A buckling length or a
            # single fourth-revision mesh interval cannot establish connection spacing.
            slot = slot_of[key]
            if slot in out and out[slot] is None:
                continue
            Hc, _ = S12.base_clear_height(spec.get("Hc_mm"), lm.dump[t]["member"].get("L_mm"),
                                          PB.subdivided_member_id(pe), fourth)
            if use18 and Hc is None:
                out[slot] = None
                continue
            need = 0.0
            for lc in CD.base_load_cases(lm.envt[t].get("records") or {}):
                V0 = float(lc["V_N"])
                P = float(lc["P_N"])
                V = max(V0, vmin)
                if use18 and Hc and (lc.get("seismic") if fixed else True):
                    # as the engine's base check: a fixed SFRS base takes the IS 18168 9.3 shear 2.2 Ry Mpc / Hc in
                    # the seismic cases; a pinned SFRS base the 9.4 shear 1.1 Ry Mpc / Hc in every case (the sizer
                    # had no 9.4 term: under the analysis-key reading it proposed keys for the analysis shear alone)
                    ry = S12._ry({"grade": cfg.get("steel_grade")}, p)[0]
                    for ax in axes:
                        Mpc = S12.mpc_9_3_1_2(p, fy, P, ax)[0]
                        V = max(V, (2.2 if fixed else 1.1) * ry * Mpc / Hc)
                need = max(need, V - 0.45 * max(P, 0.0))
            out[slot_of[key]] = max(out.get(slot_of[key], 0.0), need)
    return out


# --------------------------------------------------------------------------- base plates and anchors (third wave)
BASE_PLATE_T_MM = tuple(t for t in PLATES_MM if t >= 12.0)
ANCHOR_D_MM = (20, 24, 30, 36)


def _base_rows(lm):
    rows = {}
    for c in (lm.pkg.get("capacity_design") or {}).get("section12", {}).get("checks") or []:
        if c.get("id") in ("12.12_base", "7.4_base"):
            rows[str(c.get("member"))] = c
    return rows


def _governing_cases(per, k=4):
    """A small set of the per-case base demands that governs a plate / anchor check: the largest Mz, My, V, the
    most compressive and the most tensile P, and the cases with the largest D/C in the run."""
    if len(per) <= 4 * k:
        return list(per)
    keep = set()
    for key, sign in (("Mz_Nmm", 1), ("My_Nmm", 1), ("V_N", 1), ("P_N", 1), ("P_N", -1), ("dc", 1)):
        idx = sorted(range(len(per)), key=lambda i: -sign * float(abs(per[i].get(key) or 0.0) if key != "P_N"
                                                                  else (per[i].get(key) or 0.0)))
        keep |= set(idx[:k])
    return [per[i] for i in sorted(keep)]


def _stiffened_slab(spec):
    """A stiffened slab base (gussets / cross stiffeners) with a declared plate: its plate thickness and anchors are not
    sizer variables, only its plan (IS 800:2026 re-size, Dec 2026)."""
    return (isinstance(spec, dict) and bool(spec.get("t_plate_mm")) and bool(spec.get("stiffeners"))
            and str(spec.get("type") or "").lower() != "embedded" and bool(spec.get("B_mm")) and bool(spec.get("L_mm")))


STIFF_T_STEPS = 4          # a stiffened base plate may also thicken by up to this many IS plate sizes


def stiffened_plans(spec, step=None, max_add=None):
    """Plan growths of a stiffened base, smallest plate area first: L and B each grown by 0 ... 2 x BASE_WIDEN_MAX_MM in
    BASE_WIDEN_STEP_MM steps.  A longer plate (L, along the major-axis moment) adds lever arm to the bearing block; a
    wider one (B) adds bearing width but lengthens the plate's cantilever beyond the column flange, which the plate
    thickness row may not carry, so the two are searched together (and the plate thickness with them, in
    stiffened_search)."""
    step = float(step or BASE_WIDEN_STEP_MM)
    max_add = float(max_add or 2 * BASE_WIDEN_MAX_MM)
    B0, L0 = float(spec["B_mm"]), float(spec["L_mm"])
    n = int(max_add / step + 1e-9)
    out = []
    for i in range(n + 1):
        for j in range(n + 1):
            if i or j:
                p = {}
                if i:
                    p["L_mm"] = L0 + i * step
                if j:
                    p["B_mm"] = B0 + j * step
                out.append(p)
    return sorted(out, key=lambda p: (p.get("L_mm", L0) * p.get("B_mm", B0), -p.get("L_mm", L0)))


def worst_first(entries):
    """The base entries with duplicate cases dropped (to 1 kN / 1 kNm) and the heaviest moments first, so a failing
    candidate fails on its first calls (the bases of one slot share nearly the same capacity-design cases)."""
    out, seen = [], set()
    for e in entries:
        cs = []
        for c in sorted(e["cases"], key=lambda c: -(abs(c[1]) + abs(c[2]))):
            k = (e["sec"], round(c[0] / 1e3), round(c[1] / 1e6), round(c[2] / 1e6), round(c[3] / 1e3))   # kN, kNm
            if k not in seen:
                seen.add(k)
                cs.append(c)
        if cs:
            out.append(dict(e, cases=cs))
    return sorted(out, key=lambda e: -max(abs(c[1]) + abs(c[2]) for c in e["cases"]))


def stiffened_bearing_dc(cfg, spec, entries, pl, key_dims=None, margin=1.0):
    """Largest concrete bearing D/C of a stiffened base over the cases, at the grade the concrete rule reaches for
    the margin (above the margin: no grade up to M50 gives it)."""
    import india_connections as C
    worst = 0.0
    for e in entries:
        geo = _base_geo(cfg, spec, e["sec"], pl, key_dims)
        for P, mz, my, v in e["cases"]:
            try:
                r = C.base_plate_design_biaxial(P_N=P, Mz_Nmm=mz, My_Nmm=my, V_N=v,
                                                fck_bearing_target=min(margin, 1.0), **geo)
            except Exception:                                        # noqa: BLE001
                return float("inf")
            for k in ("bearing", "y:bearing", "bearing_biaxial"):
                c = (r.get("checks") or {}).get(k) or {}
                if c.get("dc") is not None:
                    worst = max(worst, float(c["dc"]))
    return worst


def stiffened_search(cfg, spec, entries, pl, key_dims=None, margin=1.0):
    """The smallest plan growth (stiffened_plans) at which the stiffened base passes (stiffened_base_ok), with the
    plate thickened by up to STIFF_T_STEPS IS plate sizes where the plan alone fails on a plate row.  A plan whose
    bearing fails is skipped before its thickness is tried (bearing does not depend on it).  Returns the plan
    ({'L_mm', 'B_mm', 't_plate_mm'} as grown) or None."""
    ents = worst_first(entries)
    head = [dict(ents[0], cases=ents[0]["cases"][:3])] if ents else []     # the heaviest cases: a quick bearing screen
    t0 = float(pl["t"])
    ts = [t for t in BASE_PLATE_T_MM if t > t0 + 1e-9][:STIFF_T_STEPS]
    for p in stiffened_plans(spec):
        sp = dict(spec, **p)
        if stiffened_bearing_dc(cfg, sp, head, pl, key_dims, margin) > margin + 1e-9:
            continue
        if stiffened_base_ok(cfg, sp, ents, pl, key_dims, margin):
            return p
        for t in ts:
            if stiffened_base_ok(cfg, sp, ents, dict(pl, t=t), key_dims, margin):
                return dict(p, t_plate_mm=t)
    return None


def stiffened_base_ok(cfg, spec, entries, pl, key_dims=None, margin=1.0):
    """A stiffened base under the candidate cases: no failing row; the concrete bearing rows (the ones its width
    changes) at D/C <= margin, the others at D/C <= 1 (IS 800:2026 re-size, Dec 2026)."""
    import india_connections as C
    for e in entries:
        geo = _base_geo(cfg, spec, e["sec"], pl, key_dims)
        for P, mz, my, v in e["cases"]:
            try:
                # the concrete grade rule raises fck until bearing is at the margin (not at 1, where it stops in the
                # engine), so a bearing row at D/C 1 at the required grade does not reject a base the full run passes
                r = C.base_plate_design_biaxial(P_N=P, Mz_Nmm=mz, My_Nmm=my, V_N=v,
                                                fck_bearing_target=min(margin, 1.0), **geo)
            except Exception:                                        # noqa: BLE001 -- the full run judges it
                return False
            for k, c in (r.get("checks") or {}).items():
                if not isinstance(c, dict):
                    continue
                if c.get("ok") is False:
                    return False
                lim = margin if "bearing" in k else 1.0
                if c.get("dc") is not None and float(c["dc"]) > lim + 1e-9:
                    return False
    return True


def base_plate_cases(lm, x, include_stiffened=False):
    """{slot: [{'el': tag, 'sec': candidate base section, 'cases': [(P, Mz, My, V)]}]}: per base element of each slab
    base spec, the governing per-case demands of the run's IS 800 12.12 / 7.4 base row; the capacity / minimum
    sub-cases (fixed SFRS bases: 1.2 Mpc or 1.1 Ry Mpc; IS 18168 9.4 minimum) follow the candidate column section in
    the ratio of its Mpc (IS 800 9.3.1.2) to the run's at the same P."""
    import india_is800_s12 as S12
    import peb_build as PB
    import sections as S
    cfg = lm.cfg
    conn = cfg.get("connections") or {}
    rows = _base_rows(lm)
    specs = sorted((conn.get("column_base") or {}).items(),
                   key=lambda kv: (0 if ":" in kv[0] else (2 if kv[0] == "default" else 1)))
    slot_of = {k: sl for sl, k in base_slots(conn)}
    out, assigned = {}, set()
    for key, spec in specs:
        sec_k = key.split(":", 1)[1] if ":" in key else key
        for t in lm.base_info:
            if t in assigned:
                continue
            sec_old = lm.reg[t][1]
            pe = lm.dump[t].get("peb") or {}
            mlab_old = (lm.members.get(pe.get("member")) or {}).get("section")
            if not (key == "default" or sec_old == sec_k or (":" in key and mlab_old == sec_k)):
                continue
            assigned.add(t)
            if not _plate_params(spec) and not (include_stiffened and _stiffened_slab(spec)):
                continue
            row = rows.get("base-e%d" % t)
            if not row:
                continue
            lab_new = lm.lab_of_member(pe.get("member"), x) if pe else sec_old
            sec_new = PB.section_at(lab_new, pe["f"][0] * 0.5 + pe["f"][1] * 0.5) if pe else sec_old
            PB.ensure(sec_new)
            p0, p1 = S.props(sec_old), S.props(sec_new)
            fy0, fy1 = fy_of(sec_old, cfg.get("steel_grade")), fy_of(sec_new, cfg.get("steel_grade"))
            cases = []
            for c in _governing_cases(row.get("per_case") or []):
                P = float(c.get("P_N") or 0.0)
                mz, my, v = float(c.get("Mz_Nmm") or 0.0), float(c.get("My_Nmm") or 0.0), float(c.get("V_N") or 0.0)
                ax = c.get("axis")
                if ax in ("z", "y") and sec_new != sec_old:
                    m0 = S12.mpc_9_3_1_2(p0, fy0, P, ax)[0]
                    m1 = S12.mpc_9_3_1_2(p1, fy1, P, ax)[0]
                    from is800_edition import design_edition
                    if design_edition(cfg) == "2026":
                        # A changed section can be governed by the full 18.12.1 capacity
                        # or by the axial-reduced IS 18168 term. Bound both.
                        zp_key = "Zx" if ax == "z" else "Zy"
                        full0, full1 = p0[zp_key]*fy0, p1[zp_key]*fy1
                        factor = max(full1/full0, m1/m0 if m0 > 0 else 0)
                        if ax == "z":
                            mz = max(1.2*full1, mz*factor)
                        else:
                            my = max(1.2*full1, my*factor)
                    elif m0 > 0:
                        if ax == "z":
                            mz *= m1 / m0
                        else:
                            my *= m1 / m0
                cases.append((P, mz, my, v))
            out.setdefault(slot_of[key], []).append({"el": t, "sec": sec_new, "cases": cases})
    return out


def _base_geo(cfg, spec, sec, pl, key_dims=None):
    """The base_plate_design_biaxial geometry of a slab base spec with plate / anchors pl and the shear key key_dims
    (as india_is800_s12.base_checks assembles it from india_connection_design.base_entry)."""
    import inspect
    import india_connection_design as CD
    import india_connections as C
    import sections as S
    sp = copy.deepcopy(spec)
    apply_plate(sp, pl, cfg.get("plate_grade"))
    if key_dims:
        b, t, h = key_dims
        sp["shear_key"] = shear_key(b, t, h, plate_fy(t, "E250"), float(sp.get("fck_MPa") or 30.0))
    b = {k: v for k, v in sp.items() if k not in ("fixed", "axis")}
    from is800_edition import design_edition
    if design_edition(cfg) == "2026":
        b["is800_edition"] = "2026"
        forces = (cfg.get("load_plan") or {}).get("story_forces") or {}
        b["transfers_earthquake"] = bool(b.get("transfers_earthquake") or any(
            key.startswith("EQ_") and value for key, value in forces.items()))
    pg, jg = CD._plate_grades(cfg, sp)
    if pg is not None:
        b.setdefault("plate_grade", pg)
    if jg is not None:
        b.setdefault("job_steel_grade", jg)
    bd = CD.breakout_delegation(cfg)
    if bd is not None:
        b.setdefault("breakout_delegation", bd)
    allowed = set(inspect.signature(C.base_plate_design).parameters)
    geo = {k: v for k, v in b.items() if k in allowed and k not in (
        "sfrs_fixed_base", "col_Zp_mm3", "col_fy_MPa", "col_Vd_N", "sfrs_moment_factor", "col_A_mm2", "P_N", "M_Nmm",
        "V_N")}
    p = S.props(sec)
    geo.setdefault("col_d_mm", p["d"])
    geo.setdefault("col_bf_mm", p["bf"])
    geo.setdefault("col_tf_mm", p["tf"])
    geo.setdefault("col_tw_mm", p.get("tw"))
    geo.setdefault("col_shape", p.get("section_type"))
    geo.setdefault("col_r_mm", p.get("R1") or 0.0)
    # the anchors as the design lays them out (india_connection_design.base_entry): clear of the column steel
    import india_connections as C
    lay, _note = C.clear_anchor_layout({k: geo[k] for k in ("B_mm", "L_mm", "anchors") if k in geo},
                                       {"shape": p.get("section_type"), "d": p["d"], "bf": p["bf"], "tf": p["tf"],
                                        "tw": p.get("tw"), "r": p.get("R1") or 0.0})
    if _note:
        geo.update({k: lay[k] for k in ("B_mm", "L_mm", "anchors") if k in lay})
    return geo


def base_plate_ok(cfg, spec, entries, pl, key_dims=None, margin=1.0, why=None):
    """Every governing case of every base of the slot passes base_plate_design_biaxial (no failing row, D/C <= margin).
    A row the engine does not evaluate for this base in the run either (e.g. no anchorage basis declared) does not
    reject a candidate; the full run judges it.  why: a list that receives the first reason a candidate fails."""
    import india_connections as C
    for e in entries:
        geo = _base_geo(cfg, spec, e["sec"], pl, key_dims)
        for P, mz, my, v in e["cases"]:
            try:
                r = C.base_plate_design_biaxial(P_N=P, Mz_Nmm=mz, My_Nmm=my, V_N=v,
                                                fck_bearing_target=min(margin, 1.0), **geo)
            except Exception as ex:
                if why is not None:
                    why.append("base_plate_design_biaxial failed: %s" % ex)
                return False
            bad = [k for k, c in (r.get("checks") or {}).items() if isinstance(c, dict) and c.get("ok") is False]
            if bad or (r.get("dc") is not None and float(r["dc"]) > margin + 1e-9):
                if why is not None:
                    why.append("t %s d %s: %s (D/C %s)" % (pl.get("t"), pl.get("d"), ", ".join(bad[:3]) or "D/C",
                                                         r.get("dc")))
                return False
    return True


def size_base_plate(cfg, spec, entries, key_dims=None, margin=1.0, floor=None, why=None):
    """Lightest slab base of a slot: the thinnest plate (IS 2062 plate thicknesses from 12 mm) that passes with some
    anchor diameter (M20 ... M36), then the smallest such anchor; the plan size and the anchor layout stay as
    declared (they follow the column outline and the anchor pitch / edge rules).  floor = {'t', 'd'}: strengthen
    only.  Returns {'t', 'd'} or None; with None, why (a list) receives the reason the thickest plate failed (review
    2026-11-06: per call, not module state, so a cached result names its own slot)."""
    fl = floor or {}
    ts = [t for t in BASE_PLATE_T_MM if t >= float(fl.get("t") or 0.0)]
    a0 = spec.get("anchors") if isinstance(spec.get("anchors"), dict) else {}
    ds = [d for d in ANCHOR_D_MM if d >= int(fl.get("d") or 0)] if a0.get("d_mm") else [None]
    best = None
    for d in ds:
        lo, hi = 0, len(ts) - 1
        if not ts or not base_plate_ok(cfg, spec, entries, {"t": ts[hi], "d": d}, key_dims, margin):
            continue
        while lo < hi:                       # plate checks only gain from a thicker plate: bisection on t
            mid = (lo + hi) // 2
            if base_plate_ok(cfg, spec, entries, {"t": ts[mid], "d": d}, key_dims, margin):
                hi = mid
            else:
                lo = mid + 1
        cand = (ts[lo], d or 0)
        if best is None or cand < best:
            best = cand
    if best is None:
        w = []
        if ts:
            base_plate_ok(cfg, spec, entries, {"t": ts[-1], "d": ds[-1]}, key_dims, margin, why=w)
        if why is not None:
            why.append(w[0] if w else "no plate thickness at or above the floor")
        return None
    return {"t": best[0], "d": best[1] or None}


def key_catalogue():
    cat = []
    for b in KEY_B_MM:
        for t in [tt for tt in PLATES_MM if 12.0 <= tt <= 63.0]:
            if t > b / 4.0:
                continue
            for h in KEY_H_MM:
                cat.append((round(2 * b * t * (h + 50.0) * STEEL, 3), b, t, h))
    cat.sort()
    return cat


_KEYCAT = None


def size_key(need_N, fck, margin=1.0, b_max=None, floor=None):
    """Lightest cruciform key with capacity >= need (None: no key needed); the key plates fit under the base plate
    (b <= the smaller plan dimension of the base plate).  floor = [b, t, h] of a floor design (strengthen-only): no
    key dimension below it (a shorter key can be stronger in bending, so the lightest passing key may be shorter)."""
    global _KEYCAT
    if need_N <= 0.0:
        return None, 0.0
    _KEYCAT = _KEYCAT or key_catalogue()
    for kg, b, t, h in _KEYCAT:
        if b_max and b > b_max + 1e-9:
            continue
        if floor and any(v < f - 1e-9 for v, f in zip((b, t, h), floor)):
            continue
        if shear_key(b, t, h, plate_fy(t, "E250"), fck)["capacity_N"] * margin >= need_N:
            return [b, t, h], kg
    return "none_fits", None


# =================================================================================================== the search
def dim_groups(spec, x):
    """Design dimensions as tied groups [[(const, dim), ...], ...]: the spec 'links' tie dimensions that must stay
    equal (the knee depth of column and rafter, the matching depths at an end-plate splice); 'fixed' dims are left out."""
    fixed = set(spec.get("fixed") or [])
    links = [[tuple(a.split(".")) for a in L] for L in spec.get("links") or []]
    seen, groups = set(), []
    for c in sorted(spec["members"]):
        k, _d = parse(x[c])
        for dn in DIMS.get(k, ()):
            cd = (c, dn)
            if cd in seen or "%s.%s" % cd in fixed:
                continue
            g = [cd]
            for L in links:
                if cd in L:
                    g = sorted(set(g) | set(L))
            seen.update(g)
            groups.append(g)
    return groups


def dim_values(dn, current, spec):
    fab = spec.get("fab") or {}
    if dn in ("D", "D0", "D1"):
        lo, hi = float(fab.get("D_min", 200.0)), float(fab.get("D_max", 1500.0))
        vals = set(float(v) for v in range(int(lo), int(hi) + 1, int(DEPTH_STEP_MM)))
    elif dn == "bf":
        vals = set(float(v) for v in FLANGE_W_MM)
    else:
        vals = set(PLATES_MM)
        if dn == "tw":
            vals = {v for v in vals if v >= float(fab.get("tw_min", 4.0))}
        else:
            vals = {v for v in vals if v >= 6.0}
    vals.add(float(current))
    return sorted(vals)


def step_group(x, g, n, spec):
    """x with the dims of group g moved n notches (negative: lighter); None when out of range or unchanged.  With
    spec['_floor'] (strengthen-only: {const: label}) no dimension goes below the floor's."""
    c0, d0 = g[0]
    cur = dim(x[c0], d0)
    vals = dim_values(d0, cur, spec)
    fl = spec.get("_floor") or {}
    lo = max([dim(fl[c], dn) for c, dn in g if c in fl] or [None], key=lambda v: -1e9 if v is None else v)
    if lo is not None:
        vals = [v for v in vals if v >= lo - 1e-9 or v == cur]
    i = vals.index(cur) + n
    if i < 0 or i >= len(vals):
        return None
    v = vals[i]
    x2 = dict(x)
    for c, dn in g:
        x2[c] = with_dim(x2[c], dn, v)
    return x2


def _orientation_ok(x, x_gold):
    """A tapered member keeps the gold's taper direction (shallow at the pinned base, deep at the knee)."""
    for c, lab in x.items():
        k, d = parse(lab)
        kg, dg = parse(x_gold.get(c, lab))
        if k == "tapered" and kg == "tapered":
            if (dg[0] < dg[1]) != (d[0] < d[1]) or abs(d[0] - d[1]) < 1e-9:
                return False
    return True


def _shared_label(x):
    """PEB-LEVERS (second wave): two resized constants on one label (e.g. the gable corner and wind columns both at
    the lightest plates) cannot be told apart in the next run's package, which maps members to constants by label, so
    the proposal is refused.  Returns the reason, or None when every label is distinct."""
    seen = {}
    for c in sorted(x):
        if x[c] in seen:
            return "constants %s and %s would share the label %s" % (seen[x[c]], c, x[c])
        seen[x[c]] = c
    return None


class Evaluator:
    """Local (frozen-force) feasibility and mass of member labels x, with the joints sized for them."""

    def __init__(self, lm, spec, conn_prev, margins, x_gold):
        self.lm, self.spec, self.conn_prev, self.m, self.x_gold = lm, spec, conn_prev or {}, margins, x_gold
        self.counts = lm.res.get("counts") or {}
        self.cache, self.conn_cache, self.bp_cache = {}, {}, {}
        self.n_eval = 0
        # third wave: the constants that carry a base (their base plate follows them)
        self.base_cs = sorted({c for t in (getattr(lm, "base_info", None) or []
                                           if self.spec.get("size_base_plates", True) else [])
                               for c in [lm.const_of_label.get((lm.members.get((lm.dump[t].get("peb") or {})
                                                                                .get("member")) or {}).get("section"))]
                               if c})

    def margin(self, key, default=1.0):
        return float(self.m.get(key, default))

    def connections(self, x):
        lm = self.lm
        csec, bsec = lm.face_sections(x)
        faces = self.spec.get("splice_faces") or {}
        import peb_build as PB
        fkey = tuple(sorted((k, PB.section_at(x[v[0]], v[1]) if isinstance(v, (list, tuple)) else x[v])
                            for k, v in faces.items() if (v[0] if isinstance(v, (list, tuple)) else v) in x))
        bkey = tuple(sorted((c, x[c]) for c in set(self.spec.get("base_consts") or []) | set(self.base_cs)
                            if c in x))
        key = (csec, bsec, fkey, bkey)
        if key in self.conn_cache:
            return self.conn_cache[key]
        design, kg, info = {}, 0.0, {}
        cp = self.conn_prev
        fl = self.spec.get("_conn_floor") or {}           # strengthen-only: keep a floor joint that still passes
        hold = self.spec.get("hold_joints") or {}         # third wave: joints held at given values (adopting a design)
        for slot in sorted(hold):
            design[slot] = copy.deepcopy(hold[slot])
        if cp.get("knee") and lm.knees and "knee" not in hold:
            r = knee_fixed(lm, x, fl["knee"], fl.get("knee_panel"), margin=self.margin("conn:knee")) \
                if fl.get("knee") else None
            r = r or size_knee(lm, x, cp["knee"], cp.get("knee_panel") or {}, margin=self.margin("conn:knee"),
                               t_min=max(float(self.m.get("tmin:knee") or 0.0), float((fl.get("knee") or {}).get("t") or 0.0)),
                               diag_min=float((fl.get("knee_panel") or {}).get("diag_t") or 0.0))
            if r is None:
                self.conn_cache[key] = (None, None, {"fail": "knee"})
                return self.conn_cache[key]
            design["knee"], design["knee_panel"] = r[0], r[1]
            kg += self.counts.get("knee", 0) * r[2]
            info["knee"] = {"kg_each": round(r[2], 1), "rows": [(n, round(D / 1e6 if "stiff" not in n and "panel" not in n
                                                                           else D / 1e3, 1),
                                                                 round((C or 0) / 1e6 if "stiff" not in n and "panel" not in n
                                                                       else (C or 0) / 1e3, 1)) for n, D, C in r[3]]}
        sd = splice_demands(lm, x)
        for skey, dem in sd.items():
            slot = "splice:" + skey
            if not cp.get(slot) or skey not in faces or slot in hold:
                continue
            v = faces[skey]
            face = PB.section_at(x[v[0]], v[1]) if isinstance(v, (list, tuple)) else x[v]
            r = splice_fixed(lm, skey, dem, face, fl[slot], margin=self.margin("conn:" + slot)) if fl.get(slot) else None
            r = r or size_splice(lm, skey, dem, face, cp[slot], margin=self.margin("conn:" + slot),
                                 t_min=max(float(self.m.get("tmin:" + slot) or 0.0), float((fl.get(slot) or {}).get("t") or 0.0)))
            if r is None:
                self.conn_cache[key] = (None, None, {"fail": slot})
                return self.conn_cache[key]
            design[slot] = r[0]
            kg += self.counts.get(slot, 0) * r[1]
            info[slot] = {"kg_each": round(r[1], 1), "Md_kNm": round(dem["Md"] / 1e6, 1), "cap_kNm": round(r[2][1] / 1e6, 1)}
        bd = base_demands(lm, x, self.counts)
        for slot, need in bd.items():
            if slot not in cp or slot in hold:
                continue
            if need is None:
                self.conn_cache[key] = (None, None, {"fail": slot, "reason": "Declare the column base clear height Hc_mm."})
                return self.conn_cache[key]
            fk = (fl.get(slot) or {}).get("key")
            dims, kgk = size_key(need, cp[slot].get("fck", 30.0), margin=self.margin("conn:base"),
                                 b_max=cp[slot].get("b_max"), floor=fk)
            if fk and shear_key(fk[0], fk[1], fk[2], plate_fy(fk[1], "E250"),
                                cp[slot].get("fck", 30.0))["capacity_N"] * self.margin("conn:base") >= need:
                dims, kgk = list(fk), 2 * fk[0] * fk[1] * (fk[2] + 50.0) * STEEL
            plan = None
            if dims == "none_fits" and self.spec.get("widen_base_plates"):
                # IS 800:2026 re-size (Dec 2026): the key fits under the plate (b <= its smaller plan side); with no
                # catalogue key there (the 18.12.2 1.2 Vd of a minor-axis SFRS base), widen the smaller side in
                # steps up to square -- a re-detail of the base, reported
                plan = widen_for_key(lm.cfg, bkeys_of(lm.cfg).get(slot), need, cp[slot].get("fck", 30.0),
                                     self.margin("conn:base"), fk)
                if plan:
                    dims, kgk = plan["key"], plan["key_kg"]
            if dims == "none_fits":
                self.conn_cache[key] = (None, None, {"fail": slot})
                return self.conn_cache[key]
            design[slot] = {"key": dims, "fck": plan["fck"] if plan else cp[slot].get("fck", 30.0),
                            "b_max": plan["b_max"] if plan else cp[slot].get("b_max")}
            if plan:
                design[slot]["plan"] = plan["plan"]
            kg += self.counts.get(slot, 0) * (kgk or 0.0)
            info[slot] = {"need_kN": round(need / 1e3, 1), "key": dims}
            if plan:
                info[slot]["plan_widened"] = plan["plan"]
        if self.spec.get("size_base_plates", True):
            # third wave: base plate thickness and anchor diameter for the candidate columns (and the key above)
            conn_ = lm.cfg.get("connections") or {}
            bkeys = dict(base_slots(conn_))
            for slot, entries in sorted(base_plate_cases(lm, x).items()):
                if not (cp.get(slot) or {}).get("plate") or slot in hold:
                    continue
                spec_b = (conn_.get("column_base") or {}).get(bkeys.get(slot))
                if (design.get(slot) or {}).get("plan"):
                    spec_b = dict(spec_b, **design[slot]["plan"])
                kd = (design.get(slot) or {}).get("key") if slot in design else (cp.get(slot) or {}).get("key")
                mg_bp = self.margin("conn:base_plate", self.margin("conn:base", 1.0))
                ck = (slot, tuple(e["sec"] for e in entries), tuple(kd) if isinstance(kd, (list, tuple)) else kd,
                      mg_bp, tuple(sorted(((design.get(slot) or {}).get("plan") or {}).items())))
                if ck not in self.bp_cache:       # the plate depends on the base sections and the key only
                    w_ = []
                    self.bp_cache[ck] = (size_base_plate(lm.cfg, spec_b, entries,
                                                         key_dims=kd if kd != "none_fits" else None, margin=mg_bp,
                                                         floor=(fl.get(slot) or {}).get("plate"), why=w_),
                                         w_[0] if w_ else None)
                pl, why_ = self.bp_cache[ck]
                plan_ = None
                if pl is None and self.spec.get("widen_base_plates"):
                    # IS 800:2026 re-size (Dec 2026): no plate thickness passes under the declared plan (concrete
                    # bearing under the 18.12.1 capacity moment of a fixed SFRS base): the plan grows, reported
                    wk = ("widen",) + ck
                    if wk not in self.bp_cache:
                        self.bp_cache[wk] = widen_for_plate(lm.cfg, spec_b, entries,
                                                            key_dims=kd if kd != "none_fits" else None, margin=mg_bp,
                                                            floor=(fl.get(slot) or {}).get("plate"))
                    if self.bp_cache[wk]:
                        plan_, pl = self.bp_cache[wk]
                        spec_b = dict(spec_b, **plan_)
                        info.setdefault(slot, {})["plan_widened"] = plan_
                if pl is None:
                    # nothing lighter verified locally: keep the plate of the run (the full run judges it)
                    pl = dict(cp[slot]["plate"])
                    info.setdefault(slot, {})["plate_kept"] = why_
                d_ = design.setdefault(slot, {"key": cp[slot].get("key"), "fck": cp[slot].get("fck", 30.0),
                                              "b_max": cp[slot].get("b_max")})
                d_["plate"] = pl
                if plan_:
                    d_["plan"] = dict(d_.get("plan") or {}, **plan_)
                kg += self.counts.get(slot, 0) * float(spec_b["L_mm"]) * float(spec_b["B_mm"]) * pl["t"] * STEEL
                info.setdefault(slot, {})["plate"] = pl
        if self.spec.get("widen_base_plates"):
            # IS 800:2026 re-size (Dec 2026): a stiffened fixed base keeps its plate, gussets and anchors; when its
            # plate fails (concrete bearing under the 18.12.1 capacity moment of the candidate column) the plan grows
            # (stiffened_plans: L, B or both, in 20 mm steps up to BASE_WIDEN_MAX_MM x 2), reported as a re-detail
            conn_ = lm.cfg.get("connections") or {}
            bkeys = dict(base_slots(conn_))
            cases_ = None
            for slot, bkey in sorted(bkeys.items()):
                spec_b = (conn_.get("column_base") or {}).get(bkey)
                if not _stiffened_slab(spec_b) or slot in hold:
                    continue
                if cases_ is None:
                    cases_ = base_plate_cases(lm, x, include_stiffened=True)
                entries = cases_.get(slot)
                if not entries:
                    continue
                a_ = spec_b.get("anchors") if isinstance(spec_b.get("anchors"), dict) else {}
                pl0 = {"t": float(spec_b["t_plate_mm"]), "d": int(a_["d_mm"]) if a_.get("d_mm") else None}
                kd = (design.get(slot) or {}).get("key") if slot in design else (cp.get(slot) or {}).get("key")
                kd = kd if kd != "none_fits" else None
                plan0 = (design.get(slot) or {}).get("plan") or {}
                mg_bp = self.margin("conn:base_plate", self.margin("conn:base", 1.0))
                ck = ("stiff", slot, tuple(e["sec"] for e in entries), tuple(kd) if kd else None, mg_bp,
                      tuple(sorted(plan0.items())))
                if ck not in self.bp_cache:
                    sp0 = dict(spec_b, **plan0)
                    res_ = None
                    if not stiffened_base_ok(lm.cfg, sp0, worst_first(entries), pl0, kd, mg_bp):
                        # bearing already takes the engine's concrete grade rule (up to M50); the plan grows next
                        res_ = stiffened_search(lm.cfg, sp0, entries, pl0, kd, mg_bp)
                        if res_ is None:
                            res_ = ("fails", stiffened_bearing_dc(lm.cfg, sp0, worst_first(entries)[:1], pl0, kd, mg_bp)
                                    - mg_bp)
                    self.bp_cache[ck] = res_
                res_ = self.bp_cache[ck]
                if isinstance(res_, tuple):
                    # no plan up to +400 mm (with the plate up to STIFF_T_STEPS sizes thicker) passes under this
                    # candidate column: a failure graded by the bearing excess at the declared plan, so the repair moves
                    # to a column whose 18.12.1 capacity moment the base can carry (Dec 2026: a flat or soft failure
                    # either stalled the descent or let it run on to columns no base could take)
                    self.conn_cache[key] = (None, None, {
                        "fail": slot, "excess": max(0.0, float(res_[1])),
                        "reason": "stiffened base %s: no plan up to +%g mm passes (bearing D/C %.3f at the declared plan)"
                                  % (slot, 2 * BASE_WIDEN_MAX_MM, res_[1] + mg_bp)})
                    return self.conn_cache[key]
                if res_:
                    d_ = design.setdefault(slot, {"key": cp.get(slot, {}).get("key"),
                                                  "fck": cp.get(slot, {}).get("fck", 30.0),
                                                  "b_max": cp.get(slot, {}).get("b_max")})
                    d_["plan"] = dict(d_.get("plan") or {}, **res_)
                    B_old = float(plan0.get("B_mm") or spec_b["B_mm"])
                    L_old = float(plan0.get("L_mm") or spec_b["L_mm"])
                    t_old = float(plan0.get("t_plate_mm") or pl0["t"])
                    kg += self.counts.get(slot, 0) * (float(res_.get("L_mm", L_old)) * float(res_.get("B_mm", B_old))
                                                      * float(res_.get("t_plate_mm", t_old)) - L_old * B_old * t_old) * STEEL
                    info.setdefault(slot, {})["plan_widened"] = d_["plan"]
        self.conn_cache[key] = (design, kg, info)
        return self.conn_cache[key]

    def __call__(self, x):
        key = tuple(sorted(x.items()))
        if key in self.cache:
            return self.cache[key]
        self.n_eval += 1
        lm = self.lm
        out = {"x": dict(x), "feasible": False, "mass": None, "why": None}
        if not _orientation_ok(x, self.x_gold):
            out["why"] = "taper orientation"
            self.cache[key] = out
            return out
        why = _shared_label(x)
        if why:
            out["why"] = why
            self.cache[key] = out
            return out
        geo_fail = [(c, why) for c in sorted(x) for ok, why in [lm.geometry_ok(c, x[c])] if not ok]
        if geo_fail:
            # IS 800:2026 re-size (Dec 2026): a numeric violation per group that breaks a geometry / class rule, so the
            # repair of an infeasible start (a gold that breaks a rule, e.g. a column deeper than its base plate or a
            # slender OMF web) can walk out of it -- the member checks are not evaluated until every group is valid
            out["why"] = "%s: %s" % geo_fail[0]
            out["viol"] = GEOMETRY_VIOLATION * len(geo_fail) + sum(lm._geo_excess.get((c, x[c]), 0.0)
                                                                   for c, _w in geo_fail)
            out["mass"] = lm.member_mass(x) if hasattr(lm, "member_mass") else None
            self.cache[key] = out
            return out
        viol = 0.0
        dcs = {}
        for c in sorted(x):
            cl = lm.cluster[c]
            if cl in dcs:
                continue
            dc, gov = lm.cluster_dc(c, x)
            dcs[cl] = (dc, gov)
            mg = self.margin("member:" + "+".join(cl), self.margin("member", 0.99))
            if dc > mg:
                viol += dc - mg
                out["why"] = out["why"] or "member %s D/C %.3f > %.3f (%s)" % ("+".join(cl), dc, mg, gov)
        if getattr(lm, "scwb", None):
            dcw, govw = lm.scwb_dc(x)
            mg = self.margin("scwb", 1.0)
            if dcw > mg:
                viol += dcw - mg
                out["why"] = out["why"] or "%s D/C %.3f > %.3f" % (govw, dcw, mg)
            dcs[("SCWB",)] = (dcw, govw)
        if getattr(lm, "pz", None):
            dcp, govp = lm.pz_dc(x)
            mg = self.margin("panel", 1.0)
            if dcp > mg:
                viol += dcp - mg
                out["why"] = out["why"] or "%s D/C %.3f > %.3f" % (govp, dcp, mg)
            dcs[("panel_zone",)] = (dcp, govp)
        if getattr(lm, "struts", None):
            dcs_, govs_ = lm.strut_dc(x)
            mg = self.margin("strut", self.margin("member", 0.99))
            if dcs_ > mg:
                viol += dcs_ - mg
                out["why"] = out["why"] or "%s D/C %.3f > %.3f" % (govs_, dcs_, mg)
            dcs[("secondary_struts",)] = (dcs_, govs_)
        if lm.is18:
            dc62, gov62 = lm.is18168_6_2_dc(x)
            mg = self.margin("is18168_6_2", 1.0)
            if dc62 > mg:
                viol += dc62 - mg
                out["why"] = out["why"] or "IS 18168 6.2 %.3f > %.3f (%s)" % (dc62, mg, gov62)
            dcs[("IS18168_6.2",)] = (dc62, gov62)
        pr = lm.predicted(x)
        for k, v in pr.items():
            if k.startswith("lambda_"):
                need = 5.0 / self.margin("lambda", 0.97)
                if v < need:
                    viol += (need - v) / need
                    out["why"] = out["why"] or "%s %.2f < %.2f (predicted)" % (k, v, need)
            elif k.startswith("freq_"):
                need = 1.0 / self.margin("freq", 0.98)          # IS 875-3 9.1(b): f1 >= 1.0 Hz (no gust factor)
                if v < need:
                    viol += (need - v) / need
                    out["why"] = out["why"] or "%s %.3f Hz < %.3f Hz (predicted)" % (k, v, need)
            else:
                if k.startswith("dado"):
                    mg = self.margin("dado", self.margin("sway", 0.98))      # third wave: its own margin
                else:
                    mg = self.margin("sway" if k.startswith(("wind", "drift", "crane")) else "defl", 0.98)
                if v > mg:
                    viol += v - mg
                    out["why"] = out["why"] or "%s %.3f > %.3f (predicted)" % (k, v, mg)
        design, ckg, cinfo = self.connections(x)
        if design is None:
            viol += 1.0 + float((cinfo or {}).get("excess") or 0.0)
            out["why"] = out["why"] or cinfo.get("reason") or "joint %s: nothing in the catalogue passes" % cinfo.get("fail")
        mm = lm.member_mass(x)
        out.update(viol=viol, member_kg=mm, conn_kg=ckg, conn=design, conn_info=cinfo, dcs={"+".join(k): v for k, v in dcs.items()},
                   predicted=pr)
        out["mass"] = mm + (ckg or 0.0)
        out["feasible"] = viol <= 0.0
        self.cache[key] = out
        return out


def compact_start(lm, x, log_fn=log, t_max=32.0):
    """IS 800:2026 re-size (Dec 2026): a start that meets the Section 18 class screen. For each welded / tapered
    constant of a class row (LocalModel.class26) that fails the geometry rules, the lightest (tw, tf) raise at the
    same depths and flange width that passes them; the descent then runs from there. Coordinate repair from the gold
    cannot do this: the web must be thicker than the flange allows until tf rises with it, and the per-kg repair
    walks into oversize plates (and an 18.10.4.1 knee moment no catalogue joint carries)."""
    x = dict(x)
    for c in sorted(getattr(lm, "class26", {}) or {}):
        lab = x.get(c)
        if not lab or lm.geometry_ok(c, lab)[0]:
            continue
        k, d = parse(lab)
        if k not in DIMS:
            continue
        tf0, tw0 = float(dim(lab, "tf")), float(dim(lab, "tw"))
        best = None
        for tw in [t for t in PLATES_MM if tw0 - 1e-9 <= t <= t_max]:
            for tf in [t for t in PLATES_MM if max(tf0, tw) - 1e-9 <= t <= t_max]:
                cand = with_dim(with_dim(lab, "tw", tw), "tf", tf)
                if best is not None and mass_kg_m(cand) >= best[0]:
                    continue
                if lm.geometry_ok(c, cand)[0]:
                    best = (mass_kg_m(cand), cand)
        if best:
            log_fn("    compact start: %s %s -> %s (%.1f -> %.1f kg/m)" % (c, lab, best[1], mass_kg_m(lab), best[0]))
            x[c] = best[1]
        else:
            log_fn("    compact start: %s %s -- no tw / tf up to %g mm passes (%s)"
                   % (c, lab, t_max, lm.geometry_ok(c, lab)[1]))
    return x


def local_optimize(ev, x0, groups, spec, *, max_passes=8, log_fn=log, time_cap_s=900.0):
    """Deterministic coordinate descent on the tied dimension groups with the local evaluator: first a repair of an
    infeasible start (the move that cuts the violation most per kg), then lighter moves of 1, 2, 4 or 8 notches per
    group, then pair moves (one group lighter, another heavier) when no single move helps."""
    t0 = time.time()
    x = dict(x0)
    e = ev(x)
    it = 0
    while not e["feasible"] and it < 60 and time.time() - t0 < time_cap_s:
        it += 1
        best = None
        for g in groups:
            for n in (1, 2, 4):
                x2 = step_group(x, g, n, spec)
                if not x2:
                    continue
                e2 = ev(x2)
                if e2.get("viol") is None:
                    continue
                gain = e["viol"] - e2["viol"] if e.get("viol") is not None else 1.0
                if gain <= 1e-9 and not e2["feasible"]:
                    continue
                dm = max((e2["mass"] or 0.0) - (e["mass"] or 0.0), 1e-3)
                k_ = (0 if e2["feasible"] else 1, -(gain / dm) if not e2["feasible"] else e2["mass"])
                if best is None or k_ < best[0]:
                    best = (k_, x2, e2)
        if best is None:
            log_fn("    local repair: no move reduces the violation (%s)" % e.get("why"))
            return x, e
        x, e = best[1], best[2]
    if not e["feasible"]:
        return x, e
    for p in range(max_passes):
        if time.time() - t0 > time_cap_s:
            log_fn("    local descent: time cap reached")
            break
        improved = False
        for g in groups:
            best = None
            for n in (-8, -4, -2, -1):
                x2 = step_group(x, g, n, spec)
                if not x2:
                    continue
                e2 = ev(x2)
                if e2["feasible"] and e2["mass"] < e["mass"] - 0.05 and (best is None or e2["mass"] < best[1]["mass"]):
                    best = (x2, e2)
            if best:
                x, e = best
                improved = True
        if not improved:
            # pair moves: one group a notch lighter (infeasible alone), another a notch heavier
            for g1 in groups:
                x1 = step_group(x, g1, -1, spec)
                if not x1 or ev(x1)["feasible"]:
                    continue
                for g2 in groups:
                    if g2 == g1:
                        continue
                    x12 = step_group(x1, g2, 1, spec)
                    if not x12:
                        continue
                    e12 = ev(x12)
                    if e12["feasible"] and e12["mass"] < e["mass"] - 0.05:
                        x, e = x12, e12
                        improved = True
                        break
                if improved:
                    break
        if not improved:
            break
    return x, e


# =================================================================================================== full runs
def evaluate_run(run_dir, waivers=()):
    """Pass / fail of a full run (india_seismic_gates.design_status, with the variant's accepted non-compliance
    patterns waived), the take-off and the governing check."""
    res = json.load(open(os.path.join(run_dir, "result.json")))
    out = {"ok_run": bool(res.get("ok")), "exception": res.get("exception"), "elapsed_s": res.get("elapsed_s")}
    if not res.get("ok"):
        out["passed"] = False
        return out
    pkg = json.load(open(os.path.join(run_dir, "design", "calc_package.json")))
    st = res.get("design_status") or {}
    reasons = st.get("reasons") or []
    waived = [r for r in reasons if any(re.search(w, r) for w in waivers)]
    blocking = [r for r in reasons if r not in waived]
    out.update(status=st.get("status"), reasons=reasons, waived=waived, blocking=blocking, passed=not blocking)
    ton = (pkg.get("peb") or {}).get("tonnage") or {}
    out["tonnage_kg"] = ton.get("kg")
    out["plan_area_m2"] = ton.get("plan_area_m2")
    # 2026-12: the purlins / girts by others -- nominal mass, outside tonnage_kg (the designed steel)
    out["secondary_by_others_kg"] = (ton.get("secondary_by_others") or {}).get("kg")
    out["secondary_by_others"] = [{k: r.get(k) for k in ("id", "kind", "section", "spacing_mm", "mass_kg")}
                                  for r in pkg.get("secondary_by_others") or [] if isinstance(r, dict)]
    # governing check: the largest D/C over members, connections, Section 12 rows and the analysis ratios
    cands = []
    for m in pkg.get("members") or []:
        if isinstance(m.get("DC"), (int, float)):
            cands.append((m["DC"], "member", m["id"], m.get("governing_check")))
    for c in pkg.get("connections") or []:
        if isinstance(c.get("DC"), (int, float)):
            cands.append((c["DC"], "connection", c["id"], c.get("governing_check")))
    for c in (pkg.get("capacity_design") or {}).get("section12", {}).get("checks") or []:
        if isinstance(c.get("dc"), (int, float)) and c.get("ok") is not None:
            cands.append((c["dc"], "section12", "%s@%s" % (c.get("id"), c.get("member")), c.get("clause")))
    for m in pkg.get("secondary_members") or []:           # PEB-LEVERS (second wave)
        if isinstance(m.get("DC"), (int, float)):
            cands.append((m["DC"], "secondary", "%s-%s" % (m.get("id"), m.get("section")), m.get("kind")))
    for dname, r in (pkg.get("wind_serviceability") or {}).items():
        if isinstance(r, dict):
            cands.append((r.get("ratio_top", 0.0), "sway", "wind %s eave" % dname, r.get("cite", "")[:80]))
            if r.get("ratio_dado") is not None:
                cands.append((r["ratio_dado"], "sway", "wind %s dado top" % dname, "IS 800 Table 6 H/240 at the dado"))
    for row in pkg.get("drift_table") or []:
        cands.append((row.get("dc") or 0.0, "drift", "storey drift %s" % row.get("dir"), row.get("clause")))
    for r in pkg.get("beam_deflection") or []:
        if isinstance(r, dict):
            cands.append((r.get("ratio") or 0.0, "deflection", "rafter %s" % r.get("section"), "IS 800 Table 6"))
    fs = (pkg.get("peb") or {}).get("frame_stability") or {}
    for dname in ("X", "Y"):
        lam = (fs.get(dname) or {}).get("lambda_cr")
        if lam:
            cands.append((5.0 / lam, "stability", "lambda_cr %s = %.2f" % (dname, lam), "IS 800 4.6.2(b) B-2.1"))
    # second wave: a check the variant is about (its waived non-compliance, e.g. the compression check of a
    # tension-only rod) is neither the governing check nor a failure to feed back
    def _waived(c):
        txt = "%s %s %s" % (c[1], c[2], c[3])
        return any(re.search(w, txt) for w in waivers)
    out["waived_checks"] = sorted([c for c in cands if _waived(c)], key=lambda r: -r[0])[:8]
    cands = [c for c in cands if not _waived(c)]
    cands.sort(key=lambda r: -r[0])
    out["governing"] = cands[0] if cands else None
    out["top_checks"] = cands[:8]
    out["fail_items"] = [c for c in cands if c[0] > 1.0 + 1e-9][:40]
    s12 = (pkg.get("capacity_design") or {}).get("section12", {}).get("checks") or []
    out["s12_fail"] = [(c.get("id"), c.get("member"), c.get("dc")) for c in s12 if c.get("ok") is False][:40]
    out["gates_fail"] = [g for g, v in (pkg.get("gates") or {}).items() if v is False]
    out["design_connections"] = res.get("connection_design")
    out["connection_items"] = res.get("connection_items")
    out["counts"] = res.get("counts")
    out["cfg_values"] = res.get("cfg_values")
    return out


def feedback(margins, ev_run, lm, log_fn=log, x_run=None, steps=None):
    """Tighten the local margins of what a failed full run says failed (each margin at most once per run).  steps
    (a dict, optional) receives {margin key: step} of this run's tightening (autosize relaxes them by half when a
    later passing design is not lighter)."""
    hit = False
    done = set()

    def tighten(key, by=0.03, default=1.0):
        if key in done:
            return
        done.add(key)
        margins[key] = round(float(margins.get(key, default)) - by, 4)
        if steps is not None:
            steps[key] = by
        log_fn("    feedback: margin %s -> %.3f" % (key, margins[key]))

    sec2cl = {}
    if lm is not None:
        import peb_build as PB
        for c in lm.x0:
            for mid in lm.mem_of_const[c]:
                for t in lm.el_of_mem[mid]:
                    sec2cl[lm.dump[t]["member"]["section"]] = lm.cluster[c]
                    pe = lm.dump[t].get("peb") or {}
                    if x_run and c in x_run and pe.get("f"):
                        sec2cl[PB.section_at(x_run[c], 0.5 * (pe["f"][0] + pe["f"][1]))] = lm.cluster[c]
    for dc, kind, ident, _gov in ev_run.get("fail_items") or []:
        if kind == "member":
            sec = ident.split("-", 1)[1] if "-" in ident else ident
            cl = sec2cl.get(sec)
            if cl:
                tighten("member:" + "+".join(cl), default=float(margins.get("member", 0.99)))
                hit = True
        elif kind == "connection" and "6.2" in ident:
            tighten("is18168_6_2"); hit = True
        elif kind == "connection":
            if "knee" in ident:
                tighten("conn:knee"); hit = True
            elif "splice" in ident:
                # third wave: the splice demands of the local model are the last run's frozen moments; on the
                # continuous multi-span IN_Ex2 rafters a re-sized frame moves them by 20-30 % (R = 3 route: 356
                # predicted, 452 kN-m in the run), so the margin follows the overshoot (as the sway margin does) and
                # only the joint kind that failed is tightened
                g_ = str(_gov or "").lower()
                ks = [k for k, w in (("conn:splice:rafter_splice", "rafter splice"), ("conn:splice:canopy_root", "canopy"),
                                     ("conn:splice:apex", "apex")) if w in g_]
                by = max(0.02, round(float(dc) - 1.0, 4)) if "moment" in g_ else 0.02
                for k in ks or ("conn:splice:apex", "conn:splice:rafter_splice", "conn:splice:canopy_root"):
                    tighten(k, by)
                hit = True
        elif kind == "section12":
            sid = ident.split("@")[0]
            if sid == "12.11.2.3_panel_zone":
                tighten("panel", 0.02, 1.0); hit = True         # second wave: the panel zone has its own local check
            elif sid in ("connection_moment", "connection_shear"):
                tighten("conn:knee"); hit = True
            elif sid in ("12.12_base", "7.4_base"):
                tighten("conn:base_plate", 0.03, float(margins.get("conn:base", 1.0))); hit = True   # third wave
            elif sid.startswith("12.12") or sid.startswith("7.4"):
                tighten("conn:base"); hit = True
            elif sid in ("12.11.3.2_SCWB", "is18168_8_2_SCWB"):
                tighten("scwb", 0.02, 1.0); hit = True          # second wave: SCWB has its own local check
            elif sid in ("is18168_7_2_column_KL_r", "smf_column_class", "is18168_table2_column"):
                for k in list(margins):
                    pass
                tighten("member", 0.02, 0.99); hit = True
        elif kind == "secondary" and _gov == "strut":
            tighten("strut", 0.03, float(margins.get("member", 0.99))); hit = True
        elif kind == "sway" and "dado" in str(ident):
            # third wave: the dado top has its own predictor and margin
            tighten("dado", max(0.03, round(float(dc) - 1.0, 4)), float(margins.get("sway", 0.98))); hit = True
        elif kind in ("sway", "drift"):
            # second wave: by the overshoot (at least 0.03) -- the multi-span IN_Ex2 frames overshot the predicted
            # sway by 8-14 % run after run while the margin moved 0.03 at a time
            tighten("sway", max(0.03, round(float(dc) - 1.0, 4)), 0.98); hit = True
        elif kind == "deflection":
            tighten("defl", 0.03, 0.98); hit = True
        elif kind == "stability":
            tighten("lambda", 0.03, 0.97); hit = True
    fi = ev_run.get("fail_items") or []
    dado_only = (any(k_ == "sway" and "dado" in str(i_) for _d, k_, i_, _g in fi)
                 and not any(k_ == "sway" and "dado" not in str(i_) for _d, k_, i_, _g in fi))
    for g in ev_run.get("gates_fail") or []:
        if g.startswith("wind_defl") and dado_only:
            continue                     # third wave: the gate failed on the dado top alone (its margin is set above)
        if g.startswith("dynamic_wind"):
            tighten("freq", 0.03, 0.98); hit = True
        elif g.startswith(("wind_defl", "drift")):
            tighten("sway", 0.03, 0.98); hit = True
        elif g.startswith("beam_deflection"):
            tighten("defl", 0.03, 0.98); hit = True
        elif g.startswith("stability"):
            tighten("lambda", 0.03, 0.97); hit = True
    if not hit:
        tighten("member", 0.02, 0.99)
        tighten("sway", 0.02, 0.98)
    return margins


def read_constants(path, names):
    """Literal values of top-level assignments NAME = <literal> (and tuple assignments) in a job script."""
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        tg = node.targets[0]
        try:
            if isinstance(tg, ast.Name) and tg.id in names:
                out[tg.id] = ast.literal_eval(node.value)
            elif isinstance(tg, ast.Tuple) and isinstance(node.value, ast.Tuple):
                for el, val in zip(tg.elts, node.value.elts):
                    if isinstance(el, ast.Name) and el.id in names:
                        out[el.id] = ast.literal_eval(val)
        except ValueError:
            pass
    miss = [n for n in names if n not in out]
    if miss:
        raise KeyError("%s: no literal top-level assignment for %s" % (path, miss))
    return out


def full_run(run_dir, spec, members, rules, *, conn=None, extra_overrides=None, cfg_patch=None, rods=None,
             conn_mass_basis=None, waivers=(), timeout=3600, log_fn=log, tag=""):
    """One full pipeline run (child process) of the members / connections / switches; returns evaluate_run()."""
    v = {"overrides": dict(members, **(extra_overrides or {})), "rules": dict(rules), "connections": conn,
         "conn_mass_basis": conn_mass_basis, "cfg_patch": cfg_patch or {}, "rods": rods or [],
         "job_spec": {"knee_column": spec.get("knee_column"), "splice_faces": spec.get("splice_faces") or {}}}
    json.dump(v, open(os.path.join(run_dir, "variant.json"), "w"), indent=1, default=str)
    for f in ("result.json",):
        p = os.path.join(run_dir, f)
        if os.path.exists(p):
            os.remove(p)
    if os.path.isdir(os.path.join(run_dir, "design")):
        shutil.rmtree(os.path.join(run_dir, "design"))
    rc, el = run_child([PY, os.path.abspath(__file__), "frame", run_dir], cwd=run_dir, timeout=timeout,
                       log_path=os.path.join(run_dir, "frame_child.log"))
    if not os.path.exists(os.path.join(run_dir, "result.json")):
        return {"ok_run": False, "passed": False, "exception": "child rc %s, no result.json (see frame_child.log)" % rc,
                "elapsed_s": el}
    r = evaluate_run(run_dir, waivers)
    r["elapsed_s"] = el
    g = r.get("governing")
    log_fn("    full run %s: %s in %.0f s; total %s kg; governing %s%s" % (
        tag, "PASS" if r.get("passed") else "FAIL", el, round(sum((r.get("tonnage_kg") or {}).values()), 0),
        ("%.3f %s %s" % (g[0], g[1], g[2])) if g else "-",
        "" if r.get("passed") else "; open: %s" % ("; ".join((r.get("blocking") or [str(r.get("exception"))[-300:]])[:3]))))
    return r


def _total(r):
    return round(sum((r.get("tonnage_kg") or {}).values()), 1)


def save_best(run_dir, dst):
    os.makedirs(dst, exist_ok=True)
    for f in ("variant.json", "result.json"):
        shutil.copy2(os.path.join(run_dir, f), os.path.join(dst, f))
    for f in ("calc_package.json", "bom.csv", "member_schedule.csv"):
        p = os.path.join(run_dir, "design", f)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(dst, f))
    for f in ("secondary_result.json", "peb_secondary.json"):
        p = os.path.join(run_dir, "secondary", f)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(dst, f))


def autosize(job_dir, spec, rules, work_dir, *, name, cfs_root=None, extra_overrides=None, cfg_patch=None, rods=None,
             Lr=None, free_flange=False, waivers=(), start=None, start_conn=None, calib=None, max_full_runs=8,
             resize_secondary=False, extra_pv=0.0, secondary_cache=None, floor=False, init_margins=None, log_fn=log):
    """Auto-size one variant of a PEB job.  Returns a record with the passing design of least mass ('best'), the
    history of full runs and the calibration of the connection take-off ('calib', reused by later variants).
    floor=True: strengthen only -- start from the gold, no plate dimension below the gold's, a gold joint kept while
    it passes (a strengthening option of the published design).
    The purlins and girts keep the job's declared sections (owner decision 2026-12: design by others); cfs_root,
    resize_secondary, secondary_cache, free_flange and extra_pv belonged to the removed secondary step and are
    ignored (the CFS engine is never run); the frame's roof imposed load and PV still come from extra_overrides."""
    t0 = time.time()
    waivers = tuple(waivers or ()) + REPORT_ONLY_WAIVERS
    vdir = os.path.join(work_dir, name)
    run_dir = os.path.join(vdir, "run")
    if os.path.isdir(run_dir):
        shutil.rmtree(run_dir)
    prepare_run_dir(job_dir, run_dir)
    consts = sorted(spec["members"])
    x_gold = read_constants(os.path.join(job_dir, "cfg.py"), consts)
    if floor:
        spec = dict(spec, _floor=dict(x_gold))
        start, start_conn = None, None
    out = {"variant": name, "rules": rules, "extra_overrides": extra_overrides, "cfg_patch": cfg_patch, "history": [],
           "x_gold": x_gold}
    log_fn("== %s / %s" % (spec["job"], name))
    out["secondary"] = {"design": SECONDARY_BY_OTHERS, "records": []}
    if resize_secondary:
        log_fn("    secondary: not resized -- purlins / girts are by others (resize_secondary ignored)")
    x_last = dict(start or x_gold)
    conn_run = start_conn
    margins = {"member": 1.0, "sway": 0.98, "defl": 0.98, "lambda": 0.98}
    margins.update({k: float(v) for k, v in (init_margins or {}).items()})   # second wave: e.g. a multi-span frame
    best, lm = None, None
    last_steps, relaxes = {}, 0
    groups = dim_groups(spec, x_last)
    for it in range(max_full_runs):
        if it > 0:
            lm = LocalModel(run_dir, spec, {"members": x_last}, rules)
            conn_prev = (json.load(open(os.path.join(run_dir, "result.json"))).get("connection_design") or {})
            ev = Evaluator(lm, spec, conn_prev, margins, x_gold)
            x_from = best["x"] if best else x_last
            if getattr(lm, "class26", None) and not best:
                x_from = compact_start(lm, x_from, log_fn=log_fn)
            tl = time.time()
            x_new, e = local_optimize(ev, x_from, groups, spec, log_fn=log_fn)
            log_fn("    local sizing: %d evaluations in %.0f s; %s; predicted mass %.0f kg (members %.0f + joints %.0f)%s"
                   % (ev.n_eval, time.time() - tl, "feasible" if e["feasible"] else "NOT feasible (%s)" % e.get("why"),
                      e.get("mass") or 0.0, e.get("member_kg") or 0.0, e.get("conn_kg") or 0.0,
                      "" if not e.get("conn_info") else "; joints %s" % json.dumps(e["conn_info"], default=str)[:400]))
            if not e["feasible"] and best is not None:
                log_fn("    stop: no feasible local proposal from the best design")
                break
            conn_new = e.get("conn") or conn_prev
            if best is not None and x_new == best["x"] and conn_new == best["conn"]:
                log_fn("    converged: the proposal is the best design")
                break
            x_run, conn_run = x_new, conn_new
        else:
            x_run = x_last
        R = full_run(run_dir, spec, x_run, rules, conn=conn_run, extra_overrides=extra_overrides, cfg_patch=cfg_patch,
                     rods=rods, conn_mass_basis=calib, waivers=waivers, log_fn=log_fn, tag="%s#%d" % (name, it))
        if not R.get("ok_run"):
            out["history"].append({"it": it, "x": x_run, "passed": False, "exception": R.get("exception")})
            log_fn("    run failed: %s" % str(R.get("exception"))[-1500:])
            break
        if it == 0 and floor:
            spec["_conn_floor"] = copy.deepcopy(R.get("design_connections") or {})
            out["conn_gold"] = spec["_conn_floor"]
        if it == 0 and calib is None:
            calib = {"gold_kg": float((R.get("cfg_values") or {}).get("peb_connection_mass_kg") or 0.0),
                     "items_kg": round(sum((R.get("connection_items") or {}).values()), 2),
                     "items": R.get("connection_items"), "counts": R.get("counts")}
        tot = _total(R)
        out["history"].append({"it": it, "x": x_run, "conn": R.get("design_connections"), "passed": R["passed"],
                               "total_kg": tot, "tonnage_kg": R.get("tonnage_kg"), "governing": R.get("governing"),
                               "blocking": (R.get("blocking") or [])[:12],
                               # final review Low 6: the list keeps 12 reasons; keep the full count too
                               "n_blocking": len(R.get("blocking") or []), "elapsed_s": R.get("elapsed_s"),
                               "margins": dict(margins)})
        if R["passed"]:
            if best is None or tot < best["total_kg"] - 0.5:
                best = {"x": dict(x_run), "conn": R.get("design_connections"), "total_kg": tot, "run": R, "it": it}
                save_best(run_dir, os.path.join(vdir, "best"))
            elif it > 0:
                if relaxes < 2 and last_steps and it < max_full_runs - 1:
                    # third wave (IN_Ex2 R = 3): the margins tightened by the last failed run made this proposal
                    # heavier than the best design; relax them by half the step and try again from the best design
                    # (at most twice) instead of stopping -- the failed run just before can be a near miss (1.005)
                    for k_, by_ in last_steps.items():
                        margins[k_] = round(float(margins.get(k_, 1.0)) + by_ / 2.0, 4)
                    log_fn("    passing but not lighter (%.0f >= %.0f kg): margins relaxed by half the last step (%s)"
                           % (tot, best["total_kg"], ", ".join("%s %.3f" % (k_, margins[k_]) for k_ in last_steps)))
                    last_steps = {k_: by_ / 2.0 for k_, by_ in last_steps.items()}
                    relaxes += 1
                else:
                    log_fn("    passing but not lighter (%.0f >= %.0f kg): stop" % (tot, best["total_kg"]))
                    break
        elif it > 0:
            last_steps = {}
            feedback(margins, R, lm, log_fn=log_fn, x_run=x_run, steps=last_steps)   # (the start design was not
            #                                                                          proposed by the sizer)
        x_last = x_run
    ref = (best or {}).get("run") or {}
    out["secondary"]["records"] = ref.get("secondary_by_others") or []
    out["secondary"]["kg"] = ref.get("secondary_by_others_kg")
    out.update(best=best, calib=calib, elapsed_s=round(time.time() - t0, 1), n_full_runs=len(out["history"]))
    json.dump(out, open(os.path.join(vdir, "autosize.json"), "w"), indent=1, default=str)
    return out


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "frame":
        r = frame_worker(os.path.abspath(sys.argv[2]))
        sys.exit(0 if r.get("ok") else 1)
    print(__doc__)
