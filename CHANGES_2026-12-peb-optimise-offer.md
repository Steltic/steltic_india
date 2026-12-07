# 2026-12: the PEB optimiser is offered after the first design (opt-in)

An agent working from a fresh clone had no route to the PEB sizer. `contract/AGENT_START.md` described optimisation
as resizing sections by hand, and nothing linked `docs/PEB_RESIZE_AGENT.md`.

## Changes

- **`pipeline.design_and_report` closing note.** On a PEB job (one with `peb_build` stepped members), the verbatim
  closing note now offers the PEB optimiser: "Want me to run the PEB optimiser to take the frames, bracing and joints
  to minimum steel (about 15-40 minutes)?" The agent-only text says what to do if the user accepts: follow
  `docs/PEB_RESIZE_AGENT.md`, using `scripts/peb_resize_job.py` and then `scripts/peb_make_job.py`, and never resize
  by hand. It also says not to run the sizer until the user accepts. A job that is already the sizer's design (its
  `variant.json` carries sized members or joints) is offered a route comparison instead. Other jobs keep the old
  sentence (`pipeline.optimisation_offer`).
- **`contract/AGENT_START.md`, "Economy and optimisation".** For PEB jobs, optimisation is the published sizer, still
  opt-in, with the four steps of the note. The PEB section asks for a sizer-ready cfg.py from the first design (the
  note's rules 1-10), so the offer runs without rework.
- **`docs/PEB_RESIZE_AGENT.md`** states the opt-in rule.

Tests: `tests/test_peb_optimisation_offer_2026_12.py`.
