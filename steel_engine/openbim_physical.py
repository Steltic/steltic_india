"""Physical model of a finished PEB job for openBIM India, built from the job's own records.

`declaration(JOB)` returns the physical declaration that `openbim_handoff.export_handoff` binds to the job;
`python -m steel_engine.openbim_handoff JOB` runs both. Everything comes from the native job:

- the analysis elements and their worklines (viewer_3d.html); the stepped segments of one PEB member become one
  tapered member between the scheduled end depths (design/member_schedule.csv);
- the selected grades and every member and connection check (design/calc_package.json);
- the connection, flange-brace, secondary and crane records (design/cfg_snapshot.json).

Connections that the engine designs with full geometry carry their physical parts:
- portal knees and canopy roots: the extended end plate on the column flange (EP1), its HSFG bolts and the
  bolt holes through the column flange, from cfg['connections']['beam_column'] / ['rafter_splice']['canopy_root'];
- apex joints and rafter splices: the matching pair of end plates (EP1, EP2) and their bolts, from
  cfg['connections']['rafter_splice'][spec_key] of each splice record;
- column bases: the base plate, its holes and the anchor rods, laid out as design/anchor_bolt_plan.svg.
openBIM stops the rafter at the far face of its end plate. Every part carries the typed selection it was built
from (`selection`, each value with a JSON pointer into design/cfg_snapshot.json), so the drawings and the IFC can
be checked against the design. The remaining joints (brace ends, roof-brace ends, gable post heads, gable rafter
shear ends, strut ends) are located with their native records and marked `detailing: delegated`: the engine
selects their components but not their fabrication set-out.
"""
from __future__ import annotations

import csv
import json
import math
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

WI = re.compile(r"^WI(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)$")
LZ = re.compile(r"^LZ(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)X(\d+(?:\.\d+)?)$")
CFS_MATERIAL = "CFS-BY-OTHERS"
PRODUCER = "steltic_india.openbim_physical"
# Connection records the PEB sizer reports as fabricator re-detail items rather than member changes
# (scripts/peb_resize_2026.py REDETAIL_WAIVERS): catalogue-member end connections and beam-end bolt groups.
REDETAIL = (r"^connection 'conn-[a-z_]+-(CHS|SHS|RHS|WPB|NPB|ISA|ISMB)[^']*' / ",
            r"^connection '[^']*' / beam-end shear connection",
            r"^connection '[^']*' / beam-end bolts ",
            r"^connection '[^']*' / IS 800(:20\d\d)? (10|17) / (7|14)\.4 / (12|18): ")
EP_EDGE_MM = 60.0          # end-plate edge beyond the outermost bolt row (peb_autosize.ep_height)
SPLICE_TYPES = {"apex": "apex splice", "rafter_splice": "rafter splice", "canopy_root": "canopy root"}


def _sections():
    try:
        import sections
    except ImportError:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import sections
    return sections


def _catalogue():
    """The IS 808 / IS 1161 rolled catalogue the handoff verifies every native section against."""
    try:
        from openbim_handoff import _catalogue as cat
    except ImportError:
        from .openbim_handoff import _catalogue as cat
    return cat()


def viewer(job):
    text = (Path(job) / "viewer_3d.html").read_text(encoding="utf-8-sig")
    _, marker, tail = text.partition("const DATA = ")
    if not marker:
        raise ValueError("viewer_3d.html has no native JSON frame geometry")
    data, _ = json.JSONDecoder().raw_decode(tail.lstrip())
    return data


def wi_dims(label):
    m = WI.match(label or "")
    if not m:
        return None
    d, b, tf, tw = map(float, m.groups())
    return {"d": d, "b": b, "tw": tw, "tf": tf}


def fmt(v):
    return ("%.1f" % v).rstrip("0").rstrip(".")


def wi_label(d, b, tf, tw):
    return "WI%sX%sX%sX%s" % (fmt(d), fmt(b), fmt(tf), fmt(tw))


def unit(v):
    n = math.sqrt(sum(a * a for a in v))
    return [a / n for a in v]


def sub(a, b):
    return [x - y for x, y in zip(a, b)]


def add(a, b):
    return [x + y for x, y in zip(a, b)]


def mul(a, s):
    return [x * s for x in a]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def r4(p):
    return [round(float(v), 3) for v in p]


def hole_d(d):
    """IS 800 Table 19 standard clearance hole: d + 2 mm up to M24, d + 3 mm above."""
    return float(d) + (2.0 if float(d) <= 24.0 else 3.0)


def ring(center, ax, ay, radius, n=16):
    return [r4(add(center, add(mul(ax, radius * math.cos(2 * math.pi * k / n)),
                               mul(ay, radius * math.sin(2 * math.pi * k / n))))) for k in range(n)]



def _ring_anchor_points(spec, a):
    """A perimeter ring (hr_autosize ring layout: n anchors on each face, corners shared, 4n - 4 in total) as
    (across, along f) points: faces at +-f_mm with n anchors from -f_y to +f_y and faces at +-f_y_mm with n anchors
    from -f to +f.  None unless the layout is a ring whose point count matches n_total."""
    n = int(a.get("n_per_row") or 0)
    if a.get("f_y_mm") is None or a.get("f_mm") is None or n < 2:
        return None
    if spec.get("layout") != "ring" and "ring" not in str(a.get("note") or ""):
        return None
    f, fy = float(a["f_mm"]), float(a["f_y_mm"])
    lin = lambda h: [-h + 2.0 * h * i / (n - 1) for i in range(n)]
    pts = []
    for q in [(u, s * f) for s in (-1, 1) for u in lin(fy)] + [(s * fy, v) for s in (-1, 1) for v in lin(f)]:
        if not any(abs(q[0] - r[0]) < 1.0 and abs(q[1] - r[1]) < 1.0 for r in pts):
            pts.append(q)
    return pts if len(pts) == int(a.get("n_total") or len(pts)) else None

class Builder:
    def __init__(self, job, title=None):
        self.job = Path(job)
        self.v = viewer(self.job)
        self.nodes = {int(k): [float(c) for c in v] for k, v in self.v["nodes"].items()}
        self.sched = {int(r["ele_tag"]): r for r in csv.DictReader(
            (self.job / "design/member_schedule.csv").open(encoding="utf-8-sig", newline=""))}
        self.calc = json.loads((self.job / "design/calc_package.json").read_text(encoding="utf-8-sig"))
        self.snap = json.loads((self.job / "design/cfg_snapshot.json").read_text(encoding="utf-8-sig"))
        self.name = self.snap.get("name") or self.job.name
        self.title = title or self.name
        self.data = {"schema_version": "1.0", "materials": {}, "profiles": {}, "members": [], "panels": [],
                     "connections": [], "checks": [], "assumptions": [], "units": [], "separation_joints": []}
        self.grade = self._grades()
        self.member_of = {}           # element tag -> physical member id
        self.rows = {}                # physical member id -> row
        self.ends = {}                # physical member id -> (start node, end node)
        self.redetail = []
        self.node_members = defaultdict(set)
        self.plated = set()           # (member id, node) ends stopped by an end plate (openBIM derives the fit)
        self.post_tops = {}           # (column id, node) -> splice joint the column stops under
        self.stops = {}               # (member id, node) -> (point, inward, joint): rolled end-plate stops
        self.counts = defaultdict(int)
        # a PEB job has stepped PEB members in its schedule; any other single-unit job is a rolled HR job
        self.peb = any((r.get("peb_member") or "").strip() for r in self.sched.values())
        self.cat = _catalogue()
        if self.snap.get("custom_sections"):
            # the job's own sections (welded / tapered PEB, rolled custom): the column base layout reads them
            _sections().register_custom_sections(self.snap)

    # ------------------------------------------------------------------ records
    def _grades(self):
        g = {}
        for m in self.calc.get("members", []):
            i = m.get("inputs", {})
            if i.get("grade"):
                g[(i.get("role"), i.get("section"))] = i["grade"]
        return g

    def material(self, grade):
        key = re.sub(r"[^A-Za-z0-9]", "", grade).upper()
        if key not in self.data["materials"]:
            std = "IS 1161:2014" if key.startswith("YST") else "IS 2062:2011"
            self.data["materials"][key] = {"grade": grade, "standard": std}
        return key

    def bolt_material(self, grade, kind="HSFG"):
        key = "BOLT-%s" % re.sub(r"[^A-Za-z0-9]", "", str(grade)).upper()
        std = "IS 3757 / IS 4000 (HSFG)" if kind == "HSFG" else "IS 1367"
        self.data["materials"].setdefault(key, {"grade": "%s %s" % (grade, kind), "standard": std})
        return key

    def profile(self, label, dims=None, family="I"):
        if label in self.data["profiles"]:
            return label
        if dims is None:
            dims = wi_dims(label)
        if dims is None and not self.peb:
            if label in self.cat:
                family, dims = self.cat[label]
                dims = dict(dims)
            else:
                custom = self.custom_profile(label)
                if custom:
                    self.data["profiles"][label] = custom
                    return label
        if dims is not None:
            self.data["profiles"][label] = {"family": family, "dimensions_mm": dims}
        return label

    def custom_profile(self, label):
        """Profile of a section the job registered itself (cfg custom sections): double angles as two L contours
        back to back on the gusset gap, welded I and box sections from their plates."""
        try:
            s = _sections().props(label)
        except Exception:
            return None
        typ = str(s.get("section_type") or "")
        if typ == "double_angle":
            g = float(s.get("gap_mm") or 0.0)
            leg_d, leg_b, t = float(s["leg_connected_mm"]), float(s["leg_outstanding_mm"]), float(s["t_mm"])
            # connected legs back to back against the gusset (local Y, in the truss plane), outstanding legs at the
            # top (local X, across the truss plane)
            top = leg_d / 2.0
            right = [[g / 2, -top], [g / 2 + t, -top], [g / 2 + t, top - t], [g / 2 + leg_b, top - t],
                     [g / 2 + leg_b, top], [g / 2, top]]
            left = [[-x, y] for x, y in right][::-1]
            return {"family": "POLYGON", "contours_mm": [left, right], "holes_mm": [[], []],
                    "dimensions_mm": {"d": leg_d, "b": 2 * leg_b + g, "t": t, "gap": g},
                    "description": "%s: two %s back to back on a %g mm gusset" % (label, s["component"], g)}
        if typ.lower() == "box" and s.get("tf") and s.get("tw"):
            return {"family": "RHS", "dimensions_mm": {"d": float(s["d"]), "b": float(s["bf"]),
                                                       "tw": float(s["tw"]), "tf": float(s["tf"])}}
        if s.get("tf") and s.get("tw") and s.get("bf") and str(s.get("Type")) == "WELDED_I":
            return {"family": "I", "dimensions_mm": {"d": float(s["d"]), "b": float(s["bf"]),
                                                     "tw": float(s["tw"]), "tf": float(s["tf"])}}
        return None

    def idims(self, label):
        """d, b, tf, tw (mm) of an I or channel profile: declared, welded label, or the native section table."""
        d = (self.data["profiles"].get(label) or {}).get("dimensions_mm") or {}
        if d.get("d") and d.get("tf") and d.get("tw"):
            return {"d": float(d["d"]), "b": float(d.get("b", d["d"])), "tf": float(d["tf"]), "tw": float(d["tw"])}
        w = wi_dims(label)
        if w:
            return w
        s = _sections().props(label)
        return {"d": float(s["d"]), "b": float(s.get("bf") or s["d"]), "tf": float(s.get("tf") or 0.0),
                "tw": float(s.get("tw") or 0.0)}

    def spec(self, kind, section, role=None):
        """(key, spec) of cfg['connections'][kind] for a section, in the engine's lookup order
        (india_connection_design.spec_for)."""
        specs = (self.snap.get("connections") or {}).get(kind) or {}
        for key in ("%s:%s" % (role, section), section, role, "default"):
            if key in specs and isinstance(specs[key], dict):
                return key, specs[key]
        return None, None

    # ------------------------------------------------------------------ members
    def role(self, e):
        r = e.get("role") or e.get("type")
        sec = e["sec"]
        if not self.peb:
            if e["type"] == "column":
                return "column"
            if e["type"] == "brace" or r == "brace":
                return "brace"
            return "beam"
        if e["type"] == "column":
            return "column"
        if e["type"] == "brace" or r == "brace":
            return "brace"
        if r == "roof":
            if not sec.startswith(("WI", "TI", "WPB", "NPB", "MB", "HB", "UB")):
                return "roof brace"
            a, b = self.nodes[e["n"][0]], self.nodes[e["n"][-1]]
            # frames lie on lines of constant X: a roof I member along X is an eave or roof beam, not a rafter
            return "roof beam" if abs(unit(sub(b, a))[0]) > 0.99 else "rafter"
        return str(r)

    def chain(self, tags):
        els = {t: self.el[t] for t in tags}
        starts = {e["n"][0]: t for t, e in els.items()}
        ends = {e["n"][1] for e in els.values()}
        first = [t for t, e in els.items() if e["n"][0] not in ends]
        if len(first) != 1:
            return None
        out, t = [], first[0]
        while t is not None:
            out.append(t)
            t = starts.get(els[t]["n"][1])
            if t in out:
                return None
        return out if len(out) == len(tags) else None

    def members(self):
        self.el = {int(e["tag"]): e for e in self.v["elements"]}
        if not self.peb:
            return self.members_rolled()
        groups = defaultdict(list)
        for t, e in self.el.items():
            pm = (self.sched.get(t) or {}).get("peb_member") or ""
            groups[pm or "E%d" % t].append(t)
        for key, tags in sorted(groups.items(), key=lambda kv: min(kv[1])):
            order = self.chain(tags) if len(tags) > 1 else tags
            ok = order is not None
            if ok and len(order) > 1:
                dims = [wi_dims(self.el[t]["sec"]) for t in order]
                ok = all(dims) and len({(d["b"], d["tf"], d["tw"]) for d in dims}) == 1 \
                    and len({self.role(self.el[t]) for t in order}) == 1
            if ok:
                self.add_member(key, order)
            else:
                for t in tags:
                    self.add_member("E%d" % t, [t])

    def add_member(self, key, order):
        e0, e1 = self.el[order[0]], self.el[order[-1]]
        a, b = self.nodes[e0["n"][0]], self.nodes[e1["n"][1]]
        role = self.role(e0)
        if role == "rafter" and re.match(r"^K\d", key):
            role = "canopy"
        grades = {self.grade.get((self.el[t].get("role") or self.el[t]["type"], self.el[t]["sec"])) for t in order} - {None}
        if len(grades) > 1:
            raise ValueError("%s: several native grades %s" % (key, grades))
        grade = next(iter(grades)) if grades else self.snap.get("steel_grade", "E350")
        row = {"id": key, "role": role, "material": self.material(grade), "start": r4(a), "end": r4(b)}
        s0 = self.sched.get(order[0]) or {}
        s1 = self.sched.get(order[-1]) or {}
        if len(order) == 1:
            sec = e0["sec"]
            row["profile"] = self.profile(sec)
            row["source_element"] = {"unit": "Main", "tag": order[0], "source_profile": sec}
        else:
            d = wi_dims(e0["sec"])
            d0, d1 = float(s0["start_depth_mm"]), float(s1["end_depth_mm"])
            p0 = wi_label(d0, d["b"], d["tf"], d["tw"])
            p1 = wi_label(d1, d["b"], d["tf"], d["tw"])
            row["profile"] = self.profile(p0, dict(d, d=d0))
            if p1 != p0:
                row["end_profile"] = self.profile(p1, dict(d, d=d1))
            row["source_elements"] = [{"unit": "Main", "tag": t, "source_profile": self.el[t]["sec"]} for t in order]
            row["description"] = "%s, stepped in the analysis as %d segments" % (key, len(order))
        if e0["type"] == "column" and e0.get("wd") == "X":
            row["ref_direction"] = [0, 1, 0]         # web in the X-Z plane: flange width along Y
        if e0["type"] == "column" and e0.get("wd") == "Y":
            row["ref_direction"] = [1, 0, 0]
        checks = self.member_checks(order)
        if checks:
            row["checks"] = checks
        self.data["members"].append(row)
        self.rows[key] = row
        self.ends[key] = (e0["n"][0], e1["n"][1])
        for t in order:
            self.member_of[t] = key
            for n in self.el[t]["n"]:
                self.node_members[n].add(key)

    def end_rel(self, t, n):
        """'pinned' or 'fixed' at node n of beam element t (viewer rel 'start-end'), None when not recorded."""
        e = self.el[t]
        rel = str(e.get("rel") or "")
        if "-" not in rel:
            return None
        a, b = rel.split("-", 1)
        return a if e["n"][0] == n else b

    def members_rolled(self):
        """A rolled job: collinear analysis elements of one section and role become one physical member -- columns
        through every storey node, beams through nodes without a column or a release, one brace of an X pair
        through its crossing node. Section changes and the other joints end the members."""
        at = defaultdict(list)
        for t, e in self.el.items():
            for n in (e["n"][0], e["n"][-1]):
                at[n].append(t)
        into = lambda t, n: unit(sub(self.nodes[self.el[t]["n"][-1] if self.el[t]["n"][0] == n else self.el[t]["n"][0]],
                                     self.nodes[n]))
        link = {}
        for n, ts in at.items():
            ts = sorted(ts)
            has_col = any(self.el[t]["type"] == "column" for t in ts)
            pairs = []
            for i, a in enumerate(ts):
                for b in ts[i + 1:]:
                    ea, eb = self.el[a], self.el[b]
                    if ea["sec"] != eb["sec"] or ea["type"] != eb["type"] or ea.get("role") != eb.get("role"):
                        continue
                    if dot(into(a, n), into(b, n)) > -0.9999:
                        continue
                    if ea["type"] == "column" and ea.get("wd") != eb.get("wd"):
                        continue
                    if ea["type"] != "column" and (has_col or "pinned" in (self.end_rel(a, n), self.end_rel(b, n))):
                        continue
                    pairs.append((a, b))
            cols = [p for p in pairs if self.el[p[0]]["type"] == "column"]
            rest = [p for p in pairs if self.el[p[0]]["type"] != "column"]
            # one member continues through a node: the deepest section, then the lowest tag
            rest.sort(key=lambda p: (-self.idims(self.el[p[0]]["sec"])["d"] if self.el[p[0]]["type"] == "beam" else 0, p))
            for a, b in cols + rest[:1]:
                link[(a, n)], link[(b, n)] = b, a
        seen = set()
        for t in sorted(self.el):
            if t in seen:
                continue
            seen.add(t)
            e = self.el[t]

            def walk(t0, n):
                out = []
                while (t0, n) in link and link[(t0, n)] not in seen:
                    t1 = link[(t0, n)]
                    seen.add(t1)
                    e1 = self.el[t1]
                    n = e1["n"][-1] if e1["n"][0] == n else e1["n"][0]
                    out.append((t1, n))
                    t0 = t1
                return out, n

            back, na = walk(t, e["n"][0])
            fwd, nb = walk(t, e["n"][-1])
            order = [x for x, _ in reversed(back)] + [t] + [x for x, _ in fwd]
            self.add_rolled(order, na, nb)

    def add_rolled(self, order, na, nb):
        e0 = self.el[order[0]]
        key = "E%d" % min(order)
        role = self.role(e0)
        sec = e0["sec"]
        grades = {self.grade.get((self.el[t].get("role") or self.el[t]["type"], sec)) for t in order} - {None}
        if len(grades) > 1:
            raise ValueError("%s: several native grades %s" % (key, grades))
        grade = next(iter(grades)) if grades else self.snap.get("steel_grade", "E250")
        a, b = self.nodes[na], self.nodes[nb]
        if e0["type"] == "column" and a[2] > b[2]:
            na, nb, a, b = nb, na, b, a                  # columns run upwards
        row = {"id": key, "role": role, "material": self.material(grade), "start": r4(a), "end": r4(b),
               "profile": self.profile(sec)}
        if len(order) == 1:
            row["source_element"] = {"unit": "Main", "tag": order[0], "source_profile": sec}
        else:
            row["source_elements"] = [{"unit": "Main", "tag": t, "source_profile": sec} for t in order]
            row["description"] = "%s %s, continuous over %d analysis elements" % (role, sec, len(order))
        if e0["type"] == "column" and e0.get("wd") == "X":
            row["ref_direction"] = [0, 1, 0]
        if e0["type"] == "column" and e0.get("wd") == "Y":
            row["ref_direction"] = [1, 0, 0]
        if role == "brace" and "perpendicular" in str(self.snap.get("brace_orientation") or "")                 and (self.data["profiles"].get(sec) or {}).get("family") == "I":
            u = unit(sub(b, a))
            nrm = cross(u, [0.0, 0.0, 1.0])
            if math.sqrt(dot(nrm, nrm)) > 1e-6:
                row["ref_direction"] = r4(cross(unit(nrm), u))      # web normal to the frame plane
        checks = self.member_checks(order)
        if checks:
            row["checks"] = checks
        self.data["members"].append(row)
        self.rows[key] = row
        self.ends[key] = (na, nb)
        for t in order:
            self.member_of[t] = key
            for n in self.el[t]["n"]:
                self.node_members[n].add(key)

    def member_checks(self, order):
        keys = {(self.el[t].get("role") or self.el[t]["type"], self.el[t]["sec"]) for t in order}
        return [self.cmap[k] for k in sorted(keys, key=str) if k in self.cmap]

    def checks(self):
        self.cmap = {}
        for i, m in enumerate(self.calc.get("members", []), 1):
            inp = m.get("inputs", {})
            dc = m.get("DC")
            failed = any(c.get("ok") is False for c in m.get("checks", []))
            status = "fail" if failed or (isinstance(dc, (int, float)) and dc > 1.0 + 1e-9) else \
                "pass" if isinstance(dc, (int, float)) else "review"
            cid = "M%d" % i
            row = {"id": cid, "description": "%s %s: %s" % (inp.get("role"), inp.get("section"),
                                                           m.get("governing_check") or m.get("limit_state") or m["id"]),
                   "status": status, "reference": "steltic_india native calculation package (%s)" % m["id"]}
            if isinstance(dc, (int, float)) and math.isfinite(dc) and dc >= 0:
                row["utilization"] = round(float(dc), 4)
            self.data["checks"].append(row)
            self.cmap[(inp.get("role"), inp.get("section"))] = cid
        self.conn_checks = {}
        for i, c in enumerate(self.calc.get("connections", []), 1):
            dc = c.get("DC")
            failed = any(x.get("ok") is False for x in (c.get("checks") or []) if isinstance(x, dict))
            status = "fail" if failed or (isinstance(dc, (int, float)) and dc > 1.0 + 1e-9) else \
                "pass" if isinstance(dc, (int, float)) else "review"
            cid = "J%d" % i
            text = "connection '%s' / %s" % (c["id"], c.get("governing_check") or "")
            redetail = status == "fail" and any(re.search(p, text) for p in REDETAIL)
            if redetail:
                status = "review"
                self.redetail.append("%s (D/C %.3f)" % (text, dc if isinstance(dc, (int, float)) else float("nan")))
            row = {"id": cid, "description": ("Re-detail item for the fabricator: " if redetail else "") +
                   "%s: %s" % (c["id"], c.get("governing_check") or c.get("type") or ""),
                   "status": status, "reference": str(c.get("clause") or c.get("cited") or "steltic_india native connection record")}
            if isinstance(dc, (int, float)) and math.isfinite(dc) and dc >= 0:
                row["utilization"] = round(float(dc), 4)
            self.data["checks"].append(row)
            self.conn_checks[c["id"]] = (cid, c)

    # ------------------------------------------------------------------ secondaries (by others, positioned)
    def secondaries(self):
        if not self.peb and not self.snap.get("peb_secondary"):
            return
        sec = {s["kind"]: s["section"] for s in self.snap.get("peb_secondary") or [] if s.get("kind") in ("purlin", "girt")}
        fb = self.snap.get("flange_braces") or {}
        planes = self.snap.get("roof_planes") or []
        nx, ny, sx, sy = int(self.snap["NX"]), int(self.snap["NY"]), float(self.snap["SX"]), float(self.snap["SY"])
        self.data["materials"][CFS_MATERIAL] = {"grade": "Cold-formed (design by others)",
                                                "standard": "IS 801 / IS 811, supplier design"}
        n = 0
        if sec.get("purlin") and planes and fb.get("rafter", {}).get("purlins_mm") and LZ.match(sec["purlin"]):
            lab = sec["purlin"]
            d, b, lip, t = map(float, LZ.match(lab).groups())
            self.profile(lab, {"d": d, "b": b, "t": t, "lip": lip}, "Z")
            for plane in planes:
                if plane.get("axis") != "Y":
                    continue
                y0, y1 = plane["eave_coords_mm"]
                yr, ze, zr = plane["ridge_coord_mm"], plane["eave_z_mm"], plane["ridge_z_mm"]
                for ye in (y0, y1):
                    span = yr - ye
                    dirn = unit([0, span, zr - ze])                # up-slope
                    for s in fb["rafter"]["purlins_mm"]:
                        if s >= abs(span) - 1:
                            continue
                        y = ye + math.copysign(s, span)
                        z = ze + (zr - ze) * s / abs(span)
                        nvec = unit([0, -(zr - ze) * math.copysign(1, span), abs(span)])   # roof normal, upward
                        for i in range(nx):
                            xa, xb = i * sx, (i + 1) * sx
                            depth = max(self.rafter_depth(xx, y + dy) for xx in (xa, xb) for dy in (-b, 0.0, b))
                            off = depth / 2 + d / 2
                            p0 = add([xa, y, z], mul(nvec, off))
                            p1 = add([xb, y, z], mul(nvec, off))
                            n += 1
                            self.data["members"].append({
                                "id": "PUR-%d" % n, "role": "purlin", "profile": lab, "material": CFS_MATERIAL,
                                "start": r4(p0), "end": r4(p1), "ref_direction": r4(dirn),
                                "description": "Purlin %s, design by others (positioned only)" % lab})
        g = 0
        skipped = []
        if sec.get("girt") and fb.get("column", {}).get("girts_mm") and LZ.match(sec["girt"]):
            lab = sec["girt"]
            d, b, lip, t = map(float, LZ.match(lab).groups())
            self.profile(lab, {"d": d, "b": b, "t": t, "lip": lip}, "Z")
            width = ny * sy
            for yw, out in ((0.0, -1.0), (width, 1.0)):
                for z in fb["column"]["girts_mm"]:
                    hits = [r for r in self.rows.values() if r["role"] == "canopy" and abs(r["start"][1] - yw) < 1
                            and abs(r["start"][2] - z) < self.dims(r["profile"])[0] + b + 1]
                    if hits:
                        skipped.append("%g mm on y = %g" % (z, yw))
                        continue
                    for i in range(nx):
                        xa, xb = i * sx, (i + 1) * sx
                        depth = max(self.column_depth(xx, yw, z + dz) for xx in (xa, xb) for dz in (-b, 0.0, b))
                        y = yw + out * (depth / 2 + d / 2)
                        g += 1
                        self.data["members"].append({
                            "id": "GIRT-%d" % g, "role": "girt", "profile": lab, "material": CFS_MATERIAL,
                            "start": r4([xa, y, z]), "end": r4([xb, y, z]), "ref_direction": [0, 0, 1],
                            "description": "Side-wall girt %s, design by others (positioned only)" % lab})
        if g and skipped:
            self.data["assumptions"].append("The girt course at %s is left out where the canopy cantilevers frame "
                                            "into the wall (canopy eave member by the cladding detail)." % ", ".join(skipped))
        if n or g:
            self.data["assumptions"].append(
                "Purlins (%d bay lengths) and side-wall girts (%d) are positioned at the native flange-brace stations "
                "only. Their design, laps, cleats and the gable-wall girts are by others, as recorded in the native job."
                % (n, g))

    def runway(self):
        """Crane runway girders from the native crane record (design: calc_package gantry_girder)."""
        cr = self.snap.get("crane") or {}
        if not cr.get("gantry_section") or cr.get("span_axis", "Y") != "Y" or (self.peb and not wi_dims(cr["gantry_section"])):
            return
        lab = cr["gantry_section"]
        self.profile(lab)
        d = self.idims(lab)["d"]
        mat = self.material(cr.get("gantry_grade") or "E250 B0")
        xs_, ys_ = self.grid_coords()
        nx, ny, sx, sy = len(xs_) - 1, len(ys_) - 1, xs_[1] - xs_[0], ys_[1] - ys_[0]
        ecc, top = float(cr.get("bracket_eccentricity_mm") or 750.0), float(cr["rail_height_mm"])
        g = self.calc.get("gantry_girder") or {}
        cid = None
        dc = g.get("DC") or max([c.get("dc") or 0 for c in g.get("checks") or [] if isinstance(c, dict)] or [0]) or None
        if g:
            cid = "CRANE-GIRDER"
            row = {"id": cid, "description": "Crane runway girder %s: %s" % (lab, g.get("governing_check") or "native gantry checks"),
                   "status": "pass" if dc is not None and dc <= 1.0 else "review",
                   "reference": "steltic_india native calculation package (gantry_girder)"}
            if dc is not None:
                row["utilization"] = round(float(dc), 4)
            self.data["checks"].append(row)
        # the analysis model carries each girder span as a pinned strut on the column line at rail level: draw it as
        # the girder it is, bound to that element and moved by the bracket eccentricity to the rail line (offset_mm)
        wall = {ys_[0]: ecc, ys_[-1]: -ecc}
        native = []
        for key, r in self.rows.items():
            a, b = r["start"], r["end"]
            if (r.get("profile") == lab and "source_element" in r and abs(a[1] - b[1]) < 1 and abs(a[2] - b[2]) < 1
                    and abs(a[0] - b[0]) > 1 and abs(a[2] - top) < 1 and any(abs(a[1] - y) < 1 for y in wall)):
                native.append(key)
        for key in sorted(native, key=lambda k: (self.rows[k]["start"][1], min(self.rows[k]["start"][0], self.rows[k]["end"][0]))):
            r = self.rows[key]
            dy = next(v for y, v in wall.items() if abs(r["start"][1] - y) < 1)
            off = [0.0, dy, -d / 2]
            r.update(role="crane runway girder", start=r4(add(r["start"], off)), end=r4(add(r["end"], off)),
                     description="Runway girder %s, simply supported on the column brackets (native element %s, "
                                 "modelled on the column line as the crane-level strut)" % (lab, key))
            r["source_element"]["offset_mm"] = off
            if cid:
                r["checks"] = list(r.get("checks", [])) + [cid]
            # off the column line: not a member of the column-line joints, no end fit at the column
            for n in self.ends.pop(key):
                self.node_members[n].discard(key)
        if native:
            self.data["assumptions"].append(
                "Crane runway girders %s (%s): the %d native girder spans (pinned crane-level struts on the column "
                "lines in the analysis) are drawn on the rail line, %g mm from the column worklines, top of girder at "
                "the native rail level %g mm (rail and its depth not modelled). The column brackets, rail clips and "
                "stops are not in the native model and are not drawn." % (lab, cr.get("gantry_grade"), len(native), ecc, top))
            return
        for side, y in (("L", ecc), ("R", ny * sy - ecc)):
            for i in range(nx):
                r = {"id": "RWG-%s%d" % (side, i + 1), "role": "crane runway girder", "profile": lab, "material": mat,
                     "start": r4([i * sx, y, top - d / 2]), "end": r4([(i + 1) * sx, y, top - d / 2]),
                     "description": "Runway girder %s, simply supported on the column bracket" % lab}
                if cid:
                    r["checks"] = [cid]
                self.data["members"].append(r)
        self.data["assumptions"].append(
            "Crane runway girders %s (%s) are placed from the native crane record at %g mm from the column worklines, "
            "top of girder at the native rail level %g mm (rail and its depth not modelled). The column brackets, "
            "rail clips and stops are not in the native model and are not drawn." % (lab, cr.get("gantry_grade"), ecc, top))

    def _at(self, x, y, z=None, kind="beam"):
        """Depth (mm) of the physical I member of this kind at the point (x, y[, z]); tapered members interpolated
        between their end depths, plus 1 mm of clearance."""
        best = 0.0
        for r in self.data["members"]:
            if r["role"] not in (("rafter",) if kind == "beam" else ("column",)) or r["id"] not in self.rows:
                continue
            a, b = r["start"], r["end"]
            p0 = self.data["profiles"].get(r["profile"], {}).get("dimensions_mm", {})
            p1 = self.data["profiles"].get(r.get("end_profile") or r["profile"], {}).get("dimensions_mm", {})
            if "d" not in p0 or "b" not in p0:
                continue
            if kind == "beam":
                if abs(a[0] - x) > 1 or abs(b[0] - x) > 1 or abs(b[1] - a[1]) < 1:
                    continue
                f = (y - a[1]) / (b[1] - a[1])
            else:
                if abs(a[0] - x) > 1 or abs(a[1] - y) > 1 or abs(b[2] - a[2]) < 1:
                    continue
                f = (z - a[2]) / (b[2] - a[2])
            if -1e-6 <= f <= 1 + 1e-6:
                best = max(best, p0["d"] + (p1.get("d", p0["d"]) - p0["d"]) * f)
        return best + 1.0 if best else 0.0

    def rafter_depth(self, x, y):
        return self._at(x, y, kind="beam")

    def column_depth(self, x, y, z):
        return self._at(x, y, z, kind="column")

    # ------------------------------------------------------------------ geometry of a member at a node
    def dims(self, label):
        """(half depth along local Y, half width along local X, circumscribed radius) of a profile."""
        p = self.data["profiles"].get(label)
        if p and p.get("dimensions_mm", {}).get("d"):
            d = p["dimensions_mm"]
            return d["d"] / 2, d.get("b", d["d"]) / 2, math.hypot(d["d"], d.get("b", d["d"])) / 2
        s = _sections().props(label)
        if s["section_type"] == "CHS":
            return s["d"] / 2, s["d"] / 2, s["d"] / 2
        return s["d"] / 2, s["bf"] / 2, math.hypot(s["d"], s["bf"]) / 2

    def frame_of(self, mid):
        """(axis, local X = section width, local Y = section depth) as openBIM's geometry.frame places it."""
        r = self.rows[mid]
        u = unit(sub(r["end"], r["start"]))
        if abs(u[2]) > 0.999:
            X = r.get("ref_direction") or [1, 0, 0]
        elif r.get("ref_direction") and not self.peb:
            ref = r["ref_direction"]
            X = unit(sub(ref, mul(u, dot(ref, u))))
            return u, X, cross(u, X)                 # as openBIM's geometry.frame places it
        else:
            X = unit([-u[1], u[0], 0.0])
        Y = cross(u, X)
        if Y[2] < 0:
            X, Y = mul(X, -1), mul(Y, -1)
        return u, X, Y

    def half_at(self, mid, n):
        """Half dimensions of member mid at node n (tapered: interpolated depth)."""
        r = self.rows[mid]
        h0, w0, R0 = self.dims(r["profile"])
        h1, w1, R1 = self.dims(r.get("end_profile") or r["profile"])
        p = self.nodes[n]
        L = math.dist(r["start"], r["end"])
        f = max(0.0, min(1.0, math.dist(r["start"], p) / L)) if L else 0.0
        return h0 + (h1 - h0) * f, w0 + (w1 - w0) * f, R0 + (R1 - R0) * f

    def face_profile(self, mid, n):
        """Profile label of member mid at its end node n."""
        r = self.rows[mid]
        return r["profile"] if n == self.ends[mid][0] else (r.get("end_profile") or r["profile"])

    def run(self, mid, n):
        """Unit vector from end node n into member mid."""
        a, b = self.ends[mid]
        return unit(sub(self.nodes[b if a == n else a], self.nodes[n]))

    # ------------------------------------------------------------------ end plates
    @staticmethod
    def row_offsets(ep, symmetric, hf=None):
        """Bolt-row offsets from the member mid-depth (mm, perpendicular to the member axis). The engine's rows are
        lever arms from the compression flange centroid (hf = d - tf between flange centroids, the sizer's hf_mm);
        a symmetric joint mirrors them for the other sign."""
        hf = float(ep.get("hf_mm") or hf)
        s = [float(r["h_mm"]) - hf / 2.0 for r in ep["rows"]]
        if symmetric:
            s += [-v for v in s]
        out = []
        for v in sorted(s):
            if not out or abs(v - out[-1]) > 0.5:
                out.append(v)
        return out

    def end_plate(self, joint, mid, n, F, nrm, spec, ptr, plate_id, through=0.0, bore_host=None):
        """One end plate of member mid at node n: its outline on the plane through F with normal nrm (pointing into
        the member), extruded by its thickness along nrm, with its bolt holes. Returns (plate, bolt points)."""
        ep = spec["end_plate"]
        t = float(ep["t_plate_mm"])
        d_b = float(ep["d_mm"])
        b_plate = float(spec.get("plate_b_mm") or self.idims(self.face_profile(mid, n))["b"] + 50.0)
        gauge = float(spec.get("gauge_mm") or (120.0 if d_b >= 30 else 110.0))
        u, X, Y = self.frame_of(mid)
        p = self.nodes[n]
        run = self.run(mid, n)
        # workline point on the plate face and the plate's in-plane depth direction
        W = add(p, mul(run, dot(sub(F, p), nrm) / dot(run, nrm)))
        e = unit(sub(Y, mul(nrm, dot(Y, nrm))))
        w = unit(cross(nrm, e))
        k = dot(Y, e)                       # perpendicular offset s sits at s / k along the plate
        fd = self.idims(self.face_profile(mid, n))
        dface = fd["d"]
        offs = self.row_offsets(ep, bool(spec.get("symmetric")), fd["d"] - fd["tf"])
        lo = min(-dface / 2.0, min(offs) - EP_EDGE_MM) / k
        hi = max(dface / 2.0, max(offs) + EP_EDGE_MM) / k
        corners = [add(W, add(mul(e, lo), mul(w, -b_plate / 2))), add(W, add(mul(e, lo), mul(w, b_plate / 2))),
                   add(W, add(mul(e, hi), mul(w, b_plate / 2))), add(W, add(mul(e, hi), mul(w, -b_plate / 2)))]
        # the outline's right-hand normal must be nrm (the plate is extruded along it, into the member)
        if dot(cross(sub(corners[1], corners[0]), sub(corners[2], corners[1])), nrm) < 0:
            corners = corners[::-1]
        bolts = [add(W, add(mul(e, s / k), mul(w, sgn * gauge / 2.0))) for s in offs for sgn in (-1, 1)]
        holes = [ring(c, e, w, hole_d(d_b) / 2.0) for c in bolts]
        grade = ep.get("plate_grade") or "E250"
        plate = {"id": plate_id, "kind": "plate", "material": self.material(grade), "outline": [r4(c) for c in corners],
                 "thickness_mm": t, "openings": holes,
                 "selection": [
                     {"role": "end plate", "field": "thickness_mm", "value": t, "unit": "mm",
                      "source": ptr + "/end_plate/t_plate_mm", "parts": [plate_id]},
                     {"role": "end plate", "field": "width_mm", "value": b_plate, "unit": "mm", "source": ptr + "/plate_b_mm",
                      "parts": [plate_id]},
                     {"role": "end plate", "field": "grade", "value": grade, "unit": "enum",
                      "source": ptr + "/end_plate/plate_grade", "parts": [plate_id]}]}
        return plate, bolts, (e, w, k, W, lo, hi, gauge, offs)

    def bolts(self, joint, pts, nrm, a_mm, b_mm, ep, ptr):
        d_b = float(ep["d_mm"])
        mat = self.bolt_material(ep.get("grade", "10.9"), ep.get("bolt_type", "HSFG"))
        out = []
        for i, c in enumerate(pts, 1):
            out.append({"id": "%s-B%d" % (joint["id"], i), "kind": "bolt", "material": mat,
                        "start": r4(add(c, mul(nrm, -a_mm))), "end": r4(add(c, mul(nrm, b_mm))), "diameter_mm": d_b})
        ids = [b["id"] for b in out]
        sel = [{"role": "bolt", "field": "count", "value": len(pts), "unit": "count", "source": ptr + "/end_plate/rows",
                "derivation": "2 bolts per row on %d rows (the engine's rows, mirrored for a symmetric joint)"
                % (len(pts) // 2), "parts": ids},
               {"role": "bolt", "field": "diameter_mm", "value": d_b, "unit": "mm", "source": ptr + "/end_plate/d_mm",
                "parts": ids},
               {"role": "bolt", "field": "grade", "value": str(ep.get("grade", "10.9")), "unit": "enum",
                "source": ptr + "/end_plate/grade", "parts": ids}]
        return out, sel

    def column_face(self, col, raf, n):
        """Point on the column flange face that the rafter at node n frames into, and the face normal (into the
        rafter)."""
        run = self.run(raf, n)
        _, X, Y = self.frame_of(col)
        hy, hx, _ = self.half_at(col, n)
        best = None
        for F_, h in ((X, hx), (Y, hy)):
            a = dot(run, F_)
            if abs(a) > 1e-6 and (best is None or h / abs(a) < best[0]):
                best = (h / abs(a), mul(F_, math.copysign(1, a)), h, F_ is X)
        _, nrm, h, flange_is_x = best
        F = add(self.nodes[n], mul(nrm, h))
        if not flange_is_x:
            # openBIM tapers the depth symmetrically about the workline: the flange face slopes with the taper
            nrm = self.depth_face_normal(col, nrm)
        return F, nrm

    def depth_face_normal(self, col, side):
        """Outward normal of the column's depth face on the side `side` (a unit vector along the local Y), tilted
        by the taper of a tapered member."""
        r = self.rows[col]
        h0, _, _ = self.dims(r["profile"])
        h1, _, _ = self.dims(r.get("end_profile") or r["profile"])
        if abs(h1 - h0) < 1e-6:
            return side
        L = math.dist(r["start"], r["end"])
        t = unit(add(mul(unit(sub(r["end"], r["start"])), L), mul(side, h1 - h0)))
        return unit(sub(side, mul(t, dot(side, t))))

    @staticmethod
    def stub_cut(levels, rh):
        """How far below the knee workline the column stops and its stub begins (mm, a multiple of 0.1), so that
        no bolt hole (centres at levels along the column, radius rh) is split between the column and the stub."""
        b = 0.0
        while True:
            split = [s for s in levels if s - rh < b + 0.5 and s + rh > b - 0.5]
            if not split:
                return round(-b, 1)
            b = math.floor((min(s - rh for s in split) - 1.0) * 10.0) / 10.0

    def column_stub(self, joint, col, n, nrm, plate, bolts, d_b, tf_col, cut=0.0):
        """The column continued above its top to the top of the knee end plate, as the built-up plates of a PEB
        column (two flanges, web, cap) carrying the knee's upper bolt holes. A prismatic column top is cut back by cut
        below the workline where a bolt hole would otherwise straddle it (stub_cut) and the stub starts there; on a
        tapered column such a hole is notched into the stub flange. Returns the parts and the number of bolt holes in
        the stub flange."""
        a, b = self.ends[col]
        if n != b and n != a:
            return [], 0
        up = self.run(col, n)
        up = mul(up, -1)                                   # from the column into the stub
        S = max(dot(sub(c, self.nodes[n]), up) for c in plate["outline"])
        if S < 1.0:
            return [], 0
        u, X, Y = self.frame_of(col)
        r = self.rows[col]
        dc = self.data["profiles"][r.get("end_profile") or r["profile"]]["dimensions_mm"]
        d0 = self.data["profiles"][r["profile"]]["dimensions_mm"]
        L = math.dist(r["start"], r["end"])
        hn, _, _ = self.half_at(col, n)
        slope = ((dc["d"] - d0["d"]) / 2.0 / L) * (1 if n == b else -1) if L else 0.0
        tf, tw, bw = float(dc["tf"]), float(dc["tw"]), float(dc["b"])
        tcap = tf
        p0 = self.nodes[n]
        P = lambda s, y, x: add(p0, add(mul(up, s), add(mul(Y, y), mul(X, x))))
        h = lambda s: hn + slope * s
        top = S - tcap

        def oriented(corners, inward):
            if dot(cross(sub(corners[1], corners[0]), sub(corners[2], corners[1])), inward) < 0:
                corners = corners[::-1]
            return [r4(c) for c in corners]

        grade = self.rows[col]["material"]
        parts = []
        side = 1 if dot(nrm, Y) > 0 else -1
        nb = 0
        rh = hole_d(d_b) / 2.0
        s0 = -cut                                          # the stub's bottom, at the column's (cut) top
        for sg, tag in ((side, "CF1"), (-side, "CF2")):
            inward = mul(self.depth_face_normal(col, mul(Y, sg)), -1)
            e = unit(sub(P(top, sg * h(top), 0), P(s0, sg * h(s0), 0)))     # up the sloping face
            eu = dot(e, up)
            bottom, holes = [P(s0, sg * h(s0), -bw / 2)], []
            if sg == side:
                centres = sorted((add(bo["start"], mul(nrm, tf_col + 0.8 * d_b)) for bo in bolts),
                                 key=lambda c: dot(sub(c, p0), X))           # on the column face plane
                for c in centres:
                    s_ = dot(sub(c, p0), up)
                    if s_ + rh >= top - 1.0:
                        raise ValueError("%s: a bolt hole meets the column stub cap" % joint["id"])
                    if s_ - rh > s0 + 0.05:
                        holes.append(ring(c, X, e, rh))
                    elif s_ + rh > s0 + 0.05:
                        # a tapered column is not cut back (a shortened taper would not be the native one): a hole
                        # across its top is a half-round notch in the stub flange's bottom edge
                        t1 = math.asin(max(-1.0, min(1.0, (s0 - s_) / (rh * eu))))
                        t2 = math.pi - t1
                        bottom += [add(c, add(mul(X, rh * math.cos(th)), mul(e, rh * math.sin(th))))
                                   for th in (t2 - (t2 - t1) * i / 24 for i in range(25))]
                        bottom[-25] = P(s0, sg * h(s0), dot(sub(bottom[-25], p0), X))
                        bottom[-1] = P(s0, sg * h(s0), dot(sub(bottom[-1], p0), X))
                nb = len(holes)
            corners = bottom + [P(s0, sg * h(s0), bw / 2), P(top, sg * h(top), bw / 2), P(top, sg * h(top), -bw / 2)]
            row = {"id": "%s-%s" % (joint["id"], tag), "kind": "plate", "material": grade,
                   "outline": oriented(corners, inward), "thickness_mm": tf}
            if holes:
                row["openings"] = holes
            parts.append(row)
        tfy = tf * math.sqrt(1.0 + slope * slope)          # flange thickness along Y on a sloping face
        web = [P(s0, -(h(s0) - tfy), -tw / 2), P(s0, h(s0) - tfy, -tw / 2), P(top, h(top) - tfy, -tw / 2),
               P(top, -(h(top) - tfy), -tw / 2)]
        parts.append({"id": "%s-CW" % joint["id"], "kind": "plate", "material": grade,
                      "outline": oriented(web, X), "thickness_mm": tw})
        cap = [P(top, -h(top), -bw / 2), P(top, h(top), -bw / 2), P(top, h(top), bw / 2), P(top, -h(top), bw / 2)]
        parts.append({"id": "%s-CC" % joint["id"], "kind": "plate", "material": grade,
                      "outline": oriented(cap, up), "thickness_mm": tcap})
        return parts, nb

    def knee(self, joint, col, raf, n, spec, ptr, kind):
        """Portal knee / canopy root: one extended end plate (EP1) on the column flange, its bolts and the bolt
        holes through the column flange."""
        F, nrm = self.column_face(col, raf, n)
        ep = spec["end_plate"]
        plate, pts, geo = self.end_plate(joint, raf, n, F, nrm, spec, ptr, joint["id"] + "-EP1")
        t = float(ep["t_plate_mm"])
        tf_col = float(self.data["profiles"][self.rows[col]["profile"]]["dimensions_mm"]["tf"])
        d_b = float(ep["d_mm"])
        bolts, sel = self.bolts(joint, pts, nrm, tf_col + 0.8 * d_b, t + 0.8 * d_b, ep, ptr)
        # holes in the column flange where the column is present (below its top; a prismatic column is cut back below
        # the knee workline where a bolt hole would otherwise straddle its top); the others are in the column stub
        up = mul(self.run(col, n), -1) if n in self.ends[col] else None
        rh = hole_d(d_b) / 2.0
        centres = [add(b_["start"], mul(nrm, tf_col + 0.8 * d_b)) for b_ in bolts]
        cut = 0.0
        if up is not None and not self.tapered(col):
            cut = self.stub_cut([dot(sub(c, self.nodes[n]), up) for c in centres], rh)
        if cut > 0:
            cb = self.rows[col].setdefault("end_cutbacks_mm", [0.0, 0.0])
            cb[self.ends[col].index(n)] = cut
        voids = self.rows[col].setdefault("member_voids", [])
        nb = 0
        for c in centres:
            if up is not None and dot(sub(c, self.nodes[n]), up) - rh > -cut - 0.5:
                continue                     # above the column top: the hole is in the column stub
            nb += 1
            voids.append({"id": "%s-H%d" % (joint["id"], nb), "connection": joint["id"], "kind": "bore",
                          "start": r4(add(c, mul(nrm, 1.0))), "end": r4(add(c, mul(nrm, -(tf_col + 1.0)))),
                          "diameter_mm": hole_d(d_b)})
        stub, ns = self.column_stub(joint, col, n, nrm, plate, bolts, d_b, tf_col, cut)
        joint["parts"] = [plate] + stub + bolts
        joint["selection"] = plate.pop("selection") + sel
        joint["detailing"] = "parts"
        e, w, k, W, lo, hi, gauge, offs = geo
        joint["parameters"] = {"end_plate_t_mm": t, "end_plate_b_mm": float(spec.get("plate_b_mm") or 0),
                               "end_plate_h_mm": round(hi - lo, 1), "bolt_d_mm": d_b, "bolt_grade": str(ep.get("grade")),
                               "bolt_rows": len(offs), "bolts": len(pts), "gauge_mm": gauge,
                               "column_flange_holes": nb + ns, "symmetric": bool(spec.get("symmetric"))}
        if stub:
            joint["parameters"]["column_stub_mm"] = round(max(dot(sub(c, self.nodes[n]), mul(self.run(col, n), -1))
                                                              for c in plate["outline"]), 1)
            self.counts["column stub"] += 1
        self.plated.add((raf, n))
        self.counts[kind] += 1

    def splice(self, joint, ma, mb, n, spec, ptr, collinear):
        """Apex or rafter splice: matching end plates EP1 (member ma) and EP2 (member mb) meeting on the bisector
        plane (the normal plane for a collinear splice), and the bolts through both."""
        ua, ub = self.run(ma, n), self.run(mb, n)
        na = ua if collinear else unit(sub(ua, ub))
        p = self.nodes[n]
        ep = spec["end_plate"]
        t = float(ep["t_plate_mm"])
        d_b = float(ep["d_mm"])
        pa, pts, geo = self.end_plate(joint, ma, n, p, na, spec, ptr, joint["id"] + "-EP1")
        pb, _, _ = self.end_plate(joint, mb, n, p, mul(na, -1), spec, ptr, joint["id"] + "-EP2")
        bolts, sel = self.bolts(joint, pts, na, t + 0.8 * d_b, t + 0.8 * d_b, ep, ptr)
        joint["parts"] = [pa, pb] + bolts
        pb.pop("selection")
        joint["selection"] = pa.pop("selection") + sel
        for item in joint["selection"]:
            if item["role"] == "end plate":
                item["parts"] = [pa["id"], pb["id"]]
        joint["detailing"] = "parts"
        e, w, k, W, lo, hi, gauge, offs = geo
        joint["parameters"] = {"end_plate_t_mm": t, "end_plate_b_mm": float(spec.get("plate_b_mm") or 0),
                               "end_plate_h_mm": round(hi - lo, 1), "bolt_d_mm": d_b, "bolt_grade": str(ep.get("grade")),
                               "bolt_rows": len(offs), "bolts": len(pts), "gauge_mm": gauge,
                               "symmetric": bool(spec.get("symmetric"))}
        self.plated.update({(ma, n), (mb, n)})

    # ------------------------------------------------------------------ connections
    def connections(self):
        conn = self.snap.get("connections") or {}
        bases = conn.get("column_base") or {}
        knee_specs = conn.get("beam_column") or {}
        splice_specs = conn.get("rafter_splice") or {}
        supports = {int(s["tag"]): s for s in self.v.get("supports") or []}
        done = set()
        # column bases with plates and anchors
        for t, e in sorted(self.el.items()):
            if e["type"] != "column" or e["n"][0] not in supports:
                continue
            n1 = e["n"][0]
            c = self.nodes[n1]
            if self.peb:
                key = e["sec"] if e["sec"] in bases else "default"
                spec = bases.get(key) or {}
            else:
                key, spec = self.spec("column_base", e["sec"], e.get("role"))
                spec = spec or {}
            mid = self.member_of[t]
            joint = {"id": "BASE-%d" % n1, "type": "column base", "at": r4(c), "members": [mid],
                     "level": "EL-0", "unit": "Main"}
            if spec.get("L_mm") and spec.get("B_mm") and spec.get("t_plate_mm"):
                # the anchors as the design lays them out (india_connection_design.base_entry): clear of the column
                import india_connection_design as _CD
                spec, lay_note = _CD.clear_base_anchors(spec, e["sec"])
                self.base_parts(joint, spec, e.get("wd") or "Y", c, "/connections/column_base/%s" % key, lay_note)
            else:
                joint["detailing"] = "delegated"
            ck = self.conn_checks.get("conn-%s-%s" % (e.get("role") or "lateral_col", e["sec"]))
            if ck:
                joint["checks"] = [ck[0]]
            joint["description"] = self.base_text(spec, supports[n1])
            self.data["connections"].append(joint)
            done.add(n1)
        if not self.peb:
            return self.connections_rolled(conn, done)
        # splice records of the engine: node -> (spec key, record)
        splices = {}
        for cid, rec in self.conn_checks.values():
            if rec.get("node") is not None and (rec.get("inputs") or {}).get("spec_key"):
                splices[int(rec["node"])] = (cid, rec, rec["inputs"]["spec_key"])
        knee_checks = [v[0] for k, v in self.conn_checks.items() if k.startswith("conn-peb-knee")]
        for n, mids in sorted(self.node_members.items()):
            if n in done or len(mids) < 2:
                continue
            mids = sorted(mids)
            roles = {self.rows[m]["role"] for m in mids}
            c = self.nodes[n]
            raf = [m for m in mids if self.rows[m]["role"] == "rafter"]
            through = [m for m in raf if n not in self.ends[m]]
            ending = [m for m in raf if n in self.ends[m]]
            cols = [m for m in mids if self.rows[m]["role"] == "column"]
            canopy = [m for m in mids if self.rows[m]["role"] == "canopy" and n in self.ends[m]]
            if cols and canopy:
                kind = "canopy root"
            elif cols and raf:
                kind = "gable post head" if through else "portal knee"
                if kind == "portal knee" and not (len(ending) == 1 and n not in splices and
                                                  (knee_specs.get(self.face_profile(ending[0], n)) or {}).get("end_plate")):
                    if n in splices:
                        kind = "rafter splice over column"
                    elif len(ending) == 2 and dot(self.run(ending[0], n), self.run(ending[1], n)) < -0.9999:
                        kind = "rafter over column"
                    else:
                        kind = "rafter shear end"
            elif len(ending) >= 2:
                collinear = dot(self.run(ending[0], n), self.run(ending[1], n)) < -0.9999
                kind = "rafter splice" if collinear else "apex splice"
            elif "brace" in roles:
                kind = "brace end"
            elif "roof brace" in roles:
                kind = "roof brace end"
            else:
                kind = "joint"
            joint = {"id": "J-%d" % n, "type": kind, "at": r4(c), "members": mids, "unit": "Main"}
            desc, checks = [], []
            if n in splices:
                cid, rec, skey = splices[n]
                sp_rows = ((splice_specs.get(skey) or {}).get("end_plate") or {}).get("rows")
                if kind == "rafter splice over column" and len(ending) == 2 and sp_rows:
                    collinear = dot(self.run(ending[0], n), self.run(ending[1], n)) < -0.9999
                    kind = "rafter splice" if collinear else "apex splice"
                    joint["type"] = kind
                    desc.append("Splice over the column head: the column stops under the end plates; its cap plate "
                                "and bearing are the fabricator's.")
                    for col_ in cols:
                        if n in self.ends[col_]:
                            self.post_tops[(col_, n)] = joint
                if cols and kind not in ("canopy root", "rafter splice", "apex splice"):
                    desc.append("End-plate splice over the column head: the native selection applies; the cap and "
                                "set-out are the fabricator's.")
                    sp_ = (splice_specs.get(skey) or {}).get("end_plate") or {}
                    if sp_.get("t_plate_mm"):
                        joint["selection"] = [
                            {"role": "end plate", "field": "thickness_mm", "value": float(sp_["t_plate_mm"]), "unit": "mm",
                             "source": "/connections/rafter_splice/%s/end_plate/t_plate_mm" % skey},
                            {"role": "bolt", "field": "diameter_mm", "value": float(sp_["d_mm"]), "unit": "mm",
                             "source": "/connections/rafter_splice/%s/end_plate/d_mm" % skey}]
                checks.append(cid)
                spec = splice_specs.get(skey) or {}
                desc.append("%s (%s)" % (rec.get("type"), rec.get("section")))
                if spec.get("note"):
                    desc.append(str(spec["note"]))
                ptr = "/connections/rafter_splice/%s" % skey
                if spec.get("end_plate", {}).get("rows"):
                    if kind == "canopy root" and cols:
                        self.knee(joint, cols[0], canopy[0], n, spec, ptr, "canopy root")
                    elif kind in ("rafter splice", "apex splice") and len(ending) == 2:
                        self.splice(joint, ending[0], ending[1], n, spec, ptr, kind == "rafter splice")
                        self.counts[kind] += 1
            elif kind == "portal knee" and cols and len(ending) == 1:
                face = self.face_profile(ending[0], n)
                spec = knee_specs.get(face)
                if spec and (spec.get("end_plate") or {}).get("rows"):
                    checks += knee_checks
                    ck = self.conn_checks.get("conn-roof-%s" % face)
                    if ck:
                        checks.append(ck[0])
                    desc.append("Bolted extended end-plate knee (%s on %s)" % (face, self.face_profile(cols[0], n)
                                                                              if n in self.ends[cols[0]] else self.rows[cols[0]]["profile"]))
                    self.knee(joint, cols[0], ending[0], n, spec, "/connections/beam_column/%s" % face, "portal knee")
                    extras = [x.get("item") for x in spec.get("bom_plates") or [] if x.get("item")]
                    if extras or conn.get("knee_panel"):
                        desc.append("Column stiffeners, knee-zone flange and web plates per the native record "
                                    "(cfg_snapshot connections.knee_panel / bom_plates; not modelled): %s." %
                                    ", ".join(extras or ["knee panel stiffeners"]))
            if "parts" not in joint:
                self.delegate(joint, kind, conn, mids, n)
            for m in mids:
                if self.rows[m]["role"] in ("rafter", "roof beam") and (m, n) not in self.plated:
                    ck = self.conn_checks.get("conn-roof-%s" % self.face_profile(m, n))
                    if ck and ck[1].get("type") == "beam-to-column":
                        checks.append(ck[0])
            if checks:
                joint["checks"] = list(dict.fromkeys(checks))
            elif kind == "brace end":
                bk = [v[0] for k, v in self.conn_checks.items() if k.startswith("conn-brace-")]
                if bk:
                    joint["checks"] = bk
            if desc:
                joint["description"] = " ".join(desc) + (" " + joint["description"] if joint.get("description") else "")
            self.data["connections"].append(joint)

    # ------------------------------------------------------------------ rolled (non-PEB) joints
    BEAM_ROLES = ("beam",)

    def face(self, mid, n, o):
        """Where member mid, ending at node n, stops against member o (the fits rule): (distance along mid's axis
        from the node, face normal into mid, distance of the face from the node, depth_face, web_face)."""
        u = self.run(mid, n)
        _, X, Y = self.frame_of(o)
        hy, hx, _ = self.half_at(o, n)
        best = None
        for F, h in ((X, hx), (Y, hy)):
            a = dot(u, F)
            if abs(a) > 1e-6 and (best is None or h / abs(a) < best[0]):
                best = (h / abs(a), mul(F, math.copysign(1, a)), h, F is Y, abs(a))
        dist, nrm, h, depth_face, a = best
        web = None if depth_face else self.web_face(mid, n, o, Y, hy)
        if web is not None:
            dist, h = web / a, web
        return dist, nrm, h, depth_face, web is not None

    def plate_row(self, pid, corners, normal, t, grade, openings=None):
        """A plate part: corners (any order around the outline) re-ordered so that the outline's right-hand normal
        is the extrusion direction."""
        if dot(cross(sub(corners[1], corners[0]), sub(corners[2], corners[1])), normal) < 0:
            corners = corners[::-1]
        row = {"id": pid, "kind": "plate", "material": self.material(grade), "outline": [r4(c) for c in corners],
               "thickness_mm": float(t)}
        if openings:
            row["openings"] = openings
        return row

    def fin_plate(self, joint, b, recv, n, sp, ptr, pre, parts, sel):
        """Single fin plate welded to the receiver (column flange or web, or the web of a girder), bolted to the beam
        web: the plate, its bolts, the holes in the plate and the bores in the beam web. False when the declared plate
        does not fit the beam or receiver web."""
        bo = sp.get("bolts") or {}
        t, nb_ = float(sp["t_plate_mm"]), int(bo["n_bolts"])
        d_b = float(bo["d_mm"])
        e_ = float(bo.get("e_mm") or 1.5 * hole_d(d_b))
        p_ = float(bo.get("p_mm") or 2.5 * d_b)
        h = float(sp.get("h_plate_mm") or (nb_ - 1) * p_ + 2 * e_)
        bd = self.idims(self.rows[b]["profile"])
        if h > bd["d"] - 2 * bd["tf"] - 10.0 or (nb_ - 1) * p_ + 2 * e_ > h + 0.5:
            return False
        u = self.run(b, n)
        _, Xb, Yb = self.frame_of(b)
        stop, _, _, _, webf = self.face(b, n, recv)
        if self.rows[recv]["role"] == "column":
            root = stop                                      # welded to the face the beam stops at
            if webf:                                         # ... or to the column web, past the root fillets
                _, Xc, _ = self.frame_of(recv)
                root = (self.idims(self.rows[recv]["profile"])["tw"] / 2.0) / max(abs(dot(u, Xc)), 1e-6)
        else:
            rd = self.idims(self.rows[recv]["profile"])
            if h > rd["d"] - 2 * rd["tf"] - 10.0:
                return False
            _, Xr, _ = self.frame_of(recv)
            root = (rd["tw"] / 2.0) / max(abs(dot(u, Xr)), 1e-6)   # extended fin from the girder web
        gap = 10.0
        L = (stop - root) + gap + 2 * e_
        xb = stop + gap + e_
        p0 = self.nodes[n]
        side = bd["tw"] / 2.0
        P = lambda s_, y, x: add(p0, add(mul(u, s_), add(mul(Yb, y), mul(Xb, x))))
        corners = [P(root, -h / 2, side), P(root + L, -h / 2, side), P(root + L, h / 2, side), P(root, h / 2, side)]
        ys = [(i - (nb_ - 1) / 2.0) * p_ for i in range(nb_)]
        centres = [P(xb, y, side) for y in ys]
        pid = pre + "-FP"
        grade = sp.get("plate_grade") or "E250"
        plate = self.plate_row(pid, corners, Xb, t, grade, [ring(c, u, Yb, hole_d(d_b) / 2.0) for c in centres])
        mat = self.bolt_material(bo.get("grade", "8.8"), sp.get("bolt_type") or "HSFG")
        bolts = [{"id": "%s-B%d" % (pre, i), "kind": "bolt", "material": mat, "diameter_mm": d_b,
                  "start": r4(add(c, mul(Xb, -(bd["tw"] + 0.8 * d_b)))), "end": r4(add(c, mul(Xb, t + 0.8 * d_b)))}
                 for i, c in enumerate(centres, 1)]
        voids = self.rows[b].setdefault("member_voids", [])
        for i, c in enumerate(centres, 1):
            voids.append({"id": "%s-H%d" % (pre, i), "connection": joint["id"], "kind": "bore",
                          "start": r4(add(c, mul(Xb, 1.0))), "end": r4(add(c, mul(Xb, -(bd["tw"] + 1.0)))),
                          "diameter_mm": hole_d(d_b)})
        parts += [plate] + bolts
        ids = [x["id"] for x in bolts]
        sel += [{"role": "fin plate", "field": "thickness_mm", "value": t, "unit": "mm", "source": ptr + "/t_plate_mm",
                 "parts": [pid]},
                {"role": "fin plate", "field": "height_mm", "value": h, "unit": "mm", "source": ptr + "/h_plate_mm",
                 "parts": [pid]},
                {"role": "bolt", "field": "count", "value": nb_, "unit": "count", "source": ptr + "/bolts/n_bolts",
                 "parts": ids},
                {"role": "bolt", "field": "diameter_mm", "value": d_b, "unit": "mm", "source": ptr + "/bolts/d_mm",
                 "parts": ids},
                {"role": "bolt", "field": "grade", "value": str(bo.get("grade", "8.8")), "unit": "enum",
                 "source": ptr + "/bolts/grade", "parts": ids}]
        self.counts["fin plate"] += 1
        return True

    def cover_plates(self, joint, b, col, n, sp, ptr, pre, parts, sel):
        """Welded cover-plate moment joint: one cover plate on each beam flange from the column face (CJP flange
        welds and the fillet welds are in the native record, not modelled)."""
        cp = sp["cover_plate"]
        t, w = float(cp["plate_t_mm"]), float(cp.get("plate_b_mm") or self.idims(self.rows[b]["profile"])["b"])
        L = float((cp.get("weld") or {}).get("length_mm") or 2.0 * w)
        bd = self.idims(self.rows[b]["profile"])
        u = self.run(b, n)
        _, Xb, Yb = self.frame_of(b)
        stop = self.face(b, n, col)[0]
        L = min(L, 0.4 * math.dist(self.rows[b]["start"], self.rows[b]["end"]))
        p0 = self.nodes[n]
        P = lambda s_, y, x: add(p0, add(mul(u, s_), add(mul(Yb, y), mul(Xb, x))))
        grade = sp.get("plate_grade") or "E250"
        ids = []
        for sg, tag in ((1, "CPT"), (-1, "CPB")):
            y = sg * bd["d"] / 2.0
            corners = [P(stop, y, -w / 2), P(stop + L, y, -w / 2), P(stop + L, y, w / 2), P(stop, y, w / 2)]
            parts.append(self.plate_row("%s-%s" % (pre, tag), corners, mul(Yb, sg), t, grade))
            ids.append("%s-%s" % (pre, tag))
        sel += [{"role": "cover plate", "field": "thickness_mm", "value": t, "unit": "mm",
                 "source": ptr + "/cover_plate/plate_t_mm", "parts": ids},
                {"role": "cover plate", "field": "width_mm", "value": w, "unit": "mm",
                 "source": ptr + "/cover_plate/plate_b_mm", "parts": ids}]
        return bd["d"] / 2.0 + t

    def continuity_plates(self, joint, col, n, levels, t, ptr, pre, parts, sel, done):
        """Pairs of horizontal continuity plates between the column flanges, either side of the web, at the beam
        flange levels (snipes clear of the root radius)."""
        cd = self.idims(self.rows[col]["profile"])
        r = float(((self.data["profiles"].get(self.rows[col]["profile"]) or {}).get("dimensions_mm") or {}).get("r") or 0.0)
        u, X, Y = self.frame_of(col)
        p0 = self.nodes[n]
        hi = cd["d"] / 2.0 - cd["tf"]
        x0, x1 = cd["tw"] / 2.0, cd["b"] / 2.0 - 1.0
        c = r + 5.0
        ids = []
        for z in levels:
            if any(abs(z - z0) < t for z0 in done):
                continue
            done.append(z)
            for sg in (1, -1):
                Q = lambda x, y: add(p0, add(mul(u, z - t / 2.0), add(mul(X, sg * x), mul(Y, y))))
                corners = [Q(x0, -hi + c), Q(x0 + c, -hi), Q(x1, -hi), Q(x1, hi), Q(x0 + c, hi), Q(x0, hi - c)]
                pid = "%s-CT%d" % (pre, len(ids) + 1)
                parts.append(self.plate_row(pid, corners, u, t, "E250"))
                ids.append(pid)
        if ids:
            sel.append({"role": "continuity plate", "field": "thickness_mm", "value": t, "unit": "mm",
                        "source": ptr + "/continuity_plate_t_mm", "parts": ids})

    def column_cap(self, joint, col, n, top, parts):
        """A column ending at a joint whose beams reach above its top workline continues to the top of the beams (or
        their cover plates) as the column section built from plates, with a cap plate (column_stub)."""
        if (col, n) in self.capped or n not in self.ends[col]:
            return
        up = mul(self.run(col, n), -1)
        if up[2] < 0.9 or any(o != col and self.rows[o]["role"] == "column" for o in self.node_members[n]):
            return
        self.capped.add((col, n))
        pseudo = {"outline": [add(self.nodes[n], mul(up, top + self.idims(self.rows[col]["profile"])["tf"]))]}
        stub, _ = self.column_stub(joint, col, n, mul(self.frame_of(col)[2], 1), pseudo, [], 20.0,
                                   self.idims(self.rows[col]["profile"])["tf"])
        for q in stub:
            q["id"] = q["id"].replace(joint["id"], joint["id"] + "-" + col, 1)
        parts += stub
        if stub:
            self.counts["column stub"] += 1

    def connections_rolled(self, conn, done):
        """Joints of a rolled job, one per analysis node: moment joints (cfg['connections']['beam_column']: welded
        cover plates or bolted end plates) and fin-plate shear ends (['beam_shear']) with their parts; column
        splices, brace ends and the rest located with their native records (delegated)."""
        self.capped = set()
        for n, mids in sorted(self.node_members.items()):
            if n in done or len(mids) < 2:
                continue
            mids = sorted(mids)
            role = lambda m: self.rows[m]["role"]
            cols = [m for m in mids if role(m) == "column"]
            beams = [m for m in mids if role(m) in self.BEAM_ROLES]
            b_end = [m for m in beams if n in self.ends[m]]
            b_thru = [m for m in beams if n not in self.ends[m]]
            braces = [m for m in mids if role(m) in self.BRACE_ROLES]
            others = [m for m in mids if m not in braces]
            c = self.nodes[n]
            joint = {"id": "J-%d" % n, "at": r4(c), "members": others or mids, "unit": "Main"}
            parts, sel, desc, checks, kinds = [], [], [], [], set()
            recv_beam = max(b_thru, key=lambda m: self.idims(self.rows[m]["profile"])["d"]) if b_thru else None
            tops, levels = [], defaultdict(list)
            for b in b_end:
                el_tag = next(t for t in self.el if self.member_of.get(t) == b and n in self.el[t]["n"])
                erole = self.el[el_tag].get("role") or "beam"
                sec = self.rows[b]["profile"]
                pre = "%s-%s" % (joint["id"], b)
                bd = self.idims(sec)
                recv = None
                if cols:
                    recv = max(cols, key=lambda m: self.face(b, n, m)[0])      # the larger column at a splice
                elif recv_beam:
                    recv = recv_beam
                if recv is None:
                    continue
                if cols and self.end_rel(el_tag, n) == "fixed":
                    key, sp = self.spec("beam_column", sec, "beam")
                    ptr = "/connections/beam_column/%s" % key
                    ck = self.conn_checks.get("conn-%s-%s" % (erole, sec))
                    if ck:
                        checks.append(ck[0])
                    if sp and (sp.get("end_plate") or {}).get("rows") and recv in cols:
                        sub_ = {"id": pre}
                        self.knee(sub_, recv, b, n, sp, ptr, "moment end plate")
                        self.plated.discard((b, n))
                        F, nrm = self.column_face(recv, b, n)
                        t_ep = float(sp["end_plate"]["t_plate_mm"])
                        self.stops[(b, n)] = (add(F, mul(nrm, t_ep)), nrm, joint["id"])
                        parts += sub_["parts"]
                        sel += sub_["selection"]
                        kinds.add("moment connection")
                        desc.append("%s: bolted end-plate moment joint (%s)." % (b, sec))
                        top = max(dot(sub(q, c), [0, 0, 1]) for q in sub_["parts"][0]["outline"])
                        tops.append((recv, top))
                        continue
                    if sp and sp.get("type") == "welded_cover_plate" and sp.get("cover_plate"):
                        top = self.cover_plates(joint, b, recv, n, sp, ptr, pre, parts, sel)
                        tops.append((recv, top))
                        if isinstance(sp.get("shear"), dict) and sp["shear"].get("t_plate_mm"):
                            self.fin_plate(joint, b, recv, n, sp["shear"], ptr + "/shear", pre, parts, sel)
                        if sp.get("continuity_plates") and sp.get("continuity_plate_t_mm") and self.face(b, n, recv)[3]:
                            levels[recv].append((float(sp["continuity_plate_t_mm"]), ptr,
                                                 [bd["d"] / 2.0 - bd["tf"] / 2.0, -(bd["d"] / 2.0 - bd["tf"] / 2.0)]))
                        kinds.add("moment connection")
                        desc.append("%s: CJP-welded flanges with cover plates and a bolted fin plate (%s)%s." % (
                            b, sp.get("cite") or "IS 800 12.10 / 12.11", "; panel-zone doubler %g mm per the native "
                            "record (not modelled)" % float(sp["doubler_t_mm"]) if float(sp.get("doubler_t_mm") or 0) else ""))
                        continue
                    if sp:
                        desc.append("%s: moment joint %s per the native record (set-out delegated)." % (b, sp.get("type") or ""))
                        kinds.add("moment joint")
                        continue
                key, sp = self.spec("beam_shear", sec, "beam")
                if sp and sp.get("t_plate_mm") and (sp.get("bolts") or {}).get("n_bolts"):
                    ptr = "/connections/beam_shear/%s" % key
                    if self.fin_plate(joint, b, recv, n, sp, ptr, pre, parts, sel):
                        kinds.add("beam shear connection")
                        ck = self.conn_checks.get("conn-%s-%s" % (erole, sec))
                        if ck:
                            checks.append(ck[0])
                        if recv in cols:
                            tops.append((recv, bd["d"] / 2.0))
                        continue
                desc.append("%s: shear end, set-out delegated." % b)
            for col, lv in levels.items():
                placed = []
                for t, ptr, zs in lv:
                    self.continuity_plates(joint, col, n, zs, t, ptr, joint["id"] + "-" + col, parts, sel, placed)
            for col in cols:
                tt = [top for cc, top in tops if cc == col]
                if tt:
                    self.column_cap(joint, col, n, max(tt), parts)
            splice = len([m for m in cols if n in self.ends[m]]) == 2
            if parts:
                joint["type"] = "moment connection" if "moment connection" in kinds else "beam shear connection"
                joint["parts"], joint["selection"], joint["detailing"] = parts, sel, "parts"
                joint["parameters"] = {"parts": len(parts), "bolts": sum(1 for q in parts if q["kind"] == "bolt")}
                self.counts[joint["type"]] += 1
            elif b_end or (len(others) > 1 and not splice):
                kind = ("moment joint" if "moment joint" in kinds else
                        "beam splice" if len(b_end) >= 2 and not cols and not b_thru else
                        "shear end" if b_end else "joint")
                joint["type"] = kind
                self.delegate_rolled(joint, kind, n, cols)
            if desc:
                joint["description"] = " ".join(desc) + (" " + joint["description"] if joint.get("description") else "")
            if checks:
                joint["checks"] = list(dict.fromkeys(checks))
            if "type" in joint:
                self.data["connections"].append(joint)
            if splice:
                sj = {"id": "JS-%d" % n, "type": "column splice", "at": r4(c), "members": cols, "unit": "Main"}
                self.delegate_rolled(sj, "column splice", n, cols)
                self.data["connections"].append(sj)
            if braces:
                bj = {"id": "JB-%d" % n, "type": "brace end", "at": r4(c), "members": mids, "unit": "Main"}
                self.delegate(bj, "brace end", conn, mids, n)
                bk = sorted({self.conn_checks[k][0] for k in self.conn_checks if k.startswith("conn-brace-")
                             and any(self.rows[m]["profile"] in k for m in braces)})
                if bk:
                    bj["checks"] = bk
                self.data["connections"].append(bj)

    def delegate_rolled(self, joint, kind, n, cols):
        joint["detailing"] = "delegated"
        sel, note = [], ""
        if kind == "column splice":
            upper = max((m for m in cols if n in self.ends[m]), key=lambda m: self.nodes[self.ends[m][1]][2])
            key, sp = self.spec("column_splice", self.rows[upper]["profile"], "column")
            if sp and not sp.get("none"):
                ptr = "/connections/column_splice/%s" % key
                bo = sp.get("bolts") or {}
                if bo.get("n_bolts"):
                    sel += [{"role": "flange bolt", "field": "count", "value": int(bo["n_bolts"]), "unit": "count",
                             "source": ptr + "/bolts/n_bolts"},
                            {"role": "flange bolt", "field": "diameter_mm", "value": float(bo["d_mm"]), "unit": "mm",
                             "source": ptr + "/bolts/d_mm"}]
                note = "Column splice (%s) per the native column_splice record; plate set-out by the fabricator." % (
                    sp.get("type") or "bolted")
        elif kind == "beam splice":
            note = "Beam joint between collinear or apex beam ends; set-out by the fabricator."
        if sel:
            joint["selection"] = sel
        joint["description"] = (note + " " if note else "") + \
            "Located joint: connection set-out by the fabricator (delegated in the design); the native checks apply."
        self.counts["delegated"] += 1

    def delegate(self, joint, kind, conn, mids, n):
        """A joint located with its native records; the engine selects its components (if any) but not their
        fabrication set-out."""
        joint["detailing"] = "delegated"
        sel, note = [], ""
        if kind == "brace end":
            be = (conn.get("brace_end") or {}).get("default") or {}
            g, wl = be.get("gusset") or {}, be.get("welds") or {}
            if g.get("t_mm"):
                sel.append({"role": "gusset", "field": "thickness_mm", "value": float(g["t_mm"]), "unit": "mm",
                            "source": "/connections/brace_end/default/gusset/t_mm"})
            if wl.get("length_mm"):
                sel.append({"role": "brace weld", "field": "length_mm", "value": float(wl["length_mm"]), "unit": "mm",
                            "source": "/connections/brace_end/default/welds/length_mm"})
            if be.get("weld_type"):
                sel.append({"role": "brace weld", "field": "type", "value": str(be["weld_type"]), "unit": "enum",
                            "source": "/connections/brace_end/default/weld_type"})
            note = ("Brace end: the native brace-end selection applies (gusset %s mm, %s welds %s mm long); the gusset "
                    "outline and set-out are the fabricator's." % (fmt(float(g.get("t_mm") or 0)), be.get("weld_type", ""),
                                                                    fmt(float(wl.get("length_mm") or 0))))
        elif kind in ("rafter shear end", "gable post head", "joint"):
            bs = (conn.get("beam_shear") or {}).get("default") or {}
            bo = bs.get("bolts") or {}
            if bs.get("t_plate_mm") and any(self.rows[m]["role"] in ("rafter", "column") for m in mids):
                sel += [{"role": "shear plate", "field": "thickness_mm", "value": float(bs["t_plate_mm"]), "unit": "mm",
                         "source": "/connections/beam_shear/default/t_plate_mm"},
                        {"role": "shear plate", "field": "height_mm", "value": float(bs.get("h_plate_mm") or 0), "unit": "mm",
                         "source": "/connections/beam_shear/default/h_plate_mm"},
                        {"role": "bolt", "field": "count", "value": int(bo.get("n_bolts") or 0), "unit": "count",
                         "source": "/connections/beam_shear/default/bolts/n_bolts"},
                        {"role": "bolt", "field": "diameter_mm", "value": float(bo.get("d_mm") or 0), "unit": "mm",
                         "source": "/connections/beam_shear/default/bolts/d_mm"}]
                note = ("Simple (shear) end: the native beam-shear selection applies (%s mm plate %s mm high, %d M%d %s "
                        "bolts); the plate set-out is the fabricator's." % (fmt(float(bs["t_plate_mm"])),
                                                                            fmt(float(bs.get("h_plate_mm") or 0)),
                                                                            int(bo.get("n_bolts") or 0), int(bo.get("d_mm") or 0),
                                                                            bo.get("grade", "")))
        if kind == "rafter over column":
            note = ("Rafter continuous over the column head in the native model (no beam-to-column connection); the "
                    "bearing, cap and piece joint are the fabricator's.")
        if sel:
            joint["selection"] = sel
        joint["description"] = (note + " " if note else "") + \
            "Located joint: connection set-out by the fabricator (delegated in the design); the native checks apply."
        self.counts["delegated"] += 1

    def base_text(self, spec, support):
        a = spec.get("anchors") or {}
        fixity = "fixed" if spec.get("fixed") else (support.get("kind") or "pinned")
        txt = "%s base: plate %g x %g x %g mm (%s); %d anchors M%d %s, embedment %g mm; concrete M%g." % (
            fixity, spec.get("L_mm", 0), spec.get("B_mm", 0), spec.get("t_plate_mm", 0), spec.get("plate_grade", "E250"),
            int(a.get("n_total") or 0), int(a.get("d_mm") or 0), a.get("grade", ""),
            float((a.get("embedment") or {}).get("L_mm") or 0), float(spec.get("fck_MPa") or 0))
        if spec.get("shear_key"):
            txt += " Shear key per the native record (not modelled)."
        if spec.get("stiffeners") or spec.get("gussets") or spec.get("stiffened"):
            txt += " Base stiffeners and gussets per the native record (not modelled)."
        return txt + " Anchor layout as design/anchor_bolt_plan.svg."

    def base_parts(self, joint, spec, wd, c, ptr, lay_note=None):
        L, B, t = float(spec["L_mm"]), float(spec["B_mm"]), float(spec["t_plate_mm"])
        lx, ly = (B, L) if wd == "Y" else (L, B)
        a = spec.get("anchors") or {}
        f_, p_, n_ = float(a.get("f_mm") or 100.0), float(a.get("pitch_mm") or 100.0), int(a.get("n_total") or 4)
        dia = float(a.get("d_mm") or 24)
        pts = [(-p_ / 2, -f_), (p_ / 2, -f_), (-p_ / 2, f_), (p_ / 2, f_)] if n_ == 4 else \
            [(-p_ / 2 + k * p_ / max(n_ // 2 - 1, 1), s * f_) for s in (-1, 1) for k in range(max(n_ // 2, 1))]
        import india_connections as _C
        eng = _C.anchor_points(a, B, L)
        if eng:
            # the engine's own layout (india_connections.anchor_points): declared points, ring, or rows at +-f_mm
            pts = eng
        elif not self.peb and (a.get("x_mm") or a.get("n_per_row")):
            # the engine's layout (india_connections._anchor_positions): x_mm, or n_per_row at pitch_mm centred, on
            # the tension lines at +-f_mm; further rows of a side step inwards by the pitch
            xs = [float(x) for x in a["x_mm"]] if a.get("x_mm") else \
                [-(int(a["n_per_row"]) - 1) * p_ / 2.0 + i * p_ for i in range(int(a["n_per_row"]))]
            per_side = max(n_ // 2, 1)
            pts = [(xs[k % len(xs)], sgn * (f_ - (k // len(xs)) * p_)) for sgn in (-1, 1) for k in range(per_side)]
            ring_ = _ring_anchor_points(spec, a)
            if ring_:
                pts = ring_
        pts = [(u, v) if wd == "Y" else (v, u) for u, v in pts]
        z = c[2] - t
        x0, y0 = c[0], c[1]
        outline = [[x0 - lx / 2, y0 - ly / 2, z], [x0 + lx / 2, y0 - ly / 2, z],
                   [x0 + lx / 2, y0 + ly / 2, z], [x0 - lx / 2, y0 + ly / 2, z]]
        d0 = float(a.get("d0_mm") or (dia + 3.0))
        openings = [ring([x0 + u, y0 + v, z], [1, 0, 0], [0, 1, 0], d0 / 2.0) for u, v in pts]
        emb = float((a.get("embedment") or {}).get("L_mm") or 600.0)
        pg = spec.get("plate_grade", "E250")
        gr = "ANCHOR-%s" % a.get("grade", "8.8")
        self.data["materials"].setdefault(gr, {"grade": str(a.get("grade", "8.8")), "standard": "IS 1367 / IS 5624 anchor rod"})
        parts = [{"id": joint["id"] + "-PL", "kind": "plate", "material": self.material(pg),
                  "outline": [r4(p) for p in outline], "thickness_mm": t, "openings": openings}]
        for k, (u, v) in enumerate(pts, 1):
            parts.append({"id": "%s-A%d" % (joint["id"], k), "kind": "bolt", "material": gr,
                          "start": r4([x0 + u, y0 + v, c[2] - t - emb]), "end": r4([x0 + u, y0 + v, c[2] + 2.0 * dia]),
                          "diameter_mm": dia})
        joint["parts"] = parts
        joint["detailing"] = "parts"
        pl, an = [parts[0]["id"]], [q["id"] for q in parts[1:]]
        joint["selection"] = [
            {"role": "base plate", "field": "length_mm", "value": L, "unit": "mm", "source": ptr + "/L_mm", "parts": pl},
            {"role": "base plate", "field": "width_mm", "value": B, "unit": "mm", "source": ptr + "/B_mm", "parts": pl},
            {"role": "base plate", "field": "thickness_mm", "value": t, "unit": "mm", "source": ptr + "/t_plate_mm",
             "parts": pl},
            {"role": "base plate", "field": "grade", "value": pg, "unit": "enum", "source": ptr + "/plate_grade",
             "parts": pl},
            {"role": "anchor", "field": "count", "value": n_, "unit": "count", "source": ptr + "/anchors/n_total",
             "parts": an},
            {"role": "anchor", "field": "diameter_mm", "value": dia, "unit": "mm", "source": ptr + "/anchors/d_mm",
             "parts": an},
            {"role": "anchor", "field": "embedment_mm", "value": emb, "unit": "mm", "source": ptr + "/anchors/embedment/L_mm"}]
        joint["parameters"] = {"plate_L_mm": L, "plate_B_mm": B, "plate_t_mm": t, "anchors": n_, "anchor_d_mm": dia,
                               "anchor_row_offset_mm": f_, "anchor_pitch_mm": p_, "embedment_mm": emb}
        if lay_note:
            # the declared anchors reached the column steel: the engine laid them out again (and may have grown the
            # plate); the rows whose value it set carry the rule as their derivation
            joint["parameters"]["anchor_layout"] = lay_note
            for row in joint["selection"]:
                if row["field"] in ("length_mm", "width_mm", "count"):
                    row["derivation"] = "india_connections.clear_anchor_layout: " + lay_note
        self.counts["column base"] += 1

    # ------------------------------------------------------------------ physical ends
    PRIORITY = {"column": 4, "rafter": 3, "canopy": 3, "roof beam": 3, "beam": 3, "brace": 1}

    def fits(self):
        """Stop member ends at the members they frame into, so the placed steel does not overlap. Ends stopped by
        an end plate are left to openBIM (it fits the rafter to the far face of its plate). Otherwise rafters stop
        at the column flange and at the apex bisector, posts under the rafter; braces, struts and roof braces are cut
        back clear of the receiver's section box (end_cutbacks_mm)."""
        joint, joint_of = {}, {}
        for j in self.data["connections"]:
            n_ = int(j["id"].split("-")[-1])
            joint[n_] = joint.get(n_) if not self.peb and n_ in joint else j["id"]
            for m in j.get("members", []):
                joint_of.setdefault((n_, m), j["id"])
        prio = lambda m: self.PRIORITY.get(self.rows[m]["role"], 2)
        nfit = ncut = nweb = nround = 0
        for mid, (na, nb) in self.ends.items():
            row = self.rows[mid]
            base = list(row.get("end_cutbacks_mm") or [0.0, 0.0])     # a knee's column top may already be cut
            cuts = list(base)
            mine = prio(mid)
            for k, n in enumerate((na, nb)):
                others = [o for o in self.node_members.get(n, ()) if o != mid]
                if not others or n not in joint or (mid, n) in self.plated:
                    continue
                jid = joint_of.get((n, mid), joint[n])
                if (mid, n) in self.stops:
                    pt, nrm, jid = self.stops[(mid, n)]
                    row.setdefault("end_fits", []).append({
                        "end": k, "connection": jid, "point_mm": r4(pt), "inward": [round(v, 6) for v in nrm],
                        "receivers": [o for o in others if self.rows[o]["role"] == "column"][:1]})
                    nfit += 1
                    continue
                p = self.nodes[n]
                u = self.run(mid, n)
                if (mid, n) in self.post_tops:
                    # u runs down the column from its top: the lowest end-plate corner sets the cut
                    low = max(dot(sub(q, p), u) for part in self.post_tops[(mid, n)].get("parts", [])
                              if part["kind"] == "plate" for q in part["outline"])
                    if low > 0:
                        cuts[k] = round(low, 1)
                    continue
                recv = [o for o in others if prio(o) > mine or (prio(o) == mine and n not in self.ends[o])]
                if mine == 4 and u[2] < -0.9:
                    recv = [o for o in others if self.rows[o]["role"] == "rafter" and n not in self.ends[o]] or recv
                if mine >= 3 and recv:
                    o = max(recv, key=prio)
                    if not self.peb:
                        # at a column splice the end stops clear of the larger of the two columns
                        top = [x for x in recv if prio(x) == prio(o)]
                        o = max(top, key=lambda x: (self.face(mid, n, x)[0], x))
                    if self.circular(o) and not self.tapered(mid):
                        # a round receiver has no flat face to stop at: cut back clear of it (the fin plate or cap
                        # set-out is the fabricator's; a tapered member is not shortened, see knee)
                        cuts[k] = self.clear_cut(mid, n, u, [o])
                        nround += 1
                        continue
                    _, X, Y = self.frame_of(o)
                    hy, hx, _ = self.half_at(o, n)
                    best = None
                    for F, h in ((X, hx), (Y, hy)):
                        a = dot(u, F)
                        if abs(a) > 1e-6 and (best is None or h / abs(a) < best[0]):
                            best = (h / abs(a), mul(F, math.copysign(1, a)), h, F is Y)
                    if best:
                        _, nrm, h, depth_face = best
                        web = None if depth_face else self.web_face(mid, n, o, Y, hy)
                        if web is not None and not self.peb and \
                                not self.cope(mid, n, o, web / abs(dot(u, nrm)), joint_of.get((n, mid), joint[n])):
                            web = None               # the cope would reach the beam's own fillet: stop at the tips
                        if web is not None:
                            h = web                  # framing in from the flange tips: stop at the column web
                            nweb += 1
                        pt = add(p, mul(nrm, h))
                        if depth_face and self.rows[o]["role"] == "column":
                            nrm = self.depth_face_normal(o, nrm)      # a tapered column's sloping flange
                        row.setdefault("end_fits", []).append({
                            "end": k, "connection": jid, "point_mm": r4(pt),
                            "inward": [round(v, 6) for v in nrm], "receivers": [o]})
                        nfit += 1
                    continue
                same = [o for o in others if prio(o) == mine and mine == 3 and n in self.ends[o]]
                if mine == 3 and same and not self.peb:
                    # rolled: the partner is the most nearly opposite member (the other rafter at a ridge, not a
                    # ridge strut framing in); a member at an angle is left to pair_setbacks
                    o = min(same, key=lambda x: (dot(u, self.run(x, n)), x))
                    same = [o] if dot(u, self.run(o, n)) < -0.8 else []
                    if not same:
                        continue
                if mine == 3 and same:
                    o = same[0]
                    v = self.run(o, n)
                    if dot(u, v) > -0.9999:
                        nrm = unit(sub(u, v))
                        row.setdefault("end_fits", []).append({
                            "end": k, "connection": jid, "point_mm": r4(p),
                            "inward": [round(x, 6) for x in nrm], "receivers": [o]})
                        nfit += 1
                    continue
                if mine <= 2 and recv:
                    cuts[k] = self.clear_cut(mid, n, u, recv)
            if cuts != base:
                row["end_cutbacks_mm"] = cuts
                if mine <= 2:
                    ncut += 1
        npair = 0 if self.peb else self.pair_setbacks(prio)
        self.data["assumptions"].append(
            "Member ends: rafters stop at the far face of their end plates (knees, apex joints, splices, canopy roots); "
            "%d further end fits stop rafters and roof beams at the columns they frame into (%d of them at the column "
            "web, framing in between the flanges) and posts under the rafter; %d rafter ends at round columns and %d "
            "braces, struts and roof braces are cut back clear of the members they frame into. The gusset, cleat and "
            "fin plate set-out between them is the fabricator's." % (nfit, nweb, nround, ncut))
        if npair:
            self.data["assumptions"].append(
                "Converging members: %d member ends that meet another member's end at a truss or bracing node (web "
                "members, a top chord over a bottom chord at a heel) are set back clear of it on the gusset; the "
                "gusset set-out is the fabricator's." % npair)

    def pair_cut(self, mid, n, o):
        """Setback (mm) of member mid's end at node n that clears the section box of member o (separating axes:
        o's two section axes), with a 2 mm margin; None when no axis separates them (collinear)."""
        u = self.run(mid, n)
        _, Xm, Ym = self.frame_of(mid)
        hym, hxm, _ = self.half_at(mid, n)
        _, X, Y = self.frame_of(o)
        hy, hx, _ = self.half_at(o, n)
        best = None
        for F, h in ((X, hx), (Y, hy)):
            a = abs(dot(u, F))
            if a > 0.05:
                need = (h + hxm * abs(dot(Xm, F)) + hym * abs(dot(Ym, F)) + 2.0) / a
                best = need if best is None else min(best, need)
        return best

    def pair_setbacks(self, prio):
        """Rolled jobs: two members (beams or braces) that both end at a node and converge (a truss heel, web members
        on a chord gusset, a ridge strut at the rafters' apex) would overlap near the work point.  One of each pair --
        the lower priority, then the smaller section, then the one needing the shorter setback -- is set back clear
        of the other (pair_cut); an end fit at that end is dropped
        (the member lands on the gusset, not on the receiver's face).  Returns the number of ends set back."""
        count = 0
        for n, mids in self.node_members.items():
            ending = sorted(m for m in mids if n in self.ends[m] and prio(m) <= 3 and (m, n) not in self.plated
                            and (m, n) not in self.stops)
            # at a column the members framing into different faces are kept apart by the column itself; only
            # members converging on the same side (a truss heel: chords at a small angle) are set back
            at_column = any(prio(m) >= 4 for m in mids)
            for i, m in enumerate(ending):
                for o in ending[i + 1:]:
                    um, uo = self.run(m, n), self.run(o, n)
                    if dot(um, uo) < -0.8 or dot(um, uo) > 0.9999:
                        continue                      # nearly collinear (a ridge: bisector fit), or coincident
                    if at_column and dot(um, uo) < math.cos(math.radians(45.0)):
                        continue
                    if any(y in f.get("receivers", ()) for x, y in ((m, o), (o, m))
                           for f in self.rows[x].get("end_fits", []) if f["end"] == (0 if self.ends[x][0] == n else 1)):
                        continue                      # already fitted to each other (an apex bisector)
                    cands = []
                    for a_, b_ in ((m, o), (o, m)):
                        c = self.pair_cut(a_, n, b_)
                        if c is not None:
                            L = math.dist(self.rows[a_]["start"], self.rows[a_]["end"])
                            cands.append((prio(a_), max(self.half_at(a_, n)[:2]), c, a_, min(c, 0.4 * L)))
                    if not cands:
                        continue
                    # the lower priority, then the smaller section (a strut into a rafter), then the shorter setback
                    _, _, need, x, cut = min(cands, key=lambda t: (t[0], round(t[1], 1), t[2], t[3]))
                    k = 0 if self.ends[x][0] == n else 1
                    row = self.rows[x]
                    cur = list(row.get("end_cutbacks_mm") or [0.0, 0.0])
                    fit = [f for f in row.get("end_fits", []) if f["end"] == k]
                    have = cur[k]
                    for f in fit:
                        have = max(have, dot(sub(f["point_mm"], self.nodes[n]), self.run(x, n)))
                    if have + 0.5 >= need:
                        continue
                    if fit:
                        row["end_fits"] = [f for f in row["end_fits"] if f["end"] != k]
                        if not row["end_fits"]:
                            row.pop("end_fits")
                    cur[k] = round(max(cut, have), 1)
                    row["end_cutbacks_mm"] = cur
                    count += 1
        return count

    def clear_cut(self, mid, n, u, recv):
        """Cutback (mm) that keeps the end of member mid at node n (u: from n into mid) clear of the section boxes
        of the receivers, plus 1 mm, at most 0.4 of the member length."""
        _, _, Rm = self.half_at(mid, n)
        c = 0.0
        for o in recv:
            _, X, Y = self.frame_of(o)
            hy, hx, _ = self.half_at(o, n)
            best = None
            for F, h in ((X, hx), (Y, hy)):
                a = abs(dot(u, F))
                if a > 1e-6:
                    need = (h + Rm * math.sqrt(max(0.0, 1 - a * a))) / a
                    best = need if best is None else min(best, need)
            c = max(c, best or 0.0)
        row = self.rows[mid]
        return round(min(c + 1.0, 0.4 * math.dist(row["start"], row["end"])), 1)

    def circular(self, mid):
        label = self.rows[mid]["profile"]
        p = self.data["profiles"].get(label)
        if p:
            return p.get("family") in ("CHS", "ROD")
        return _sections().props(label)["section_type"] == "CHS"

    def tapered(self, mid):
        r = self.rows[mid]
        return bool(r.get("end_profile")) and r["end_profile"] != r["profile"]

    def web_face(self, mid, n, o, Yr, hy):
        """Half the web thickness of I-section column o when member mid, framing into o's flange-tip side at node n,
        fits between o's flanges there (it then stops at the web face, the cleat set-out being the fabricator's);
        None otherwise."""
        if self.rows[o]["role"] != "column":
            return None
        prof = self.data["profiles"].get(self.rows[o]["profile"], {})
        d = prof.get("dimensions_mm", {})
        if prof.get("family", "I") != "I" or not d.get("tw") or not d.get("tf"):
            return None                         # a box / RHS column is closed: the beam stops at its wall face
        _, Xm, Ym = self.frame_of(mid)
        hym, hxm, _ = self.half_at(mid, n)
        if abs(dot(Ym, Yr)) * hym + abs(dot(Xm, Yr)) * hxm > hy - float(d["tf"]) - 1.0:
            return None
        return float(d["tw"]) / 2.0

    def cope(self, mid, n, o, dist, jid):
        """A rolled beam stopped at the web of rolled column o clears the column's root fillets: its flange tips are
        coped (a slot void through the beam depth) over the fillet reach. False where the cope would reach the
        beam's own web fillet."""
        d = (self.data["profiles"].get(self.rows[o]["profile"]) or {}).get("dimensions_mm") or {}
        r = float(d.get("r") or 0.0)
        if not r:
            return True
        _, Xr, Yr = self.frame_of(o)
        hy = self.half_at(o, n)[0]
        u, Xm, Ym = self.frame_of(mid)
        u = self.run(mid, n)
        hym, hxm, _ = self.half_at(mid, n)
        if abs(dot(Xm, Yr)) < 0.99:
            return False
        c0 = hy - float(d["tf"]) - r - 1.0                  # half the clear width between the fillets
        if hxm <= c0:
            return True
        bm = (self.data["profiles"].get(self.rows[mid]["profile"]) or {}).get("dimensions_mm") or {}
        if c0 < float(bm.get("tw") or 0.0) / 2.0 + float(bm.get("r") or 0.0) + 2.0:
            return False
        p0 = self.nodes[n]
        P = lambda s_, x, y: add(p0, add(mul(u, s_), add(mul(Xm, x), mul(Ym, y))))
        s0, s1 = dist - 1.0, dist + r + 2.0
        voids = self.rows[mid].setdefault("member_voids", [])
        for sg in (1, -1):
            xa, xb = sg * c0, sg * (hxm + 1.0)
            ring_ = [P(s0, xa, -hym - 1.0), P(s1, xa, -hym - 1.0), P(s1, xb, -hym - 1.0), P(s0, xb, -hym - 1.0)]
            if dot(cross(sub(ring_[1], ring_[0]), sub(ring_[2], ring_[1])), Ym) < 0:
                ring_ = ring_[::-1]
            voids.append({"id": "%s-%s-COPE%d" % (jid, mid, 1 if sg > 0 else 2), "connection": jid, "kind": "slot",
                          "outline": [r4(q) for q in ring_], "thickness_mm": round(2 * hym + 2.0, 3)})
        self.counts["cope"] += 1
        return True

    # ------------------------------------------------------------------ X-brace crossings
    BRACE_ROLES = ("brace", "roof brace")

    def crossings(self):
        """Braces of an X pair cross mid-bay without a native node. The first stays continuous; the second is drawn
        as two pieces of the same native element (source_element.piece_mm), each cut back clear of the continuous
        brace, and the crossing is a delegated joint."""
        rows = [r for r in self.data["members"] if r["role"] in self.BRACE_ROLES and "source_element" in r]
        split = {}
        for i, ra in enumerate(rows):
            for rb in rows[i + 1:]:
                if rb["id"] in split or ra["id"] in split:
                    continue
                a0, b0 = ra["start"], rb["start"]
                ua, ub = sub(ra["end"], a0), sub(rb["end"], b0)
                La, Lb = math.sqrt(dot(ua, ua)), math.sqrt(dot(ub, ub))
                ua, ub = mul(ua, 1 / La), mul(ub, 1 / Lb)
                nn = cross(ua, ub)
                if dot(nn, nn) < 1e-6:
                    continue
                w0 = sub(a0, b0)
                bq, d_, e_ = dot(ua, ub), dot(ua, w0), dot(ub, w0)
                den = 1 - bq * bq
                sa, sb = (bq * e_ - d_) / den, (e_ - bq * d_) / den
                pa, pb = add(a0, mul(ua, sa)), add(b0, mul(ub, sb))
                if math.dist(pa, pb) > 1.0 or not (0.05 * La < sa < 0.95 * La and 0.05 * Lb < sb < 0.95 * Lb):
                    continue
                split[rb["id"]] = (ra, rb, sb, pb, ua, ub)
        for key, (ra, rb, sb, P, ua, ub) in split.items():
            _, _, Ra = self.dims(ra["profile"])
            _, _, Rb = self.dims(rb["profile"])
            cos_, sin_ = abs(dot(ua, ub)), math.sqrt(max(0.0, 1 - dot(ua, ub) ** 2))
            c = 0.0
            while c < 2000 and c * c + Rb * Rb - (c * cos_ + Rb * sin_) ** 2 < (Ra + 5.0) ** 2:
                c += 1.0
            c0, c1 = rb.get("end_cutbacks_mm", [0.0, 0.0])
            Lb = math.dist(rb["start"], rb["end"])
            pieces = []
            for k, (s, e, cut, span) in enumerate(((rb["start"], r4(P), [c0, c], [0.0, round(sb, 3)]),
                                                   (r4(P), rb["end"], [c, c1], [round(sb, 3), round(Lb, 3)])), 1):
                row = {kk: v for kk, v in rb.items() if kk not in ("end_fits", "end_cutbacks_mm")}
                row.update(id="%s-%d" % (key, k), start=s, end=e, end_cutbacks_mm=cut,
                           source_element=dict(rb["source_element"], piece_mm=span),
                           description="%s, piece %d of 2: interrupted at the crossing with %s" % (key, k, ra["id"]))
                fits = [dict(f) for f in rb.get("end_fits", []) if f["end"] == k - 1]
                if fits:
                    row["end_fits"] = fits
                pieces.append(row)
            idx = self.data["members"].index(rb)
            self.data["members"][idx:idx + 1] = pieces
            na, nb_ = self.ends.pop(key)
            for j in self.data["connections"]:
                if key in j["members"]:
                    near = pieces[0]["id"] if math.dist(j["at"], rb["start"]) <= math.dist(j["at"], rb["end"]) else pieces[1]["id"]
                    j["members"] = [near if m == key else m for m in j["members"]]
            self.data["connections"].append({
                "id": "X-%s-%s" % (ra["id"], key), "type": "brace crossing", "at": r4(P),
                "members": [ra["id"], pieces[0]["id"], pieces[1]["id"]], "unit": "Main", "detailing": "delegated",
                "description": "X-brace crossing: %s is continuous; %s is interrupted and cut back %g mm each side "
                               "to clear it. The crossing plate and its welds or bolts, which restore the continuity of "
                               "%s assumed in the analysis, are the fabricator's (delegated); the native checks of "
                               "both braces apply." % (ra["id"], key, c, key)})
            self.counts["delegated"] += 1
            self.counts["brace crossing"] += 1

    def mark_defaults(self):
        """A selection value the native record does not hold (the exporter's default, e.g. an E250 plate when the
        record names no grade) says so in `derivation` instead of pointing at a missing record."""
        for j in self.data["connections"]:
            for row in j.get("selection", []):
                if "derivation" in row:
                    continue
                node = self.snap
                for key in row["source"].lstrip("/").split("/"):
                    key = key.replace("~1", "/").replace("~0", "~")
                    if isinstance(node, dict) and key in node:
                        node = node[key]
                    elif isinstance(node, list) and key.isdigit() and int(key) < len(node):
                        node = node[int(key)]
                    else:
                        node = None
                        break
                if node is None:
                    row["derivation"] = ("exporter default: the native record %s holds no value; %s is used"
                                         % (row["source"], row["value"]))

    # ------------------------------------------------------------------ frame
    def grid_coords(self):
        xs, ys = self.snap.get("xcoords"), self.snap.get("ycoords")
        if xs and ys:
            return [float(v) for v in xs], [float(v) for v in ys]
        nx, ny, sx, sy = int(self.snap["NX"]), int(self.snap["NY"]), float(self.snap["SX"]), float(self.snap["SY"])
        return [i * sx for i in range(nx + 1)], [j * sy for j in range(ny + 1)]

    def frame(self):
        xs, ys = self.grid_coords()
        self.data["grids"] = {"x": [{"id": str(i + 1), "coordinate_mm": x} for i, x in enumerate(xs)],
                              "y": [{"id": chr(ord("A") + j), "coordinate_mm": y} for j, y in enumerate(ys)]}
        zs = sorted({round(p[2], 1) for p in self.nodes.values()})
        if self.peb:
            eave = float(self.snap["heights"][0]) if self.snap.get("heights") else max(zs)
            levels = [0.0, eave]
        else:
            levels, z = [0.0], 0.0
            for h in self.snap.get("heights") or [max(zs)]:
                z += float(h)
                levels.append(round(z, 1))
        self.data["levels"] = [{"id": "EL-%g" % h, "elevation_mm": h} for h in levels]
        for r in self.data["members"]:
            z = min(r["start"][2], r["end"][2])
            r["level"] = "EL-%g" % max(h for h in levels if h <= z + 0.1) if z >= -0.1 else "EL-0"
            r["unit"] = "Main"
        for j in self.data["connections"]:
            z = j["at"][2]
            j["level"] = "EL-%g" % max(h for h in levels if h <= z + 0.1) if z >= -0.1 else "EL-0"
        self.data["units"] = [{"id": "Main", "name": "Main", "origin_mm": [0.0, 0.0, 0.0],
                               "levels": [l["id"] for l in self.data["levels"]]}]

    def build(self):
        edition = self.calc.get("is800_edition") or self.snap.get("is800_edition") or "2007"
        self.data["project"] = {"id": self.name, "name": self.title, "module": "HR", "units": "mm",
                                "design_status": "review", "require_connection_parts": True,
                                "design_basis": ["IS 800:%s" % edition, "IS 875 Parts 1-5 (as applicable)",
                                                 "IS 1893 Part 1:2016", "IS 18168:2023 where applicable",
                                                 "IS 2062 and IS 1161 steels"]}
        self.data["producer"] = {"id": PRODUCER, "selection_source": "design/cfg_snapshot.json"}
        self.checks()
        self.members()
        self.secondaries()
        self.runway()
        self.connections()
        self.fits()
        self.crossings()
        self.mark_defaults()
        self.frame()
        st = (self.calc.get("design_status") or {})
        if self.redetail:
            self.data["assumptions"].append("Re-detail items (connection bolt groups the sizer does not design; "
                                            "the fabricator adds or enlarges bolts, members unchanged): " + "; ".join(self.redetail))
        c = self.counts
        if not self.peb:
            self.data["assumptions"] += [
                "Physical members follow the native analysis worklines; collinear analysis elements of one section are "
                "one physical member (columns continuous through the storey nodes, beams between their supports, one "
                "brace of each X pair continuous through the crossing).",
                "Connections with parts, from the native selections: %d column bases (plate and anchor rods), %d moment "
                "connections (welded cover plates or bolted end plates, continuity plates, fin plates) and %d beam "
                "shear connections; %d fin plates in all (single plates welded to the column or girder web, HSFG "
                "bolts through the beam web). %d column tops continue to the top of the beams they carry as the "
                "column section built from plates with a cap plate. CJP and fillet welds, panel-zone doublers, base "
                "stiffeners and shear keys are in the native records and not modelled." % (
                    c["column base"], c["moment connection"], c["beam shear connection"], c["fin plate"],
                    c["column stub"]),
                "%d joints (brace ends and gussets, %d X-brace crossings, column splices and the remaining shear ends) "
                "are located with their native selections; their set-out is delegated to the fabricator." % (
                    c["delegated"], c["brace crossing"]),
                "Native design status: %s. %s" % (st.get("status"), " ".join(st.get("reasons") or [])[:1500])]
            return self.data
        self.data["assumptions"] += [
            "Physical members follow the native analysis worklines; tapered PEB members are drawn tapered between the "
            "scheduled end depths of their stepped analysis segments.",
            "Connections with parts, from the native selections: %d column bases (plate and anchor rods), %d portal "
            "knees and %d canopy roots (extended end plate and HSFG bolts on the column flange), %d apex joints and %d "
            "rafter splices (matching end plates and HSFG bolts). Above the top workline %d knee columns continue to "
            "the top of the end plate as the built-up PEB section (flanges, web and cap plate, column flange holes). "
            "Knee stiffeners, knee-zone flange and web plates, rib stiffeners, shear keys and welds are in the native "
            "records and not modelled." % (
                c["column base"], c["portal knee"], c["canopy root"], c["apex splice"], c["rafter splice"],
                c["column stub"]),
            "%d joints (brace ends, roof-brace ends, %d X-brace crossings, gable post heads and simple shear ends) are "
            "located with their native selections; their set-out is delegated to the fabricator." % (
                c["delegated"], c["brace crossing"]),
            "Native design status: %s. %s" % (st.get("status"), " ".join(st.get("reasons") or [])[:1500])]
        return self.data


def supported(job):
    """True for a finished single-unit job this builder covers: a PEB job (stepped PEB members) or a rolled HR job,
    with its native records and a rectangular grid."""
    job = Path(job)
    try:
        snap = json.loads((job / "design/cfg_snapshot.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return (not (job / "units_summary.json").is_file()
            and all((job / f).is_file() for f in ("viewer_3d.html", "design/member_schedule.csv", "design/calc_package.json"))
            and (all(k in snap for k in ("NX", "NY", "SX", "SY")) or bool(snap.get("xcoords") and snap.get("ycoords"))))


def declaration(job, title=None):
    if not supported(job):
        raise ValueError("%s: the native physical export covers finished single-unit jobs on a grid; supply a physical "
                         "declaration for this job" % Path(job).name)
    return Builder(job, title).build()
