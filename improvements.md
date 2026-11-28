# Biomarker tracker improvement plan

Prepared 2026-11-29 against local commit `6ea17fa` (release 1.3.3).

## 1. Outcome and priorities

Make the existing tracker dependable: preserve what each laboratory actually reported, prevent cross-user changes, require review before publication, and make every biomarker identity, conversion, and applied interval auditable. Retain React, FastAPI, SQLite, local processing, and Docker. UI inspiration comes last; this is not a redesign.

Priority order:

1. Fix authorization and data-loss bugs; establish regression checks.
2. Build the fresh database schema and reliable seed tooling.
3. Audit **all 104 existing seed entries**, including descriptions, identifiers, aliases, units, and conversions. Expand only after existing coverage is accounted for.
4. Make extraction, confirmation, interpretation, charts, exports, and restore agree.
5. Apply selected Vital Atlas presentation improvements to existing screens.

The improvement handover says there is no deployed database to preserve. Use a clean development database and a documented explicit reset; do not build a legacy data migration. This document does not authorize deleting any files now. Once the new schema is released, subsequent schema changes must be versioned.

“Bug free” is a release objective supported by explicit invariants, regression tests, and end-to-end evidence—not a claim that passing tests prove absence of defects.

## Implementation checkpoints

- Initial containment is active in the existing app. Report review rejects foreign result IDs atomically. Unknown resolution is owner scoped, and shared unit mutation and destructive reprocessing are disabled pending their replacements. Configuration requires a generated signing secret.
- The [v2 contract](ARCHITECTURE.md), SQLite schema, legacy audit ledger, transactional seed importer, and approved-manifest dry run are implemented separately from legacy startup. Initialize a separate file with `PYTHONPATH=backend python -m app.db.v2_schema --database /path/to/staged-v2.sqlite`. An existing legacy database is rejected without migration or deletion.
- Run the legacy audit with `PYTHONPATH=backend python -m app.db.seed_audit --format json`. It accounts for 104 of 104 records. All 104 remain pending review. See [source intake](CATALOGUE_SOURCES.md) for the verified public starting points and outstanding package evidence.
- Staged backend pieces include a contextual matcher, exact conversion and classification, owner-scoped extraction, transactional confirmation, and confirmed JSON/CSV projection. The staged router composes upload, job status, reprocess, draft mutations, published reads, and original downloads. Draft mutations currently return revision IDs. The live app still uses the legacy workflow.
- Standalone backup/restore and a synthetic PDF journey pass. The next integration work is to acquire and verify pinned catalogue packages, finish reviewer dispositions, provide complete v2 report and revision views, and connect the frontend and deployment to the v2 database. See [local verification and backup commands](DEVELOPMENT.md).
- React Router is locked at 7.18.2. The npm production dependency audit passed after the update. The complete audit still reports development dependency findings for review before release.

## 2. Review scope and current setup

Reviewed inputs:

- `~/Downloads/biomarker-tracker-improvement-handover.md`: primary data-integrity and clean-start requirements.
- `~/Downloads/biomarker-tracker-agent-handover.md`: broader product scope and candidate sources. Its greenfield/app-comparison phase is superseded by improving this repo. Its suggested 150–200 tests is an eventual coverage goal, not permission to pad the catalogue with unverified records.
- `~/Downloads/Vital-Atlas.html`: inspected HTML, CSS, and application code for layout and interaction ideas; not used as a clinical dataset. Browser rendering was not performed in this review.
- Repository README, CLAUDE.md, dependencies, Docker/CI configuration, ORM and seed, parser/pipeline/conversion services, report/biomarker/unknown/export APIs, review/chart frontend code, and test structure.

This review concerns the local checkout; remote `main` was not fetched. External clinical sources and licensing claims in the handovers were not independently validated. Source verification is an explicit implementation task before importing data.

| Area | Current implementation |
| --- | --- |
| Backend | FastAPI 0.115.0, SQLAlchemy 2.0.35, SQLite, Pydantic contracts; pinned Python requirements |
| Frontend | React 19, TypeScript, Vite 8, React Router 7, TanStack Query, Tailwind 3, Recharts 3; committed npm lockfile |
| Identity | JWT access tokens, refresh cookies, users/admins, impersonation; account ownership on reports |
| Ingestion | PDF/image rasterization, Tesseract, regex parser, alias lookup, in-process background task |
| Storage | Reports and float-valued result rows; shared biomarker catalogue with four global range bounds and JSON conversion tables |
| Startup | `create_all`, swallowed raw ALTER exceptions, seed sync, sex-specific result relinking |
| Delivery | Multi-stage Docker, persistent data volume, AMD64/ARM64 image publishing |
| Tests | Backend parser/conversion/pipeline/preprocessor/seed/API tests; no frontend test script |
| CI | Backend tests on PRs; frontend lint is absent; container build/publish runs on push/release, not PR validation |

Baseline attempts during review:

- `DATA_DIR=/tmp/biomarker-plan-review-data PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=backend pytest backend/tests -q -p no:cacheprovider`: collection blocked by `ModuleNotFoundError: sqlalchemy`.
- `cd frontend && npm run lint && npm run build`: lint blocked by missing `eslint`; build consequently did not run. `frontend/node_modules` is absent.
- Container build, running-app checks, OCR integration, and dependency vulnerability scans were not performed. Do not describe this baseline as passing.

## 3. Findings to drive regression tests

The following are code-review findings; reproduce them in focused tests before fixing. File references are relative to the repository root.

| ID | Priority | Evidence and consequence | Planned work |
| --- | --- | --- | --- |
| F01 | P0 | `api/reports.py:submit_review` looks up existing results by ID without constraining `report_id`. Owning one report can permit edits to another report's result, including another user's. | A02 |
| F02 | P0 | `api/unknowns.py:resolve_unknown` fetches a global unknown by ID, sets its global resolved state, and adds a global alias. User-result updates are scoped, but shared resolution and future matching are not. | A03 |
| F03 | P0 | `api/biomarkers.py:change_default_unit` allows an authenticated user to change shared units and ranges; startup seed sync can overwrite these changes. | A04, D04 |
| F04 | P0 | No confirmed/draft publication distinction. Pipeline inserts results directly; summary/detail/export queries do not require confirmation. Review includes “Skip review.” | B03, E03, F01 |
| F05 | P0 | Reprocess endpoint deletes results and commits before processing; pipeline also deletes results. Corrections/history can be lost, including on failure. | A05, E03 |
| F06 | P0 | Parser returns only name/float/unit, discards `<`/`>`, ranges and flags; pipeline converts before storing. Exact original values/units cannot be recovered. | B03, D01, E01 |
| F07 | P0 | Three `_compute_zone` implementations in biomarker/report/export APIs use global seed bands and default missing ranges to out-of-range. Failed conversions can still be compared to bounds in another unit. | D03, F01, G01 |
| F08 | P1 | Parser drops subsequent rows sharing a raw name. Summary/detail pick one row per biomarker/report; report summary picks the first. Conflicting repeats can disappear. | E01, F01 |
| F09 | P1 | Date extraction mixes report and collection labels and falls back to any date; ambiguous day/month handling can misdate results. Chart substitutes report ID for absent dates. | E01, F02 |
| F10 | P1 | Matching strips parenthetical context, returns first alias match, and has hormone sex fallbacks. Ambiguity/specimen/method differences can be hidden. | D02 |
| F11 | P1 | SQLite foreign-key enforcement is not configured; no explicit schema version; startup exceptions are swallowed; seed rows are keyed by mutable name. | B02–B04, C02 |
| F12 | P1 | Upload checks extension and reads the whole body before enforcing size. Background tasks receive a request DB session; no durable job recovery or overlap protection. | E02, E03 |
| F13 | P1 | Review uses permissive `parseFloat`; unmatched new rows are filtered out; clearing dates/mappings is not supported consistently; no extraction revision audit. | E04, F03 |
| F14 | P1 | Default development JWT secret exists in code; Compose supplies a known placeholder. README says secret is required, but code does not enforce it. | A06 |
| F15 | P1 | Chart uses current catalogue bands across all historical points and connects results without a comparability contract. Percentage deltas can compare incompatible units. | D04, F01–F02 |
| F16 | P2 | README advertises 71 markers; actual seed has 104. CLAUDE.md describes Router v6 and fuzzy matching, while package/code differ. | G04 |

Additional verification targets, not established failures: refresh-token rotation and concurrent refresh, impersonation authorization and inactive targets, direct SPA deep-link reload, stale React Query caches after account switching/review, atomic report/file deletion, and actual ARM64 OCR startup.

### Seed audit measured in this checkout

- 104 entries in 15 categories; all lack a per-record `source` field and the provenance structure required by the handovers.
- 40 entries have empty/missing conversion tables. This is an audit queue, **not** proof that 40 conversions should be invented. Some tests legitimately have no safe alternate representation.
- 16 hormone entries are eight male/female pairs sharing codes. Move physiological partitions into intervals where test identity is the same; do not collapse genuinely different assays.
- Free T3 and Reverse T3 both use `3051-0`. The handover proposes `3052-8` for Reverse T3; verify exact component/property/specimen against a pinned authoritative release before applying that correction.
- Audit LOINC property versus default unit for every record, including mass versus substance concentration. A duplicate-code check alone will not catch wrong mappings.
- Audit unsupported interpretation in descriptions, including the Reverse T3 narrative, as well as numeric bands. Remove unsupported medical assertions rather than rewriting them as facts.

## 4. Non-negotiable data and behavior contracts

### Fresh schema

Keep SQLite for the current household-scale app. Preserve isolated user accounts; do not add a separate household-sharing feature during this work. An owned subject/profile can initially be one-to-one with an account, with optional DOB and range-selection context. Do not infer missing physiological context from names or account defaults.

| Entity | Required contents and constraints |
| --- | --- |
| Test concepts | Stable seed key independent of display name; display name/category/neutral description/value type; specimen/property/method context; active/retired state |
| Codes and aliases | Separate rows with source/version/review status; code mapping rationale; contextual aliases can be ambiguous; user aliases scoped to owner; curated aliases distinct |
| Sources and seed releases | URL/citation, upstream release/date, retrieval/import dates, checksum, license/attribution/use restrictions, importer and validation versions, reviewer/change notes |
| Units and conversions | Canonical UCUM codes and exact display spellings; supported units; explicit concept-scoped rule, direction, factor/offset or approved formula ID, applicability/source/version/review state |
| Documents and extraction runs | Owner/subject, file hash/storage key, upload/report/collection dates separately, date precision/source, lab, run ID, parser/OCR version, page/text evidence, job state/error |
| Observations and revisions | Nullable concept; immutable extracted label/value/comparator/unit/range/flag; separately reviewed values; numeric or qualitative type; normalized fields and conversion version; specimen/method; confirm/reject state; revision/actor/time/reason |
| Interval/target records | Kind, nullable bounds, endpoint semantics, unit, source/version, lab/specimen/method/platform, age/physiological/pregnancy/population partitions, effective dates, evidence/review status |
| Interpretations | Observation revision plus applied interval snapshot/source/version, classification/reason, interpretation-engine version; historical interpretation cannot drift with seed updates |
| Preferences | Owner + concept + preferred display unit; does not mutate catalogue, source observations, or another user's view |

Use decimal arithmetic and a representation that round-trips exactly through SQLite and JSON; choose/test canonical decimal strings or another explicitly lossless encoding. Merely declaring SQLAlchemy `Numeric` is not sufficient evidence of lossless SQLite behavior. Reject NaN/infinity. Plotting floats are derived presentation values only.

Enforce foreign keys on every connection; add indexes for ownership, document/run/revision lookups, concept + collection date, and hash deduplication within owner scope. Define deletion policies explicitly. Constraints must prevent invalid states, orphan rows, reversed interval bounds, and duplicate active publication—not prevent legitimate repeated observations.

### Interpretation and publication

1. Extraction creates a draft. Explicit confirmation publishes a revision transactionally. Unmatched confirmed rows remain visible in the report but excluded from concept-specific trends.
2. Reprocessing creates a new draft; the previous confirmed revision remains active until replacement confirmation. Retries and concurrent submissions are idempotent or conflict clearly.
3. Preserve the exact report interval/flag. An uninterpretable printed interval requires review; do not silently replace it with a fallback.
4. If no printed interval exists, select a fallback only when exactly one sufficiently reviewed record matches all required context at collection time. Missing required age, specimen, method, lab, partition, or effective-date context means no fallback.
5. Separate laboratory intervals, clinical decision limits, therapeutic ranges, and wellness/personal targets. Targets never determine the lab abnormal badge.
6. Computed status supports below/within/above, unknown, indeterminate, and not applicable, with explicit reasons. Preserve a reported flag even when it disagrees with computation.
7. For censored results, classify only if every possible value has the same classification; otherwise indeterminate. Exclude them from exact deltas. Use endpoint inclusivity and unrounded decimal values.
8. Conversion must transform result and interval together using a verified rule. Unknown units retain their original spelling and value; normalization failure must block comparisons, not erase results.
9. Trends require compatible concepts, units, specimen, and method. Do not treat different LOINC codes as interchangeable without an explicit reviewed comparability rule. Missing dates remain undated, not fabricated timestamps.
10. No generic mass-to-molar rule, no universal Lp(a) conversion, no automatic clinical intervals from research datasets, and no medical advice generated from direction of change.

## 5. Work packets for cheaper models/agents

Checked packets have local implementation and focused verification. Additive v2 packets remain staged until the coordinated cutover. `L` means a cheaper implementation model should be sufficient with the fixed contract and tests. `R` means a bounded implementation packet needing stronger technical review. `C` means evidence curation: an agent can gather/format evidence, but cannot self-certify clinical correctness. No model-generated citation or numerical rule is accepted without source inspection.

Aim for one behavior and roughly 1–3 hours per packet; split further if it exceeds about five implementation files or needs new design decisions. Each packet includes its focused tests. Cross-stack cutover is deliberately a later integration gate; keep the main branch runnable using additive modules or an integration branch until the new API/frontend are ready. Do not expose incomplete new flows.

### A. Baseline and immediate containment

| Done | ID / class | Depends on | Scope and files | Acceptance |
| --- | --- | --- | --- | --- |
| [x] | A01 / L | — | Reproducible local test environment; `backend/tests/conftest.py`, dependency setup docs. Isolate startup DB/files as well as request sessions. | Backend suite/lint/build results recorded with versions; tests never initialize normal `DATA_DIR`; existing failures listed individually. |
| [x] | A02 / R | A01 | Fix review ownership in `api/reports.py`; validate all IDs before any mutation. | Another user's result ID and another report's result ID both rejected; mixed valid/invalid payload rolls back wholly. |
| [x] | A03 / R | A01 | Contain unknown resolution in `api/unknowns.py`. Disable shared alias mutation by ordinary users pending new scoped tables. | User A cannot resolve B's unknown by ID, change B's unresolved state, or influence B's future matches. |
| [x] | A04 / L | A01 | Contain shared default-unit mutation in `api/biomarkers.py`; temporarily disable mutation and its UI control until D04. | Ordinary users cannot change shared units/ranges; useful original-unit display remains available. |
| [x] | A05 / L | A01 | Disable destructive reprocessing until revision-safe replacement is available; report API/button only. | Existing corrected rows survive attempted reprocess; UI explains temporary unavailability. |
| [x] | A06 / R | A01 | `core/auth.py`, auth/admin endpoints, Compose config: fail closed on missing/known-placeholder secrets; verify impersonation and token lifecycle. Split token fixes separately if found. | Production startup rejects defaults; explicit test configuration works; non-admin/disabled-target access blocked; account isolation regressions pass. |
| [x] | A07 / L | A01 | `.github/workflows/ci.yml`: PR lint/type build, backend suite, non-publishing container build; use locked frontend install. | A lint/build failure blocks PR; PR build cannot publish; existing release flow preserved. |

Gate A passed locally. Authorization regressions are green and destructive operations are contained. See [development checks](DEVELOPMENT.md).

### B. Database contracts and implementation

| Done | ID / class | Depends on | Scope and files | Acceptance |
| --- | --- | --- | --- | --- |
| [x] | B01 / R | A01 | Write schema/API/state-machine contract and representative JSON fixtures in `docs/`; finalize decimal encoding, alias scope, revision ownership, and status reasons. | Reviewer can trace raw → draft → confirmed → interpreted → exported without lost context; frontend/backend agree on nullable/text values. |
| [x] | B02 / R | B01 | Catalogue/source/unit/interval ORM tables and fresh schema version. `db/models.py` or focused new model modules. | Invalid references/bounds rejected; identical names can represent distinct contextual concepts; aliases do not force false uniqueness. |
| [x] | B03 / R | B01 | Documents/runs/observations/revisions/interpretations/preferences ORM tables. | Original extraction immutable through edits; one active confirmed revision; exact decimal/text/comparator round-trip; owner joins enforced. |
| [ ] | B04 / L | B02, B03 | `db/database.py`, fresh initialization/reset CLI, startup schema check; replace silent ALTER and legacy sex migration at cutover. | Empty DB initializes deterministically; unknown schema fails clearly; reset requires explicit target/confirmation and cannot silently run at startup; FK checks and reopen pass. |
| [x] | B05 / L | B02, B03 | Indexes, transaction boundaries, deletion behavior and SQLite concurrency configuration. | Integrity checks pass after rollback/delete; duplicate confirmation constrained; simultaneous readers/import writers handled; representative query plans use intended indexes. |

Gate B: schema review and destructive reset review complete. No legacy-data migration deliverable. Future schema versions have an explicit upgrade mechanism.

### C. Seed infrastructure before seed expansion

Suggested structure: `db/seed/manifest.json`, `db/seed/catalogue/`, `db/seed/units/`, `db/seed/conversions/`, `db/seed/intervals/`, plus `docs/catalogue/` and an importer/validator command. These are proposed paths, not files that already exist. Keep approved runtime seed distinct from quarantined candidates and restricted upstream downloads.

| Done | ID / class | Depends on | Scope | Acceptance |
| --- | --- | --- | --- | --- |
| [x] | C01 / L | B01 | Machine-readable audit ledger and source manifest schema; one entry for every current seed row. | Exactly 104 original rows accounted for by stable legacy audit key; each has status/owner/reason and eventual concept mapping or retirement reason. |
| [x] | C02 / R | B02, B04, C01 | Replace name-based startup sync with versioned, transactional importer keyed by stable IDs. | Same release imported twice changes nothing; rename does not duplicate; invalid batch rolls back; local curation/user aliases/preferences preserved; startup does not rewrite history. |
| [x] | C03 / L | C01, B02 | Seed validator CLI with human-readable and JSON diagnostics. | Reports missing provenance/license state, invalid units/rules/ranges, duplicate concepts/codes, ambiguous aliases, dangling links and unsupported alternate units; approved-seed errors cause nonzero exit. |
| [ ] | C04 / C | C01 | Verify source acquisition/version/terms; LOINC for identity, UCUM for units, CLCI for candidate local aliases. Record exact rows and mapping rationale. | Pinned inputs/checksums where available; reproducible acquisition instructions; restricted files excluded; no assumption that code license covers medical data. |
| [ ] | C05 / C | C03, C04 | Small end-to-end pilot: Free T3/Reverse T3, HbA1c, hemoglobin, ferritin, glucose, creatinine, Lp(a). | Identity/property/specimen verified or explicitly unmapped; no inherited unsourced bands; all required unit fixtures pass before batch expansion. |
| [ ] | C06 / L | C02, C03 | CI catalogue coverage report and contributor template. | Every approved concept has evidence, explicit conversion capability, neutral description and reviewed aliases; every legacy row has disposition; quarantined data never auto-loads. |

#### Complete catalogue audit batches

Each row is a separate C-class work packet, dependent on C03–C05. Split a row into subpackets of at most 8–10 concepts if source research grows. Work on separate data files; an integration owner merges the manifest. Source evidence is reviewed before promotion, not after.

| Done | ID | Existing records to audit | Focus |
| --- | --- | --- | --- |
| [ ] | S01 | Lipids: Total Cholesterol, LDL, HDL, Triglycerides (4) | Direct/calculated distinctions; analyte-specific conversions |
| [ ] | S02 | Metabolic: Glucose, HbA1c, Insulin (3) | Collection/fasting context; affine conversion and precision |
| [ ] | S03 | Creatinine, eGFR, Urea, Urate, Cystatin C, Microalbumin, UACR (7) | Serum/urine and concentration/ratio; eGFR equation/method; urea versus BUN |
| [ ] | S04 | Calcium, Adjusted Calcium, Phosphate, Sodium, Potassium, Chloride, Bicarbonate, Magnesium (8) | Calculated versus measured; ionic/total distinctions; unit evidence |
| [ ] | S05 | Thyroid: TSH, Free T4, Free T3, Reverse T3, Total T3, Total T4, Thyroid Peroxidase Ab, Thyroglobulin Ab (8) | Known duplicate code; free/total/reverse; antibody assay context |
| [ ] | S06 | Vitamins: D, B12, Folate, Selenium, A, E (6) | Vitamin D forms; serum/red-cell variants; method and specimen |
| [ ] | S07 | Ferritin, Iron, UIBC, TIBC, Transferrin, Transferrin Saturation (6) | Calculated ratios versus concentration; UK/Indian labels |
| [ ] | S08 | WBC, Hemoglobin, Haematocrit, RBC, MCV, MCH, MCHC, RDW (8) | Fraction versus percent; RDW variants; count units |
| [ ] | S09 | Platelets, MPV, Neutrophils, Lymphocytes, Monocytes, Eosinophils, Basophils (7) | Absolute versus percentage differential; lakhs/cumm and /cumm |
| [ ] | S10 | ALT, AST, Total Bilirubin, ALP, GGT, Total Protein, Albumin, Globulins, Direct Bilirubin, LDH (10) | Activity units; total/direct; calculated globulins |
| [ ] | S11 | CRP, Homocysteine, ESR, HsCRP, IL-6 (5) | Assay sensitivity and intended comparison; units |
| [ ] | S12 | Cortisol and male/female Testosterone, SHBG, LH, FSH (9 rows) | Merge only identical concepts; retain range partitions and collection context |
| [ ] | S13 | Male/female Estradiol, Progesterone, Prolactin, DHEA-S (8 rows) | Eight legacy rows mapped without losing applicability context |
| [ ] | S14 | Lp(a), ApoB, ApoA1, Troponin I, Troponin T, BNP, NT-proBNP (7) | Non-convertible units; method-specific troponin; distinct peptides |
| [ ] | S15 | PSA, Zinc, Copper, Fibrinogen (4) | Total/free PSA scope, specimen/method; no generic clinical cutoffs |
| [ ] | S16 | Lead (Blood), Mercury (Blood), Arsenic (Urine), Calprotectin (4) | Specimen, timed urine/creatinine ratios, stool context |

Batch counts total 104. The final approved concept count may differ because of justified merges/splits. Audit completion requires an explicit disposition for every original record; do not silently delete unsupported records or mark candidates approved to reach a count.

For **every** record: verify identity/property/specimen/method; review all identifiers and aliases; separate UK/Indian spelling evidence from clinical equivalence; preserve display unit and canonical unit; validate every conversion direction; remove unsourced ranges; record provenance/reuse terms/reviewer; add a synthetic matching fixture and applicable numeric/negative conversion fixtures. Empty conversion coverage must state why (same-unit only, non-convertible, or pending evidence).

After all batches pass, create a separate gap list from representative report fixtures (e.g. percentage differentials, urinalysis, missing common panels). Add reviewed concepts in batches of at most ten. Do not bulk import all LOINC or chase 150–200 entries at the expense of correctness.

### D. Deterministic interpretation services

| Done | ID / class | Depends on | Scope | Acceptance |
| --- | --- | --- | --- | --- |
| [ ] | D01 / R | B01, C05 | Decimal unit service replacing `services/unit_converter.py`; structured success/unsupported/ambiguous result. | Unicode/display aliases preserved; value and interval convert together; verified affine and round-trip fixtures pass; incompatible pairs rejected; no silent default-unit relabel. |
| [ ] | D02 / R | B02, C05 | Contextual matcher replacing `_match_biomarker`; return candidates/reason/evidence rather than first match. | Free/Reverse T3, absolute/percent counts, serum/urine and method collisions stay distinct; ambiguous alias stays unresolved; unknown sex does not choose a hormone variant. |
| [x] | D03a / R | B03, D01 | Pure classifier for supplied intervals and comparators. | Missing ranges unknown; mismatched units indeterminate; one-sided/open endpoints tested; reported flag kept separately; rounding cannot change status. |
| [x] | D03b / R | B02, B03, D03a | Fallback selector and interpretation snapshot persistence. | Age at collection/effective dates honored; missing required context or multiple eligible records yields unavailable; seed update cannot alter old interpretation. |
| [ ] | D04 / L | B03, D01 | Owner-scoped display preferences and safe comparison helper. | A's unit choice does not affect B or stored raw fields; same incompatible method/unit pair is rejected in both chart and delta helper. |

### E. Extraction and confirmation

| Done | ID / class | Depends on | Scope | Acceptance |
| --- | --- | --- | --- | --- |
| [x] | E01a / R | B01 | Parser value/range/flag contract in `services/parser.py`; synthetic text fixtures. | Raw numeric/text values, comparator, source unit, one/two-sided interval, flag and original line survive; repeated names not dropped. |
| [x] | E01b / L | E01a | Date and metadata parsing with explicit confidence/provenance. | Collection date preferred over report/upload date; ambiguous dates require review; missing dates remain missing; page evidence retained. |
| [ ] | E02a / R | B03 | Upload validation/storage helper in report API. | Streamed limit, content signature validation, bounded page/pixel processing, malformed/encrypted/empty input behavior, cleanup on failed DB write; owner-scoped hash duplicates detected without leaking another user's files. |
| [x] | E02b / L | E01a | Local embedded-text path before OCR, per-page evidence; preprocessor/OCR integration. | Digital, scanned and mixed-page synthetic PDFs work; text pages avoid unnecessary OCR; local processing and cleanup verified. |
| [x] | E03a / R | B03, B05, D02, E01b, E02 | Durable extraction-run state and worker-owned sessions in pipeline. | Retry/restart/delete races do not create duplicate publications; overlapping runs controlled; errors scrubbed of report content; failures leave confirmed revision intact. |
| [x] | E03b / R | E03a | Transactional confirm/reject/replacement service and optimistic revision checks. | Draft invisible in published views; atomic confirmation; stale review gets conflict; repeat confirm is idempotent; successful replacement preserves audit and old revision. |
| [ ] | E04 / L | E03b, D03b | Review API schema + correction endpoint. | Edit/clear label/date/mapping/unit/value/range/flag/notes; unknown and qualitative rows retained; validation never silently skips requested rows; originals remain inspectable. |

For dependencies, `E02` means both E02a and E02b. Re-enable reprocessing only after E03a/E03b pass. A durable SQLite job table and a bounded local worker are sufficient initially; do not add Redis/Celery without evidence it is needed.

### F. Correct application behavior before visual polish

| Done | ID / class | Depends on | Scope | Acceptance |
| --- | --- | --- | --- | --- |
| [ ] | F01 / R | E03b, D03b, D04 | Shared confirmed-observation query/serialization service; summary, detail and report APIs. | Same observation has identical status/unit/range provenance everywhere; only active confirmed revisions included; repeated same-draw results preserved or explicitly disambiguated. |
| [ ] | F02 / L | F01 | `TrendChart.tsx`, detail page/API types. | Time axis uses real collection dates; undated results listed separately; per-point interval/source; gaps for incompatible series; censored points distinct; no exact deltas for censored/zero-baseline/qualitative data. |
| [ ] | F03a / L | E04 | `ReviewReport.tsx`, API types: original page/line alongside editable fields. | Numeric/text/comparator edits persist; source access authorized; invalid data gives row errors; explicit confirmation; unresolved rows remain visible. |
| [ ] | F03b / L | F03a | Review state/error UX and query invalidation. | No stale draft on report route change; dates/tags can be cleared; errors retain work; double submit prevented; save/reload and account-switch cache isolation tested. |
| [ ] | F04 / L | F01, F03 | Dashboard/report list/manual-entry states and search. | Needs-review and unknown-range filters; confirmed unmatched rows visible in report; manual entry follows same confirm path; no misleading “normal”/“optimal” fallback. |

For dependencies, `F03` means both F03a and F03b. These are correctness-driven UI changes and should not wait for the final visual phase.

### G. Export, recovery, integration and release

| Done | ID / class | Depends on | Scope | Acceptance |
| --- | --- | --- | --- | --- |
| [ ] | G01a / L | F01 | `api/export.py`: replace duplicated interpretation and update PDF labels. | PDF agrees with screen; original and displayed units distinguished; no draft/superseded observations or other-owner data. |
| [ ] | G01b / L | F01 | Versioned CSV/JSON exports and schemas. | Original + normalized values, comparator/text, dates, range/flag, provenance and revision IDs exported; CSV formula-like text safely escaped; round-trip fixture. |
| [ ] | G02 / R | B04, E03, G01b | Consistent backup/restore of DB, uploads, required configuration and manifest. | SQLite-consistent snapshot, hashes and schema checked; restore into separate empty instance reproduces values, revisions and files; corrupt/unsafe archives rejected. |
| [ ] | G03 / R | A07, F01–F04, G01–G02, S01–S16 | Synthetic end-to-end integration suite; update existing tests that encode unsafe legacy behavior. | UK/Indian digital/scanned fixture matrix passes; owner isolation and reprocess failure scenarios pass; frontend lint/build and PR container build pass. |
| [ ] | G04 / L | G03 | README, CLAUDE.md, environment example, catalogue contribution/reset/backup docs. Verify dependency and container configuration; audit app license file. | Fresh install matches docs; secret required; deep-link reload/API 404 behavior verified; counts generated from seed; dependency findings recorded and fixes scoped. |
| [ ] | G05 / R | G04 | Release rehearsal on fresh persistent volume plus restored instance. | Restart persistence, deletion, failed-job recovery, original download, export, and restore exercised; AMD64/ARM64 smoke evidence or explicit unresolved blocker. |

For dependencies, `E03` means E03a/E03b; `G01` means G01a/G01b. Keep container publish/deploy separate from validation. Release cannot proceed with unresolved P0/P1 correctness or isolation failures.

### H. Vital Atlas-inspired improvements — last

Retain the current navigation, routes, branding, dark/light mode, and component stack. Adopt small presentation ideas from the reference; do not transplant its localStorage/IndexedDB persistence, hardcoded medical ranges, simplified conversion logic, repeated-marker restrictions, or latest-range-across-history chart behavior.

The reference uses a soft off-white background (`#f6f6fb`), dark indigo surfaces (`#20203c` / `#26253f`), coral accents, restrained borders, compact tables, pastel category icons, and a responsive two-column overview. Treat colors as inspiration, and preserve readable contrast/status semantics in both existing themes.

| Done | ID / class | Depends on | Small change | Acceptance |
| --- | --- | --- | --- | --- |
| [ ] | H01 / L | G05 | Shared spacing/typography/border tokens in existing CSS/Tailwind; clearer page title and upload/manual-entry actions. | Existing layout/routes unchanged; keyboard focus and light/dark contrast checked; before/after desktop/mobile screenshots. |
| [ ] | H02 / L | H01 | Optional compact latest-results table on Dashboard, inspired by Vital Atlas columns and category marks. | Value/unit/date/status visible; label+icon as well as color; unknown/indeterminate filter; card view still usable on narrow screens. |
| [ ] | H03 / L | H02, F02 | Reuse corrected TrendChart for a single selectable biomarker spotlight and time-window control. | Shows only confirmed comparable data, source interval semantics and correct date bounds; empty/one-point states; no duplicated calculation engine. |
| [ ] | H04 / L | H02 | Recent reports and supplement/medication context alongside overview using existing records. | Links reach current routes; mobile stacks cleanly; supplements presented as context, without causal claims or a new notes subsystem. |
| [ ] | H05 / L | H03, H04 | Review/detail readability and accessibility pass: compact provenance drawer, touch targets, table overflow, status badges. | At 375px, 768px and desktop: no lost controls, keyboard access/focus, loading/error/empty states, no color-only meaning; functional suite remains green. |

Do not begin H until catalogue accounting, confirmation safety, interpretation consistency, and restore verification pass. Any functional defect discovered during polish returns to its owning packet before cosmetic completion.

## 6. Verification matrix and release gates

Every regression should demonstrate the intended invariant with meaningful input/output, not simply restate implementation. Do not weaken assertions merely to preserve old global-zone behavior.

| Fixture/scenario | Required outcome |
| --- | --- |
| User A reviews own report with user B's result ID | Entire mutation rejected; neither record changes |
| User A resolves an unknown or changes display unit | B's mappings, preferences and results unchanged |
| `<5` against synthetic interval `3–7` | Comparator retained; indeterminate; no exact percentage change |
| Synthetic `140 g/L`, report range `130–170 g/L`, display `g/dL` | `14` and `13–17`; same classification; raw fields intact |
| Missing range, zero bound, one-sided/open bound | Unknown when missing; zero is a real bound; endpoint semantics honored |
| Reported H/L conflicts with computed status | Both visible with attribution; neither silently overwritten |
| Two labs with different intervals | Each point retains its interval; no single current band rewrites history |
| Missing fallback context or overlapping eligible records | No inferred applicable range |
| Seed update changes a source interval/conversion | Existing confirmed interpretation unchanged; explicit re-interpretation creates an audited revision |
| HbA1c affine conversion and reverse conversion | Verified source/formula version, representative values and tolerances; no premature rounding |
| Lp(a) mass versus molar; different troponin assays | No invented conversion or joined trend |
| Free T3 / Reverse T3; absolute / percentage differential | Distinct context-aware matches; collisions remain unresolved |
| Unknown unit, trace/positive/negative, decimal comma, scientific notation | Raw data survives; safe parsing or review requirement, no fabricated number |
| Duplicate file; repeated name with differing values | Duplicate upload detected within owner; conflicting observations retained for review |
| Collection date differs from report/upload date | Collection used; ambiguous/missing dates explicitly handled |
| Digital, scanned, mixed/multiple-page PDF; OCR noise | Page evidence retained; uncertain fields editable; extraction failure actionable |
| Draft / rejected / superseded extraction | Excluded from confirmed trends, alerts and result exports |
| Reprocess failure/restart/concurrent confirm | Prior confirmed revision stays active; no duplicate publication or partial replacement |
| Save/reload review, clear date/mapping, unmatched manual row | Corrections preserved; original evidence and revision history retained |
| Fresh init / repeated import / interrupted seed import | Deterministic seed; no duplicate rows; transactional rollback |
| Backup and restore with original files | Record counts, hashes, raw/normalized values, provenance and revisions match |

Use synthetic or de-identified fixtures only. Keep expected values explicit; synthetic bounds are test inputs, never seed evidence. Add a small real OCR integration suite separate from fast mocked parser tests. Add frontend tests for review-state transitions and API-contract handling, then a short browser suite for upload → review → confirm → chart → export; do not rely solely on screenshots.

Standard checks after dependencies are installed:

```sh
# From repository root; use an isolated temporary DATA_DIR for backend tests.
PYTHONPATH=backend pytest backend/tests -q

# From frontend/
npm ci
npm run lint
npm run build

# From repository root; build only, no publishing.
docker build -t personal-health-tracker:verify .
```

Add the new validator, frontend tests, and end-to-end commands to scripts/CI when implemented; proposed commands must not be documented as already available. Run targeted tests per packet and all applicable gates at integration. Fix and rerun a failing gate; record environmental blockers honestly.

Release checklist:

- [ ] No unresolved P0/P1 isolation, data-loss, interpretation or confirmation failures.
- [ ] 104/104 legacy seed rows accounted for; every approved runtime record passes provenance/unit/mapping validation; candidate data excluded.
- [ ] No unsourced universal reference/optimal bands in the approved seed or descriptions.
- [ ] All publication paths consume the same confirmed revision and interpretation contract.
- [ ] Raw observations, edits and source files survive conversion, reprocess, export and restore.
- [ ] Backend, frontend, OCR integration and container gates pass with recorded evidence.
- [ ] Fresh install, repeat startup, backup/restore and documented reset verified.
- [ ] Cosmetic phase starts only after these functional gates pass.

## 7. Delegation and cost control

Use cheaper models for bounded implementation, fixtures, validators, documentation, and category-sized data formatting. Reserve stronger technical review for B01, ownership/transaction boundaries, interpretation/comparability rules, and final integration. Qualified clinical review is separate from technical/model review for user-facing fallback ranges and decision limits; ship range-unavailable when that evidence is not ready.

Recommended sequence: A → B → C01–C05 → pilot D/E/F → remaining S batches and C06 → G → H. Seed batches can run independently after the source/validator contracts are stable; they must all finish before G03. Avoid running agents concurrently against shared `models.py`, `schemas.py`, `api.ts`, or the central seed manifest. Assign one integration owner to those files. Parallel seed/fixture work should use separate files/worktrees and bounded packets.

Give each worker only this plan's relevant contract, its packet, named files, prerequisite interfaces, and test fixtures—not the entire repo/history. Use this task template:

```text
Implement packet <ID> from improvements.md.
Prerequisites verified: <IDs and commits>.
Read: <contract sections and specific files>.
Allowed scope: <files/behavior>; preserve unrelated work.
Required regression: <input, expected behavior, negative case>.
Do not invent mappings, ranges, conversions or citations.
If a clinical/source fact is unresolved, retain candidate/unmapped state.
Return: changed files, test commands/results, remaining risks, review evidence.
Do not mark complete if acceptance tests are blocked or failing.
```

Each completed packet should update its checkbox and link its implementation/review evidence. Keep schema and medical-data decisions explicit so inexpensive agents implement a reviewed contract rather than independently designing incompatible behavior.

Deferred beyond this plan: full FHIR server, wearables, AI advice/health scores, external cloud report processing, PostgreSQL migration, bulk research-catalogue import, and a replacement frontend. Source links supplied in the two handovers are research starting points; verify the pinned release, exact record and current reuse terms before production use.
