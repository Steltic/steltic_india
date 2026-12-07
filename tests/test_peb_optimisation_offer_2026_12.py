"""2026-12: the PEB optimiser is offered, opt-in, after the first design.  A PEB job's closing note offers the
published sizer (docs/PEB_RESIZE_AGENT.md), the agent-only text says how to run it and not to run it unasked; the
sizer's rebuilt design is not offered it again; other jobs keep the general offer.  AGENT_START points PEB jobs at
the note and asks for a sizer-ready cfg.py from the first design."""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "steel_engine"))

import pipeline as P      # noqa: E402


def test_peb_job_is_offered_the_sizer():
    offer, ref = P.optimisation_offer(True)
    assert "PEB optimiser" in offer and "minimum steel" in offer
    assert "docs/PEB_RESIZE_AGENT.md" in ref and "scripts/peb_resize_job.py" in ref and "peb_make_job.py" in ref
    assert "never resize" in ref and "until the user accepts, do not run it" in ref


def test_other_jobs_keep_the_general_offer():
    offer, ref = P.optimisation_offer(False)
    assert offer == "Want to do an optimization run to reduce member sizes?" and ref == ""


def test_sizer_rebuild_is_not_offered_again(tmp_path):
    assert P._sizer_variant(str(tmp_path)) is False
    (tmp_path / "variant.json").write_text(json.dumps({"overrides": {}, "rules": {}}))
    assert P._sizer_variant(str(tmp_path)) is False                    # a plain frame run: not sized
    (tmp_path / "variant.json").write_text(json.dumps({"overrides": {"COL_T": "TI300-900X200X10X5"}}))
    assert P._sizer_variant(str(tmp_path)) is True
    offer, ref = P.optimisation_offer(True, sized=True)
    assert "optimiser" not in offer and "do not offer or run the optimiser again" in ref


def test_contract_points_peb_jobs_at_the_sizer():
    txt = open(os.path.join(ROOT, "contract", "AGENT_START.md"), encoding="utf-8").read()
    econ = txt[txt.index("## Economy and optimisation"):]
    econ = econ[:econ.index("\n## ", 5)]
    assert "docs/PEB_RESIZE_AGENT.md" in econ and "opt-in" in econ and "Never resize PEB" in econ
    assert "scripts/peb_resize_job.py" in econ and "scripts/peb_make_job.py" in econ
    assert "Write cfg.py sizer-ready from the first design" in txt
    for f in ("docs/PEB_RESIZE_AGENT.md", "scripts/peb_resize_job.py", "scripts/peb_make_job.py"):
        assert os.path.isfile(os.path.join(ROOT, f)), f
