# Steltic India (HR)

[![License: MIT](https://img.shields.io/badge/License-MIT-orange.svg)](LICENSE)
[![Release](https://img.shields.io/github/v/release/Steltic/steltic_india?color=orange)](https://github.com/Steltic/steltic_india/releases)
[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](pyproject.toml)

### Export a saved India design for drawings and IFC

A finished single-unit PEB job writes `JOB/design/openbim_handoff.json` for [Steltic openBIM India](https://github.com/Steltic/steltic_openBIM_india)
at the end of `design_and_report`. Deliver it with `steltic-openbim-india deliver-job JOB --output delivery`.
The handoff is built from the job's own records (`steel_engine/openbim_physical.py`). Tapered members run between their scheduled end depths.
Knees, canopy roots, apex joints, rafter splices and column bases carry their plates, bolts, anchors and holes from the native connection
selections. Each connection lists the typed selection it was built from, with a JSON pointer into `design/cfg_snapshot.json`; the writer
checks every pointer before publishing. Brace ends, X-brace crossings, gable post heads and simple shear ends are located and
`delegated` to the fabricator with their native selections. To rebuild the handoff of a saved job, run `python -m steel_engine.openbim_handoff JOB`.

For other jobs, write a physical declaration and run `python -m steel_engine.openbim_handoff JOB PHYSICAL_DECLARATION.json`.
Use the metric physical handoff format for member occurrences, levels, dimensions, grades, orientations and connection parts.
For a member taken directly from the analysis, set `"source_element": {"tag": 5}`. The exporter can fill its native section and endpoints.
Include `unit` and the global `offset_mm` when a unit is displaced. A member formed by contiguous, collinear analysis segments
can provide `source_elements`; each segment can name its original `source_profile` when the physical member is tapered.
A member interrupted at a crossing is declared as pieces of one analysis element, each with `"piece_mm": [from, to]` measured from its first node; the pieces must cover the element.
The writer checks the actual saved worklines and selected sections, fingerprints the native design artifacts, and forwards incomplete design statuses.
Upload the sidecar to the India openBIM module or import the job directly in its local Hub interface.

### Publish the analytical viewer of a saved India job

From the checkout and its installed Python environment, run
`python steel_engine/viewer3d.py JOB --output SITE/example/viewer_3d.html`.
For a multi-unit job, run the command for each `JOB/units/UNIT`. Choose an output directory outside the
saved job. The standalone HTML retains the original analytical geometry and modes and records source SHA-256
hashes. It reads native member forces from `design/member_schedule.csv`, strength groups and controlling
elements from `design/calc_package.json`, and support restraints from `model_opensees.py`. The installed
India engine supplies the nodal gravity totals from the frozen configuration. Missing quantities appear as
unavailable. The design report carries the complete engineering checks and the IFC carries the physical parts.

![Steltic India HR](docs/img/social_hr.png)

Free, open-source AI agent for hot-rolled building design with **IS 800:2026 member checks**, a legacy **IS 800:2007** design path, **IS 875** loads,
**IS 1893 (Part 1):2016** seismic and **IS 18168:2023** detailing, on your own machine. Paste a design brief and
get an OpenSees model, a calculation report written for senior review, and an interactive 3D viewer. Bring your
own LLM API key.

- **Start with the Hub:** most people install this module through
  [Steltic Hub India](https://github.com/Steltic/steltic_hub_india), which sets everything up.
- **See the output first:** 24 worked Indian buildings (20 briefs plus four sub-units, five of them PEB sheds) with reports,
  3D models, and for the PEB sheds the reactions, bill of materials and STAAD.Pro file, at
  [stelticai.com/india.html](https://stelticai.com/india.html).
- **Setup video:** [YouTube](https://www.youtube.com/watch?v=lcKjj9wLcno).

> Steltic assists with structural design but does not replace a licensed professional engineer. All output
> must be independently verified.


This repository is the **India HR variant** of [Steltic/steltic](https://github.com/Steltic/steltic)
(USA AISC/ASCE). The selected IS 800 edition is recorded with each new calculation (+ IS 808, IS 816/9595,
IS 4000, IS 2062 (Part 1), IS 1161). Loads: **IS 875 Parts 1–5** and **IS 1893 Part 1:2016**: the job's load VALUES
(Vb, zone / Z, I, R, imposed and dead loads, snow, Cpe for the building) are retrieved LIVE via RAG every job into
`cfg['load_plan']`. The engine carries transcriptions of the code tables it computes with — IS 875-3 Tables 4 / 5 /
6, 6.3.4 k4 and 7.3.2.2 Cpi (`india_wind_tables`), IS 1893 Tables 3 / 7 / 9 and the Table 8 keyword rules
(`india_seismic`, `india_seismic_gates`), IS 800 tables (`india_is800`, `india_connections`) and IS 18168 Table 1
Ry / Ru (`india_is18168`). Retrieved values take precedence where the engine accepts them (e.g. the Table 5
record passed to `lowrise_member_wind`), and `tests/test_fix_H15_tables_vs_corpus.py` diffs the IS 875-3 Table 5 /
6 transcriptions against the corpus cell by cell.

```
browser ──▶ FastAPI app (localhost) ──▶ your LLM (key in app memory, never stored)
                 │  parses tool calls
                 ▼
           sandbox executor (run_python only) — Docker when available
                 │
           steel engine + OpenSees ─▶ report.html + viewer_3d.html
```

> **Not for construction.** Every output is produced by your own AI model, may be incomplete or
> incorrect, and must be independently checked and sealed by a licensed professional engineer before
> any use for design, construction, or permitting. See [DISCLAIMER.md](DISCLAIMER.md).

## For videos and demonstrations see [stelticai.com](https://stelticai.com)

## Install & run

Most people should start with [Steltic Hub](https://github.com/Steltic/steltic_hub_india), which clones and installs
this module for you. To run this module on its own, install it from GitHub. It needs **Python 3.10–3.12**
(openseespy, the analysis engine, ships compiled binaries for those versions only); 3.12 is recommended.

**Windows (PowerShell)**

```powershell
git clone https://github.com/Steltic/steltic_india
cd steltic_india
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
steltic-india                # starts on http://127.0.0.1:8000 and opens your browser
```

**macOS / Linux**

```bash
git clone https://github.com/Steltic/steltic_india
cd steltic_india
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e .
steltic-india                # starts on http://127.0.0.1:8000 and opens your browser
```

The install brings the full engine (openseespy, numpy, scipy, matplotlib, about 400 MB), so designs run without
Docker. To run with a `.env` file of settings, use `./run_local.sh` instead of `steltic-india`.

**Update:** in the repo folder, `git pull`, then `pip install -e .` again (needed only when `pyproject.toml`
changed, harmless otherwise).

First run: open **Settings**, enter your provider's **API base URL**, **API key**, and **model**.
Point `RAG_API_URL` at your IS corpus (see [IS corpus](#is-corpus-standards-grounding) below; never a USA
AISC / ASCE corpus). Then paste a brief and click **Design building**.

Offline smoke test: set Model to `MOCK`.

**Windows note:** if starting fails with *"Application Control policy has blocked this file"* or
*"os error 4551"*, Windows **Smart App Control** is blocking an unsigned Python. Use the signed python.org
build and recreate the environment:

```powershell
winget install Python.Python.3.12       # then open a new terminal in the repo folder
Remove-Item -Recurse -Force .venv
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

## Critical difference from USA steltic: loads are retrieved

| | USA `steltic` | India `steltic_india` |
|--|--|--|
| Design code | AISC 360/341/358 | IS 800:2026 (coverage below) / IS 800:2007 |
| Loads | ASCE 7-22 **computed inside the engine** | IS 875 + IS 1893 **RAG every job → cfg['load_plan']** |
| Corpus | the USA corpus (AISC / ASCE / AISI) | your IS corpus (BIS documents), built in the Steltic hub |

The agent must call `search_engineering_standards` against `engineering_standards_IS875_P*` and
`engineering_standards_IS1893` before `pipeline.design_and_report`, then write retrieved factors into
`cfg['load_plan']` (schema in `steel_engine/india_loads.py`). Preflight fails closed if that is missing.

## Sandbox

Same as USA: `EXECUTOR=auto|docker|subprocess`. Binds to 127.0.0.1; no auth — don't expose the port.
Data under `DATA_DIR` (default OS user-data `Steltic` / override for India installs if desired).

## IS corpus (standards grounding)

The agent grounds every load value, clause and factor in **your IS corpus, built in the Steltic hub from your own
licensed BIS PDFs** (see [`CORPUS_FIX_LLM_INSTRUCTIONS.md`](CORPUS_FIX_LLM_INSTRUCTIONS.md)). BIS standards are
copyrighted: no corpus is published with Steltic, and each user builds their own. Recommended workflow:

1. In the Steltic hub, convert your licensed BIS PDFs (first pass, Docling): **Standards** / **Convert**, then
   **Rebuild index** and **Validate**.
2. Zip that first-pass corpus with your PDFs and `CORPUS_FIX_LLM_INSTRUCTIONS.md`, and give them to a frontier LLM
   agent with code execution (the smarter the better). It fixes OCR, tables, figures and metadata, and returns a
   fixed corpus.
3. Replace the hub's corpus with it, then **Rebuild index** and **Validate**.
4. Point the engines at it: the hub sets `RAG_API_URL` (and `INDIA_CORPUS_ROOT`) for every engine it starts;
   standalone, set them yourself:

```bash
export RAG_API_URL=http://127.0.0.1:<port>/query      # the hub's IS corpus server (POST /query, GET /healthz)
export INDIA_CORPUS_ROOT=/path/to/your/is_corpus       # the corpus folder (documents/, indexes/, scripts/)
```

**Without a corpus** the engine still runs, but every standards retrieval comes back `found: false`. The gates
never turn a miss into a value: each found:false `load_plan.retrieval` row needs an EOR record
`{value, source, cite, verify: True}` (on the row or in `cfg['eor_assumptions']`), which the report discloses as
an engineer's assumption to verify; a row without one keeps the job PARTIAL. The engine's own table
transcriptions still compute, and the corpus cross-check tests skip.

**How the agent queries it:** [`contract/QUERYING_IS_CORPUS.md`](contract/QUERYING_IS_CORPUS.md) is part of the
design agent's prompt. It covers one document per call, an exact clause or table id when the provision is known,
full text only to navigate, the IS id formats and traps, and what each kind of "not found" means. The
`search_engineering_standards` tool takes the same fields (`type`, `doc`, `query`, `purpose`, `context_neighbors`),
applies the policy to every call, and records the form it sent. The same file ships in `steltic_CFS_india` and
`steltic_nonlinear_india`.

### Retrieval details

Set `RAG_API_URL` / `RAG_API_TOKEN` / optionally `RAG_ALIASES_FILE` (default `$INDIA_CORPUS_ROOT/indexes/aliases.json`).
`INDIA_CORPUS_ROOT` is the one place the corpus location is decided (the app's aliases and the engine's own
corpus lookups, e.g. `india_omega_is18168`). The search tool reports `not_found_kind` = `no_specification_index`,
`document_not_in_corpus`, `not_tabulated` (the corpus answered: no table row, e.g. a town in neither Annex A nor
Annex E), `server_error` (`found: None`, retry — never evidence of absence) or `term_absent_from_document`; hits carry
`exact_match` / `also_found_in`, and `retrieval_errors` lists failed rungs. Every hit is saved under the job's `rag/`
(keyed on collection, clause, type, query and a content hash; never overwritten).

## Design contract and capabilities

The agent contract is `contract/AGENT_START.md` + `contract/README_AGENT.md` (cfg key index) +
`contract/IS800_WORKED_METHOD.md`. Beyond the regular grid model the engine supports: per-direction R
(`R_x` / `R_y`), the IS 1893 Table 5(ii) flexible-diaphragm 3-D analysis of re-entrant plans (`diaphragm_stiffness`),
true-slope pitched roofs (`roof_planes`) and roof regions, the JSON frame builder with chevron EBF links
(`frame_build.py`, `example_build_ebf.py`), several seismically separated units in one job
(`pipeline.design_units`), the IS 875-3 10.3 across-wind load case, gusseted / embedded column bases, IS 18168
column splices, and an optional erection sequence (braces after the dead load).

### Engine cfg keys outside the India contract

The engine is shared with the USA heritage code and still reads a few keys that India jobs must not use (the
contract lint `tests/test_fix_D05_contract_lint.py` checks that they are named here): `sdc`, `rho`, `drift_relief_16_1_2`,
`use_asce7_engine_loads`, `force_kip_in`, `metric` / `si_native`, `code_jurisdiction` / `code_region` (aliases of
`jurisdiction`), `Fy` (legacy material input), `L_roof` (legacy report label; India uses `Lr`),
`Omega0` / `Om0` / `Omega0_source` / `Omega0_cite` / `Omega0_found` (the legacy overstrength provenance API — India
jobs use the IS 18168 5.5 / IS 800 12.2.3 combinations and never declare it), `r_source` (alias of `R_source`),
`imf_as_smrf` (maps an 'IMF' label; IMF has no Indian basis and is refused), `dual_check` / `softstorey_check` /
`torsion_check` (flags of the legacy quick `run()` path; the India gates screen these themselves), and the legacy
connection worksheet inputs `base_plate_geometry` / `column_base_geometry` / `base_plate` / `splice_geometry` /
`connection_rag_capacities` (India jobs declare `cfg['connections']`). Keys with a leading underscore are
engine-private caches.

## IS 800 edition and coverage

New fourth-revision jobs set `cfg["is800_edition"] = "2026"`. To reproduce a third-revision job, select
`"2007"`. Saved configurations which predate edition selection use 2007. BIS established the fourth revision
on 28 October 2026 and scheduled withdrawal of the 2007 edition for 28 April 2027.
[BIS Gazette notification, item 2](https://egazette.gov.in/WriteReadData/2026/277916.pdf#page=8).

The 2026 member path uses material and section classifications, yield-dependent flexural buckling curves,
lateral-torsional buckling of symmetric I beams, beam-column interaction under concurrent actions, and the
slenderness limits in Tables 1–3, 7, 10 and 13–19. It records separate compression-flange lengths for each
moment sign. The Table 1 and IS 2062 product minimums both apply to supported hot-rolled grades.
Fire-resistant and seismic steel designations include `FR-Fe410`, `FR-Fe490` and `E350S`.
For compression the published 14.1.2.1 equation and Table 8 differ. The engine uses the lower resistance
from the printed equation and records it for review.

For seismic design under 18.3 the declared system controls the response reduction factor in each direction.
Ordinary moment frames detailed to 18.10 use R = 4.0 and ordinary eccentric braced frames use R = 4.5.
The special-system checks identify the applicable IS 18168 requirements and missing connection evidence.

Each 2026 report identifies outstanding checks and the edition of supporting worksheets. Symmetric I and
box sections can use conservative Class 4 effective widths under 10.8.2(d). Slender-web combined shear and
bending, nonprismatic stability, other Class 4 shapes, and weather-resistant steel grades
require separate assessment. IS 11587 weathering steels need product-standard and mill-certificate
confirmation of their strengths. Corrugated-web plate girders require an Annex G check. Declaring a
corrugated web stops the flat-web design path. Generic connections, fire response, frame stability and fabrication require
project review before completion. For the 11.7 screen, supply `cfg["is800_second_order"]` with Boolean
`clad` and `includes_cladding_stiffness` and `load_factors_by_combo` containing `lambda_cr` and `lambda_p`
for each combination. The package lists each required analysis method and any missing combination.

## Product shape (unchanged)

brief → OpenSees → `report.html` + `viewer_3d.html` + agent contract (`contract/AGENT_START.md`).

## License

MIT — see LICENSE / NOTICE / DISCLAIMER.md.
