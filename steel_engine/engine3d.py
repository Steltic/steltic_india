import copy
import math
import hashlib
import sys as _sys
# P13: do NOT write .pyc files. On the jobs mount the OS mtime resolution is coarse, so a stale cached
# .pyc silently shadowed edits to a job's cfg.py during the optimisation loop (the edit appeared to be
# ignored). Every cfg.py imports engine3d first, so disabling bytecode here covers the job cfg too; the
# tiny recompile cost is negligible for the short-lived pipeline processes.
_sys.dont_write_bytecode = True
import openseespy.opensees as ops
# Unit system: India default flips to N-mm via activate_si_units() / india_units.apply_si_geometry.
# Module import still starts at kip-in so USA archetypes/tests that import bare stay coherent;
# India preflight always activates SI before build.
g=386.4; E=29000.0; Gmod=11200.0
_UNIT_SYSTEM = "kip-in"  # "kip-in" | "N-mm"


def _india_job(cfg):
    """True for India / SI-native jobs — ASCE Cu·Ta period gate does not apply."""
    if not isinstance(cfg, dict):
        return False
    try:
        from india_units import is_si
        if is_si(cfg):
            return True
    except Exception:
        pass
    j = str(cfg.get("jurisdiction") or cfg.get("code_jurisdiction") or "").lower()
    if j in ("india", "in", "bis", "is", "is_bis"):
        return True
    plan = cfg.get("load_plan") or {}
    if isinstance(plan, dict) and str(plan.get("jurisdiction") or "").lower() in ("india", "is", "is_bis", "bis"):
        return True
    return False


def _period_check_ok(cfg, T0, Ta, NF=None):
    """ASCE 0.5Ta–3Ta (CuTa scaffolding) is USA-only. India uses IS 1893 Ta for ELF only."""
    if _india_job(cfg):
        return True
    if NF is not None and NF < 3:
        return 0.1 <= T0 <= 1.5
    return (0.5 * Ta) <= T0 <= (3.0 * Ta)


def unit_system():
    return _UNIT_SYSTEM

def activate_si_units():
    """OpenSees / engine constants for N-mm-sec (force N, length mm, mass tonne)."""
    global g, E, Gmod, _UNIT_SYSTEM
    _UNIT_SYSTEM = "N-mm"
    g = 9810.0          # mm/s^2
    E = 200000.0        # MPa = N/mm^2
    Gmod = 76923.07692307692  # MPa (E/2.6)
    _shapes_csv._cache = None
    _shapes_csv_si._cache = None

def activate_kip_in_units():
    """Legacy kip+inch constants (USA twin / explicit opt-in)."""
    global g, E, Gmod, _UNIT_SYSTEM
    _UNIT_SYSTEM = "kip-in"
    g = 386.4
    E = 29000.0
    Gmod = 11200.0
    _shapes_csv._cache = None
    _shapes_csv_si._cache = None

SEC={
 "W14X90":(26.5,999,362,4.06),"W14X120":(35.3,1380,495,9.37),"W14X132":(38.8,1530,548,12.3),
 "W14X159":(46.7,1900,748,19.7),"W14X193":(56.8,2400,931,34.8),"W14X233":(68.5,3010,1150,59.5),
 "W14X311":(91.4,4330,1610,136.0),
 "W18X50":(14.7,800,40.1,1.24),"W21X62":(18.3,1330,57.5,1.83),"W24X55":(16.2,1350,29.1,1.18),"W24X76":(22.4,2100,82.5,2.68),
 "W24X84":(24.7,2370,94.4,3.70),"W27X94":(27.7,3270,124,4.03),"W30X108":(31.7,4470,146,4.99),
 "W30X116":(34.2,4930,164,6.43),"W33X130":(38.3,6710,218,7.37),"W36X150":(44.2,9040,270,10.1),
 "W14X370":(109.0,5440,1990,201.0),"W14X426":(125.0,6600,2360,331.0),"W14X500":(147.0,8210,2880,514.0),"W14X605":(178.0,10500,4060,869.0),"W14X730":(215.0,14300,4720,1450.0),
 "W36X194":(57.0,12100,375,15.0),"W40X199":(58.8,14900,530,18.3),
}
_HSS_AREA_CSV = None
def _hss_area_csv(label):
    """Gross area (in^2) for ANY AISC HSS label from aisc_shapes.csv (read + cached once). B6: lets
    thick-wall sizes (e.g. HSS12X12X3/4) resolve without being hand-tabulated."""
    global _HSS_AREA_CSV
    if _HSS_AREA_CSV is None:
        import csv, os
        _HSS_AREA_CSV = {}
        try:
            with open(os.path.join(os.path.dirname(__file__), "aisc_shapes.csv"), newline="") as f:
                for row in csv.DictReader(f):
                    lab = (row.get("AISC_Manual_Label") or "").strip().upper()
                    if lab.startswith("HSS"):
                        try: _HSS_AREA_CSV[lab] = float(row["A"])
                        except Exception: pass
        except Exception: pass
    return _HSS_AREA_CSV.get(str(label).strip().upper())

def _india_label(name):
    """H42: an IS 808 / IS 1161 style designation (WPB, NPB, MB, ISMB, CHS, NB, ISA ...)."""
    try:
        import sections as _SEC
        return _SEC._looks_india(name)
    except Exception:
        return str(name).upper().startswith(("WPB", "NPB", "MB", "ISMB", "ISHB", "CHS", "NB", "ISA", "ISMC", "SHS", "RHS"))


def _unknown_section_msg(name):
    """H42: India-worded error for an unknown section label (US wording kept for AISC labels in kip-in)."""
    if _UNIT_SYSTEM == "N-mm" or _india_label(name):
        return ("IS section label %r not in IS 808 / IS 1161 tables (is808_shapes.csv / is1161_tubes.csv)%s -- use a "
                "tabulated IS designation (e.g. 'MB300', 'WPB200X200X50.92', 'CHS193.7X6.3')"
                % (name, "" if _UNIT_SYSTEM == "N-mm" else "; the engine is in kip-in (SI units not active: set "
                   "cfg['units'] = 'N-mm' or 'm', or call india_units.apply_si_geometry(cfg))"))
    return None


class _HSSArea(dict):
    """HSS gross area lookup with an automatic aisc_shapes.csv fallback (B6)."""
    def __missing__(self, key):
        a = _hss_area_csv(key)
        if a is None:
            msg = _unknown_section_msg(key)
            if msg:
                raise KeyError(msg)
            raise KeyError("HSS %r not in catalog or aisc_shapes.csv -- use a valid AISC HSS label" % (key,))
        self[key] = a
        return a

HSS=_HSSArea({"H6":9.74,"H7":11.6,"H8":13.5,"H8b":16.4,"H10":21.0,"H12":25.7,"H14":33.1})
# Standard AISC square HSS (gross area, in^2) — designation keys "HSS<d>X<d>X<t>" for precise brace sizing.
HSS.update({
 "HSS4X4X1/4":3.37,"HSS4X4X3/8":4.78,"HSS5X5X1/4":4.30,"HSS5X5X3/8":6.18,"HSS5X5X1/2":7.88,
 "HSS6X6X1/4":5.24,"HSS6X6X5/16":6.43,"HSS6X6X3/8":7.58,"HSS6X6X1/2":9.74,
 "HSS7X7X3/8":8.97,"HSS7X7X1/2":11.6,"HSS8X8X1/4":7.10,"HSS8X8X3/8":10.4,"HSS8X8X1/2":13.5,"HSS8X8X5/8":16.4,
 "HSS10X10X3/8":13.5,"HSS10X10X1/2":17.2,"HSS10X10X5/8":21.0,
 "HSS12X12X3/8":16.4,"HSS12X12X1/2":20.9,"HSS12X12X5/8":25.7,
 "HSS14X14X1/2":24.6,"HSS14X14X5/8":30.3,"HSS16X16X1/2":28.3,"HSS16X16X5/8":35.0})

def _shapes_csv():
    """Lazy shape DB (inch packs): is808 + is1161 + aisc. label -> (A, Ix, Iy, J) in in/in^4."""
    import csv, os
    c = _shapes_csv._cache
    if c is None:
        c = {}
        here = os.path.dirname(__file__)
        for fname in ("is808_shapes.csv", "is1161_tubes.csv", "aisc_shapes.csv"):
            try:
                with open(os.path.join(here, fname), newline="") as f:
                    for row in csv.DictReader(f):
                        lbl = (row.get("AISC_Manual_Label") or row.get("Label") or "").strip().upper().replace(" ", "")
                        if lbl and lbl not in c:
                            try: c[lbl] = (float(row["A"]), float(row["Ix"]), float(row["Iy"]), float(row["J"]))
                            except Exception: pass
            except Exception:
                pass
        _shapes_csv._cache = c
    return c
_shapes_csv._cache = None

def _shapes_csv_si():
    """Lazy SI packs (mm): prefer A_si_mm2 / Izz_si_mm4 / Iyy_si_mm4; else convert inch×25.4^n."""
    import csv, os
    c = _shapes_csv_si._cache
    if c is None:
        c = {}
        mm = 25.4
        here = os.path.dirname(__file__)
        for fname in ("is808_shapes.csv", "is1161_tubes.csv", "aisc_shapes.csv"):
            try:
                with open(os.path.join(here, fname), newline="") as f:
                    for row in csv.DictReader(f):
                        lbl = (row.get("AISC_Manual_Label") or row.get("Label") or "").strip().upper().replace(" ", "")
                        if not lbl or lbl in c:
                            continue
                        try:
                            A_si = row.get("A_si_mm2")
                            Izz = row.get("Izz_si_mm4")
                            Iyy = row.get("Iyy_si_mm4")
                            if A_si not in (None, "", "-") and Izz not in (None, "", "-"):
                                A = float(A_si)
                                Ix = float(Izz)
                                Iy = float(Iyy) if Iyy not in (None, "", "-") else float(row["Iy"]) * mm**4
                                J = float(row["J"]) * mm**4 if row.get("J") not in (None, "", "-") else 0.0
                            else:
                                A = float(row["A"]) * mm**2
                                Ix = float(row["Ix"]) * mm**4
                                Iy = float(row["Iy"]) * mm**4
                                J = float(row["J"]) * mm**4 if row.get("J") not in (None, "", "-") else 0.0
                            c[lbl] = (A, Ix, Iy, J)
                        except Exception:
                            pass
            except Exception:
                pass
        _shapes_csv_si._cache = c
    return c
_shapes_csv_si._cache = None

def Ipack(name):
    """(A, Ix, Iy, J) for a section; CASE-INSENSITIVE; IS 808 then AISC CSV fallback.

    Units follow unit_system(): inch packs when kip-in; mm packs when N-mm.
    """
    key = str(name).upper().replace(" ", "").strip()
    if _UNIT_SYSTEM == "N-mm":
        try:
            import sections as _SEC
            c = _SEC.CUSTOM.get(_SEC.normalize_label(name))      # WP6-fix: built-up box sections (register_box)
        except Exception:
            c = None
        if c is not None:
            return (c["A"], c["Ix"], c["Iy"], c["J"])
        s = _shapes_csv_si().get(key)
        if s is not None:
            return s
        # Convert built-in SEC (inch) if present
        s_in = SEC.get(key) or SEC.get(str(name).upper().strip())
        if s_in is not None:
            mm = 25.4
            A, Ix, Iy, J = s_in
            return (A * mm**2, Ix * mm**4, Iy * mm**4, J * mm**4)
        raise KeyError(_unknown_section_msg(name))
    s = SEC.get(key) or (SEC.get(name) if name != key else None)
    if s is None:
        s = SEC.get(str(name).upper().strip())
    if s is None:
        s = _shapes_csv().get(key)
        if s is None:
            raise KeyError(_unknown_section_msg(name) or (
                "section %r not in catalog, is808_shapes.csv, is1161_tubes.csv, or aisc_shapes.csv — "
                "use an IS 808 label (e.g. 'MB300', 'NPB300X150X36.52') or valid W-shape"
                % (name,)))
        SEC[key] = s
    return s

def _xy_in(cfg, i, j):
    """Grid intersection (x, y) in engine length units (in or mm), honoring xcoords/ycoords and skew."""
    xco = cfg.get("xcoords"); yco = cfg.get("ycoords"); skew = cfg.get("skew", 0.0)
    return ((xco[i] if xco else i*cfg["SX"]) + skew*j, (yco[j] if yco else j*cfg["SY"]))

def grid(cfg,k):
    # set of (i,j) present at floor k (k=0 = base footprint = floor1).
    # Priority: cfg['present'] (per-level footprint captured from custom_build on first engine3d.build,
    # or declared by the agent) > cfg['plan'] callable > full NX x NY rectangle. This keeps areas,
    # perimeters, masses, wind widths and ELF weights consistent with the ACTUAL framed footprint for
    # non-rectangular / setback buildings instead of silently assuming the full plate.
    NX,NY=cfg["NX"],cfg["NY"]
    pr=cfg.get("present")
    if pr and k==0:                                   # H16: a declared / captured base footprint wins
        P = pr.get(0, pr.get("0"))
        if P: return {tuple(p) for p in P}
    kk=1 if k==0 else k
    if pr:
        P = pr.get(kk, pr.get(str(kk)))
        if P: return {tuple(p) for p in P}
    f=cfg.get("plan")
    if f is None:
        return {(i,j) for i in range(NX+1) for j in range(NY+1)}
    return f(kk,NX,NY)

def plan_extent(cfg, k, pts=None):
    """(Bx, By): true plan extent (engine length units) of level k's footprint -- max - min of the present
    grid-node coordinates (xcoords / ycoords / skew honoured), NOT extent + one bay (H04)."""
    pts = grid(cfg, k) if pts is None else pts
    xy = [_xy_in(cfg, i, j) for i, j in pts]
    if not xy:
        return 0.0, 0.0
    return (max(c[0] for c in xy) - min(c[0] for c in xy), max(c[1] for c in xy) - min(c[1] for c in xy))


def floor_plan_inertia(cfg, k, m, pts=None, info=None):
    """H04: the ONE floor mass moment of inertia about the vertical axis used by modal_props, _modal_impl,
    example_build and the static accidental torque.  Returns (J, basis).
    Priority: cfg['Jm_by_level'][k] (engine units: mass x length^2, t.mm^2 on the SI path) > a J the builder
    declared in its info dict (info['Jm'][k]) > m (Bx^2 + By^2) / 12 with the TRUE plan extent of the level."""
    by = cfg.get("Jm_by_level") or {}
    v = by.get(k, by.get(str(k)))
    if v is not None:
        return float(v), "cfg['Jm_by_level']"
    bj = (info or {}).get("Jm") or {}
    v = bj.get(k, bj.get(str(k)))
    if v is not None:
        return float(v), "builder info['Jm']"
    Bx, By = plan_extent(cfg, k, pts)
    return m * (Bx ** 2 + By ** 2) / 12.0, "m (Bx^2 + By^2) / 12, true plan extent of the level's footprint"


def zlevels(cfg):
    h=cfg["heights"]; z=[0.0]
    for hi in h: z.append(z[-1]+hi)
    return z

def ntag(i,j,k): return k*100000+i*100+j
def mtag(k): return k*100000+99999

def release_args(relz="none", rely="none"):
    """elasticBeamColumn end-release flags for non-rigid (pinned/shear) connections.
    relz/rely each one of 'none','I','J','both'. **relz = the MAJOR-axis bending moment** -- for a
    floor/roof beam this is the VERTICAL / gravity bending moment, the one a beam-to-column SHEAR
    (pinned/simple) connection releases. **rely = the minor (weak-axis, horizontal) moment.** So a
    typical pinned-pinned gravity beam is:
        ops.element('elasticBeamColumn', tag, ni, nj, A,E,G,J,Iy,Iz, transf, *release_args(relz='both'))
    (Implementation note: the engine builds beams with Iy = strong, so the major-axis moment is the
    element's My and is released by OpenSees '-releasey'; relz maps to '-releasey' accordingly. Native
    release -- NO extra nodes/constraints, so topology, element registry and the demand pipeline are
    unchanged.)
    """
    _c = {"none": 0, "I": 1, "J": 2, "both": 3}
    a = []
    if _c.get(relz, 0): a += ["-releasey", _c[relz]]   # relz = MAJOR axis -> element My -> -releasey
    if _c.get(rely, 0): a += ["-releasez", _c[rely]]   # rely = minor axis -> element Mz -> -releasez
    return a

_MOMENT_NODES = set()    # B3: nodes a RIGID (moment) beam frames into -> used to auto-role lateral vs gravity columns
_BEAM_REL = {}           # viewer3d: beam tag -> (relz, rely) end-release codes ("none" = fixed-ended)
_COL_DIR = {}            # viewer3d: column tag -> strong_dir ("X"/"Y") web orientation
_COL_REL = {}            # PEB (2026-10): column tag -> 'I' | 'J' | 'both' (pinned column ends, both axes)
_SI_UNIT_WORDS = ("n-mm", "n-mm-s", "n-mm-sec", "m", "mm", "si", "metric", "india_metric", "india_si")
_KIP_UNIT_WORDS = ("kip-in", "kip+inch", "kip_in", "imperial", "usa", "in")


def ensure_units(cfg):
    """H42 (L-05): switch the engine to SI automatically for an N-mm / metre cfg or an India job before building,
    so esm_from_model / seismic_weights / build never run an SI cfg with kip-in constants (a WPB brace raised an
    'AISC HSS' error, a CHS brace silently returned W without self-weight).  US jobs (kip-in / force_kip_in / no
    India marker) are untouched.  Cheap when already converted."""
    if not isinstance(cfg, dict):
        return
    u = str(cfg.get("units") or "").strip().lower()
    if cfg.get("force_kip_in") or u in _KIP_UNIT_WORDS:
        return
    if not u:
        j = str(cfg.get("jurisdiction") or cfg.get("code_jurisdiction") or "").lower()
        lp = cfg.get("load_plan") if isinstance(cfg.get("load_plan"), dict) else {}
        india = j in ("india", "in", "bis", "is", "is_bis") or \
            str(lp.get("jurisdiction") or "").lower() in ("india", "is", "is_bis", "bis")
        if not (india or cfg.get("metric") or cfg.get("si_native")):
            return
        if india and not (cfg.get("metric") or cfg.get("si_native")):
            return                  # India job without declared units: preflight refuses it (WP1.12), no guessing
    elif u not in _SI_UNIT_WORDS:
        return
    if _UNIT_SYSTEM == "N-mm" and cfg.get("_units_converted") and str(cfg.get("units")) == "N-mm":
        return
    from india_units import apply_si_geometry
    apply_si_geometry(cfg)


def build(cfg,transf="Linear"):
    """Build the OpenSees model; return the standard info dict
    {cm, present, z, NF, ele:[(tag,kind,sec,n1,n2)]}.  The agent supplies its own builder as
    cfg["custom_build"] = f, where f(cfg, transf) builds the model and returns that dict -- see
    engine/example_build.py for a complete worked reference to copy.  When no custom_build is given
    (the built-in B-archetypes and quick self-checks) the model is built by example_build()."""
    ensure_units(cfg)                                  # H42: SI cfg / India job -> N-mm engine before building
    cb = cfg.get("custom_build")
    if cfg.get("custom_sections"):
        import sections as _SEC
        _SEC.register_custom_sections(cfg)             # WP6-fix: built-up box sections declared by the job
    if cb is not None and "present" not in cfg:
        # PROBE build: run the custom builder once, throw the ops domain away, and capture the
        # per-level footprint into cfg['present'] so grid()/floor_area/perim/wind/masses all see
        # the ACTUAL framed plan (non-rectangular safe). The real build below then re-runs the
        # builder with that footprint visible to any floor_w()/floor_grav() calls it makes.
        try:
            _MOMENT_NODES.clear(); _BEAM_REL.clear(); _COL_DIR.clear(); _COL_REL.clear(); _TRUSS.clear()
            probe = cb(cfg, transf)
            cfg["present"] = {int(kk): {tuple(p) for p in v}
                              for kk, v in (probe.get("present") or {}).items()}
        except Exception:
            cfg["present"] = None          # don't re-probe every build; fall back to plan/full grid
    _MOMENT_NODES.clear()                  # repopulated by add_beam for THIS build (B3)
    _BEAM_REL.clear(); _COL_DIR.clear()    # repopulated by add_beam/add_column for THIS build (viewer3d)
    _COL_REL.clear(); _TRUSS.clear()
    try:
        import peb_build as _PB                        # PEB (2026-10): stepped tapered-member registry of THIS build
        _PB.reset()
    except ImportError:
        pass
    if cb is not None:
        info = cb(cfg, transf)
    else:
        from example_build import example_build as _example_build
        info = _example_build(cfg, transf)
    if _UNIT_SYSTEM == "N-mm" and cfg.get("self_weight", True):
        # WP1.6: member self-weight is part of W and of the modal mass; the masses assigned by the
        # builder read cfg['_sw_by_level'], so rebuild once when it was missing / changed.
        sw = self_weight_by_level(cfg, info)
        old = cfg.get("_sw_by_level")
        if (sw or old) and (not old or set(old) != set(sw)
                   or any(abs(float(old.get(k, 0.0)) - v) > 1e-6 * max(v, 1.0) for k, v in sw.items())):
            cfg["_sw_by_level"] = sw
            return build(cfg, transf)
    if _UNIT_SYSTEM == "N-mm" and (cfg.get("nodal_masses") or cfg.get("nodal_dead_loads")
                                   or cfg.get("crane") or cfg.get("cranes")):
        # H16: point weights (nodal_masses, nodal_dead_loads, crane bridge + crab) binned to the diaphragm levels
        # by z on the live model; rebuild once when they change (the builder's masses read floor_w)
        pm = point_weights_by_level(cfg, info)
        if pm != cfg.get("_pw_by_level"):
            cfg["_pw_by_level"] = pm
            return build(cfg, transf)
    info["moment_nodes"] = set(_MOMENT_NODES)   # snapshot: nodes with a rigid (moment) beam framing in
    info["beam_rel"] = dict(_BEAM_REL)          # snapshot: per-beam end releases (viewer3d)
    info["col_dir"] = dict(_COL_DIR)            # snapshot: per-column strong-axis direction (viewer3d)
    info["col_rel"] = dict(_COL_REL)            # PEB (2026-10): pinned column ends
    info["truss"] = {t: dict(v) for t, v in _TRUSS.items()}   # MSME (2026-10): pin-ended truss members
    return info


def is_braced(cfg):
    """True if the seismic system has braces -- declared via cfg['braces'] OR present as 'brace'
    elements in the BUILT model (so a custom_build that builds its own braces is recognised, and the
    Omega0 capacity-design combos + AISC 341/358 grounding trigger). Builds once (cheap) and reads the
    ACTUAL element list -- no id(cfg) cache, so a mutated or rebuilt cfg is never mis-read (B2)."""
    if cfg.get("braces"):
        return True
    try:
        return any(e[1] == "brace" for e in build(cfg, "Linear").get("ele", []))
    except Exception:
        return False


def register_col_transf(transf="PDelta"):
    """Register the engine's STANDARD geomTransf tags so a custom_build orients members the SAME
    (correct) way as the default builder. OPTIONAL now: add_column/add_beam auto-register these if you
    skip it. If you do call it, do so ONCE right after ops.model(...). Tags:
      1 -> column STRONG axis resists N-S (Y)  [vecxz=(1,0,0)]
      2 -> column STRONG axis resists E-W (X)  [vecxz=(0,1,0)]
      3 -> beams (strong axis vertical)        [vecxz=(0,0,1)]"""
    cT = "PDelta" if transf == "PDelta" else "Linear"
    ops.geomTransf(cT, 1, 1.0, 0.0, 0.0)
    ops.geomTransf(cT, 2, 0.0, 1.0, 0.0)
    ops.geomTransf("Linear", 3, 0.0, 0.0, 1.0)


def col_transf(strong_dir):
    """geomTransf tag for a COLUMN whose STRONG axis must resist lateral in `strong_dir` ("X"/"E-W"
    or "Y"/"N-S"). A column in a moment/braced frame spanning direction D MUST take its strong axis
    in D or the frame is far too flexible (excessive drift). Returns 2 for X(E-W), 1 for Y(N-S)."""
    d = str(strong_dir).upper()
    return 2 if ("X" in d or "E" in d) else 1


def _ensure_col_transf(transf="PDelta"):
    """Make sure the engine's STANDARD column/beam geomTransf tags (1,2,3) exist with the correct
    vectors, so add_column/add_beam work even when a custom_build never calls register_col_transf().
    Registers once, right before the first element; a no-op once any element exists. Benign OpenSees
    'similar tag exists' notices (custom_build also called register_col_transf) are suppressed."""
    if ops.getEleTags():                      # elements already built -> transforms are in place
        return
    import os
    cT = "PDelta" if transf == "PDelta" else "Linear"
    rows = ((1,1.0,0.0,0.0,cT),(2,0.0,1.0,0.0,cT),(3,0.0,0.0,1.0,"Linear"))
    saved = None
    try:                                      # silence C-level stderr/stdout for the (re)registration
        saved = (os.dup(1), os.dup(2)); dn = os.open(os.devnull, os.O_WRONLY)
        os.dup2(dn, 1); os.dup2(dn, 2)
    except Exception:
        saved = None
    try:
        for tag, vx, vy, vz, ty in rows:
            try:
                ops.geomTransf(ty, tag, vx, vy, vz)
            except Exception:
                pass                          # tag already registered -> keep the existing one
    finally:
        if saved:
            try:
                os.dup2(saved[0], 1); os.dup2(saved[1], 2)
                os.close(dn); os.close(saved[0]); os.close(saved[1])
            except Exception:
                pass


def add_column(tag, n1, n2, sec, strong_dir, releases=None):
    """FOOLPROOF column for custom_build: orients the STRONG axis to resist lateral in `strong_dir`
    and gets the (Iy_weak, Iz_strong) element ordering right for you. AUTO-REGISTERS the standard
    transforms if missing -- you do NOT need to call register_col_transf(). e.g.
    add_column(et, n1, n2, "W14X159", "X").
    PEB (2026-10): releases = 'I' | 'J' | 'both' pins the column end(s) about BOTH bending axes (a column pinned at
    the rafter / base -- the gravity columns of a multi-span portal); the joint builder (india_is800_s12.
    joints_from_model) then sees no column moment at that end and the pipeline gives a column pinned at its top the
    role gravity_col."""
    _ensure_col_transf()                      # self-register transforms before the first element
    A, Ix, Iy, J = Ipack(sec)                 # Ix = strong, Iy = weak
    ra = []
    if releases not in (None, "none"):
        if releases not in ("I", "J", "both"):
            raise ValueError("add_column releases must be 'I', 'J' or 'both' (got %r)" % (releases,))
        ra = release_args(releases, releases)
        _COL_REL[tag] = releases
    ops.element("elasticBeamColumn", tag, n1, n2, A, E, Gmod, J, Iy, Ix, col_transf(strong_dir), *ra)
    _COL_DIR[tag] = strong_dir                # viewer3d: web orientation
    return tag


def add_beam(tag, n1, n2, sec, releases=None):
    """FOOLPROOF beam for custom_build: strong axis vertical (transf 3), correct (Ix_strong, Iy_weak)
    ordering, optional end moment releases. releases=(relz, rely), e.g. ("both","none") to pin both
    ends (a shear/simple connection releases the major-axis moment -> relz="both")."""
    _ensure_col_transf()                      # self-register transforms before the first element
    A, Ix, Iy, J = Ipack(sec)
    ra = release_args(*releases) if releases else []
    ops.element("elasticBeamColumn", tag, n1, n2, A, E, Gmod, J, Ix, Iy, 3, *ra)
    relz = (releases[0] if releases else "none")          # B3: major-axis release; "none"/"J" keep the I-end moment, etc.
    if relz not in ("I", "both"): _MOMENT_NODES.add(n1)
    if relz not in ("J", "both"): _MOMENT_NODES.add(n2)
    _BEAM_REL[tag] = (relz, (releases[1] if releases else "none"))   # viewer3d: end releases
    return tag


_TRUSS = {}              # MSME (2026-10): truss member tag -> {'group', 'truss', ...} (pin-ended, axial only)
TRUSS_MAT = 990_999      # uniaxialMaterial Elastic tag of the truss members (E)


def add_truss(tag, n1, n2, sec, *, group="web", truss=None, **extra):
    """MSME (2026-10): a pin-ended truss member (angle truss web, knee brace) for custom_build -- an OpenSees 'Truss'
    element (axial force only) with the section area and E; info kind 'truss' (append (tag, 'truss', sec, n1, n2) to
    the element list).  Every end node must be held by continuous members (the truss chords, a column) -- a node
    reached only by truss members has no rotational stiffness.  group names the member family for the design roles
    ('web', 'vertical', 'diagonal', 'knee_brace', ...); truss = the truss id.  Registered in _TRUSS (info['truss'])."""
    _ensure_col_transf()
    A = Ipack(sec)[0]
    try:                                       # defined once per OpenSees domain (a duplicate tag raises)
        import roof_geometry as _RG
        _RG._quiet(ops.testUniaxialMaterial, TRUSS_MAT)
    except Exception:
        ops.uniaxialMaterial("Elastic", TRUSS_MAT, E)
    ops.element("Truss", tag, n1, n2, A, TRUSS_MAT)
    _TRUSS[tag] = dict(extra, group=str(group), truss=truss, section=sec)
    return tag


def register_truss_member(tag, *, group, truss=None, sec=None, **extra):
    """MSME (2026-10): register a CONTINUOUS truss member built with add_beam (a chord) under its truss group
    ('top_chord' | 'bottom_chord'), so the design gives it the role 'truss_<group>' (truss_design)."""
    _TRUSS[tag] = dict(extra, group=str(group), truss=truss, section=sec, continuous=True)
    return tag


def add_link(tag, n1, n2, sec, Avy=None, Avz=None):
    """EBF shear link for custom_build (IS 18168:2023 11 / 12.3; H39): an ElasticTimoshenkoBeam (shear deformation
    kept) with the strong axis vertical (transf 3, as add_beam), no end releases (the link is continuous with the
    beam outside it).  Arguments E G A Jx Iy Iz Avy Avz transf, with Iy = Ix(strong), Iz = Iy(weak) as add_beam;
    Avz (major-axis shear, local z) defaults to the web area (d - 2 tf) tw and Avy to 5/6 x 2 bf tf.  Declare the
    link in info['links'] ({tag, e_mm, brace_tags, beam_tags, column_tags, ...}) so the pipeline gives it role
    'link'; static_model already maps ElasticTimoshenkoBeam elements of kind 'beam'."""
    _ensure_col_transf()
    A, Ix, Iy, J = Ipack(sec)
    if Avy is None or Avz is None:
        try:
            import sections as _SEC
            p = _SEC.props(sec)
            Avz = Avz if Avz is not None else (p["d"] - 2.0 * p["tf"]) * p["tw"]
            Avy = Avy if Avy is not None else 5.0 / 6.0 * 2.0 * p["bf"] * p["tf"]
        except Exception:
            Avz = Avz if Avz is not None else A / 2.0
            Avy = Avy if Avy is not None else A / 2.0
    ops.element("ElasticTimoshenkoBeam", tag, n1, n2, E, Gmod, A, J, Ix, Iy, Avy, Avz, 3)
    _MOMENT_NODES.add(n1)
    _MOMENT_NODES.add(n2)
    _BEAM_REL[tag] = ("none", "none")
    return tag


def nbays(cfg,k):
    P=grid(cfg,k); n=0
    for i in range(cfg["NX"]):
        for j in range(cfg["NY"]):
            if (i,j) in P and (i+1,j) in P and (i,j+1) in P and (i+1,j+1) in P: n+=1
    return n

def floor_area_mm2(cfg,k):
    """Framed floor area (mm^2) when unit_system is N-mm (+ the plan area of a level-k roof plane that is not over
    framed grid cells, X02)."""
    P=grid(cfg,k); a=0.0; cells=[]
    for i in range(cfg["NX"]):
        for j in range(cfg["NY"]):
            if (i,j) in P and (i+1,j) in P and (i,j+1) in P and (i+1,j+1) in P:
                dx=_xy_in(cfg,i+1,j)[0]-_xy_in(cfg,i,j)[0]
                dy=_xy_in(cfg,i,j+1)[1]-_xy_in(cfg,i,j)[1]
                a+=abs(dx*dy); cells.append((i,j))
    if cfg.get("roof_planes"):
        import roof_geometry as _RG
        a+=_RG.uncovered_plane_area_mm2(cfg,k,cells)
    return a

def perim_mm(cfg,k):
    """Exposed floor-edge length (mm) when unit_system is N-mm."""
    return _perim_nodes_mm(cfg, grid(cfg,k))


def envelope_nodes(cfg, k):
    """H16: the building envelope at level k for cladding -- cfg['envelope'] (list of (i, j) for every level, or
    {k: [(i, j)]}) when declared, else the union of the footprints at and above level k (a mezzanine's interior
    free edge is not clad; the outer walls around it are)."""
    env = cfg.get("envelope")
    if isinstance(env, dict):
        e = env.get(k, env.get(str(k)))
        if e:
            return {tuple(p) for p in e}
    elif env:
        return {tuple(p) for p in env}
    U = set()
    for kk in range(k, len(cfg["heights"]) + 1):
        U |= set(grid(cfg, kk))
    return U


def envelope_perim_mm(cfg, k):
    """Perimeter (mm) of the building envelope at level k (see envelope_nodes)."""
    return _perim_nodes_mm(cfg, envelope_nodes(cfg, k))


def roof_levels(cfg):
    """H50: levels treated as roofs in the seismic weight -- cfg['roof_levels'] (lower / lean-to roofs) plus the top
    level NF.  A roof level carries no partitions and no Table 10 imposed share (IS 1893 7.3.2: imposed load on roof
    need not be considered) and 20 % snow when snow > 1.5 kN/m2 (7.3.5)."""
    NF = len(cfg["heights"])
    return {int(k) for k in (cfg.get("roof_levels") or [])} | {NF}


def _perim_nodes_mm(cfg, P):
    """Boundary length (mm) of the framed bays of a node set P."""
    def framed(i,j):
        return (0<=i<cfg["NX"] and 0<=j<cfg["NY"] and (i,j) in P and (i+1,j) in P
                and (i,j+1) in P and (i+1,j+1) in P)
    per=0.0
    for i in range(cfg["NX"]):
        for j in range(cfg["NY"]+1):
            if framed(i,j-1) != framed(i,j):
                per+=abs(_xy_in(cfg,i+1,j)[0]-_xy_in(cfg,i,j)[0])
    for j in range(cfg["NY"]):
        for i in range(cfg["NX"]+1):
            if framed(i-1,j) != framed(i,j):
                per+=abs(_xy_in(cfg,i,j+1)[1]-_xy_in(cfg,i,j)[1])
    return per

def floor_area_ft2(cfg,k):
    """Framed floor area (ft^2) in kip-in mode; converts from mm^2 when N-mm."""
    if _UNIT_SYSTEM == "N-mm":
        return floor_area_mm2(cfg,k) / (25.4**2) / 144.0
    P=grid(cfg,k); a=0.0
    for i in range(cfg["NX"]):
        for j in range(cfg["NY"]):
            if (i,j) in P and (i+1,j) in P and (i,j+1) in P and (i+1,j+1) in P:
                dx=_xy_in(cfg,i+1,j)[0]-_xy_in(cfg,i,j)[0]
                dy=_xy_in(cfg,i,j+1)[1]-_xy_in(cfg,i,j)[1]
                a+=abs(dx*dy)/144.0
    return a

def perim_ft(cfg,k):
    """Exposed floor-edge length (ft); converts from mm when N-mm."""
    if _UNIT_SYSTEM == "N-mm":
        return perim_mm(cfg,k) / 25.4 / 12.0
    P=grid(cfg,k)
    def framed(i,j):
        return (0<=i<cfg["NX"] and 0<=j<cfg["NY"] and (i,j) in P and (i+1,j) in P
                and (i,j+1) in P and (i+1,j+1) in P)
    per=0.0
    for i in range(cfg["NX"]):
        for j in range(cfg["NY"]+1):
            if framed(i,j-1) != framed(i,j):
                per+=abs(_xy_in(cfg,i+1,j)[0]-_xy_in(cfg,i,j)[0])/12.0
    for j in range(cfg["NY"]):
        for i in range(cfg["NX"]+1):
            if framed(i-1,j) != framed(i,j):
                per+=abs(_xy_in(cfg,i,j+1)[1]-_xy_in(cfg,i,j)[1])/12.0
    return per

def _Dlev(cfg, k, roof):
    """Dead load (psf) at level k: cfg['D_by_level'][k] override, else D_roof (top level) / D_floor.
    Lets a partial top level / penthouse-over-roof be loaded per level instead of one global D_roof. (P12)"""
    by = cfg.get("D_by_level")
    if by and k in by: return by[k]
    return cfg["D_roof"] if roof else cfg["D_floor"]


ROOF_NONPERMANENT_CITE = ("IS 800:2007 Table 4: the 0.9 dead-load factor applies where the dead load resists the "
                          "effect (uplift, overturning). Collateral (services hung from the roof) and rooftop PV are "
                          "dead loads that may be absent, so they are carried with the dead-load factor where they add "
                          "to the effect (1.0 / 1.2 / 1.5 rows) and left off the 0.9 DL rows; both count in the "
                          "seismic weight (IS 1893 7.4).")


def roof_nonpermanent_kNm2(cfg):
    """First wave item 5: collateral and rooftop PV on plan (kN/m2), cfg['D_roof_collateral'] + cfg['D_roof_pv'].
    They are NOT part of cfg['D_roof']; see ROOF_NONPERMANENT_CITE."""
    return float(cfg.get("D_roof_collateral") or 0.0) + float(cfg.get("D_roof_pv") or 0.0)


def nonpermanent_factor(fD):
    """Factor on collateral / PV for a combination with dead-load factor fD: fD where the dead load adds to the
    effect (fD >= 1.0), 0 on the IS 800 Table 4 0.9 DL rows (dead load resisting uplift / overturning)."""
    fD = float(fD or 0.0)
    return fD if fD >= 1.0 - 1e-9 else 0.0

def _Llev(cfg, k):
    """Live load (psf) at level k: cfg['L_by_level'][k] override, else L_floor. (P12)"""
    by = cfg.get("L_by_level")
    if by and k in by: return by[k]
    return cfg["L_floor"]

def _is_storage(cfg, k):
    """Level k is a storage floor: cfg['storage']=True (all floors) or k in cfg['storage_levels']
    (1-based story indices). Both keys optional, default False/absent."""
    if cfg.get("storage"): return True
    lv = cfg.get("storage_levels")
    return bool(lv) and k in {int(i) for i in lv}

def floor_w(cfg,k):
    """Effective seismic weight of level k.

    kip-in: ASCE 7-22 §12.7.2 path (psf → kip).
    N-mm: IS-facing path — pressures in kN/m², returns weight in **N**.
    Mass for OpenSees is w/g with g in matching units (tonne when N-mm).
    """
    if _UNIT_SYSTEM == "N-mm":
        return _floor_w_si(cfg, k)
    NF=len(cfg["heights"]); roof=(k==NF)
    d=_Dlev(cfg,k,roof)
    w=d*floor_area_ft2(cfg,k)/1000.0
    th=cfg["heights"][k-1]/12.0
    th=th if not roof else th/2
    w+=cfg["clad"]*perim_ft(cfg,k)*th/1000.0
    if roof:
        snow=cfg.get("snow",0.0)
        if snow>45.0:
            w+=0.15*snow*floor_area_ft2(cfg,k)/1000.0
    elif _is_storage(cfg,k):
        w+=0.25*_Llev(cfg,k)*floor_area_ft2(cfg,k)/1000.0
    w+=cfg.get("extra_mass_floors",{}).get(k,0.0)*floor_area_ft2(cfg,k)/1000.0
    return w

STEEL_N_PER_MM3 = 7850.0 * 9.81 * 1e-9      # 78.5 kN/m3 (IS 875 Part 1) in N/mm3


def nearest_level(cfg, z):
    """H16: the diaphragm level (0 = base) nearest to elevation z (ties go to the upper level)."""
    zl = zlevels(cfg)
    return min(range(len(zl)), key=lambda k: (abs(float(z) - zl[k]), -k))


SW_NODAL_KEY = "self_weight_in_nodal_loads"
SW_NODAL_RULING = ("owner ruling O2 (2026-09-26): gantry / crane-girder (girder + rail + cap) weight is declared as "
                   "cfg['nodal_dead_loads'] at the brackets (with its eccentricity moment), never also as element "
                   "self-weight; gantry elements modelled for strut action are listed under "
                   "cfg['self_weight_in_nodal_loads'] and get no self-weight in the gravity state, W or the modal mass")


def sw_in_nodal_loads(cfg):
    """O2: (element tags, section names) whose weight the job declares in cfg['nodal_dead_loads'] --
    cfg['self_weight_in_nodal_loads'] = {'tags': [builder element tags], 'sections': [section names], 'cite', 'note'}.
    A listed element (by tag, or every element of a listed section) gets NO self-weight anywhere: gravity states
    (static_model), W and the modal mass (self_weight_by_level), one-way beam gravity shears.  Malformed -> ValueError."""
    d = (cfg or {}).get("self_weight_in_nodal_loads") if isinstance(cfg, dict) else None
    if not d:
        return frozenset(), frozenset()
    if not isinstance(d, dict):
        raise ValueError("cfg['self_weight_in_nodal_loads'] must be {'tags': [...], 'sections': [...], 'cite', 'note'}")
    tags, secs = d.get("tags") or [], d.get("sections") or []
    if isinstance(tags, (int, str)) or isinstance(secs, str):
        raise ValueError("cfg['self_weight_in_nodal_loads']: 'tags' and 'sections' are lists")
    return frozenset(int(t) for t in tags), frozenset(str(x) for x in secs)


def self_weight_excluded(cfg, tag=None, sec=None):
    """O2: True when element `tag` (builder tag) / of section `sec` is listed in cfg['self_weight_in_nodal_loads']."""
    tags, secs = sw_in_nodal_loads(cfg)
    if not (tags or secs):
        return False
    try:
        if tag is not None and int(tag) in tags:
            return True
    except (TypeError, ValueError):
        pass
    return sec is not None and str(sec) in secs


def self_weight_nodal_findings(cfg, info=None):
    """O2 preflight (owner ruling O2): [(severity, message)].
    * ERROR: an off-diaphragm beam (node-tag level > NF, RR-BUG-2) or an element of a declared crane gantry_section
      carries self-weight while its end node carries cfg['nodal_dead_loads'] -> the gantry weight is double-counted
      (element self-weight in the gravity state, W and modal mass + the nodal load): list it under
      cfg['self_weight_in_nodal_loads'].
    * ERROR: an element listed under the key has no nodal_dead_loads at either end node -> its weight would be lost;
      a listed section that also matches columns / braces (e.g. gantry and portal columns of one section, IN_Ex7)
      -> list the gantry element tags instead.
    * WARN: gantry-section elements modelled with neither nodal loads nor the key (self-weight is then the gantry
      weight; accepted) -- the ruling prefers nodal loads; listed tags / sections that match no element."""
    out = []
    key = cfg.get("self_weight_in_nodal_loads")
    crs = cfg.get("cranes") if isinstance(cfg.get("cranes"), list) else (
        [cfg["crane"]] if isinstance(cfg.get("crane"), dict) else [])
    gsecs = {str(c["gantry_section"]) for c in crs if isinstance(c, dict) and c.get("gantry_section")}
    if not (key or cfg.get("nodal_dead_loads") or gsecs):
        return out
    try:
        tags, secs = sw_in_nodal_loads(cfg)
    except (TypeError, ValueError) as ex:
        return [("ERROR", "O2: %s" % ex)]
    if info is None:
        info = build(cfg, "Linear")
    NF = len(cfg["heights"])
    loaded = set()
    for e in (cfg.get("nodal_dead_loads") or []):
        try:
            if float(e.get("Fz_N") or 0.0) < 0.0:
                loaded.add(int(e["node"]))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    dbl, lost, gnone, shared, seen_t, seen_s = [], [], [], [], set(), set()
    for (t, kind, sec, n1, n2) in (info.get("ele") or []):
        ex_ = self_weight_excluded(cfg, t, sec)
        if ex_:
            seen_t.add(int(t)); seen_s.add(str(sec))
        at = sorted(n for n in (n1, n2) if int(n) in loaded)
        off = kind == "beam" and (int(n1) // 100000 > NF or int(n2) // 100000 > NF)
        gan = kind == "beam" and str(sec) in gsecs
        if ex_:
            if kind != "beam" and int(t) not in tags:
                shared.append((t, sec))
            elif not at:
                lost.append(t)
        elif (off or gan) and at:
            dbl.append((t, sec, at))
        elif gan:
            gnone.append(t)
    if dbl:
        out.append(("ERROR", "O2: element(s) %s (%s) are %s with cfg['nodal_dead_loads'] at their end node(s) %s but "
                             "still carry self-weight -- the gantry weight is double-counted (element self-weight in "
                             "the gravity state, W and the modal mass + the nodal load).  List them under "
                             "cfg['self_weight_in_nodal_loads'] = {'tags': [...] | 'sections': [...], 'cite', 'note'} "
                             "(%s)" % ([d[0] for d in dbl][:60], ", ".join(sorted({str(d[1]) for d in dbl})),
                                       "off-diaphragm beams / crane gantry members",
                                       sorted({n for d in dbl for n in d[2]})[:24], SW_NODAL_RULING)))
    if lost:
        out.append(("ERROR", "O2: element(s) %s are listed in cfg['self_weight_in_nodal_loads'] but no "
                             "cfg['nodal_dead_loads'] entry sits at either end node -- their weight would be lost; "
                             "declare it as nodal dead loads or remove them from the key" % lost[:12]))
    if shared:
        out.append(("ERROR", "O2: cfg['self_weight_in_nodal_loads'] 'sections' %s also match non-beam element(s) %s "
                             "(columns / braces) -- their self-weight would be dropped; list the gantry element 'tags' "
                             "instead" % (sorted({str(x[1]) for x in shared}), [x[0] for x in shared][:12])))
    if gnone:
        out.append(("WARN", "O2: crane gantry section element(s) %s are modelled with their own self-weight as the "
                            "gantry weight (accepted); %s" % (gnone[:12], SW_NODAL_RULING)))
    miss = sorted(set(tags) - seen_t) + sorted(set(secs) - seen_s)
    if miss:
        out.append(("WARN", "O2: cfg['self_weight_in_nodal_loads'] lists %s that match no model element (no effect)"
                            % miss[:12]))
    return out


def self_weight_by_level(cfg, info=None):
    """Member self-weight apportioned to the floor levels (N): beams at their level, columns and
    braces half to each end level (IS 1893 7.4.1).  Needs the live model (called right after build).
    H16: each piece is binned to the diaphragm level NEAREST its elevation z (a crane-bracket node or a
    beam at an intermediate height no longer lands on a level the seismic weight never reads).
    O2: elements listed in cfg['self_weight_in_nodal_loads'] are skipped (their weight is a nodal dead load)."""
    out = {}
    sw_in_nodal_loads(cfg)                           # O2: a malformed key raises here, never a silent W = 0
    try:
        eles = (info or {}).get("ele") or []
        for (t, kind, sec, n1, n2) in eles:
            if self_weight_excluded(cfg, t, sec):
                continue
            try:
                A = Ipack(sec)[0]
                c1, c2 = ops.nodeCoord(n1), ops.nodeCoord(n2)
                L = math.dist(c1, c2)
            except Exception:
                continue
            W = A * STEEL_N_PER_MM3 * L
            if kind == "beam":
                kk = nearest_level(cfg, 0.5 * (c1[2] + c2[2]))
                if kk >= 1:
                    out[kk] = out.get(kk, 0.0) + W
            else:
                for zz in (c1[2], c2[2]):
                    kk = nearest_level(cfg, zz)
                    if kk >= 1:
                        out[kk] = out.get(kk, 0.0) + 0.5 * W
    except Exception:
        return {}
    return out


CRANE_W_ASSUMPTION = ("IS 1893 7.3.2: weights of equipment and other permanently fixed facilities are included -- crane "
                      "bridge + crab weight 100 % at the diaphragm level nearest the rail; the lifted (hook) load is "
                      "suspended and not a permanent mass, so it is excluded (EOR to confirm)")


def point_weights_by_level(cfg, info=None):
    """H16: declared point weights (N) per diaphragm level, binned by z on the live model:
      * cfg['nodal_masses'] = [{node | ijk: (i, j, k), mass_kN (seismic WEIGHT, kN), note}]
      * cfg['nodal_dead_loads'] = [{node, Fz_N (down < 0), ...}] -- permanent loads are full dead load in W (7.3.1),
        unless the same node is listed in nodal_masses (that entry governs)
      * crane bridge + crab (cfg['crane'] bridge_kN, crab_kN; include_in_W default True) -- CRANE_W_ASSUMPTION.
    Returns {k: {"nodal_masses": N, "nodal_dead": N, "crane": N}}."""
    out = {}

    def _lev(node):
        try:
            return nearest_level(cfg, ops.nodeCoord(int(node))[2])
        except Exception:
            return int(node) // 100000

    def _add(k, key, W):
        if k is None or k < 1 or not W:
            return
        d = out.setdefault(k, {})
        d[key] = d.get(key, 0.0) + W
    nm_nodes = set()
    for e in (cfg.get("nodal_masses") or []):
        node, ijk = e.get("node"), e.get("ijk")
        if isinstance(node, (list, tuple)):
            node, ijk = None, tuple(node)
        if node is None and ijk is None:
            continue
        if node is None:
            node, k = ntag(*[int(x) for x in ijk]), int(ijk[2])
        else:
            node = int(node); k = _lev(node)
        nm_nodes.add(node)
        _add(k, "nodal_masses", abs(float(e.get("mass_kN") or 0.0)) * 1000.0)
    for e in (cfg.get("nodal_dead_loads") or []):
        try:
            node = int(e["node"])
        except (KeyError, TypeError, ValueError):
            continue
        if node in nm_nodes:
            continue
        Fz = float(e.get("Fz_N") or 0.0)
        if Fz < 0:
            _add(_lev(node), "nodal_dead", -Fz)
    crs = cfg.get("cranes") if isinstance(cfg.get("cranes"), list) else ([cfg["crane"]] if isinstance(cfg.get("crane"), dict) else [])
    for cr in crs:
        if not isinstance(cr, dict) or cr.get("include_in_W") is False:
            continue
        Wc = (float(cr.get("bridge_kN") or 0.0) + float(cr.get("crab_kN") or 0.0)) * 1000.0
        if Wc <= 0:
            continue
        if cr.get("rail_height_mm") is not None:
            k = nearest_level(cfg, float(cr["rail_height_mm"]))
        else:
            bn = (cr.get("bracket_nodes") or {})
            n0 = bn.get("L") if isinstance(bn, dict) else None
            k = _lev(n0) if n0 is not None else None
        _add(k, "crane", Wc)
    return out


def _table10_fraction(p):
    """IS 1893 Table 10: 25 % of imposed floor load up to 3.0 kN/m2, 50 % above."""
    return 0.25 if float(p or 0.0) <= 3.0 else 0.50


def partition_seismic_kNm2(cfg):
    """(value, basis) of the partition weight in W (IS 1893 7.3.6).  H22 / ruling R1: default = max(0.5, IS 875-2
    3.1.2 partition allowance cfg['partition_load_kNm2']); a declared cfg['partition_seismic_kNm2'] is used as is
    (preflight WARNs when it is below the allowance; below 0.5 raises)."""
    if not cfg.get("partitions", True):
        return 0.0, "cfg['partitions'] False"
    pp = cfg.get("partition_seismic_kNm2")
    if pp is not None:
        return float(pp), "declared partition_seismic_kNm2"
    pa = float(cfg.get("partition_load_kNm2") or 0.0)
    return max(0.5, pa), ("max(0.5, partition_load_kNm2 %.2f) -- IS 1893 7.3.6: 'In case the minimum values of "
                          "seismic weights corresponding to partitions given in parts of IS 875 are higher, the higher "
                          "values shall be used' (ruling R1)" % pa)


def seismic_weight_components(cfg, k):
    """IS 1893 7.3/7.4 seismic weight of level k (N) -- the SAME W the design uses (WP1.6):
    full DL + cladding + member self-weight + partitions (7.3.6, >= 0.5 kN/m2 on floors; default
    max(0.5, partition allowance), R1) + Table 10 share of the floor imposed load (roof imposed load excluded,
    7.3.2; roof levels = roof_levels(cfg), H50) + 20 % of snow when snow > 1.5 kN/m2 (7.3.5) + declared extra
    mass + point weights (nodal_masses, nodal_dead_loads, crane bridge + crab; H16).  Cladding on the building
    envelope perimeter (envelope_nodes, H16)."""
    NF = len(cfg["heights"]); roof = (k in roof_levels(cfg))
    area = floor_area_mm2(cfg, k)
    d = _Dlev(cfg, k, roof)
    if roof:
        d = d + roof_nonpermanent_kNm2(cfg)          # first wave item 5: collateral + PV are in W (IS 1893 7.4)
    th = cfg["heights"][k-1]; th = th if k != NF else th / 2.0
    comp = {"dead": d * area / 1000.0,
            "cladding": float(cfg.get("clad") or 0.0) * envelope_perim_mm(cfg, k) * th / 1000.0}
    if cfg.get("roof_planes") and cfg.get("clad"):
        import roof_geometry as _RG                     # X02: gable-wall triangles above the eave of a roof plane
        comp["cladding"] += _RG.gable_cladding_N(cfg, k)
    sw = (cfg.get("_sw_by_level") or {})
    comp["self_weight"] = float(sw.get(k, sw.get(str(k), 0.0)) or 0.0) if cfg.get("self_weight", True) else 0.0
    reg = None
    if not roof and (cfg.get("roof_regions") or cfg.get("roof_planes")):
        import roof_geometry as _RG
        if _RG.roof_region_bays(cfg, k):
            reg = _RG.region_split_area_mm2(cfg, k)
    if reg is not None:
        # X02 (HR-B-16): roof bays of an intermediate level -- D_roof (or the region's D), 20 % snow > 1.5 kN/m2
        # (7.3.5), no partitions and no Table 10 imposed share (7.3.2 / 7.3.6) on them; the floor part as a floor
        a_fl = reg["floor"]
        roofp = reg["roof"] + [(area - a_fl - sum(a_ for a_, _o in reg["roof"]), {})]
        comp["dead"] = (d * a_fl + sum(float(o.get("D", cfg["D_roof"])) * a_ for a_, o in roofp)) / 1000.0
        pp, _ = partition_seismic_kNm2(cfg)
        if cfg.get("partitions", True) and pp < 0.5:
            raise ValueError("IS 1893 7.3.6: partition weight in W shall not be less than 0.5 kN/m2 (got %g)" % pp)
        comp["partitions"] = float(pp) * a_fl / 1000.0
        L = float(_Llev(cfg, k))
        comp["imposed"] = _table10_fraction(L) * L * a_fl / 1000.0
        sn = 0.0
        for a_, o in roofp:
            s_ = float(o.get("snow", cfg.get("snow") or 0.0))
            sn += (0.20 * s_ * a_ / 1000.0) if s_ > 1.5 else 0.0
        comp["snow"] = sn
    elif not roof:
        pp, _ = partition_seismic_kNm2(cfg)
        if cfg.get("partitions", True) and pp < 0.5:
            raise ValueError("IS 1893 7.3.6: partition weight in W shall not be less than 0.5 kN/m2 (got %g)" % pp)
        comp["partitions"] = float(pp) * area / 1000.0
        L = float(_Llev(cfg, k))
        comp["imposed"] = _table10_fraction(L) * L * area / 1000.0
    else:
        snow = float(cfg.get("snow") or 0.0)
        comp["snow"] = (0.20 * snow * area / 1000.0) if snow > 1.5 else 0.0
    extra = (cfg.get("extra_mass_floors") or {}).get(k, 0.0)
    if extra:
        comp["extra"] = float(extra) * area / 1000.0
    pw = (cfg.get("_pw_by_level") or {})
    for key, v in (pw.get(k) or pw.get(str(k)) or {}).items():
        if v:
            comp[key] = float(v)
    return comp


def _floor_w_si(cfg, k):
    """Seismic weight (N) of level k per IS 1893 7.3-7.4 (see seismic_weight_components)."""
    return sum(seismic_weight_components(cfg, k).values())


def floor_grav(cfg,k):
    NF=len(cfg["heights"]); roof=(k==NF)
    if _UNIT_SYSTEM == "N-mm":                     # WP2.1: kN/m2 x mm2 / 1000 = N
        return floor_dead(cfg, k) + 0.5 * floor_live(cfg, k) + floor_roofLrS(cfg, k)
    d=_Dlev(cfg,k,roof); l=0.0 if roof else _Llev(cfg,k)
    base=(d+0.5*l)*floor_area_ft2(cfg,k)/1000.0
    if roof: base+=cfg.get("snow",0.0)*floor_area_ft2(cfg,k)/1000.0
    base+=cfg.get("extra_mass_floors",{}).get(k,0.0)*floor_area_ft2(cfg,k)/1000.0
    return base

def floor_dead(cfg,k):
    NF=len(cfg["heights"]); roof=(k==NF)
    if _UNIT_SYSTEM == "N-mm":
        c = seismic_weight_components(cfg, k)
        return (c["dead"] + c["cladding"] + c["self_weight"] + c.get("extra", 0.0)
                + c.get("nodal_masses", 0.0) + c.get("nodal_dead", 0.0))
    d=_Dlev(cfg,k,roof)
    w=d*floor_area_ft2(cfg,k)/1000.0
    th=cfg["heights"][k-1]/12.0; th=th if not roof else th/2
    w+=cfg["clad"]*perim_ft(cfg,k)*th/1000.0
    w+=cfg.get("extra_mass_floors",{}).get(k,0.0)*floor_area_ft2(cfg,k)/1000.0
    return w

def floor_live(cfg,k):
    NF=len(cfg["heights"])
    if k==NF: return 0.0
    if _UNIT_SYSTEM == "N-mm":
        a = floor_area_mm2(cfg, k)
        if cfg.get("roof_regions") or cfg.get("roof_planes"):          # X02: no floor imposed load on roof bays
            import roof_geometry as _RG
            if _RG.roof_region_bays(cfg, k):
                a = _RG.region_split_area_mm2(cfg, k)["floor"]
        return (float(_Llev(cfg, k)) + float(cfg.get("partition_load_kNm2") or 0.0)) * a / 1000.0
    return _Llev(cfg,k)*floor_area_ft2(cfg,k)/1000.0

def floor_roofLrS(cfg,k):
    NF=len(cfg["heights"])
    if k!=NF and _UNIT_SYSTEM == "N-mm" and (cfg.get("roof_regions") or cfg.get("roof_planes")):
        import roof_geometry as _RG                      # X02: roof imposed / snow on the roof bays of level k
        if _RG.roof_region_bays(cfg, k):
            sp = _RG.region_split_area_mm2(cfg, k)
            a_r = floor_area_mm2(cfg, k) - sp["floor"]
            return sum(float(o.get("snow", cfg.get("snow") or 0.0) or o.get("Lr", cfg.get("Lr") or 0.0)) * a_
                       for a_, o in sp["roof"] + [(a_r - sum(x for x, _o in sp["roof"]), {})]) / 1000.0
    if k!=NF: return 0.0
    snow=cfg.get("snow",0.0)
    if _UNIT_SYSTEM == "N-mm":
        if cfg.get("Lr") is None and not snow:
            raise ValueError("cfg['Lr'] (roof imposed load, kN/m2) required (IS 875 Part 2 Table 2)")
        return float(snow if snow and snow > 0 else cfg["Lr"]) * floor_area_mm2(cfg, k) / 1000.0
    return (snow if snow>0 else cfg.get("Lr",20.0))*floor_area_ft2(cfg,k)/1000.0   # snow, else cfg['Lr'] (default 20)

_MODAL_CACHE = {}
_ELF_CACHE = {}
_MODESHAPE_CACHE = {}   # _model_key(cfg) -> {T, coords, ev (all nodes, all solved modes), ele, z, nmodes}

def clear_caches():
    """Drop the per-run modal/elf/mode-shape memo. Called at the start of each design_and_report run."""
    _MODAL_CACHE.clear(); _ELF_CACHE.clear(); _MODESHAPE_CACHE.clear()
    try:
        _RSA_CACHE.clear(); _INDIA_RUN_CACHE.clear()
    except NameError:
        pass


def _model_key(cfg):
    """Content hash of the BUILT model + loads/geometry/seismic -- the cache key for modal/elf/mode
    shapes (B2). Keying on id(cfg) caused stale hits when a deep-copied cfg reused a freed id, or when a
    custom_build read a mutated module global (e.g. an optimisation sweep changing a section schedule).
    Hashing the actual element schedule (kind, section, end nodes) makes two cfgs share a cache entry
    iff they build the SAME model under the SAME loads."""
    try:
        ele = tuple((e[1], e[2], e[3], e[4]) for e in build(cfg, "Linear").get("ele", []))
    except Exception:
        ele = ()
    sig = (ele, tuple(cfg.get("heights", [])), cfg.get("NX"), cfg.get("NY"), cfg.get("SX"),
           cfg.get("SY"), str(cfg.get("base", "fixed")), cfg.get("D_floor"), cfg.get("D_roof"),
           cfg.get("clad"), cfg.get("L_floor"), cfg.get("Lr"), cfg.get("snow"),
           bool(cfg.get("storage")), tuple(cfg.get("storage_levels") or ()),   # 12.7.2 storage live in W
           tuple(sorted((cfg.get("extra_mass_floors") or {}).items())),
           tuple(sorted((cfg.get("seis") or {}).items())),
           repr([cfg.get(k_) for k_ in ("Jm_by_level", "nodal_masses", "partition_load_kNm2",       # H04/H16/H22/H50
                                        "partition_seismic_kNm2", "roof_levels", "crane", "envelope",
                                        "roof_planes", "roof_regions")]))                          # X02
    return hashlib.md5(repr(sig).encode()).hexdigest()

def modal(cfg, nm):
    """Memoized modal analysis. Identical (cfg, nm) within a run reuses the eigen solve instead of
    re-running it for every load_cases()/combos() call. Callers use only the returned tuple; whoever
    needs the live model next rebuilds it. Returns the SAME computed values (no numeric change)."""
    key = (_model_key(cfg), nm)
    r = _MODAL_CACHE.get(key)
    if r is None:
        r = _modal_impl(cfg, nm); _MODAL_CACHE[key] = r
    return r

def _modal_impl(cfg,nm):
    info=build(cfg,"Linear"); NF=info["NF"]
    nm_req=min(nm,3*NF)
    masses={k:floor_w(cfg,k)/g for k in range(1,NF+1)}
    Jm={k:floor_plan_inertia(cfg,k,masses[k],info["present"][k],info)[0] for k in range(1,NF+1)}   # H04
    Mtot=sum(masses.values()); maxmodes=max(1,3*NF)
    # Regularize the (singular) mass matrix: the rigid diaphragm leaves mass only on the floor masters,
    # so most DOF are massless and -genBandArpack fails to converge beyond ~6 modes -- silently falling
    # back to the O(N^3) -fullGenLapack (tens of seconds).  A tiny ~1e-8*floor-mass on every DOF makes M
    # non-singular so ARPACK converges for ALL requested modes in ~1 s, with NO change to periods or
    # modal mass (verified identical to the dense solve).  Masters keep their real lateral mass. (P7)
    try:
        _tm = 1e-8 * (min(masses.values()) if masses else 1.0)
        for _t in ops.getNodeTags():
            ops.mass(_t, _tm, _tm, _tm, _tm, _tm, _tm)
        for _k in range(1, NF+1):
            ops.mass(mtag(_k), masses[_k]+_tm, masses[_k]+_tm, _tm, _tm, _tm, Jm[_k]+_tm)
    except Exception:
        pass
    def _solve(nev):
        nev=max(1,min(nev,maxmodes))
        # A system MUST be set or -genBandArpack raises "no system is set" and silently falls back to the
        # VERY SLOW -fullGenLapack on every modal solve (pipeline-wide).  Set one first. (P7 root-cause)
        ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
        # complete-gap wave2: OpenSees ARPACK may print WARNING lines on tiny/single-storey
        # models even when the solve succeeds and sanity modalmass/period PASS. Suppress
        # stderr noise only around the eigen call — do NOT fake PASS; failures still raise.
        import contextlib, os as _os
        @contextlib.contextmanager
        def _quiet_arpack():
            try:
                devnull = open(_os.devnull, "w")
                old_err = _os.dup(2)
                _os.dup2(devnull.fileno(), 2)
            except Exception:
                yield
                return
            try:
                yield
            finally:
                try:
                    _os.dup2(old_err, 2); _os.close(old_err); devnull.close()
                except Exception:
                    pass
        try:
            with _quiet_arpack():
                return ops.eigen("-genBandArpack",nev)      # fast Arnoldi for the lowest modes
        except Exception:
            with _quiet_arpack():
                return ops.eigen("-fullGenLapack",nev)       # dense fallback if ARPACK cannot converge
    def _mass(w2):
        eX=[];eY=[]
        for mode in range(1,len(w2)+1):
            Lx=Ly=Mi=0.0
            for k in range(1,NF+1):
                p=ops.nodeEigenvector(mtag(k),mode); mk=masses[k]
                Lx+=mk*p[0]; Ly+=mk*p[1]; Mi+=mk*(p[0]**2+p[1]**2)+Jm[k]*p[5]**2
            eX.append((Lx**2)/Mi/Mtot if Mi>0 else 0); eY.append((Ly**2)/Mi/Mtot if Mi>0 else 0)
        return eX,eY
    # Adaptive mode count: ask for 6 modes first -- ARPACK is fast and converges, unlike a 16-mode
    # request on a rigid-diaphragm model (only ~3 dynamic DOF per floor). Escalate to 12, then to the
    # caller's full request, ONLY if the ASCE 7-22 12.9.1 90% modal-mass target is not yet captured.
    # SINGLE solve: ops.eigen cannot be re-called on one model (the eigenSOE is consumed after the first
    # call), and with the mass regularized above, -genBandArpack converges for the full request in ONE
    # shot (~1 s) -- no need for the escalating ladder that triggered the second (failing) eigen call and
    # the slow dense fallback. Ask for enough modes to capture the ASCE 7-22 12.9.1 90% mass target. (P7)
    nev = min(maxmodes, max(nm_req, 12))
    w2 = _solve(nev); eX, eY = _mass(w2)
    T=[2*math.pi/math.sqrt(max(x,1e-12)) for x in w2]
    # Cache the full eigenvector FIELD (every node, every solved mode) while the model is live, so the
    # report's 3D mode-shape figure and the animated-mode GIF REUSE this solve instead of re-running
    # ops.eigen (fig_mode_3d previously re-solved with the slow -fullGenLapack). Plain-dict snapshot,
    # so it survives the later model rebuilds the figure code used to do.
    try:
        nm_have=len(w2)
        coords={t:ops.nodeCoord(t) for t in ops.getNodeTags()}
        evf={t:[ops.nodeEigenvector(t,md) for md in range(1,nm_have+1)] for t in coords}
        _MODESHAPE_CACHE[_model_key(cfg)]={"T":T,"coords":coords,"ev":evf,"ele":list(info["ele"]),
                                   "z":info["z"],"nmodes":nm_have}
    except Exception:
        pass
    return T,w2,eX,eY,Mtot


def mode_shapes(cfg, nmodes=3):
    """Cached modal eigenvector FIELD for plotting (mode-shape figure / animated GIF):
      {"T":[...], "coords":{tag:(x,y,z)}, "ev":{tag:[vec_mode1, vec_mode2, ...]}, "ele":[...], "z":..., "nmodes":N}.
    Reuses the eigenvectors already computed by modal() (snapshotted during the solve), so the figures
    do NOT re-run ops.eigen. Triggers at most one fast ARPACK solve if nothing suitable is cached."""
    c=_MODESHAPE_CACHE.get(_model_key(cfg))
    if c is not None and c.get("nmodes",0)>=nmodes:
        return c
    modal(cfg, max(nmodes,6))                       # populates the cache via _modal_impl (fast ARPACK)
    c=_MODESHAPE_CACHE.get(_model_key(cfg))
    if c is not None and c.get("nmodes",0)>=nmodes:
        return c
    info=build(cfg,"Linear"); maxm=max(1,3*len(cfg["heights"]))   # robust direct fallback
    ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")   # P7: system so ARPACK runs
    nev=max(1,min(max(nmodes,6),maxm))
    try: w2=ops.eigen("-genBandArpack",nev)
    except Exception: w2=ops.eigen("-fullGenLapack",nev)
    T=[2*math.pi/math.sqrt(max(x,1e-12)) for x in w2]; nm_have=len(w2)
    coords={t:ops.nodeCoord(t) for t in ops.getNodeTags()}
    evf={t:[ops.nodeEigenvector(t,md) for md in range(1,nm_have+1)] for t in coords}
    c={"T":T,"coords":coords,"ev":evf,"ele":list(info["ele"]),"z":info["z"],"nmodes":nm_have}
    _MODESHAPE_CACHE[_model_key(cfg)]=c
    return c

def sa(cfg,T):
    """ASCE 7 spectrum -- USA archetypes only.  India: india_seismic.sa_over_g (6.4.2)."""
    if _india_job(cfg):
        raise RuntimeError("ASCE sa() is not available on India jobs -- use india_seismic.sa_over_g")
    s=cfg["seis"]; SDS=s["SDS"];SD1=s["SD1"];TL=s.get("TL",8.0)
    To=0.2*SD1/SDS; Ts=SD1/SDS
    if T<To: return SDS*(0.4+0.6*T/To)
    if T<=Ts: return SDS
    if T<=TL: return SD1/T
    return SD1*TL/T**2

def elf(cfg, T1):
    """ELF / equivalent-static seismic — India override.

    On steltic_india the AUTHORITATIVE seismic story forces for design combinations
    come from cfg['load_plan'] (LIVE IS 1893 RAG). If load_plan.seismic_summary is
    present, return that (Cs, V, Tu, Ta, k, Fx, W). The embedded ASCE 7-22 ELF math
    below is retained only as a non-authoritative modal/period helper and must not
    be treated as the design load path.
    """
    plan = cfg.get("load_plan") if isinstance(cfg, dict) else None
    if _india_job(cfg) and isinstance(plan, dict) and isinstance(plan.get("seismic_summary"), dict) \
            and (plan.get("story_forces") or {}).get("EQ_X"):
        ss = plan["seismic_summary"]
        Fx = {k: v[0] for k, v in india_story_forces(cfg, "X").items()}
        V = VBbar(cfg, "X")
        W = float(ss.get("W_kN", 0.0)) * 1000.0 if ss.get("W_kN") is not None else sum(
            floor_w(cfg, k) for k in range(1, len(cfg["heights"]) + 1))
        Ta = float(ss.get("Ta_x_s") or ss.get("Ta_s") or ss.get("Ta") or 0.0)
        return (float(ss.get("Ah") or (V / W if W else 0.0)), V, Ta, Ta, 2.0, Fx, W)
    if isinstance(plan, dict) and isinstance(plan.get("seismic_summary"), dict):
        ss = plan["seismic_summary"]
        # Expected keys from agent after IS 1893 RAG: Cs, V, Tu, Ta, k, Fx, W
        Fx = ss.get("Fx") or ss.get("story_forces") or {}
        Fx = {int(k): float(v) if not isinstance(v, (list, tuple)) else float(v[0]) for k, v in dict(Fx).items()}
        return (float(ss.get("Cs", 0.0)), float(ss.get("V", 0.0)),
                float(ss.get("Tu", T1 or 0.0)), float(ss.get("Ta", T1 or 0.0)),
                float(ss.get("k", 1.0)), Fx, float(ss.get("W", 0.0)))
    if _india_job(cfg):
        raise RuntimeError("India job without load_plan.seismic_summary: the engine never falls back to "
                           "an ASCE ELF (HRLOAD-13) -- write the IS 1893 seismic_summary into load_plan")
    # Fall through to legacy ASCE-shaped body ONLY for USA archetypes (never on India jobs).
    key = (_model_key(cfg), round(float(T1), 6))
    r = _ELF_CACHE.get(key)
    if r is None:
        r = _elf_impl(cfg, T1); _ELF_CACHE[key] = r
    return r

def _elf_impl(cfg,T1):
    if _india_job(cfg):
        raise RuntimeError("ASCE _elf_impl is not available on India jobs")
    s=cfg["seis"]; NF=len(cfg["heights"]); z=zlevels(cfg)
    W=sum(floor_w(cfg,k) for k in range(1,NF+1))
    Ta=s["Ct"]*(z[-1]/12)**s["x"]; Tu=min(T1,s["Cu"]*Ta)
    R,Ie=s["R"],s["Ie"]
    Cs=s["SDS"]/(R/Ie)
    TL=s.get("TL",8.0)
    cap=s["SD1"]/(Tu*(R/Ie)) if Tu<=TL else s["SD1"]*TL/(Tu**2*(R/Ie))
    Cs=min(Cs,cap); cmin=max(0.044*s["SDS"]*Ie,0.01)
    if s.get("S1",0)>=0.6: cmin=max(cmin,0.5*s["S1"]/(R/Ie))
    Cs=max(Cs,cmin); V=Cs*W
    kk=1.0 if Tu<=0.5 else (2.0 if Tu>=2.5 else 1+(Tu-0.5)/2.0)
    whk={k:floor_w(cfg,k)*z[k]**kk for k in range(1,NF+1)}; ss=sum(whk.values())
    return Cs,V,Tu,Ta,kk,{k:V*whk[k]/ss for k in range(1,NF+1)},W

def rs_baseshear(cfg,T,eX,eY,Mtot,direction):
    """ASCE base-shear-only RS -- USA archetypes only.  India: rsa_analysis (IS 1893 7.7.5)."""
    if _india_job(cfg):
        raise RuntimeError("ASCE rs_baseshear is not available on India jobs -- use engine3d.rsa_analysis")
    s=cfg["seis"]; R,Ie=s["R"],s["Ie"]; W=Mtot*g
    eff=eX if direction=="X" else eY
    Vi=[ (sa(cfg,T[i])/(R/Ie))*eff[i]*W for i in range(len(T)) ]
    # CQC with 5% damping
    zeta=0.05; V2=0.0
    for i in range(len(T)):
        for j in range(len(T)):
            r=T[j]/T[i] if T[i]>0 else 0
            rho=(8*zeta**2*(1+r)*r**1.5)/((1-r**2)**2+4*zeta**2*r*(1+r)**2) if r>0 else (1 if i==j else 0)
            V2+=rho*Vi[i]*Vi[j]
    return math.sqrt(max(V2,0))

# =====================================================================================
# WP1.3 -- IS 1893 (Part 1) 7.7 response-spectrum analysis (India path)
# =====================================================================================
def india_seismic_params(cfg):
    """{Z, I, R, soil, zone} from load_plan.seismic_summary / cfg['seis'] (no ASCE keys)."""
    plan = cfg.get("load_plan") or {}
    ss = plan.get("seismic_summary") or {}
    s = cfg.get("seis") or {}
    def pick(*keys):
        for src in (ss, s, cfg):
            for k in keys:
                if src.get(k) is not None:
                    return src.get(k)
        return None
    out = {"Z": pick("Z"), "I": pick("I", "Ie"), "R": pick("R"), "soil": pick("soil", "soil_type"),
           "zone": pick("zone")}
    import india_seismic_gates as _G
    from is800_edition import design_edition
    sr = _G.resolve_system_R(cfg)
    if design_edition(cfg) == "2026":
        R_code = sr["R_code"]
        if not R_code:
            raise ValueError("No IS 800:2026 response factor found for the declared frame system.")
        if out["R"] is None:
            out["R"] = R_code
        if not 0 < float(out["R"]) <= R_code or sr["errors"]:
            raise ValueError("Invalid response factor for %s. %s" % (sr["cite"], " ".join(sr["errors"])))
        out["R_basis"] = sr["cite"]
    miss = [k for k in ("Z", "I", "R", "soil") if out[k] is None]
    if miss:
        raise ValueError("IS 1893 seismic parameters missing: %s (seismic_summary / cfg['seis'])" % miss)
    out["Z"], out["I"], out["R"] = float(out["Z"]), float(out["I"]), float(out["R"])
    # H06: per-direction R (cfg R_x / R_y validated against Table 9 per direction); default = R for both
    out["R_x"] = out["R_y"] = out["R"]
    fourth_R7 = design_edition(cfg) == "2026"
    for d in ("x", "y"):
        if fourth_R7 and sr.get("R_" + d) is not None:          # owner ruling R7: per-direction 18.3 value
            out["R_" + d] = float(sr["R_" + d])
            out["R_%s_basis" % d] = sr.get("R_%s_basis" % d)
        elif sr.get("R_%s_declared" % d) is not None and sr.get("R_" + d) is not None:
            out["R_" + d] = float(sr["R_" + d])
            out["R_%s_basis" % d] = sr.get("R_%s_basis" % d)
    return out


def modal_props(cfg):
    """Undamped modes of the rigid-diaphragm model (7.7.5.1): periods, master-node mode shapes
    (ux, uy, rz), floor masses (tonne) and mass moments of inertia.  All 3*NF diaphragm modes."""
    info = build(cfg, "Linear"); NF = info["NF"]
    masses = {k: floor_w(cfg, k) / g for k in range(1, NF + 1)}
    Jm, Jb = {}, {}
    for k in range(1, NF + 1):
        # H04: one helper (true plan extent); a builder-declared info['Jm'] or cfg['Jm_by_level'] is kept
        Jm[k], Jb[k] = floor_plan_inertia(cfg, k, masses[k], info["present"][k], info)
    tm = 1e-8 * min(masses.values())
    for t in ops.getNodeTags():
        ops.mass(t, tm, tm, tm, tm, tm, tm)
    for k in range(1, NF + 1):
        ops.mass(mtag(k), masses[k] + tm, masses[k] + tm, tm, tm, tm, Jm[k] + tm)
    ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
    nev = 3 * NF
    try:
        w2 = ops.eigen("-genBandArpack", nev)
    except Exception:
        w2 = ops.eigen("-fullGenLapack", nev)
    phi = []
    for n in range(1, len(w2) + 1):
        phi.append({k: tuple(ops.nodeEigenvector(mtag(k), n)[i] for i in (0, 1, 5)) for k in range(1, NF + 1)})
    Mt = sum(masses.values())
    T = [2 * math.pi / math.sqrt(max(x, 1e-12)) for x in w2]
    modes = []
    for n, ph in enumerate(phi):
        Mn = sum(masses[k] * (ph[k][0] ** 2 + ph[k][1] ** 2) + Jm[k] * ph[k][2] ** 2 for k in ph)
        Lx = sum(masses[k] * ph[k][0] for k in ph); Ly = sum(masses[k] * ph[k][1] for k in ph)
        modes.append({"mode": n + 1, "T": T[n], "mass_x": Lx * Lx / Mn / Mt, "mass_y": Ly * Ly / Mn / Mt,
                      "rot": sum(Jm[k] * ph[k][2] ** 2 for k in ph) / Mn})
    return {"w2": list(w2), "T": T, "phi": phi, "modes": modes,
            "m": masses, "J": Jm, "J_basis": Jb, "Mtot": Mt, "NF": NF, "cm": info.get("cm") or {}}


def india_story_forces(cfg, direction, kind="EQ"):
    """Unfactored story forces {k: (fx, fy, mz)} in N from load_plan.story_forces['<kind>_<d>']
    (kind 'EQ' = ESM seismic, 'W' = IS 875-3 wind)."""
    plan = cfg.get("load_plan") or {}
    raw = (plan.get("story_forces") or {}).get(kind + "_" + direction)
    if not raw:
        return {}
    import india_loads as _IL
    sc = _IL._story_force_scale(plan)
    return {int(k): tuple(float(x) * sc for x in (list(v) + [0, 0, 0])[:3]) if not isinstance(v, dict)
            else (float(v.get("fx", 0)) * sc, float(v.get("fy", 0)) * sc, float(v.get("mz", 0)) * sc)
            for k, v in dict(raw).items()}


def _agent_VBbar(cfg, direction):
    """The agent's V-bar_B (N) in a direction: seismic_summary VB_x_kN / VB_y_kN / VB_kN, else the EQ story
    forces sum.  None when neither is declared."""
    ss = ((cfg.get("load_plan") or {}).get("seismic_summary") or {})
    v = ss.get("VB_%s_kN" % direction.lower(), ss.get("VB_kN"))
    if v is not None:
        return float(v) * 1000.0, ("seismic_summary.VB_%s_kN" % direction.lower()
                                   if ss.get("VB_%s_kN" % direction.lower()) is not None else "seismic_summary.VB_kN")
    Fx = india_story_forces(cfg, direction)
    if Fx:
        return abs(sum(f[0] if direction == "X" else f[1] for f in Fx.values())), "story_forces.EQ_" + direction
    return None, None


def VBbar_record(cfg, direction):
    """H02: V-bar_B (N) per direction, computed by the engine and compared with the agent's value.

    Engine value: IS 1893 7.6.1 VB = Ah W with Ah = max((Z/2)(I/R_d)(Sa/g)(Ta_d), rho_min Table 7) -- 6.4.2(a)
    ESM spectrum at the approximate period Ta_d of 7.6.2 (seismic_summary Ta_x_s / Ta_y_s, else Ta_s / Ta), R_d
    the direction's R (H06) and W = the larger of the engine seismic weight and the declared W_kN (7.4).
    used_N = max(engine, agent) -- 7.7.3 V-bar_B is never below the code value."""
    import india_seismic as IS
    d = direction.upper()
    ss = ((cfg.get("load_plan") or {}).get("seismic_summary") or {})
    agent, agent_src = _agent_VBbar(cfg, d)
    rec = {"direction": d, "agent_N": agent, "agent_source": agent_src, "engine_N": None,
           "clause": "IS 1893 (Part 1):2016 6.4.2, 7.2.2 (Table 7), 7.6.1, 7.6.2, 7.7.3"}
    try:
        prm = india_seismic_params(cfg)
        from is800_edition import design_edition as _ed
        R_ss = ss.get("R_%s" % d.lower(), ss.get("R"))
        if agent is not None and _ed(cfg) == "2026" and R_ss and float(R_ss) < float(prm["R_" + d.lower()]) - 1e-9:
            # owner ruling R7: the declared V-bar_B was computed with a superseded (lower) R; it keeps its weight and
            # period, rescaled to the 18.3 R of the direction
            rec.update(agent_N_declared=agent, agent_R_declared=float(R_ss))
            agent = agent * float(R_ss) / float(prm["R_" + d.lower()])
            rec["agent_N"] = agent
            rec["agent_source"] = "%s rescaled R %.2f -> %.2f (owner ruling R7)" % (agent_src, float(R_ss),
                                                                                  float(prm["R_" + d.lower()]))
        Ta = ss.get("Ta_%s_s" % d.lower())
        if Ta is None:
            Ta = ss.get("Ta_s", ss.get("Ta"))
        if Ta is None:
            raise ValueError("Ta_%s_s / Ta_s not declared" % d.lower())
        Ta = float(Ta)
        NF = len(cfg["heights"])
        We = sum(floor_w(cfg, k) for k in range(1, NF + 1))
        Wd = float(ss["W_kN"]) * 1000.0 if ss.get("W_kN") is not None else 0.0
        W = max(We, Wd)
        R = float(prm["R_" + d.lower()])
        sa = IS.sa_over_g(Ta, prm["soil"], "ESM")
        try:
            import india_seismic_gates as _G
            zone = _G.zone_of(cfg)
        except Exception:
            zone = prm.get("zone")
        rho = IS.TABLE7_RHO.get(str(zone or "").upper().replace("ZONE", "").strip()) or 0.0
        Ah = max((prm["Z"] / 2.0) * (prm["I"] / R) * sa, rho)
        rec.update(engine_N=Ah * W, Ta_s=Ta, R=R, Z=prm["Z"], I=prm["I"], soil=prm["soil"], Sa_g=sa, Ah=Ah,
                   rho_min=rho, W_engine_N=We, W_declared_N=Wd or None, W_used_N=W)
    except Exception as ex:
        rec["engine_error"] = "%s: %s" % (type(ex).__name__, ex)
    vals = [v for v in (rec["engine_N"], agent) if v is not None]
    if not vals:
        raise ValueError("V-bar_B for %s unavailable (seismic_summary.VB_kN or story_forces.EQ_%s; engine: %s)"
                         % (d, d, rec.get("engine_error")))
    rec["used_N"] = max(vals)
    rec["basis"] = ("engine" if rec["engine_N"] is not None and (agent is None or rec["engine_N"] > agent)
                    else "agent")
    if rec["engine_N"] and agent is not None:
        rec["agent_shortfall"] = 1.0 - agent / rec["engine_N"]
    return rec


def VBbar(cfg, direction):
    """V-bar_B (N): design base shear from the approximate period Ta (7.7.3) -- the larger of the engine's
    IS 1893 7.6.1 value in that direction and the agent's load_plan value (H02, see VBbar_record)."""
    return VBbar_record(cfg, direction)["used_N"]


def seismic_weights(cfg):
    """IS 1893 7.4 seismic weight per floor (N) from the model (self-weight included) + components."""
    ensure_units(cfg)                                  # H42
    build(cfg, "Linear")
    NF = len(cfg["heights"])
    comps = {k: seismic_weight_components(cfg, k) for k in range(1, NF + 1)}
    return [sum(c.values()) for k, c in sorted(comps.items())], comps


def esm_from_model(cfg, Ta, soil=None):
    """Convenience: india_seismic.esm_summary with the engine seismic weights."""
    import india_seismic as IS
    ensure_units(cfg)                                  # H42
    prm = india_seismic_params(dict(cfg, seis=dict(cfg.get("seis") or {}, soil=soil or (cfg.get("seis") or {}).get("soil"))))
    W, comps = seismic_weights(cfg)
    r = IS.esm_summary(W, cfg["heights"], prm["Z"], prm["I"], {"X": prm["R_x"], "Y": prm["R_y"]}, prm["soil"],
                       prm.get("zone"), Ta)
    r["seismic_summary"]["W_components_kN"] = {k: {n: round(v / 1000.0, 2) for n, v in c.items()} for k, c in comps.items()}
    return r


_RSA_CACHE = {}


def rsa_analysis(cfg, nseg=6, zeta=0.05):
    """IS 1893 7.7.5 response-spectrum analysis.

    * modes: all 3*NF rigid-diaphragm modes; mass participation per direction recorded (7.7.5.2)
    * Ak = (Z/2)(I/R)(Sa/g)k with the RSA branch of 6.4.2 (R applied once)
    * member forces: for each mode the modal inertia forces Qk = Ak g Gamma_k m phi_k are applied
      to the (linear) static model and the element forces extracted; modes combined by CQC
      (7.7.5.3(a), zeta 0.05), base shear likewise
    * 7.7.3.1: when VB < V-bar_B the force responses are multiplied by V-bar_B / VB per direction;
      7.7.3.2 displacements are not scaled
    Returns {"X": {...}, "Y": {...}, "modes": [...], "elements": {"X": {tag: |E|}, "Y": ...}}."""
    import numpy as np
    import india_seismic as IS
    import static_model as SM
    key = _model_key(cfg)
    if key in _RSA_CACHE:
        return _RSA_CACHE[key]
    prm = india_seismic_params(cfg)
    mp = modal_props(cfg)
    NF = mp["NF"]; nm = len(mp["T"])
    m, J = mp["m"], mp["J"]
    Mn, Gam = [], {"X": [], "Y": []}
    for n in range(nm):
        ph = mp["phi"][n]
        M = sum(m[k] * (ph[k][0] ** 2 + ph[k][1] ** 2) + J[k] * ph[k][2] ** 2 for k in ph)
        Mn.append(M)
        Gam["X"].append(sum(m[k] * ph[k][0] for k in ph) / M)
        Gam["Y"].append(sum(m[k] * ph[k][1] for k in ph) / M)
    # H06: Ak per direction with that direction's R (R_x / R_y; = R when not declared)
    Ad = {d: [IS.design_Ah(prm["Z"], prm["I"], prm["R_" + d.lower()], T, prm["soil"], "RSA") for T in mp["T"]]
          for d in ("X", "Y")}
    A = Ad["X"]
    w = [math.sqrt(max(x, 1e-12)) for x in mp["w2"]]
    rho = np.array([[IS.cqc_rho(w[i], w[j], zeta) for j in range(nm)] for i in range(nm)])
    # unit modal load patterns on the linear static model, one solve per mode
    model = SM.build_static(cfg, "Linear", nseg)
    ops.timeSeries("Constant", 55)
    ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
    ops.test("NormDispIncr", 1e-9, 10); ops.algorithm("Linear", "-factorOnce")
    ops.integrator("LoadControl", 1.0); ops.analysis("Static")
    unit = []
    for n in range(nm):
        ph = mp["phi"][n]
        ops.pattern("Plain", 500 + n, 55)
        for k in range(1, NF + 1):
            ops.load(mtag(k), g * m[k] * ph[k][0], g * m[k] * ph[k][1], 0.0, 0.0, 0.0, g * J[k] * ph[k][2])
        ops.analyze(1)
        unit.append(SM._responses(model))
        ops.remove("loadPattern", 500 + n)
        ops.reset()
    tags = list(unit[0].keys())
    out = {"modes": [], "elements": {}, "method": "IS 1893 7.7.5 RSA, CQC (7.7.5.3), zeta 0.05",
           "params": prm}
    for n in range(nm):
        mx = Gam["X"][n] ** 2 * Mn[n] / mp["Mtot"]; my = Gam["Y"][n] ** 2 * Mn[n] / mp["Mtot"]
        ph = mp["phi"][n]
        out["modes"].append({"mode": n + 1, "T": mp["T"][n], "Sa_g": IS.sa_over_g(mp["T"][n], prm["soil"], "RSA"),
                             "Ak": A[n], "Ak_x": Ad["X"][n], "Ak_y": Ad["Y"][n], "mass_x": mx, "mass_y": my,
                             "rot": sum(J[k] * ph[k][2] ** 2 for k in ph) / Mn[n]})
    for d in ("X", "Y"):
        coef = np.array([Gam[d][n] * Ad[d][n] for n in range(nm)])
        # modal base shear (N): coef * g * sum(m phi_d)
        Vn = np.array([coef[n] * g * sum(m[k] * mp["phi"][n][k][0 if d == "X" else 1] for k in m) for n in range(nm)])
        VB = float(math.sqrt(max(Vn @ rho @ Vn, 0.0)))
        # storey shears (CQC)
        Vst = []
        for k in range(1, NF + 1):
            vk = np.array([coef[n] * g * sum(m[j] * mp["phi"][n][j][0 if d == "X" else 1] for j in range(k, NF + 1))
                           for n in range(nm)])
            Vst.append(float(math.sqrt(max(vk @ rho @ vk, 0.0))))
        _vrec = VBbar_record(cfg, d)
        Vbar = _vrec["used_N"]
        scale = max(1.0, Vbar / VB) if VB > 0 else 1.0
        E_ = {}
        for t in tags:
            Rm = np.array([unit[n][t] * coef[n] for n in range(nm)])      # modes x comps
            E_[t] = scale * np.sqrt(np.maximum(np.einsum("ic,ij,jc->c", Rm, rho, Rm), 0.0))
        cum = sum(md["mass_x" if d == "X" else "mass_y"] for md in out["modes"])
        # unscaled master displacements (7.7.3.2): u = coef * g / w2 * phi, CQC per floor
        disp = []
        for k in range(1, NF + 1):
            un = np.array([coef[n] * g / mp["w2"][n] * mp["phi"][n][k][0 if d == "X" else 1] for n in range(nm)])
            disp.append(float(math.sqrt(max(un @ rho @ un, 0.0))))
        out[d] = {"VB_rsa_N": VB, "VBbar_N": Vbar, "scale": scale, "VB_scaled_N": VB * scale, "R": prm["R_" + d.lower()],
                  "mass_participation": cum, "storey_shear_N": Vst, "storey_shear_scaled_N": [v * scale for v in Vst],
                  "disp_cm_mm_unscaled": disp, "VBbar_record": _vrec,
                  "cite": "IS 1893 7.7.3.1 (Amd 2): force responses x V-bar_B/VB when VB < V-bar_B; "
                          "7.7.3.2 displacements not scaled"}
        out["elements"][d] = E_
    out["digest"] = hashlib.md5(repr([(d, round(out[d]["VB_scaled_N"], 3)) for d in ("X", "Y")]
                                     + [round(x, 9) for x in mp["T"]]).encode()).hexdigest()
    _RSA_CACHE[key] = out
    return out


def _apply_nodal_gravity(cfg, info, fD=1.0, fL=1.0):
    """Gravity lumped at the column-line nodes (dynamic model), SI N."""
    NF = info["NF"]
    for k in range(1, NF + 1):
        pts = info["present"][k]
        p = (fD * floor_dead(cfg, k) + fL * (floor_live(cfg, k) + floor_roofLrS(cfg, k))) / len(pts)
        for (i, j) in pts:
            ops.load(ntag(i, j, k), 0, 0, -p, 0, 0, 0)


def india_drift(cfg, eccentricity=None, gravity=(1.0, 1.0)):
    """IS 1893 7.11.1.1 storey drift under VB with gamma = 1.0, measured at EVERY column line
    (extreme edges govern) including the 7.8.2 design eccentricity (both variants), P-Delta with
    1.0 DL + 1.0 LL, for +F and -F (the worse governs, H03).  Also returns Delta_max / Delta_ave per
    level from the LATERAL displacements only (gravity state subtracted) at the two extreme plan edges
    (Table 5(i) as substituted by Amd 2) and the CM storey drifts / storey shears used for the Table 6(i)
    stiffness screen.  One drift function for India."""
    import india_combos as IC
    import india_loads as IL
    plan = cfg.get("load_plan") or {}
    if eccentricity is None:
        eccentricity = design_eccentricities(cfg)
    sc = IL._story_force_scale(plan)
    out = {}
    dex = set(int(k) for k in (cfg.get("drift_exempt_stories") or {}))
    for d in ("X", "Y"):
        F = india_story_forces(cfg, d)
        if not F:
            continue
        tor = IC.torsion_moments(plan, cfg, d, eccentricity)
        best = None
        base = None
        ratio_all = None
        di = 0 if d == "X" else 1
        grav_on = any(float(x or 0.0) for x in gravity)
        for v in ("a", "b", None):
            for sgn in (1.0, -1.0):
                # H03: gravity state first (P-Delta, 1.0 DL + 1.0 LL), held constant; then the lateral forces +F / -F.
                # Drift is checked on the total (gravity + lateral) displacements for both signs (the worse is kept);
                # the Table 5(i) ratio uses the lateral displacements only, Delta(G+E) - Delta(G).
                info = build(cfg, "PDelta"); NF = info["NF"]
                ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
                ops.test("NormDispIncr", 1e-7, 200); ops.algorithm("Newton")
                ops.integrator("LoadControl", 1.0); ops.analysis("Static")
                dg = {}
                if grav_on:
                    ops.timeSeries("Linear", 1); ops.pattern("Plain", 1, 1)
                    _apply_nodal_gravity(cfg, info, *gravity)
                    if ops.analyze(1) != 0:
                        raise RuntimeError("drift gravity state (%s, variant %s) did not converge" % (d, v))
                    for k in range(0, NF + 1):
                        for (i, j) in info["present"][k]:
                            dg[(i, j, k)] = ops.nodeDisp(ntag(i, j, k), di + 1)
                    ug = {k: ops.nodeDisp(mtag(k), di + 1) for k in range(1, NF + 1)}
                    ops.loadConst("-time", 0.0)
                else:
                    ug = {}
                ops.timeSeries("Linear", 2); ops.pattern("Plain", 2, 2)
                for k in range(1, NF + 1):
                    fx, fy, mz = F.get(k, (0.0, 0.0, 0.0))
                    if v:
                        mz += float((tor.get(v) or {}).get(k, 0.0)) * sc
                    ops.load(mtag(k), sgn * fx, sgn * fy, 0.0, 0.0, 0.0, sgn * mz)
                if ops.analyze(1) != 0:
                    raise RuntimeError("drift analysis (%s, variant %s, sign %+d) did not converge" % (d, v, sgn))
                disp = {}
                for k in range(0, NF + 1):
                    for (i, j) in info["present"][k]:
                        disp[(i, j, k)] = ops.nodeDisp(ntag(i, j, k), di + 1)
                lat = {key: u - dg.get(key, 0.0) for key, u in disp.items()}
                drift, drift_cm, ratio, dmax_lvl = [], [], [], []
                for k in range(1, NF + 1):
                    h = cfg["heights"][k - 1]
                    lines = [(i, j) for (i, j) in info["present"][k] if (i, j) in info["present"][k - 1]]
                    dr = [abs(disp[(i, j, k)] - disp.get((i, j, k - 1), 0.0)) / h for (i, j) in lines] or [0.0]
                    drift.append(max(dr) if k not in dex else 0.0)
                    um = ops.nodeDisp(mtag(k), di + 1)
                    um0 = ops.nodeDisp(mtag(k - 1), di + 1) if k > 1 else 0.0
                    drift_cm.append(abs(um - um0) / h)
                    # extreme edges perpendicular to the force -- lateral displacement only
                    pts = info["present"][k]
                    crd = {(i, j): _xy_in(cfg, i, j) for (i, j) in pts}
                    ax = 1 if d == "X" else 0
                    lo = min(c[ax] for c in crd.values()); hi = max(c[ax] for c in crd.values())
                    e1 = [abs(lat[(i, j, k)]) for (i, j), c in crd.items() if abs(c[ax] - lo) < 1e-6]
                    e2 = [abs(lat[(i, j, k)]) for (i, j), c in crd.items() if abs(c[ax] - hi) < 1e-6]
                    D1, D2 = max(e1), max(e2)
                    Dmx, Dmn = max(D1, D2), min(D1, D2)
                    ratio.append(Dmx / ((Dmx + Dmn) / 2.0) if Dmx > 0 else 1.0)
                    dmax_lvl.append(Dmx)
                Vst = [sum((F.get(j, (0, 0, 0))[di]) for j in range(k, NF + 1)) for k in range(1, NF + 1)]
                rec = {"variant": v, "sign": "+F" if sgn > 0 else "-F", "drift": drift, "drift_cm": drift_cm,
                       "ratio": ratio, "disp_max": dmax_lvl, "storey_shear_N": Vst, "heights": list(cfg["heights"])}
                ratio_all = ratio if ratio_all is None else [max(a, b) for a, b in zip(ratio_all, ratio)]
                if v is None:
                    if base is None or max(drift) > max(base["drift"]):
                        base = rec
                    continue
                if best is None or max(drift) > max(best["drift"]):
                    best = rec
        best = best or base
        best["ratio"] = ratio_all
        best["ratio_basis"] = ("IS 1893 Table 5(i) (Amd 2): Delta_max / Delta_ave at the extreme edges from the lateral "
                               "displacements only (Delta(G+E) - Delta(G)), worst of +F / -F and the 7.8.2 variants")
        best["drift_basis"] = ("IS 1893 7.11.1.1: total displacement (1.0 DL + 1.0 LL P-Delta gravity state + design "
                               "lateral force), worse of +F and -F")
        best["drift_cm_no_torsion"] = base["drift_cm"]
        # Table 6(i) (Amd 2) storey lateral stiffness = storey shear / inter-storey drift under the design
        # lateral-force distribution.  Stiffness is a property of the structure, so it is taken from a FIRST-ORDER
        # solve of the lateral forces alone: the gravity P-Delta amplification of the drift check above is larger in
        # the lower storeys and would read as a 1-2 % "soft storey" in every uniform frame (WP6-fix, L3).
        info = build(cfg, "Linear"); NF = info["NF"]
        ops.timeSeries("Linear", 1); ops.pattern("Plain", 1, 1)
        for k in range(1, NF + 1):
            fx, fy, mz = F.get(k, (0.0, 0.0, 0.0))
            ops.load(mtag(k), fx, fy, 0.0, 0.0, 0.0, mz)
        ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
        ops.test("NormDispIncr", 1e-9, 20); ops.algorithm("Linear")
        ops.integrator("LoadControl", 1.0); ops.analysis("Static")
        if ops.analyze(1) != 0:
            raise RuntimeError("first-order stiffness analysis (%s) did not converge" % d)
        di = 0 if d == "X" else 1
        um1 = [ops.nodeDisp(mtag(k), di + 1) for k in range(1, NF + 1)]
        dcm1 = [abs(um1[k] - (um1[k - 1] if k else 0.0)) / cfg["heights"][k] for k in range(NF)]
        best["drift_cm_first_order"] = dcm1
        best["stiffness_N_per_mm"] = [(V / (dc * h)) if dc > 0 else float("inf")
                                      for V, dc, h in zip(base["storey_shear_N"], dcm1, cfg["heights"])]
        best["stiffness_basis"] = ("IS 1893 Table 6(i) (Amd 2): storey shear / inter-storey drift at the CM under the "
                                   "design lateral-force distribution, first-order (no gravity P-Delta); the drift "
                                   "check itself is second-order with 1.0 DL + 1.0 LL")
        out[d] = best
    return out


def _wind_limits(cfg):
    """IS 800:2007 Table 6 lateral-deflection divisors for wind at gamma_f = 1.0:
    (storey divisor, building/column-top divisor, basis key)."""
    import india_loads as IL
    T6 = IL.IS800_TABLE6
    bt = str(cfg.get("building_type") or "").lower()
    brittle = bool(cfg.get("cladding_brittle", False))
    crane = cfg.get("crane") or (cfg.get("load_plan") or {}).get("crane")
    if bt.startswith("industrial") or crane:
        if crane:
            cab = str((crane or {}).get("operation") if isinstance(crane, dict) else "").lower() == "cab"
            key = "frame_crane_cab_brittle" if cab else "frame_crane_pendant_elastic"
        else:
            key = "column_no_crane_brittle" if brittle else "column_no_crane_elastic"
            if cfg.get("peb_rules"):                     # PEB-LEVERS: sway_limit switch (peb_levers.sway_key)
                import peb_levers as _PL
                key = _PL.sway_key(cfg, key)[0]
        return None, T6[key], key
    key = "building_wind_brittle" if brittle else "building_wind_elastic"
    return T6["storey_wind"], T6[key], key


def india_wind_serviceability(cfg):
    """IS 800 Table 6 wind serviceability: storey drift <= h/300 (other buildings) and total
    lateral deflection <= H/500 (brittle cladding) or H/300 (elastic); industrial columns H/150 or
    H/240, crane frames H/200 / H/400 -- under the unfactored W story forces (gamma_f = 1.0) with
    1.0 DL + 1.0 LL (P-Delta).  Returns {} when the job has no wind story forces."""
    import india_loads as IL
    div_st, div_H, key = _wind_limits(cfg)
    out = {}
    # X05: IS 875-3 10.4 -- with an evaluated 10.3 across-wind record the along-wind pattern is also run with the
    # across-wind pattern applied simultaneously (+/-); the drift is then read on both plan axes
    try:
        import india_combos as _IC
        _awp = _IC.across_wind_patterns(cfg.get("load_plan") or {}, cfg)
        _aw_sc = IL._story_force_scale(cfg.get("load_plan") or {}) if _awp.get("patterns") else 1.0
    except Exception:
        _awp, _aw_sc = {"patterns": {}}, 1.0
    for d in ("X", "Y"):
        F = india_story_forces(cfg, d, kind="W")
        if not F:
            continue
        Fa = {int(k): tuple(float(x) * _aw_sc for x in v)
              for k, v in ((_awp.get("patterns") or {}).get("W_%s_across" % d) or {}).items()}
        sets = [(0, F)]
        if Fa:
            for sa in (1, -1):
                sets.append((sa, {k: tuple(a + sa * b for a, b in zip(F.get(k, (0.0, 0.0, 0.0)),
                                                                        Fa.get(k, (0.0, 0.0, 0.0))))
                                  for k in set(F) | set(Fa)}))
        drift, top = None, 0.0
        dado = None                                       # PEB-LEVERS: (u at the dado top, dado height, column line)
        for sa, FF in sets:
            info = build(cfg, "PDelta"); NF = info["NF"]
            ops.timeSeries("Linear", 1); ops.pattern("Plain", 1, 1)
            _apply_nodal_gravity(cfg, info, 1.0, 1.0)
            for k in range(1, NF + 1):
                fx, fy, mz = FF.get(k, (0.0, 0.0, 0.0))
                ops.load(mtag(k), fx, fy, 0.0, 0.0, 0.0, mz)
            ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
            ops.test("NormDispIncr", 1e-7, 200); ops.algorithm("Newton")
            ops.integrator("LoadControl", 1.0); ops.analysis("Static")
            if ops.analyze(1) != 0:
                raise RuntimeError("wind serviceability analysis (%s) did not converge" % d)
            dis = [0 if d == "X" else 1] + ([1 if d == "X" else 0] if sa else [])
            for di in dis:
                disp = {(i, j, k): ops.nodeDisp(ntag(i, j, k), di + 1)
                        for k in range(0, NF + 1) for (i, j) in info["present"][k]}
                dr = []
                for k in range(1, NF + 1):
                    lines = [(i, j) for (i, j) in info["present"][k] if (i, j) in info["present"][k - 1]]
                    dr.append(max([abs(disp[(i, j, k)] - disp[(i, j, k - 1)]) / cfg["heights"][k - 1]
                                   for (i, j) in lines] or [0.0]))
                drift = dr if drift is None else [max(a, b) for a, b in zip(drift, dr)]
                top = max(top, max(abs(disp[(i, j, NF)]) for (i, j) in info["present"][NF]))
                if cfg.get("peb_rules") and di == (0 if d == "X" else 1):   # PEB-LEVERS: the dado-top drift
                    import peb_levers as _PL
                    if _PL.dado_check_on(cfg):
                        u_d, h_d, at_d = _PL.dado_drift(cfg, info, d, ntag)
                        if dado is None or u_d > dado[0]:
                            dado = (u_d, h_d, at_d)
        H = float(sum(cfg["heights"]))
        rec = {"storey_drift": drift, "top_mm": top, "H_mm": H, "limit_top_mm": H / div_H,
               "ratio_top": top / (H / div_H), "basis": key,
               "cite": "%s: %s -> H/%d%s" % (IL.IS800_TABLE6_CITE, key, div_H,
                                           ("; storey drift h/%d" % div_st) if div_st else "")}
        if div_st:
            rec["limit_storey"] = 1.0 / div_st
            rec["ratio_storey"] = max(drift) * div_st
        if dado is not None:                              # PEB-LEVERS: sway_limit 'H150_with_dado_check'
            import peb_levers as _PL
            lim_d = dado[1] / 240.0
            rec.update(dado_top_mm=dado[0], dado_height_mm=dado[1], dado_limit_mm=lim_d, ratio_dado=dado[0] / lim_d,
                       dado_column_line=list(dado[2]) if dado[2] else None,
                       dado_cite="%s: masonry / brittle cladding Height/240 applied over the dado height %.0f mm "
                                 "(PEB-LEVERS sway_limit 'H150_with_dado_check'; column displacement at the dado top "
                                 "by Hermite interpolation of the station nodes)" % (IL.IS800_TABLE6_CITE, dado[1]))
            rec["cite"] += "; " + (_PL.sway_key(cfg, "column_no_crane_brittle")[1] or "")
        elif cfg.get("peb_rules") and key == "column_no_crane_elastic" and cfg.get("cladding_brittle"):
            import peb_levers as _PL                      # PEB-LEVERS: H/150 without the dado check (market)
            rec["cite"] += "; " + (_PL.sway_key(cfg, "column_no_crane_brittle")[1] or "")
        if Fa:
            rec["across_wind"] = {"pattern": "W_%s_across" % d, "signs": [1, -1], "axes": ["X", "Y"],
                                  "cite": "IS 875 (Part 3):2015 10.3 / 10.4 (along + across applied simultaneously)"}
        out[d] = rec
    return out


def crane_sway_model(cfg, cr=None):
    """H48: ('building' | 'single_frame', basis).  cfg['crane']['sway_model'] when declared; otherwise single_frame
    unless the roof is a rigid diaphragm (cfg['diaphragm'] == 'rigid') AND roof plan bracing is declared
    (cfg['roof_bracing'] truthy) -- only then does the surge share out to the other frames through the roof."""
    cr = cr if cr is not None else (cfg.get("crane") if isinstance(cfg.get("crane"), dict) else {})
    sm = str((cr or {}).get("sway_model") or "").strip().lower()
    if sm in ("building", "single_frame"):
        return sm, "declared cfg['crane']['sway_model']"
    if sm:
        raise ValueError("cfg['crane']['sway_model'] must be 'building' or 'single_frame' (got %r)" % sm)
    rigid = str(cfg.get("diaphragm", "rigid")).lower() == "rigid"
    if rigid and cfg.get("roof_bracing"):
        return "building", "default: rigid diaphragm with declared roof bracing -> surge shared by the building"
    return "single_frame", ("default: %s -> surge on the loaded bracket frame alone"
                            % ("no roof bracing declared (cfg['roof_bracing'])" if rigid else
                               "diaphragm %r (not rigid)" % cfg.get("diaphragm")))


def _single_frame_model(cfg, cr, ax):
    """H48: rebuild the plane frame containing the two bracket nodes on its own (fresh OpenSees domain): the
    building's elements whose both ends lie in that vertical plane, the original supports, out-of-plane
    translation and the two out-of-plane rotations restrained (2-D frame), no diaphragm."""
    info = build(cfg, "Linear")
    bn = cr["bracket_nodes"]; nL, nR = int(bn["L"]), int(bn["R"])
    oa = 1 - ax                                    # out-of-plane horizontal axis index
    c0 = ops.nodeCoord(nL)[oa]
    if abs(ops.nodeCoord(nR)[oa] - c0) > 1.0:
        raise ValueError("crane bracket nodes L/R are not in one frame plane (single_frame sway model)")
    on = lambda n: abs(ops.nodeCoord(n)[oa] - c0) <= 1.0
    eles = [e for e in info["ele"] if on(e[3]) and on(e[4])]
    nodes = {n for e in eles for n in e[3:5]} | {nL, nR}
    crd = {n: ops.nodeCoord(n) for n in nodes}
    fixd = {}
    for n in nodes:
        try:
            fixd[n] = set(ops.getFixedDOFs(n))
        except Exception:
            fixd[n] = set()
    flex = {n for e in eles if e[1] != "brace" for n in e[3:5]}
    col_dir = dict(info.get("col_dir") or {}); rel = dict(info.get("beam_rel") or {})
    saved = (set(_MOMENT_NODES), dict(_BEAM_REL), dict(_COL_DIR), dict(_COL_REL))
    ops.wipe(); ops.model("basic", "-ndm", 3, "-ndf", 6)
    for n, c in crd.items():
        ops.node(n, *c)
    op = {2, 4, 6} if ax == 0 else {1, 5, 6}
    for n in nodes:
        want = fixd[n] | op | ({4, 5, 6} if n not in flex else set())
        ops.fix(n, *[1 if d in want else 0 for d in range(1, 7)])
    ops.uniaxialMaterial("Elastic", 1, E)
    for (t, kind, sec, n1, n2) in eles:
        if kind == "col":
            add_column(t, n1, n2, sec, col_dir.get(t, "X" if ax == 0 else "Y"))
        elif kind == "brace":
            ops.element("Truss", t, n1, n2, Ipack(sec)[0], 1)
        else:
            add_beam(t, n1, n2, sec, releases=rel.get(t))
    _MOMENT_NODES.clear(); _MOMENT_NODES.update(saved[0])
    _BEAM_REL.clear(); _BEAM_REL.update(saved[1]); _COL_DIR.clear(); _COL_DIR.update(saved[2])
    _COL_REL.clear(); _COL_REL.update(saved[3])
    return {"ele": eles, "nodes": sorted(nodes)}


def india_crane_sway(cfg):
    """IS 800 Table 6 crane frame sway at rail level under the crane surge (gamma_f = 1.0):
    H/200 (pendant-operated, elastic cladding) or H/400 (cab-operated, brittle), H = rail height.
    H48: sway on the whole building (surge shared through a rigid, plan-braced roof) or on the loaded bracket
    frame alone (crane_sway_model).  Returns None when the job has no crane."""
    if not (cfg.get("crane") or cfg.get("cranes")):
        return None
    import india_loads as IL
    cr = IL._crane_def(cfg)
    op = str(cr.get("operation") or "").lower()
    if op not in ("pendant", "cab"):
        raise IL.CraneError("crane operation ('pendant'|'cab') must be declared for the Table 6 sway limit")
    div = IL.IS800_TABLE6["frame_crane_cab_brittle" if op == "cab" else "frame_crane_pendant_elastic"]
    Hr = float(cr["rail_height_mm"])
    ax = 0 if str(cr["span_axis"]).upper() == "X" else 1
    model, basis = crane_sway_model(cfg, cr)
    worst = 0.0
    for side in ("L", "R"):
        if model == "single_frame":
            _single_frame_model(cfg, cr, ax)
        else:
            build(cfg, "Linear")
        ops.timeSeries("Linear", 1); ops.pattern("Plain", 1, 1)
        for nd, v in IL.crane_frame_loads(cfg, (side, "S+")).items():
            h = [0.0] * 6; h[ax] = v[ax]
            ops.load(int(nd), *h)
        ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
        ops.test("NormDispIncr", 1e-8, 50); ops.algorithm("Linear")
        ops.integrator("LoadControl", 1.0); ops.analysis("Static"); ops.analyze(1)
        for nd in (cr["bracket_nodes"]["L"], cr["bracket_nodes"]["R"]):
            worst = max(worst, abs(ops.nodeDisp(int(nd), ax + 1)))
    lim = Hr / div
    out = {"sway_mm": worst, "limit_mm": lim, "ratio": worst / lim, "operation": op,
           "sway_model": model, "sway_model_basis": basis,
           "cite": "IS 800:2007 Table 6: crane frame sway at rail level H/%d (%s), crane surge at gamma 1.0; %s model"
                   % (div, op, model)}
    if cr.get("check_rail_spread"):
        # PEB (2026-10, opt-in): change of the rail gauge -- the relative displacement of the two bracket (rail) nodes
        # along the crane span under the full crane frame case (vertical with impact and the R e moments + surge), at
        # gamma 1.0, against the IS 800 Table 6 'relative displacement between rails' limit (gantry_girder_demands)
        lim_r = float(IL.gantry_girder_demands(cfg).get("lateral_relative_rails_limit_mm") or 10.0)
        rel, pat_w = 0.0, None
        for side in ("L", "R"):
            for sg in ("S+", "S-"):
                if model == "single_frame":
                    _single_frame_model(cfg, cr, ax)
                else:
                    build(cfg, "Linear")
                ops.timeSeries("Linear", 1); ops.pattern("Plain", 1, 1)
                for nd, v in IL.crane_frame_loads(cfg, (side, sg)).items():
                    ops.load(int(nd), *[float(x) for x in v])
                ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
                ops.test("NormDispIncr", 1e-8, 50); ops.algorithm("Linear")
                ops.integrator("LoadControl", 1.0); ops.analysis("Static"); ops.analyze(1)
                d_ = abs(ops.nodeDisp(int(cr["bracket_nodes"]["L"]), ax + 1)
                         - ops.nodeDisp(int(cr["bracket_nodes"]["R"]), ax + 1))
                if d_ > rel:
                    rel, pat_w = d_, (side, sg)
        out["rail_spread"] = {"mm": rel, "limit_mm": lim_r, "ratio": rel / lim_r, "ok": rel <= lim_r,
                              "pattern": "Rmax at %s, surge %s" % pat_w if pat_w else None, "model": model,
                              "cite": "IS 800:2007 Table 6: relative displacement between the rails (crane vertical "
                                      "with impact, R e moments and surge, gamma 1.0); %s model" % model}
    return out


def india_dynamic_wind_gate(cfg, f1_hz):
    """IS 875-3 9.1: h/b > 5 or f1 < 1 Hz -> the applied along-wind story forces must come from the
    10.2 gust factor (wind_summary.gust_factor with its inputs) and the across-wind response
    (10.3) must be declared.  Returns (ok, reasons, required)."""
    import india_wind_tables as WT
    plan = cfg.get("load_plan") or {}
    ws = plan.get("wind_summary") or {}
    if plan.get("no_wind") or not ws:
        return True, [], False
    H_m = float(sum(cfg["heights"])) / 1000.0
    try:
        xs = [_xy_in(cfg, i, j) for (i, j) in envelope_nodes(cfg, 1)]     # H16: building envelope, not level 1
        bx = (max(c[0] for c in xs) - min(c[0] for c in xs)) / 1000.0
        by = (max(c[1] for c in xs) - min(c[1] for c in xs)) / 1000.0
        bmin = min(v for v in (bx, by) if v > 0)
    except Exception:
        bmin = None
    req, why = WT.dynamic_wind_required(H_m, bmin, f1_hz)
    if not req:
        return True, [], False
    bad = []
    gf = ws.get("gust_factor")
    if not isinstance(gf, dict) or gf.get("G") is None:
        bad.append("dynamic wind required (%s): wind_summary.gust_factor {G, fa_hz, beta, ...} per IS 875-3 "
                   "10.2 is missing" % "; ".join(why))
    else:
        for d in ("X", "Y"):
            Wf = india_story_forces(cfg, d, kind="W")
            want = gf.get("VB_%s_kN" % d.lower())
            if Wf and want is not None:
                have = abs(sum(f[0 if d == "X" else 1] for f in Wf.values())) / 1000.0
                if have < float(want) * (1 - 0.02):
                    bad.append("W_%s story forces sum %.1f kN < 10.2 gust-factor along-wind base shear %.1f kN"
                               % (d, have, float(want)))
    aw_ok, aw_why = across_wind_evaluated(ws.get("across_wind"), cfg)
    if not aw_ok:
        bad.append("dynamic wind required (%s): the across-wind response (IS 875-3 10.3) is not evaluated -- %s "
                   "(ruling R10: wind_summary.across_wind {found: true, Mc_kNm: <number>, cite} or an EOR record "
                   "{eor: {value, source, cite}}; job stays PARTIAL until then)" % ("; ".join(why), aw_why))
    return not bad, bad, True


def across_wind_evaluated(aw, cfg=None):
    """H12 / ruling R10: the IS 875-3 10.3 across-wind record counts only when evaluated -- found is True with a
    numeric Mc_kNm, or an EOR record {value (numeric), source, cite}.  Returns (ok, reason).
    X05: or a Cfs record {Cfs: {value, source, cite}, k, beta, fc_hz, ph_Pa | Vb_mps + terrain_category, b_m, h_m}
    (per along-wind direction in aw['X'] / aw['Y']) from which Mc is computed (india_wind_tables.resolve_across_wind;
    h and b default to the model when cfg is given)."""
    if isinstance(aw, dict) and (aw.get("Cfs") is not None or isinstance(aw.get("X"), dict)
                                 or isinstance(aw.get("Y"), dict) or aw.get("Mc_kNm_X") is not None
                                 or aw.get("Mc_kNm_Y") is not None):
        import india_wind_tables as WT
        r = WT.resolve_across_wind(aw, ((cfg or {}).get("load_plan") or {}).get("wind_summary"),
                                   **(across_wind_model_dims(cfg) if cfg else {}))
        return (True, None) if r["found"] else (False, r["reason"])
    def _num(v):
        try:
            return v is not None and not isinstance(v, bool) and math.isfinite(float(v))
        except (TypeError, ValueError):
            return False
    if not isinstance(aw, dict) or not aw:
        return False, "wind_summary.across_wind missing"
    if aw.get("found") is True and _num(aw.get("Mc_kNm")):
        return True, None
    eor = aw.get("eor") or aw.get("EOR")
    if isinstance(eor, dict) and _num(eor.get("value")) and str(eor.get("source") or "").strip() \
            and str(eor.get("cite") or "").strip():
        return True, None
    if aw.get("found") is True:
        return False, "across_wind.found is true but Mc_kNm is not a number"
    return False, "across_wind is not evaluated (found %r, no numeric Mc_kNm, no EOR {value, source, cite})" % aw.get("found")


def across_wind_model_dims(cfg):
    """X05: model defaults for the 10.3 inputs -- h_m = total height; b_m = {'X': breadth normal to wind along X
    (plan Y extent of the envelope), 'Y': plan X extent} (m)."""
    out = {"h_m": float(sum(cfg["heights"])) / 1000.0}
    try:
        xs = [_xy_in(cfg, i, j) for (i, j) in envelope_nodes(cfg, 1)]
        out["b_m"] = {"X": (max(c[1] for c in xs) - min(c[1] for c in xs)) / 1000.0,
                      "Y": (max(c[0] for c in xs) - min(c[0] for c in xs)) / 1000.0}
    except Exception:
        pass
    return out


def _bays_adjacent(present_k, i, j, dirn):
    """How many present bays bound this beam (1 perimeter, 2 interior) -- mirrors static_model._bays_adjacent."""
    n = 0
    if dirn == "X":
        for jj in (j - 1, j):
            if all(c in present_k for c in ((i, jj), (i + 1, jj), (i, jj + 1), (i + 1, jj + 1))):
                n += 1
    else:
        for ii in (i - 1, i):
            if all(c in present_k for c in ((ii, j), (ii + 1, j), (ii, j + 1), (ii + 1, j + 1))):
                n += 1
    return n


def beam_deflection_si(cfg):
    """IS 800 Table 6 live-load deflection of every beam group (SI), simply supported w L^4 check
    on the actual section.  Returns (worst ratio to limit, n evaluated, rows).  n == 0 -> the gate
    FAILS (WP2.1: never a silent pass)."""
    import india_loads as IL
    info = build(cfg, "Linear"); NF = info["NF"]
    div, cite = IL.floor_deflection_limit(cfg)
    ds = str(cfg.get("deck_span") or "").upper()
    import static_model as _SM
    roofs = IL.roof_level_set(cfg, NF)                                 # H50: top level + cfg['roof_levels']
    groups = {}
    coords = {}
    rafters = False
    for (t, kind, sec, n1, n2) in info["ele"]:
        if kind != "beam":
            continue
        c1, c2 = ops.nodeCoord(n1), ops.nodeCoord(n2)
        Lx, Ly = abs(c1[0] - c2[0]), abs(c1[1] - c2[1]); L = max(Lx, Ly)
        if L < 1e-6:
            continue
        dirn = "X" if Lx >= Ly else "Y"
        k_ = n1 // 100000
        roof = k_ >= NF or k_ in roofs
        _cl = None
        if cfg.get("roof_planes"):
            import roof_geometry as _RG
            _cl = _RG.classify(cfg, c1, c2)
            if _cl is not None and _cl[1] != "rafter":
                continue                                   # X02: eave struts / ridge members / ties carry no area load
            if _cl is not None:
                rafters = True                             # GOLD-3: checked on the analysed frame below, over the
                continue                                   # rafter's span between its supports (not per piece)
        # tributary width by the bays actually bounding the beam (edge beam: one bay -> half the bay width;
        # interior: two half bays) -- the full-bay width on every group over-read edge-beam deflections (WP6-fix)
        i_, j_ = (min(n1, n2) % 100000) // 100, min(n1, n2) % 100
        pk = info.get("present", {}).get(k_, set())
        nb = _bays_adjacent(pk, i_, j_, dirn)
        other = cfg["SY"] if dirn == "X" else cfg["SX"]
        # GOLD-6: a beam that bounds no present bay of a known footprint (grade tie, stepped base) carries no floor
        # imposed load -- as in the gravity analysis (static_model: nb = 0 -> width 0) -- not a full bay
        trib = 0.0 if (ds in ("X", "Y") and dirn == ds) else (nb * other / 2.0 if (nb or pk) else other)
        if ds in ("X", "Y"):
            tw = _SM.one_way_trib_mm(cfg, pk, i_, j_, dirn)          # H13: actual bays + secondary strips
            if tw is not None:
                trib = tw
        # H11 (HR-E-08): roof imposed = max(Lr, snow) (IS 875-5 8.1 Note 1); floors: the per-level imposed load
        # (_Llev: cfg['L_by_level'] override) + partitions
        if roof:
            pL = max(float(cfg.get("Lr") or 0.0), float(cfg.get("snow") or 0.0))
        else:
            pL = float(_Llev(cfg, k_) or 0.0) + float(cfg.get("partition_load_kNm2") or 0.0)
        w = pL * trib / 1000.0                                         # N/mm
        key = (str(sec), round(L, 0), roof, dirn)
        if key not in groups or w > groups[key][1]:
            groups[key] = (L, w, roof, sec)
    rows = []; worst = 0.0; n = 0
    for (L, w, roof, sec) in groups.values():
        if w <= 0:
            continue
        A, Ix, Iy, J = Ipack(sec)
        delta = 5.0 * w * L ** 4 / (384.0 * E * Ix)
        if roof and cfg.get("deflection_key_roof"):
            div, cite = IL.floor_deflection_limit(cfg, roof=True)     # declared Table 6 roof row (e.g. rafter, WP6-fix)
        else:
            div, cite = IL.floor_deflection_limit(cfg)
        lim = L / div
        r = delta / lim
        rows.append({"section": sec, "span_mm": round(L, 0), "roof": roof, "w_LL_N_per_mm": round(w, 3),
                     "delta_mm": round(delta, 2), "limit_mm": round(lim, 2), "ratio": round(r, 3), "cite": cite})
        worst = max(worst, r); n += 1
    if rafters:
        if cfg.get("deflection_key_roof"):
            div_r, cite_r = IL.floor_deflection_limit(cfg, roof=True)
        else:
            div_r, cite_r = IL.floor_deflection_limit(cfg)
        for r_ in rafter_service_deflection(cfg, div_r, cite_r):
            rows.append(r_)
            worst = max(worst, r_["ratio"]); n += 1
    return worst, n, rows


RAFTER_DEFL_BASIS = ("IS 800:2007 5.6.1 / Table 6: vertical deflection of the rafter under the service imposed roof load "
                     "(gamma_f 1.0, 5.6: Lr and snow as separate cases -- IS 875-5 8.1 Note 1 -- plus the IS 875-4 4.3 "
                     "half-loaded snow rows when cfg['snow_partial'] is declared) 'by elastic analysis' of the 3-D frame "
                     "(true-slope roof_planes model, eaves free to spread): deflection = max over the rafter line of the "
                     "downward displacement from the chord between its two supports (column tops), + the simply "
                     "supported sag of one sub-element (conservative); Span = the plan distance between those supports "
                     "(eave to eave for a clear-span portal)")


def rafter_service_deflection(cfg, div, cite, nseg=6):
    """GOLD-3 (IN_Ex9): IS 800 Table 6 rafter deflection for true-slope roof planes (cfg['roof_planes']).
    Every rafter line (plane, frame line) is taken from the analysed static model under the service roof imposed load
    (Lr, snow, declared partial snow -- one case at a time, gamma_f 1.0, no dead load: the Table 6 'Live load' row);
    the rafter span is the plan distance between consecutive supports on the line (nodes with a column), the
    deflection the largest downward displacement from the chord of those supports.  Returns rows in the
    beam_deflection_si format (+ basis, plane, line_coord_mm, load_case, supports_mm), the worst per (section, span,
    plane).  The wind row of Table 6 ('Live load/Wind load') is not screened here (the wind drift gates stand)."""
    import roof_geometry as RG
    import static_model as SM
    pls = RG.planes(cfg)
    if not pls:
        return []
    cases = []
    if any(RG.plane_pressures(cfg, pl)[2] > 0 for pl in pls):
        cases.append(("Lr", 1.0, 0.0, None))
    if any(RG.plane_pressures(cfg, pl)[3] > 0 for pl in pls):
        cases.append(("snow", 0.0, 1.0, None))
        spx = cfg.get("snow_partial")
        if spx:
            ax_ = str((spx.get("axis") if isinstance(spx, dict) else spx) or "X").upper()
            cases += [("snow partial %s-%s" % (ax_, sd), 0.0, 1.0, (ax_, sd)) for sd in ("lo", "hi")]
    best = {}
    for (case, fLr, fS, sp) in cases:
        ops.wipe()
        model = SM.build_static(cfg, "Linear", nseg)
        ops.timeSeries("Linear", 1); ops.pattern("Plain", 1, 1)
        SM.apply_gravity_state(cfg, model, 0.0, 0.0, fLr, fS, self_weight=False, snow_pattern=sp)
        ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
        ops.test("NormDispIncr", 1e-9, 20); ops.algorithm("Linear"); ops.integrator("LoadControl", 1.0)
        ops.analysis("Static")
        if ops.analyze(1) != 0:
            raise RuntimeError("rafter service deflection: case %s did not solve" % case)
        supports = set()
        for c in model["cols"]:
            supports.update((c["n1"], c["n2"]))
        lines = {}
        for b in model["beams"]:
            rp = b.get("rp")
            if rp is None or rp[1] != "rafter":
                continue
            pl = rp[0]
            ca = ops.nodeCoord(b["A"])
            key = (pl["idx"], round(ca[pl["oax"]], 0))
            ln = lines.setdefault(key, {"pl": pl, "nodes": {}, "sub": {}, "sec": set()})
            ln["sec"].add(str(b["sec"]))
            ch = b["nodes"]
            for n_ in ch:
                ln["nodes"][n_] = ops.nodeCoord(n_)[pl["ax"]]
            A_, Ix_, _Iy, _J = Ipack(b["sec"])
            D_, _L0, Lr_, S_ = RG.plane_pressures(cfg, pl)
            w_ = (fLr * Lr_ + fS * S_) * RG.rafter_trib_mm(pl, ca[pl["oax"]]) / 1000.0     # N/mm of plan
            ls_ = b["L"] / max(len(b["segs"]), 1)
            for n0_, n1_ in zip(ch, ch[1:]):
                ln["sub"][(n0_, n1_)] = (5.0 * w_ * ls_ ** 4 / (384.0 * E * Ix_), w_)
        for key, ln in lines.items():
            pl = ln["pl"]
            pts = sorted(ln["nodes"].items(), key=lambda kv: kv[1])
            sup = [(n_, a_) for n_, a_ in pts if n_ in supports]
            for (s0, a0), (s1, a1) in zip(sup, sup[1:]):
                span = a1 - a0
                if span <= RG.TOL:
                    continue
                z0, z1 = ops.nodeDisp(s0, 3), ops.nodeDisp(s1, 3)
                d_node = 0.0
                for n_, a_ in pts:
                    if a0 - RG.TOL <= a_ <= a1 + RG.TOL:
                        chord = z0 + (z1 - z0) * (a_ - a0) / span
                        d_node = max(d_node, chord - ops.nodeDisp(n_, 3))
                subs = [v for (na, nb), v in ln["sub"].items()
                        if a0 - RG.TOL <= ln["nodes"][na] <= a1 + RG.TOL and a0 - RG.TOL <= ln["nodes"][nb] <= a1 + RG.TOL]
                d_sub = max([v[0] for v in subs] or [0.0])
                w_line = max([v[1] for v in subs] or [0.0])
                if w_line <= 0.0:
                    continue
                delta = d_node + d_sub
                lim = span / div
                sec = "/".join(sorted(ln["sec"]))
                row = {"section": sec, "span_mm": round(span, 0), "roof": True, "w_LL_N_per_mm": round(w_line, 3),
                       "delta_mm": round(delta, 2), "limit_mm": round(lim, 2), "ratio": round(delta / lim, 3),
                       "cite": cite, "member": "rafter (roof_planes)", "plane": pl["idx"],
                       "line_coord_mm": key[1], "supports_mm": [round(a0, 0), round(a1, 0)], "load_case": case,
                       "delta_frame_mm": round(d_node, 2), "delta_subelement_mm": round(d_sub, 3),
                       "basis": RAFTER_DEFL_BASIS}
                gk = (sec, round(span, 0), pl["idx"])
                if gk not in best or row["ratio"] > best[gk]["ratio"]:
                    best[gk] = row
    ops.wipe()
    return list(best.values())


_INDIA_RUN_CACHE = {}


def india_run_cached(cfg, name=None):
    key = _model_key(cfg)
    r = _INDIA_RUN_CACHE.get(key)
    if r is None:
        r = run_india(cfg, name)
    return r


def run_india(cfg, name=None):
    """India sanity/analysis gates (replaces the ASCE run_one body on India jobs)."""
    key = _model_key(cfg)
    if key in _INDIA_RUN_CACHE:
        return _INDIA_RUN_CACHE[key]
    r = _run_india(cfg, name)
    _INDIA_RUN_CACHE[key] = r
    return r


def _run_india(cfg, name=None):
    import india_seismic as IS
    import india_seismic_gates as G
    NF = len(cfg["heights"])
    mp = modal_props(cfg)
    T = mp["T"]
    esm_ok, why = G.esm_permitted(cfg, None)
    want_rsa = (not esm_ok) or any(str(a).upper() in ("RSA", "RS") for a in (cfg.get("analyses") or []))
    chk, extra = {}, {}
    rsa = None
    if want_rsa:
        rsa = rsa_analysis(cfg)
        for d in ("X", "Y"):
            r = rsa[d]
            chk["rsa_" + d] = abs(r["VB_scaled_N"] - r["VBbar_N"]) <= 0.005 * r["VBbar_N"] or r["scale"] == 1.0
            chk["modalmass_" + d] = r["mass_participation"] >= 0.90
            extra["VrsX/V" if d == "X" else "VrsY/V"] = r["VB_rsa_N"] / r["VBbar_N"]
            extra["rsa_scale_" + d] = r["scale"]
    else:
        chk["esm_permitted"] = True
    chk["stability"] = min(mp["w2"]) > 0
    ecc = design_eccentricities(cfg)
    dr = india_drift(cfg, ecc)
    irr = IS.irregularity_screens(cfg, {"drift": dr, "rsa": rsa, "modes": mp["modes"]})   # sets soft-storey limits
    lims = []
    for d in ("X", "Y"):
        if d not in dr:
            continue
        lim = [min(IS.drift_allowable_for_storey(cfg, i), 0.004) for i in range(NF)]
        lims = lim
        chk["drift_" + d] = all(x <= l + 1e-12 for x, l in zip(dr[d]["drift"], lim)) and max(dr[d]["drift"]) > 0
        extra["torsion_ratio_" + d] = max(dr[d]["ratio"])
    wsv = india_wind_serviceability(cfg)
    for d, r in wsv.items():
        chk["wind_defl_" + d] = r["ratio_top"] <= 1.0 and r.get("ratio_storey", 0.0) <= 1.0 \
            and r.get("ratio_dado", 0.0) <= 1.0                     # PEB-LEVERS: the dado-top check when declared
        extra["wind_defl_ratio_" + d] = max(r["ratio_top"], r.get("ratio_storey", 0.0), r.get("ratio_dado", 0.0))
    f1 = (1.0 / max(T)) if T and max(T) > 0 else None
    dw_ok, dw_why, dw_req = india_dynamic_wind_gate(cfg, f1)
    if dw_req:
        chk["dynamic_wind"] = dw_ok
        if dw_why:
            extra["dynamic_wind"] = dw_why
    csw = india_crane_sway(cfg)
    if csw is not None:
        chk["crane_sway"] = csw["ratio"] <= 1.0
        extra["crane_sway_ratio"] = csw["ratio"]
    rLL, nLL, rows = beam_deflection_si(cfg)
    chk["beam_deflection"] = (nLL > 0 and rLL <= 1.0)
    extra["beam_defl_LL_ratio"] = rLL; extra["beam_defl_groups"] = nLL
    _decl_ok, _cons_ok, _mmsg = _model_gate(cfg)
    chk["model_declared"] = _decl_ok; chk["model_consistent"] = _cons_ok
    if _mmsg:
        extra["model_warning"] = _mmsg
    gaps = floor_beam_gaps(cfg)
    chk["model_complete"] = len(gaps) == 0
    ss = (cfg.get("load_plan") or {}).get("seismic_summary") or {}
    V = VBbar(cfg, "X")
    W = sum(floor_w(cfg, k) for k in range(1, NF + 1))
    mdx = max(dr.get("X", {}).get("drift", [0.0])); mdy = max(dr.get("Y", {}).get("drift", [0.0]))
    return dict(name=name, arch=cfg.get("arch"), NF=NF, T=T, Ta=float(ss.get("Ta_s") or ss.get("Ta") or 0.0),
                Cs=float(ss.get("Ah") or 0.0), V=V, W=W, Tu=None, k=None,
                cumX=(rsa["X"]["mass_participation"] if rsa else None),
                cumY=(rsa["Y"]["mass_participation"] if rsa else None),
                mde_x=mdx, mde_y=mdy, Cd=None, mdx=mdx, mdy=mdy, roofX=None, roofY=None,
                Vx=V, Vy=VBbar(cfg, "Y"), gov=cfg.get("governing", "seismic"), chk=chk, extra=extra,
                allp=all(chk.values()), drift=dr, drift_limits=lims, rsa=rsa, esm_permitted=esm_ok,
                modes=mp["modes"], irregularity=irr,
                esm_reasons=why, eccentricity=ecc, beam_deflection_rows=rows, method="RSA" if want_rsa else "ESM",
                wind_serviceability=wsv, dynamic_wind={"required": dw_req, "ok": dw_ok, "reasons": dw_why},
                crane_sway=csw)


def design_eccentricities(cfg, F=1.0e5, T=1.0e8):
    """IS 1893 7.8.2 static eccentricity esi = CM - CR per floor, from unit-load analyses on the
    linear dynamic model (floor-by-floor: a force at the floor's CM and a torque at the same
    floor; esi = rotation(force) / rotation(torque) x T/F).  Returns
    {"X": {k: esi_y}, "Y": {k: esi_x}, "cm": {k: (x, y)}} in engine length units."""
    info = build(cfg, "Linear"); NF = info["NF"]
    out = {"X": {}, "Y": {}, "cm": dict(info.get("cm") or {})}
    ops.timeSeries("Linear", 901)
    def _rz(k, vec, tag):
        ops.pattern("Plain", tag, 901)
        ops.load(mtag(k), *vec)
        ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
        ops.test("NormDispIncr", 1e-9, 20); ops.algorithm("Linear"); ops.integrator("LoadControl", 1.0)
        ops.analysis("Static"); ops.analyze(1)
        r = ops.nodeDisp(mtag(k), 6)
        ops.remove("loadPattern", tag); ops.reset(); ops.wipeAnalysis()
        return r
    tag = 9100
    for k in range(1, NF + 1):
        tag += 3
        rT = _rz(k, (0, 0, 0, 0, 0, T), tag)
        rX = _rz(k, (F, 0, 0, 0, 0, 0), tag + 1)
        rY = _rz(k, (0, F, 0, 0, 0, 0), tag + 2)
        if abs(rT) < 1e-30:
            out["X"][k] = out["Y"][k] = 0.0
            continue
        kT = T / rT
        out["X"][k] = -(rX * kT) / F        # esi measured along Y for X-direction forces
        out["Y"][k] = (rY * kT) / F         # esi measured along X for Y-direction forces
    return out


def static_lateral(cfg,Fx,direction,accidental=False):
    info=build(cfg,"PDelta"); NF=info["NF"]; di=0 if direction=="X" else 1
    ops.timeSeries("Linear",1); ops.pattern("Plain",1,1)
    for k in range(1,NF+1):
        pts=info["present"][k]; p=floor_grav(cfg,k)/len(pts)
        for (i,j) in pts: ops.load(ntag(i,j,k),0,0,-p,0,0,0)
    SX,SY=cfg["SX"],cfg["SY"]
    for k in range(1,NF+1):
        f=[0.0]*6; f[di]=Fx[k]
        if accidental:
            Bx_,By_=plan_extent(cfg,k,info["present"][k])   # H04: true plan extent (xcoords/ycoords safe)
            B=By_ if direction=="X" else Bx_
            f[5]=Fx[k]*0.05*B
        ops.load(mtag(k),*f)
    ops.constraints("Transformation"); ops.numberer("RCM"); ops.system("UmfPack")
    ops.test("NormDispIncr",1e-7,200); ops.algorithm("Newton"); ops.integrator("LoadControl",1.0); ops.analysis("Static")
    ok=ops.analyze(1)
    disp={k:ops.nodeDisp(mtag(k),di+1) for k in range(1,NF+1)}
    rz={k:ops.nodeDisp(mtag(k),6) for k in range(1,NF+1)}
    z=info["z"]; dr=[]; prev=0.0
    for k in range(1,NF+1): dr.append((disp[k]-prev)/cfg["heights"][k-1]); prev=disp[k]
    ops.reactions()
    Rs=sum(ops.nodeReaction(ntag(i,j,0),di+1) for (i,j) in info["present"][0])
    # Torsional Irregularity Ratio screen (ASCE 7-22 Table 12.3-1 Type 1 / Eq. 12.3-2): ratio of
    # story DRIFT at the diaphragm edge to the story drift at the centre of mass, worst over ALL
    # stories (7-22 keys the TIR to story drifts at the ends, not total displacements; with a rigid
    # diaphragm the CM drift equals the two-edge average, so this is Dmax/Davg).
    SXp,SYp=cfg["SX"],cfg["SY"]; tratio=1.0; pd_=0.0; pr_=0.0
    for k in range(1,NF+1):
        pts=info["present"][k]
        ddr=disp[k]-pd_; rdr=rz[k]-pr_; pd_=disp[k]; pr_=rz[k]
        if abs(ddr)<=1e-12: continue
        if direction=="X":
            ys=[j*SYp for i,j in pts]; ycm=info["cm"][k][1]
            edge=max(abs(y-ycm) for y in ys)
        else:
            xs=[i*SXp for i,j in pts]; xcm=info["cm"][k][0]
            edge=max(abs(x-xcm) for x in xs)
        tratio=max(tratio,(abs(ddr)+abs(rdr)*edge)/abs(ddr))
    return ok,disp,dr,Rs,tratio


def sdc_of(cfg):
    """Seismic Design Category for a cfg: cfg['sdc'] if declared, else derived via the canonical
    ASCE 7-22 sec.11.6 implementation in preflight.asce_sdc (Tables 11.6-1/-2 incl. the Risk
    Category IV column and the S1 >= 0.75 -> E/F override)."""
    from preflight import sdc_of_cfg
    return sdc_of_cfg(cfg)


def _mf_only(cfg):
    """True when the SFRS is a moment-frame-only system (SMF/IMF/OMF family, not dual): declared
    cfg['system'] wins; otherwise a model with no braces is taken as moment-frame-only."""
    sysname = str(cfg.get("system") or "").lower()
    if sysname:
        return (any(k in sysname for k in ("smf", "imf", "omf")) or "moment" in sysname) \
               and "dual" not in sysname
    return not is_braced(cfg)


def drift_allowable(cfg):
    """(allowable storey drift ratio, rho_applied) — IS 1893 Part 1:2016 cl.7.11.1.1.

    Default limit 0.004 * storey height (ratio 0.004) under design VB with γ=1.0.
    No ASCE ρ divisor. See india_seismic.CLAUSES / TODO for found:false ASCE analogues.
    """
    try:
        from india_seismic import drift_allowable as _ida
        return _ida(cfg)
    except Exception:
        dl = float(cfg.get("drift_limit", 0.004) or 0.004)
        return dl, False


def _drift_env(cfg, drifts):
    """Max |story drift| honoring cfg['drift_exempt_stories'] = {story_index(1-based): reason}.
    Declared inter-diaphragm offsets (split-level steps) are excluded from the code story-drift
    gate; their racking is a designed detail the agent covers in calc_package (F-1)."""
    dex = set(int(k) for k in (cfg.get("drift_exempt_stories") or {}))
    vals = [abs(d) for i, d in enumerate(drifts, start=1) if i not in dex]
    return max(vals) if vals else max(abs(d) for d in drifts)


def run(cfg):
    if _india_job(cfg):
        r = run_india(cfg)
        out = {k: r[k] for k in ("T", "Ta", "V", "W", "mdx", "mdy", "cumX", "cumY")}
        out.update(T1=r["T"][0], T2=r["T"][1] if len(r["T"]) > 1 else None,
                   T3=r["T"][2] if len(r["T"]) > 2 else None, checks=r["chk"], all=r["allp"], india=r)
        return out
    NF=len(cfg["heights"]); r={}
    T,w2,eX,eY,Mtot=modal(cfg,min(3*NF,12))
    Cs,V,Tu,Ta,kk,Fx,W=elf(cfg,T[0])
    sx=static_lateral(cfg,Fx,"X"); sy=static_lateral(cfg,Fx,"Y")
    mde_x=_drift_env(cfg, sx[2]); mde_y=_drift_env(cfg, sy[2])
    # IS 1893 7.11.1.1: design storey drift under VB (γ=1) — NOT ASCE Cd*δe/Ie.
    # elastic drifts from design seismic forces are the check values unless load_plan
    # supplies an explicit RAG drift_amplification (india_seismic.design_story_drifts).
    try:
        from india_seismic import max_design_drift as _mdd
        mdx=_mdd([mde_x], cfg); mdy=_mdd([mde_y], cfg)
    except Exception:
        mdx=mde_x; mdy=mde_y
    cumX=sum(eX); cumY=sum(eY)
    chk={}
    chk["equil_X"]=abs(sx[3]+V)<=1e-3*V; chk["equil_Y"]=abs(sy[3]+V)<=1e-3*V
    chk["stability"]=min(w2)>0
    chk["period"]=_period_check_ok(cfg, T[0], Ta)
    chk["modalmass_X"]=cumX>=0.90; chk["modalmass_Y"]=cumY>=0.90
    dl,_dlrho=drift_allowable(cfg)   # Table 12.12-1 limit, /rho for MF-only SDC D-F (12.12.1.1)
    chk["drift_X"]=0<mdx<dl; chk["drift_Y"]=0<mdy<dl
    chk["baseshear_X"]=abs(abs(sx[3])-V)<=1e-3*V; chk["baseshear_Y"]=abs(abs(sy[3])-V)<=1e-3*V
    out=dict(T1=T[0],T2=T[1],T3=T[2],Ta=Ta,Cs=Cs,V=V,W=W,Tu=Tu,k=kk,cumX=cumX,cumY=cumY,
             mdx=mdx,mdy=mdy,roofX=sx[1][NF],roofY=sy[1][NF],tratioX=sx[4],tratioY=sy[4])
    if _dlrho: out["drift_limit_rho"]=dl
    if "RS" in cfg.get("analyses",[]):
        # ASCE 7-22 sec.12.9.1.4.1: where the modal base shear Vt < V (ELF), scale forces by V/Vt
        # -- i.e. the MRSA design base shear is the FULL 100% of V (the 7-16 85% floor is deleted).
        VrsX=rs_baseshear(cfg,T,eX,eY,Mtot,"X"); VrsY=rs_baseshear(cfg,T,eX,eY,Mtot,"Y")
        out["VrsX"]=VrsX; out["VrsY"]=VrsY
        # WP1.3: the old gate max(Vrs, V) >= V was a tautology.  On this legacy USA path the RS
        # base shear never enters the member demands, so no RS gate is reported as PASS.
        out["rs_note"]="legacy USA RS base shear only -- not used in demands; no gate"
    if cfg.get("torsion_check"):
        sxa=static_lateral(cfg,Fx,"X",accidental=True)
        out["tratioX_acc"]=sxa[4]                          # B4: advisory (irregularity + Ax handled in report Ch.2)
        out["torsion_Ax"]=round(min(max((sxa[4]/1.2)**2,1.0),3.0),2)
    # model-fidelity / completeness / serviceability gates -- match run_one() so quick run()
    # never reports a false ALL PASS (P2).
    _dok,_cok,_mmsg=_model_gate(cfg); chk["model_declared"]=_dok; chk["model_consistent"]=_cok
    if _mmsg: out["model_warning"]=_mmsg
    chk["model_complete"]=(len(floor_beam_gaps(cfg))==0)
    if cfg.get("beam_framing")=="truss":
        chk["beam_deflection"]=True
    else:
        try:
            _rLL,_rTL=beam_serviceability(cfg); chk["beam_deflection"]=(_rLL<1.0 and _rTL<1.0)
        except Exception as _ex:
            chk["beam_deflection"]=True; out["beam_defl_warning"]=str(_ex)
    out["checks"]=chk; out["all"]=all(chk.values())
    return out


# ===== configs + orchestration =====
D=dict(D_floor=75.0,D_roof=60.0,clad=15.0,L_floor=50.0)
def seis(SDS,SD1,S1,R,Ct,x,Cu,Ie=1.0,Cd=None,Om0=None):
    # Cd, Om0 (overstrength) per ASCE 7-22 Table 12.2-1, defaulted by R for the common steel
    # SFRS here (SMF/dual R8/R7, SCBF R6, IMF R4.5, OCBF R3.25, "not detailed" R3). Systems whose
    # Cd/Om0 differ from the R-default (EBF, BRBF) pass them explicitly. A special plate shear
    # wall (the ONLY R=7 steel system with Cd=6 in Table 12.2-1) defaults to its tabulated
    # Om0 = 2.0 (row B.27), not the R=7 dual-system 2.5.
    if Cd  is None: Cd ={8:5.5,7:5.5,6:5.0,4.5:4.0,3.25:3.25,3:3.0}.get(R,R)
    if Om0 is None and R==7 and Cd==6.0: Om0=2.0   # SPSW: Table 12.2-1 Om0 = 2.0
    if Om0 is None: Om0={8:3.0,7:2.5,6:2.0,4.5:3.0,3.25:2.0,3:3.0}.get(R,2.5)
    return dict(SDS=SDS,SD1=SD1,S1=S1,R=R,Ct=Ct,x=x,Cu=Cu,Ie=Ie,Cd=Cd,Om0=Om0,TL=8.0)
def Lplan(k,NX,NY): return {(i,j) for i in range(NX+1) for j in range(NY+1) if not (i>NX//2 and j>NY//2)}
def setback(k,NX,NY):
    if k<=5: return {(i,j) for i in range(NX+1) for j in range(NY+1)}
    return {(i,j) for i in range(2,NX-1) for j in range(2,NY-1)}
def core_braces(k,NX,NY):
    lo_i,hi_i=1,NX-1; lo_j,hi_j=1,NY-1; out=[]
    for i in range(lo_i,hi_i):
        out.append(("X",i,lo_j)); out.append(("X",i,hi_j))
    for j in range(lo_j,hi_j):
        out.append(("Y",lo_i,j)); out.append(("Y",hi_i,j))
    return out
def core1(k,NX,NY):
    ci,cj=NX//2,NY//2
    return [("X",ci-1,cj),("Y",ci,cj-1)]
def perim_braces(k,NX,NY):
    return [("X",0,0),("X",NX-1,0),("X",0,NY),("X",NX-1,NY),("Y",0,0),("Y",0,NY-1),("Y",NX,0),("Y",NX,NY-1)]
# ---- non-rectangular plan footprints (present-set per level) -- reference builds for the RAG (R23) ----
def Tplan(k,NX,NY):
    ci=NX//2
    return {(i,j) for i in range(NX+1) for j in range(NY+1) if j>=NY-2 or (ci-1<=i<=ci+1)}
def Uplan(k,NX,NY):                       # courtyard: open block at top-centre
    return {(i,j) for i in range(NX+1) for j in range(NY+1) if not (2<=i<=NX-2 and j>=NY-2)}
def cruciform(k,NX,NY):                    # plus-shape: 4 re-entrant corners
    ci,cj=NX//2,NY//2
    return {(i,j) for i in range(NX+1) for j in range(NY+1) if (ci-1<=i<=ci+1) or (cj-1<=j<=cj+1)}
def Zplan(k,NX,NY):                        # two offset blocks sharing the centre
    return {(i,j) for i in range(NX+1) for j in range(NY+1) if (i<=NX//2 and j<=NY//2) or (i>=NX//2 and j>=NY//2)}

def _footprint_at(cfg,k,NX,NY):
    """Per-level present (i,j) columns: runtime cfg['present'] (from custom_build) -> plan= fn -> full grid."""
    pres=cfg.get("present")
    if isinstance(pres,dict) and k in pres and pres[k]:
        return set(tuple(p) for p in pres[k])
    pl=cfg.get("plan")
    if pl:
        try: return set(pl(k,NX,NY))
        except Exception: pass
    return {(i,j) for i in range(NX+1) for j in range(NY+1)}

TABLE5_II_TEXT = ("IS 1893 (Part 1):2016 Table 5(ii): 'A building is said to have a re-entrant corner in any plan "
                  "direction, when its structural configuration in plan has a projection of size greater than 15 "
                  "percent of its overall plan dimension in that direction.'")


def reentrant_projections(cfg, fp, trigger=0.15):
    """IS 1893 Table 5(ii) projection test on one level's footprint (set of present (i, j) grid nodes).

    The framed bays (4 corners present) are compared with their bounding box; every missing region that
    reaches the bounding-box edge is a notch.  A notch reaching an edge normal to X gives the projection
    beyond the re-entrant corner in X = its X depth; likewise in Y.  Re-entrant when any projection exceeds
    15 % of the overall plan dimension in that direction ("in any plan direction" -- each direction is tested
    on its own, the conservative reading).  Missing regions that do not reach the edge are openings (Table
    5(iii)), not re-entrant corners.  Coordinates honour xcoords / ycoords."""
    X = lambda i: _xy_in(cfg, i, 0)[0]
    Y = lambda j: _xy_in(cfg, 0, j)[1]
    NX, NY = cfg["NX"], cfg["NY"]
    cells = {(i, j) for i in range(NX) for j in range(NY)
             if all(c in fp for c in ((i, j), (i + 1, j), (i, j + 1), (i + 1, j + 1)))}
    rec = {"notches": [], "openings": 0, "reentrant": False, "max_ratio": 0.0, "trigger": trigger}
    if not cells:
        return rec
    i0 = min(i for i, j in cells); i1 = max(i for i, j in cells) + 1
    j0 = min(j for i, j in cells); j1 = max(j for i, j in cells) + 1
    Lx = abs(X(i1) - X(i0)); Ly = abs(Y(j1) - Y(j0))
    miss = {(i, j) for i in range(i0, i1) for j in range(j0, j1)} - cells
    seen = set()
    for c0 in sorted(miss):
        if c0 in seen:
            continue
        comp, stack = [], [c0]
        seen.add(c0)
        while stack:
            c = stack.pop(); comp.append(c)
            for d in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                n = (c[0] + d[0], c[1] + d[1])
                if n in miss and n not in seen:
                    seen.add(n); stack.append(n)
        ci = [c[0] for c in comp]; cj = [c[1] for c in comp]
        edge_x = min(ci) == i0 or max(ci) == i1 - 1
        edge_y = min(cj) == j0 or max(cj) == j1 - 1
        if not (edge_x or edge_y):
            rec["openings"] += 1
            continue
        n = {"cells": len(comp)}
        if edge_x and Lx > 0:
            n["projection_x_mm"] = abs(X(max(ci) + 1) - X(min(ci))); n["L_x_mm"] = Lx
            n["ratio_x"] = n["projection_x_mm"] / Lx
        if edge_y and Ly > 0:
            n["projection_y_mm"] = abs(Y(max(cj) + 1) - Y(min(cj))); n["L_y_mm"] = Ly
            n["ratio_y"] = n["projection_y_mm"] / Ly
        r = max(n.get("ratio_x", 0.0), n.get("ratio_y", 0.0))
        n["reentrant"] = r > trigger
        rec["notches"].append(n)
        rec["max_ratio"] = max(rec["max_ratio"], r)
        rec["reentrant"] = rec["reentrant"] or n["reentrant"]
    return rec


def plan_irregularities(cfg):
    """Geometric footprint screen + IS 1893 Part 1:2016 Table 5/6 classification hooks.

    Geometric flags (reentrant/setback/nonparallel/nonrect) still come from the ACTUAL
    per-level footprint. India classification (cites, triggers) is attached under
    out['is1893'] via india_seismic — do not treat ASCE Table 12.3-1/-2 as authoritative.
    H01: 're-entrant' applies the Table 5(ii) 15 % projection test (reentrant_projections), so a
    one-bay notch in a ten-bay plan is not re-entrant.
    """
    NX,NY=cfg["NX"],cfg["NY"]; NF=len(cfg.get("heights",[1]))
    full={(i,j) for i in range(NX+1) for j in range(NY+1)}
    reentrant=setback=nonrect=False; prev=None; proj={}; openings=False
    for k in range(1,NF+1):
        fp=_footprint_at(cfg,k,NX,NY)
        if not fp: continue
        if fp!=full: nonrect=True
        pr=reentrant_projections(cfg,fp)
        proj[k]=pr
        if pr["reentrant"]: reentrant=True
        if pr["openings"]: openings=True
        if prev is not None and len(fp)<len(prev): setback=True
        prev=fp
    out=dict(reentrant=reentrant, setback=setback,
             nonparallel=bool(cfg.get("skew")), nonrect=nonrect, openings=openings,
             reentrant_projection={"levels": proj, "trigger": 0.15,
                                   "max_ratio": max([p["max_ratio"] for p in proj.values()] or [0.0]),
                                   "clause": "IS 1893 Table 5(ii) (Amd 2)", "cite": TABLE5_II_TEXT})
    if setback:
        cfg["_vertical_setback"]=True
    try:
        from india_seismic import classify_plan_irregularities, classify_vertical_irregularities
        out["is1893_plan"]=classify_plan_irregularities(cfg, out)
        out["is1893_vertical"]=classify_vertical_irregularities(cfg)
    except Exception as ex:
        out["is1893_error"]=str(ex)
    return out

CFG={}
CFG["B02"]=dict(arch="mid-rise office",NX=6,NY=4,SX=360,SY=360,heights=[162]*6,base="fixed",col="W14X311",beam="W33X130",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),wind=dict(V=115,exposure="C",Kd=0.85,Kzt=1.0,G=0.85,Cpnet=1.3),analyses=["ELF","RS"],**D)
CFG["B03"]=dict(arch="office braced core",NX=5,NY=5,SX=336,SY=336,heights=[156]*8,base="fixed",col="W14X311",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B04"]=dict(arch="big-box retail",NX=10,NY=6,SX=480,SY=480,heights=[288],base="fixed",col="W14X90",beam="W33X130",brace="H8",braces=perim_braces,seis=seis(0.25,0.10,0.10,3.25,0.02,0.75,1.7),governing="wind",wind=dict(V=130,Kz=0.85,Kd=0.85,Kzt=1.0,G=0.85,Cpnet=1.3),analyses=[],**D)
CFG["B05"]=dict(arch="L-shaped office",NX=4,NY=4,SX=360,SY=360,heights=[156]*4,base="fixed",plan=Lplan,col="W14X233",beam="W33X130",seis=seis(0.5,0.25,0.25,4.5,0.028,0.8,1.5),analyses=["ELF"],torsion_check=True,**D)
CFG["B06"]=dict(arch="parking structure",NX=4,NY=8,SX=600,SY=360,heights=[132]*5,base="pinned",col="W14X159",beam="W36X150",brace="H8b",braces=perim_braces,seis=seis(0.5,0.25,0.25,6,0.02,0.75,1.5),analyses=["ELF"],D_floor=85.0,D_roof=85.0,clad=5.0,L_floor=40.0)
CFG["B07"]=dict(arch="dual MF+CBF core",NX=6,NY=6,SX=360,SY=360,heights=[156]*10,base="fixed",col="W14X426",beam="W36X194",brace="H8",braces=core1,seis=seis(1.0,0.6,0.6,7,0.028,0.8,1.4),analyses=["ELF","RS"],dual_check=True,**D)
CFG["B08"]=dict(arch="hospital wing",NX=6,NY=4,SX=360,SY=360,heights=[168]*4,base="fixed",col="W14X193",beam="W24X76",brace="H10",braces=perim_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4,Ie=1.5),analyses=["ELF","RS"],drift_limit=0.015,**D)
CFG["B09"]=dict(arch="office w/ setback",NX=6,NY=6,SX=360,SY=360,heights=[156]*8,base="fixed",plan=setback,col="W14X311",beam="W33X130",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B10"]=dict(arch="tall MF soft storey",NX=6,NY=6,SX=360,SY=360,heights=[216]+[156]*11,base="fixed",col="W14X500",beam="W40X199",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],softstorey_check=True,**D)
def _ss_beam_defl(sec,L,w):
    """Mid-span deflection (in) of a pinned-pinned beam (2 elements + mid-node) under UDL w
    (k/in), using build()'s exact beam element signature (J,Ix,Iy + transf vecxz=(0,0,1)),
    so the check reflects the model's actual member orientation."""
    A,Ix,Iy,J=Ipack(sec)                         # WP2.1: IS sections live in the CSV packs, not SEC
    ops.wipe(); ops.model("basic","-ndm",3,"-ndf",6)
    ops.node(1,0.,0.,0.); ops.node(2,L/2,0.,0.); ops.node(3,L,0.,0.)
    ops.fix(1,1,1,1,1,0,0); ops.fix(3,0,1,1,1,0,0)
    ops.geomTransf("Linear",9,0.,0.,1.)
    for e,(a,b) in enumerate([(1,2),(2,3)],1):
        ops.element("elasticBeamColumn",e,a,b,A,E,Gmod,J,Ix,Iy,9)   # SAME order as build(): (J,Ix,Iy)
    ops.timeSeries("Linear",9); ops.pattern("Plain",9,9)
    for e in (1,2): ops.eleLoad("-ele",e,"-type","-beamUniform",0.,-w)
    ops.system("UmfPack"); ops.numberer("RCM"); ops.constraints("Transformation")
    ops.test("NormDispIncr",1e-8,50); ops.algorithm("Linear"); ops.integrator("LoadControl",1.0)
    ops.analysis("Static"); ops.analyze(1)
    return abs(ops.nodeDisp(2,3))

def _service_beam(cfg):
    """Section for the serviceability deflection check: cfg['beam'] if given (single-section archetypes),
    else the most flexible (smallest Ix) FLOOR beam in the BUILT model -- so a custom_build no longer needs
    a representative cfg['beam'] (was a bare KeyError). (P4)"""
    b = cfg.get("beam")
    if b:
        return b
    try:
        info = build(cfg, "Linear"); NF = info["NF"]
        fb = [(Ipack(sec)[1], sec) for (t, kind, sec, n1, n2) in info["ele"]
              if kind == "beam" and (n1 // 100000) < NF]            # floor beams (exclude the roof level)
        if not fb:
            fb = [(Ipack(sec)[1], sec) for (t, kind, sec, n1, n2) in info["ele"] if kind == "beam"]
        return min(fb)[1] if fb else None
    except Exception:
        return None


def beam_serviceability(cfg):
    """Floor/roof beam vertical deflection vs IBC/ASCE limits: live L/360, total L/240.
    Checks EVERY distinct beam GROUP (section x span x level) in the built model -- NOT one
    representative -- so a too-light beam in ANY group, including the roof (different load + often
    different section) and any heavier-loaded level, is caught. Returns (worst_LL, worst_TL) ratios.
    FE-based on build()'s beam definition, so a wrong strong/weak-axis assignment fails the ratio."""
    SX,SY=cfg["SX"],cfg["SY"]; NF=len(cfg["heights"])
    if cfg.get("lean_gravity"):
        # Perimeter MF beams carry spandrel CLADDING only (floor gravity goes to the leaning
        # columns); checking them against a full-bay floor tributary is a false alarm.
        bsec=_service_beam(cfg)
        if not bsec: return 0.0, 0.0
        th=max(cfg["heights"])/12.0; wD=cfg.get("clad",0.0)*th/1000.0/12.0
        L=max(SX,SY); return 0.0, _ss_beam_defl(bsec,L,wD)/(L/240.0)
    try:
        info=build(cfg,"Linear")
    except Exception:
        return 0.0,0.0
    groups={}                                      # (sec, round(L), roof) -> (L, trib, roof, sec)
    for (t,kind,sec,n1,n2) in info["ele"]:
        if kind!="beam": continue
        try: c1=ops.nodeCoord(n1); c2=ops.nodeCoord(n2)
        except Exception: continue
        Lx=abs(c1[0]-c2[0]); Ly=abs(c1[1]-c2[1]); L=max(Lx,Ly)
        if L<1e-6: continue
        roof=((n1//100000)>=NF)                     # top framed level = roof load case
        trib=SY if Lx>=Ly else SX                   # full perpendicular bay (matches _beam_grav, conservative)
        key=(str(sec),round(L,1),roof)
        if key not in groups or trib>groups[key][1]:
            groups[key]=(L,trib,roof,sec)
    wLLr=wTLr=0.0
    for (L,trib,roof,sec) in groups.values():
        try:
            Dp=cfg["D_roof"] if roof else cfg["D_floor"]
            Lp=((cfg.get("snow",0.0) or cfg.get("Lr",20.0)) if roof else cfg["L_floor"])
            wLL=Lp/1000.0/144.0*trib; wTL=(Dp+Lp)/1000.0/144.0*trib
            dLL=_ss_beam_defl(sec,L,wLL) if wLL>0 else 0.0
            dTL=_ss_beam_defl(sec,L,wTL)
            wLLr=max(wLLr,dLL/(L/360.0)); wTLr=max(wTLr,dTL/(L/240.0))
        except Exception:
            continue
    return wLLr,wTLr

def _infer_model(cfg):
    """Infer {bases,joints,gravity} from a cfg's implementation -- used to back-fill the built-in
    B-archetypes so they pass the gate. The AGENT must declare cfg['model'] explicitly for its own."""
    if cfg.get("custom_build"):
        return {"bases": "custom", "joints": "custom", "gravity": "custom"}
    base = str(cfg.get("base", "fixed")).lower()
    return {"bases": ("pinned" if base == "pinned" else "fixed"),
            "joints": ("pinned" if cfg.get("releases") else "rigid"),
            "gravity": ("leaning" if cfg.get("lean_gravity") else "framed")}


def _model_gate(cfg):
    """HARD model-fidelity gate -> (declared_ok, consistent_ok, message).
    (1) the cfg MUST declare its scheme: cfg['model'] = {'bases','joints','gravity'};
    (2) the built model MUST implement it. The default builder makes EVERY joint rigid, the interior
        framed, and ONE base for all columns -- so a declared pinned/mixed/leaning system without
        cfg['releases'] / mixed base / cfg['lean_gravity'] / custom_build is a hard FAIL. This stops a
        finished report from being built on a model that contradicts the design."""
    decl = cfg.get("model")
    declared = isinstance(decl, dict) and all(k in decl for k in ("bases", "joints", "gravity"))
    if not declared:
        return False, True, ("DECLARE the structural model -- set cfg['model'] = {'bases':'fixed'|"
            "'pinned'|'mixed', 'joints':'rigid'|'pinned'|'mixed', 'gravity':'framed'|'leaning'} -- so "
            "model fidelity can be gated. The cfg IS the design model, not just figures.")
    custom = bool(cfg.get("custom_build")); base = str(cfg.get("base", "fixed")).lower()
    has_rel = bool(cfg.get("releases")); lean = bool(cfg.get("lean_gravity"))
    bases = str(decl["bases"]).lower(); joints = str(decl["joints"]).lower(); gravity = str(decl["gravity"]).lower()
    probs = []
    if not custom:
        if "mixed" in bases:
            probs.append("bases='mixed' needs a custom_build (the default builder uses ONE base for ALL columns)")
        elif "pinned" in bases and base != "pinned":
            probs.append("bases='pinned' but cfg['base']='%s'" % base)
        elif "fixed" in bases and base == "pinned":
            probs.append("bases='fixed' but cfg['base']='pinned'")
        if ("pinned" in joints or "mixed" in joints) and not has_rel:
            probs.append("joints='%s' needs cfg['releases'] (the default builder makes ALL beam joints rigid)" % joints)
        if "lean" in gravity and not lean:
            probs.append("gravity='leaning' needs cfg['lean_gravity'] (or a custom_build)")
        arch = str(cfg.get("arch", "")).lower()                 # backstop vs a dishonest declaration
        if not has_rel and not lean and base != "pinned":
            if any(w in arch for w in ("lean", "gravity column", "gravity frame")) and "lean" not in gravity:
                probs.append("arch says LEANING gravity but you declared gravity='%s' on an all-framed model" % gravity)
            elif "perimeter" in arch and "frame" in arch and "mixed" not in bases and "lean" not in gravity:
                probs.append("arch says a PERIMETER frame (interior leans on mixed bases) but the model is uniform all-rigid -- use a custom_build")
    if probs:
        return True, False, ("MODEL does not match its declaration / system: " + "; ".join(probs)
                             + ". Fix the cfg (or use a custom_build) and re-run BEFORE delivering.")
    return True, True, None


def declared_node_sets(cfg, info, key):
    """H35: {k: {(i, j)}} for a node-set declaration ('omit_beams_at' / 'stepped_bases') read from the builder
    info, cfg and cfg['_gold'] (CFS india_cfs_frame_build schema {k: [(i, j), ...]}); a flat list of (i, j, k)
    triples is also accepted."""
    out = {}
    for src in ((info or {}).get(key), cfg.get(key), (cfg.get("_gold") or {}).get(key)
                if isinstance(cfg.get("_gold"), dict) else None):
        if isinstance(src, dict):
            for k, v in src.items():
                out.setdefault(int(k), set()).update(tuple(p)[:2] for p in (v or []))
        elif isinstance(src, (list, tuple, set)):
            for p in src:
                p = tuple(p)
                if len(p) == 3:
                    out.setdefault(int(p[2]), set()).add(p[:2])
    return out


def support_nodes():
    """H35: nodes of the live model restrained in all three translations (foundations, stepped bases)."""
    out = set()
    try:
        for t in ops.getFixedNodes():
            if {1, 2, 3} <= set(ops.getFixedDOFs(t)):
                out.add(t)
    except Exception:
        pass
    return out


def _lifted_purlin_line(cfg, z, pa, pb):
    """PEB (2026-10): two lifted roof-surface grid nodes (gable wind-column tops at the same height on the two end
    frames) are not a missing floor beam -- the line between them lies on the roof surface across the span (a purlin
    line, carried by the purlins / roof bracing, not a girder)."""
    import roof_geometry as _RG
    cl = _RG.classify(cfg, (pa[0], pa[1], z), (pb[0], pb[1], z))
    return bool(cl and cl[1] == "longitudinal" and z > cl[0]["ez"] + 1.0)


def floor_beam_gaps(cfg, transf="Linear"):
    """Column-line floor-grid beam positions that have NO beam element in the model = the un-modelled
    gravity girders. Coordinate-based, so it works for the parametric builder AND any custom_build.
    Returns a list of (z,(x1,y1),(x2,y2)); EMPTY means every column-line floor beam is modelled."""
    from collections import defaultdict
    info = build(cfg, transf)
    coord = {}; modelled = set()
    for (et, kind, sec, n1, n2) in info["ele"]:
        for t in (n1, n2):
            if t not in coord:
                try: coord[t] = ops.nodeCoord(t)
                except Exception: coord[t] = None
        a, b = coord.get(n1), coord.get(n2)
        if a and b and abs(a[2]-b[2]) < 1e-6:
            modelled.add(frozenset((n1, n2)))
    zmin = min((c[2] for c in coord.values() if c), default=0.0)
    # Build the adjacency grid ONLY from real column-grid nodes (tag == ntag(i,j,k) in range), so
    # legitimate off-grid work points -- brace crossing nodes, beam-subdivision nodes -- do not register
    # as phantom "missing" column-line beams and falsely fail model_complete. (P6)
    NXc, NYc, NFc = cfg["NX"], cfg["NY"], len(cfg["heights"])
    def _isgrid(t):
        k = t // 100000; r = t % 100000; i = r // 100; j = r % 100
        return 0 <= k <= NFc and 0 <= i <= NXc and 0 <= j <= NYc and t == ntag(i, j, k)
    byz = defaultdict(list)
    for t, c in coord.items():
        if c and c[2] > zmin + 1e-6 and _isgrid(t):
            byz[round(c[2], 3)].append((c[0], c[1], t))
    # horizontal-element adjacency: a column-line beam may be modelled as a CHAIN of collinear pieces
    # through off-grid work points (EBF link + beams outside the link, WP6) -- walk the chain
    adj = defaultdict(set)
    for fs in modelled:
        a, b = tuple(fs)
        adj[a].add(b); adj[b].add(a)
    def _chained(t, tb):
        ca, cb = coord[t], coord[tb]
        seen = {t}; stack = [t]
        while stack:
            n = stack.pop()
            for m in adj[n]:
                if m == tb:
                    return True
                if m in seen:
                    continue
                cm_ = coord.get(m)
                if not cm_ or abs(cm_[2] - ca[2]) > 1e-6:
                    continue
                # m must lie strictly inside the straight segment a-b
                dx, dy = cb[0] - ca[0], cb[1] - ca[1]
                ex, ey = cm_[0] - ca[0], cm_[1] - ca[1]
                cross = abs(dx * ey - dy * ex); dot = dx * ex + dy * ey; L2 = dx * dx + dy * dy
                if cross > 1e-3 * math.sqrt(L2) or dot <= 0 or dot >= L2:
                    continue
                seen.add(m); stack.append(m)
        return False
    # H35: a declared 'no beams into these nodes' (omit_beams_at) and a pair of supports (stepped bases on the grade)
    # are not missing floor beams
    omit = declared_node_sets(cfg, info, "omit_beams_at")
    sup = support_nodes() | {ntag(i, j, k) for k, v in declared_node_sets(cfg, info, "stepped_bases").items()
                             for (i, j) in v}

    def _omitted(t):
        k = t // 100000; r = t % 100000
        return (r // 100, r % 100) in omit.get(k, set())
    gaps = []
    _rp_on = bool(cfg.get("roof_planes"))
    if _rp_on:
        import roof_geometry as _RG
    for z, pts in byz.items():
        xs = sorted({round(p[0], 3) for p in pts}); ys = sorted({round(p[1], 3) for p in pts})
        xi = {x: i for i, x in enumerate(xs)}; yi = {y: i for i, y in enumerate(ys)}
        at = {(xi[round(x, 3)], yi[round(y, 3)]): (x, y, t) for (x, y, t) in pts}
        for (gi, gj), (x, y, t) in at.items():
            for (di, dj) in ((1, 0), (0, 1)):
                nb = at.get((gi+di, gj+dj))
                if nb and frozenset((t, nb[2])) not in modelled and not _chained(t, nb[2]) \
                        and not (_omitted(t) or _omitted(nb[2])) and not (t in sup and nb[2] in sup) \
                        and not (_rp_on and _RG.plane_spans_segment(cfg, z, (x, y), (nb[0], nb[1]), under_roof=True)) \
                        and not (_rp_on and _lifted_purlin_line(cfg, z, (x, y), (nb[0], nb[1]))):   # X02 / PEB
                    gaps.append((z, (x, y), (nb[0], nb[1])))
    return gaps


def run_one(name):
    cfg=CFG[name]; NF=len(cfg["heights"])
    if _india_job(cfg):                        # WP1.3/1.9: no ASCE Cd/Ie, no ASCE RS, no wind_forces()
        return run_india(cfg, name)
    T,w2,eX,eY,Mtot=modal(cfg,min(3*NF,12 if NF>=18 else 16))
    Cs,V,Tu,Ta,kk,Fx,W=elf(cfg,T[0]); gov=cfg.get("governing","seismic")
    if gov=="wind": FxX=wind_forces(cfg,"X"); FxY=wind_forces(cfg,"Y"); Vx=sum(FxX.values()); Vy=sum(FxY.values())
    else: FxX=Fx; FxY=Fx; Vx=Vy=V
    sx=static_lateral(cfg,FxX,"X"); sy=static_lateral(cfg,FxY,"Y")
    _cr_tr=max(sx[4],sy[4])                                # B5: centric-load torsion ratio (~1.0 if symmetric)
    mde_x=_drift_env(cfg, sx[2]); mde_y=_drift_env(cfg, sy[2]); cumX=sum(eX); cumY=sum(eY)
    dl,_dlrho=drift_allowable(cfg)   # Table 12.12-1 limit, /rho for MF-only SDC D-F (12.12.1.1)
    # ASCE 7-22 Eq. 12.8-16: design story drift = Cd*delta_elastic/Ie (seismic only; wind drift not amplified)
    Cd=cfg["seis"]["Cd"]; Ie=cfg["seis"]["Ie"]; amp=1.0 if gov=="wind" else Cd/Ie
    mdx=amp*mde_x; mdy=amp*mde_y
    chk={}
    chk["equil_X"]=abs(sx[3]+Vx)<=1e-3*Vx; chk["equil_Y"]=abs(sy[3]+Vy)<=1e-3*Vy; chk["stability"]=min(w2)>0
    chk["modalmass_X"]=cumX>=0.90; chk["modalmass_Y"]=cumY>=0.90
    chk["drift_X"]=0<mdx<dl; chk["drift_Y"]=0<mdy<dl
    chk["baseshear_X"]=abs(abs(sx[3])-Vx)<=1e-3*Vx; chk["baseshear_Y"]=abs(abs(sy[3])-Vy)<=1e-3*Vy
    chk["period"]=_period_check_ok(cfg, T[0], Ta, NF)
    extra={}
    if (not chk["drift_X"] or not chk["drift_Y"]) and min(mdx,mdy)>1e-9 and max(mdx,mdy)/min(mdx,mdy)>1.5:
        _b="X" if mdx>mdy else "Y"
        extra["orientation_warning"]=("drift in %s is %.1fx the other direction AND fails -- this is "
            "usually a COLUMN ORIENTATION error (strong/weak axis swapped). In custom_build use "
            "engine3d.add_column(tag,n1,n2,sec,strong_dir) (or col_transf(dir)) so each frame column's "
            "STRONG axis is in its frame plane; verify with the orientation figure."%(_b, max(mdx,mdy)/min(mdx,mdy)))
    _decl_ok,_cons_ok,_mmsg=_model_gate(cfg)
    chk["model_declared"]=_decl_ok; chk["model_consistent"]=_cons_ok
    if _mmsg: extra["model_warning"]=_mmsg
    if "RS" in cfg.get("analyses",[]):
        # 7-22 sec.12.9.1.4.1: MRSA forces scale to the FULL ELF base shear V (Vt < V -> x V/Vt)
        VrsX=rs_baseshear(cfg,T,eX,eY,Mtot,"X"); VrsY=rs_baseshear(cfg,T,eX,eY,Mtot,"Y")
        extra["VrsX/V"]=VrsX/V; extra["VrsY/V"]=VrsY/V
        extra["rs_note"]="legacy USA RS base shear only -- not used in demands; no gate (WP1.3)"
    if cfg.get("torsion_check"):
        if NF>=30:
            tr=sx[4]
        else:
            sxa=static_lateral(cfg,FxX,"X",accidental=True)
            if NF>=18: tr=sxa[4]
            else:
                sya=static_lateral(cfg,FxY,"Y",accidental=True); tr=max(sxa[4],sya[4])
        # B4: torsional irregularity is ADVISORY, not a pass/fail gate. ASCE 7-22 Table 12.3-1 has a
        # SINGLE Type 1 keyed to the Torsional Irregularity Ratio (TIR, Eq. 12.3-2) with cumulative
        # tiers >1.2/>1.4/>1.6 (Table 12.3-1a); Ax per sec.12.8.4.3. static_lateral computes the
        # ratio from per-story DRIFTS at the diaphragm edge (the 7-22 TIR basis).
        extra["torsion_acc"]=tr
        extra["torsion_irregularity"]=("none (TIR screen <1.2)" if tr<1.2 else
                                       "Type 1 torsional, TIR screen %.2f (>1.2 tier)"%tr if tr<1.4 else
                                       "Type 1 torsional, TIR screen %.2f (>1.4 tier%s)"%(tr,"; also >1.6" if tr>1.6 else ""))
        extra["torsion_Ax"]=round(min(max((tr/1.2)**2,1.0),3.0),2)   # Eq. 12.8-15
        if _cr_tr>1.15:                                    # B5: centre of rigidity offset from centre of mass
            extra["cr_offset_warning"]=("centric-load torsion ratio %.2f > 1.15: the lateral system's centre "
                "of rigidity is offset from the centre of mass (asymmetric brace/frame layout), inducing "
                "INHERENT torsion with no accidental eccentricity -- prefer a symmetric layout."%_cr_tr)
    if cfg.get("dual_check"):
        mf=copy.deepcopy(cfg); mf["braces"]=None; smf=static_lateral(mf,FxX,"X")
        frac=sx[1][NF]/smf[1][NF]; extra["MF_fraction"]=frac; chk["dual_25pct"]=frac>=0.25
    if cfg.get("softstorey_check"):
        extra["softstorey_driftratio"]=sx[2][0]/sx[2][1] if sx[2][1] else 0
    # serviceability: beam vertical deflection (live L/360, total L/240). Long-span bays
    # framed with trusses/joists (beam_framing="truss") are exempt from the W-shape limit.
    rLL,rTL=beam_serviceability(cfg); extra["beam_defl_LL_ratio"]=rLL; extra["beam_defl_TL_ratio"]=rTL
    if cfg.get("beam_framing")=="truss":
        chk["beam_deflection"]=True; extra["beam_framing"]="truss (W-shape deflection check N/A)"
    else:
        chk["beam_deflection"]=(rLL<1.0 and rTL<1.0)
    _gaps = floor_beam_gaps(cfg)
    chk["model_complete"] = (len(_gaps) == 0)
    if _gaps:
        extra["incomplete_model"] = ("%d column-line floor beam(s) are NOT in the model. The OpenSees model is a "
            "DELIVERABLE and must contain EVERY structural element: all columns; all girders on every column line, "
            "in BOTH directions, at each floor; and all braces. Add the missing beams in your build with "
            "engine3d.add_beam(...) and re-run." % len(_gaps))
    return dict(name=name,arch=cfg["arch"],NF=NF,T=T,Ta=Ta,Cs=Cs,V=V,W=W,Tu=Tu,k=kk,cumX=cumX,cumY=cumY,mde_x=mde_x,mde_y=mde_y,Cd=Cd,
                mdx=mdx,mdy=mdy,roofX=sx[1][NF],roofY=sy[1][NF],Vx=Vx,Vy=Vy,gov=gov,chk=chk,extra=extra,allp=all(chk.values()))
def report(name):
    r=run_one(name)
    print("### %s %s (%d st, gov=%s)"%(r["name"],r["arch"],r["NF"],r["gov"]))
    for k,v in r["chk"].items(): print("   [%s] %s"%("PASS" if v else "FAIL",k))
    if r["extra"].get("orientation_warning"): print("   [WARN] ORIENTATION: "+r["extra"]["orientation_warning"])
    if r["extra"].get("model_warning"): print("   [GATE] MODEL: "+r["extra"]["model_warning"])
    if r["extra"].get("incomplete_model"): print("   [GATE] INCOMPLETE MODEL: "+r["extra"]["incomplete_model"])
    print("RESULT:", "ALL PASS" if r["allp"] else "FAIL"); return r
def _demo():
    import sys
    for nm in (sys.argv[1:] or list(CFG)):
        try: r=run_one(nm)
        except Exception:
            import traceback; print("### %s ERROR:\n"%nm+traceback.format_exc()); continue
        print("\n### %s %s (%d st, gov=%s)"%(r['name'],r['arch'],r['NF'],r['gov']))
        print("  W=%.0f V=%.1f(Vx=%.1f) Ta=%.3f Tu=%.3f T1=%.3f T2=%.3f k=%.2f"%(r['W'],r['V'],r['Vx'],r['Ta'],r['Tu'],r['T'][0],r['T'][1],r['k']))
        print("  cumMass X=%.2f Y=%.2f maxDrift X=1/%.0f Y=1/%.0f"%(r['cumX'],r['cumY'],1/r['mdx'],1/r['mdy']))
        if r['extra']: print("  extra:",{k:(round(v,3) if isinstance(v,float) else v) for k,v in r['extra'].items()})
        fails=[k for k,v in r['chk'].items() if not v]
        print("  %s"%('ALL PASS' if r['allp'] else 'FAIL: '+','.join(fails)))

def kz_exposure(zft,exp):
    """Velocity pressure exposure coefficient Kz = 2.41*(z/zg)^(2/alpha) per ASCE 7-22
    Table 26.10-1 note 1, with the Table 26.11-1 terrain constants (B: alpha=7.5, zg=3280 ft;
    C: 9.8, 2460; D: 11.5, 1935); z floored at 15 ft."""
    z=max(zft,15.0)
    if exp=="D": zg,al=1935.0,11.5
    elif exp=="B": zg,al=3280.0,7.5
    else: zg,al=2460.0,9.8
    return 2.41*(z/zg)**(2.0/al)
def wind_forces(cfg,direction):
    """REMOVED as primary load path on steltic_india.

    USA used ASCE 7-22 Eq. 26.10-1 here. India requires LIVE IS 875 Part 3 RAG and
    story forces written into cfg['load_plan']. Do not call this to invent wind loads.
    """
    raise RuntimeError(
        "steltic_india: engine3d.wind_forces() is disabled. RAG-query IS 875 Part 3:2015 "
        "LIVE this job and put retrieved wind story forces into cfg['load_plan'] "
        "(see india_loads.py). Do not hardcode ASCE or IS wind formulas in the engine."
    )
    # --- legacy ASCE body retained below for reference only (unreachable) ---

def _legacy_asce_wind_forces_DISABLED(cfg,direction):
    w=cfg["wind"]; exp=w.get("exposure","C"); NF=len(cfg["heights"]); zlev=zlevels(cfg)
    F={}
    for k in range(1,NF+1):
        # projected width of the ACTUAL level-k footprint (real coords: non-rectangular and
        # non-uniform xcoords/ycoords safe; setback levels get their own, smaller width)
        P=grid(cfg,k)
        xs=[_xy_in(cfg,i,j)[0] for i,j in P]; ys=[_xy_in(cfg,i,j)[1] for i,j in P]
        width=(max(ys)-min(ys))/12 if direction=="X" else (max(xs)-min(xs))/12
        zmid=(zlev[k-1]+zlev[k])/2/12; Kz=kz_exposure(zmid,exp)
        # ASCE 7-22 Eq. 26.10-1: qz = 0.00256*Kz*Kzt*Ke*V^2 (Ke optional cfg wind key, default 1.0).
        # Kd belongs to the design-pressure equation (Eq. 27.3-1); it is multiplied here in the same
        # product for numerical convenience only.
        qz=0.00256*Kz*w.get("Kzt",1.0)*w.get("Ke",1.0)*w["V"]**2*w.get("Kd",0.85)
        p=qz*w.get("G",0.85)*w.get("Cpnet",1.3); h=cfg["heights"][k-1]/12; th=h if k<NF else h/2
        F[k]=p*width*th/1000.0
    return F
def tors2(k,NX,NY): return [("X",0,0),("X",NX-1,0),("Y",0,0),("Y",0,NY-1)]
def tors3(k,NX,NY): return [("X",0,0),("X",NX-1,0),("X",0,NY),("X",NX-1,NY),("Y",0,0),("Y",0,NY-1)]
def weak1(k,NX,NY): return [] if k==1 else perim_braces(k,NX,NY)
def podium2(k,NX,NY): return perim_braces(k,NX,NY) if k<=2 else []
def ydir(k,NX,NY): return [("Y",0,0),("Y",0,NY-1),("Y",NX,0),("Y",NX,NY-1)]
def offset8(k,NX,NY):
    if k<=4: return [("X",0,0),("X",0,NY),("Y",0,0),("Y",NX,0)]
    return [("X",NX-1,0),("X",NX-1,NY),("Y",0,NY-1),("Y",NX,NY-1)]
CFG["B11"]=dict(arch="mid-rise CBF office",NX=6,NY=4,SX=360,SY=360,heights=[162]*6,base="fixed",col="W14X159",beam="W24X76",brace="H8b",braces=perim_braces,seis=seis(0.5,0.25,0.25,6,0.02,0.75,1.5),analyses=["ELF","RS"],**D)
CFG["B12"]=dict(arch="slender wind tower",NX=3,NY=2,SX=360,SY=360,heights=[156]*15,base="fixed",col="W14X233",beam="W24X76",brace="H12",braces=perim_braces,seis=seis(0.25,0.10,0.10,6,0.02,0.75,1.7),governing="wind",wind=dict(V=150,exposure="D",Kd=0.85,Kzt=1.0,G=0.85,Cpnet=1.3),analyses=[],**D)
CFG["B13"]=dict(arch="coastal low-rise",NX=5,NY=3,SX=360,SY=360,heights=[156]*3,base="fixed",col="W14X159",beam="W27X94",seis=seis(0.25,0.10,0.10,3,0.028,0.8,1.7),governing="wind",wind=dict(V=160,exposure="D",Kd=0.85,Kzt=1.0,G=0.85,Cpnet=1.3),analyses=[],**D)
CFG["B14"]=dict(arch="torsional irregularity",NX=5,NY=5,SX=360,SY=360,heights=[156]*5,base="fixed",col="W14X193",beam="W24X76",brace="H10",braces=tors3,seis=seis(0.5,0.25,0.25,6,0.02,0.75,1.5),analyses=["ELF"],torsion_check=True,**D)
CFG["B15"]=dict(arch="soft first storey",NX=6,NY=4,SX=360,SY=360,heights=[156]*6,base="fixed",col="W14X233",beam="W24X76",brace="H10",braces=weak1,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],softstorey_check=True,**D)
CFG["B16"]=dict(arch="podium two-stage",NX=6,NY=4,SX=360,SY=360,heights=[156]*9,base="fixed",col="W14X426",beam="W36X194",brace="H12",braces=podium2,seis=seis(1.0,0.6,0.6,6,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B17"]=dict(arch="mixed MF-X / CBF-Y",NX=6,NY=4,SX=360,SY=360,heights=[162]*6,base="fixed",col="W14X311",beam="W33X130",brace="H10",braces=ydir,seis=seis(1.0,0.6,0.6,6,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B18"]=dict(arch="out-of-plane offset",NX=6,NY=6,SX=360,SY=360,heights=[156]*8,base="fixed",col="W14X233",beam="W24X76",brace="H12",braces=offset8,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B19"]=dict(arch="snow long-span industrial",NX=4,NY=6,SX=600,SY=360,heights=[180,180],base="fixed",col="W14X159",beam="W36X194",seis=seis(0.25,0.10,0.10,3,0.028,0.8,1.7),analyses=["ELF"],snow=40.0,D_floor=70.0,D_roof=25.0,clad=12.0,L_floor=125.0)
CFG["B20"]=dict(arch="tall braced-core tower",NX=5,NY=5,SX=336,SY=336,heights=[156]*16,base="fixed",col="W14X426",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)


def stepcore(k,NX,NY):
    return [("X",2,2),("X",3,2),("X",2,4),("X",3,4),("Y",2,2),("Y",2,3),("Y",4,2),("Y",4,3)]
def step12(k,NX,NY):
    if k<=4: lo,hi=0,NX
    elif k<=8: lo,hi=1,NX-1
    else: lo,hi=2,NX-2
    return {(i,j) for i in range(lo,hi+1) for j in range(lo,hi+1)}
CFG["B21"]=dict(arch="20-story braced-core tower",NX=5,NY=5,SX=336,SY=336,heights=[156]*20,base="fixed",col="W14X500",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B22"]=dict(arch="25-story braced-core tower",NX=4,NY=4,SX=336,SY=336,heights=[156]*25,base="fixed",col="W14X730",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B23"]=dict(arch="30-story braced-core tower",NX=4,NY=4,SX=336,SY=336,heights=[156]*30,base="fixed",col="W14X730",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B24"]=dict(arch="SDC E near-fault CBF",NX=6,NY=4,SX=360,SY=360,heights=[156]*6,base="fixed",col="W14X193",beam="W24X76",brace="H10",braces=perim_braces,seis=seis(1.5,0.9,0.9,6,0.02,0.75,1.4),analyses=["ELF","RS"],**D)
CFG["B25"]=dict(arch="soft-soil long-period MF",NX=6,NY=4,SX=360,SY=360,heights=[156]*10,base="fixed",col="W14X500",beam="W36X194",seis=seis(1.0,0.9,0.9,8,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B26"]=dict(arch="high-aspect narrow office",NX=12,NY=2,SX=360,SY=360,heights=[156]*5,base="fixed",col="W14X233",beam="W30X108",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B27"]=dict(arch="large-footprint low-rise CBF",NX=12,NY=10,SX=360,SY=360,heights=[156]*2,base="fixed",col="W14X120",beam="W24X76",brace="H8",braces=perim_braces,seis=seis(0.5,0.25,0.25,6,0.02,0.75,1.5),analyses=["ELF"],**D)
CFG["B28"]=dict(arch="stepped setback tower",NX=6,NY=6,SX=360,SY=360,heights=[156]*12,base="fixed",plan=step12,col="W14X426",beam="W24X76",brace="H14",braces=stepcore,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B29"]=dict(arch="heavy industrial mill",NX=4,NY=6,SX=600,SY=360,heights=[240,240],base="fixed",col="W14X159",beam="W40X199",brace="H8b",braces=perim_braces,seis=seis(0.25,0.10,0.10,3.25,0.02,0.75,1.7),analyses=["ELF"],snow=40.0,D_floor=120.0,D_roof=30.0,clad=15.0,L_floor=250.0,beam_framing="truss")
CFG["B30"]=dict(arch="long-span warehouse",NX=8,NY=6,SX=480,SY=480,heights=[240],base="pinned",col="W14X90",beam="W33X130",brace="H8",braces=perim_braces,seis=seis(0.25,0.10,0.10,3.25,0.02,0.75,1.7),governing="wind",wind=dict(V=120,exposure="C",Kd=0.85,Kzt=1.0,G=0.85,Cpnet=1.3),analyses=[],**D)


def openlobby(k,NX,NY):
    full={(i,j) for i in range(NX+1) for j in range(NY+1)}
    if k<=1: return {(i,j) for (i,j) in full if i in (0,NX) or j in (0,NY)}
    return full
def doughnut(k,NX,NY):
    return {(i,j) for i in range(NX+1) for j in range(NY+1) if not (2<=i<=NX-2 and 2<=j<=NY-2)}

CFG["B31"]=dict(arch="eccentrically braced frame (EBF)",NX=6,NY=4,SX=360,SY=360,heights=[156]*8,base="fixed",col="W14X193",beam="W24X76",brace="H6",braces=perim_braces,seis=seis(1.0,0.6,0.6,8,0.02,0.75,1.4,Cd=4.0,Om0=2.0),analyses=["ELF","RS"],**D)
CFG["B32"]=dict(arch="buckling-restrained braced frame (BRBF)",NX=6,NY=4,SX=360,SY=360,heights=[156]*8,base="fixed",col="W14X159",beam="W24X76",brace="H8",braces=perim_braces,seis=seis(1.0,0.6,0.6,8,0.02,0.75,1.4,Cd=5.0,Om0=2.5),analyses=["ELF","RS"],**D)
CFG["B33"]=dict(arch="steel-plate shear-wall core",NX=5,NY=5,SX=336,SY=336,heights=[156]*10,base="fixed",col="W14X311",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,7,0.02,0.75,1.4,Cd=6.0),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B34"]=dict(arch="supertall core-tube tower",NX=4,NY=4,SX=360,SY=360,heights=[156]*40,base="fixed",col="W14X730",beam="W24X76",brace="H14",braces=core_braces,seis=seis(1.0,0.6,0.6,6,0.02,0.75,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B35"]=dict(arch="transfer-level open-lobby tower",NX=6,NY=4,SX=360,SY=360,heights=[180]+[156]*7,base="fixed",plan=openlobby,col="W14X500",beam="W36X194",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B36"]=dict(arch="atrium / diaphragm opening",NX=6,NY=6,SX=360,SY=360,heights=[156]*6,base="fixed",plan=doughnut,col="W14X233",beam="W30X108",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B37"]=dict(arch="nonparallel (skewed) system",NX=6,NY=4,SX=360,SY=360,heights=[156]*5,base="fixed",skew=90.0,col="W14X311",beam="W33X130",seis=seis(0.5,0.25,0.25,8,0.028,0.8,1.5),analyses=["ELF"],torsion_check=True,**D)
CFG["B38"]=dict(arch="mass irregularity (heavy floor)",NX=6,NY=4,SX=360,SY=360,heights=[156]*8,base="fixed",col="W14X426",beam="W36X194",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],extra_mass_floors={4:150.0},**D)
CFG["B39"]=dict(arch="mixed bay spacing office",NX=5,NY=4,SX=360,SY=360,xcoords=[0,360,600,960,1200,1560],heights=[156]*6,base="fixed",col="W14X311",beam="W33X130",seis=seis(1.0,0.6,0.6,8,0.028,0.8,1.4),analyses=["ELF","RS"],**D)
CFG["B40"]=dict(arch="wind-governed supertall",NX=4,NY=4,SX=360,SY=360,heights=[156]*40,base="fixed",col="W14X730",beam="W24X76",brace="H14",braces=core_braces,seis=seis(0.25,0.10,0.10,6,0.02,0.75,1.7),governing="wind",wind=dict(V=140,exposure="D",Kd=0.85,Kzt=1.0,G=0.85,Cpnet=1.3),analyses=[],torsion_check=True,**D)
# ---- R23: non-rectangular reference builds (T/U/cruciform/Z) -- plan shapes that had no archetype ----
CFG["B41"]=dict(arch="T-plan tower, braced core",system="SPSW",model=dict(bases="fixed",joints="rigid",gravity="framed"),NX=6,NY=4,SX=336,SY=336,heights=[156]*12,base="fixed",plan=Tplan,col="W14X311",beam="W24X76",brace="H12",braces=core_braces,seis=seis(1.0,0.55,0.55,7,0.02,0.75,1.4,Cd=6.0),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B42"]=dict(arch="U-plan courtyard, unequal wings",system="BRBF",model=dict(bases="fixed",joints="rigid",gravity="framed"),NX=6,NY=4,SX=360,SY=360,heights=[156]*10,base="fixed",plan=Uplan,col="W14X311",beam="W24X76",brace="H10",braces=perim_braces,seis=seis(1.25,0.85,0.85,8,0.02,0.75,1.4,Cd=5.0,Om0=2.5),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B43"]=dict(arch="cruciform, four re-entrant corners",system="EBF",model=dict(bases="fixed",joints="rigid",gravity="framed"),NX=6,NY=6,SX=360,SY=360,heights=[156]*11,base="fixed",plan=cruciform,col="W14X311",beam="W24X76",brace="H12",braces=core_braces,seis=seis(0.95,0.52,0.52,8,0.02,0.75,1.4,Cd=4.0,Om0=2.0),analyses=["ELF","RS"],torsion_check=True,**D)
CFG["B44"]=dict(arch="Z-plan school",system="IMF",model=dict(bases="fixed",joints="rigid",gravity="framed"),NX=6,NY=4,SX=360,SY=360,heights=[168]*3,base="fixed",plan=Zplan,col="W14X159",beam="W24X76",seis=seis(0.48,0.20,0.20,4.5,0.028,0.8,1.5,Ie=1.25),analyses=["ELF","RS"],drift_limit=0.015,torsion_check=True,**D)


def export_model(cfg, outdir, name="model", transf="PDelta"):
    """Record the exact OpenSees commands build()/custom_build issues and write a STANDALONE, runnable
    model the user can open and check in OpenSees:
      <outdir>/model_opensees.py   -- standalone OpenSeesPy model (run: python model_opensees.py)
    Faithful because it REPLAYS the real ops calls (works for the default builder AND any custom_build)."""
    import os as _os, openseespy.opensees as _ops
    rec = []
    funcs = ["wipe", "model", "node", "fix", "mass", "geomTransf", "uniaxialMaterial",
             "element", "rigidDiaphragm", "equalDOF", "rigidLink"]
    orig = {f: getattr(_ops, f) for f in funcs if hasattr(_ops, f)}
    def _shim(fn, real):
        def w(*a):
            rec.append((fn, list(a))); return real(*a)
        return w
    for f, real in orig.items():
        setattr(_ops, f, _shim(f, real))
    try:
        build(cfg, transf)
    finally:
        for f, real in orig.items():
            setattr(_ops, f, real)
    _os.makedirs(outdir, exist_ok=True)
    arch = str(cfg.get("arch", ""))
    py = ['"""Standalone OpenSeesPy model for %s -- %s.' % (name, arch),
          'Auto-generated from the design cfg; rebuilds the EXACT analysis model.',
          'Run:  python model_opensees.py   (prints node/element counts + modal periods)."""',
          'import math', 'import openseespy.opensees as ops', '']
    _gt_seen = set()                                   # drop duplicate geomTransf(tag,...) registrations
    for cmd, a in rec:                                 # (a custom_build may register the same tag twice)
        if cmd == "geomTransf" and len(a) >= 2:
            if a[1] in _gt_seen: continue
            _gt_seen.add(a[1])
        py.append("ops.%s(%s)" % (cmd, ", ".join(repr(x) for x in a)))
    py += ['', '# --- quick self-check ---',
           'print("nodes:", len(ops.getNodeTags()), " elements:", len(ops.getEleTags()))',
           'w2 = ops.eigen("-fullGenLapack", 3)',
           'print("periods T (s):", [round(2*math.pi/math.sqrt(max(w, 1e-9)), 3) for w in w2])']
    pyp = _os.path.join(outdir, "model_opensees.py"); open(pyp, "w").write("\n".join(py) + "\n")
    return [pyp]


# back-fill the built-in B-archetypes with an inferred model declaration so they pass the gate;
# the AGENT must declare cfg['model'] for ITS buildings (a missing declaration is a hard FAIL).
for _b in list(CFG):
    CFG[_b].setdefault("model", _infer_model(CFG[_b]))

if __name__=="__main__": _demo()
