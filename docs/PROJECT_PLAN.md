# Nhịp học — HCMUS activity assistant

Status: implementation plan for a local proof of concept, not an official university service.

## 1. Problem and hypothesis

HCMUS–VNUHCM students need to turn long activity announcements into understandable event details and determine whether the event overlaps their own busy intervals. The risky hypothesis is that a conservative extractor plus explicit student review can produce usable event times without inventing missing information.

Baseline: manually read an announcement, copy times into a calendar, and compare intervals. This prototype reduces copying and makes the comparison and its uncertainty visible. It does not establish source credibility, registration eligibility, training points, or travel feasibility.

## 2. Source and scope register

Implementation baseline: the user's NhomCT.csv, especially the rows tagged Keep. The supplied NhomCT.pdf contains a single 1326 × 753 raster image of a large board; the small flowchart text is not legible. No claim is made to have transcribed that algorithm. The Miro page did not expose readable board content in this session. A high-resolution Frame 5 export is needed to verify exact agreement with its algorithm.

Course sources are the six PDFs in the supplied Computational Thinking folder. Their text was extracted locally, without modifying or publishing the PDFs. Topic 5 and Topic 6 slides themselves carry 2025 footers despite living in the 2026 folder; preserve that distinction.

Keep:
- Manually pasted announcement and optional HTTP(S) source URL; do not crawl the URL.
- Title, start, end, location, field-level evidence, and explicit missing/conflicting warnings.
- Student review/correction before calendar comparison.
- Manual busy-interval entry and local persistence.
- Three schedule outcomes: conflict, clear, insufficient information.
- Conflict preferences: keep activity, keep busy schedule, handle later. Preferences never silently erase a conflict or delete a calendar item.

Defer:
- Google Calendar authorization/sync, social scraping, source monitoring, cross-post merging.
- Training-point calculations, eligibility/ranking, reminders, evidence uploads, participation history.
- General chat, online accounts, shared hosting, automatic registration.

Academic-brief amendment: the later-supplied 2026_Project_Virtual_Assistant_Academic.pdf is the authoritative project target. Its R4 explicitly requires an AI-enabled capability, so a rules-only system would be incomplete. Include real local Ollama inference for semantic title/location extraction with verbatim evidence checks; preserve deterministic time parsing and overlap computation. On timeout, unsupported output, or unavailable model, visibly fall back to rules. Include local course-document retrieval with page/source metadata for R3; this auxiliary reference search is not an expansion into university-policy advice.

## 3. Decomposition and contracts

System
  Announcement
    Validate pasted text and source URL
    Extract conservative field candidates and evidence
    Mark missing, invalid, or ambiguous values
  Student review
    Show original text alongside editable fields
    Require explicit confirmation of times
  Busy schedule
    Add/remove valid dated intervals
    Require confirmation that the relevant schedule has been reviewed
  Comparison
    Validate both event and busy intervals
    Compute exact half-open interval intersections
    Return result with reasons and overlap evidence
  Interface and privacy
    Vietnamese-first responsive blue HTML workspace
    Persist on this browser only; provide explicit clear-data control
    No student content sent to an external model

API contracts:
- POST /api/extract: text and optional source_url -> structured event, evidence, warnings, requires_review, engine, trace.
- POST /api/check: reviewed event, busy intervals, schedule_confirmed -> status, reason, conflicts, warnings, trace.
- GET /api/health: local service state and engine.

All timestamps use explicit ISO 8601 offsets. The interface uses Vietnam time (UTC+07:00). Unknown fields are null, not guessed defaults. Busy intervals have unique local identifiers. Event comparisons use concrete dates, not recurring weekly schedules.

## 4. Algorithm proposed from the readable abstraction

1. Validate input size, type, and optional URL. Never fetch a source URL.
2. Identify explicitly labeled title, location, event date/time candidates. Do not substitute registration deadlines or check-in times for the event start.
3. Keep exact supporting text. If year/time is missing, invalid, or ambiguous, preserve uncertainty rather than filling a default. Derive an end only from an explicitly stated duration and a valid start.
4. Display extracted fields and warnings for student correction. Do not conclude availability until the time information is reviewed.
5. Receive validated busy intervals. An empty list is not proof of a free schedule until the student explicitly confirms schedule coverage.
6. If required event times or calendar data are invalid/unconfirmed, return insufficient.
7. For each busy interval B and event E, conflict iff E.start < B.end AND B.start < E.end. Overlap is [max(starts), min(ends)). Touching endpoints do not overlap.
8. Return all overlaps in input order, or clear only when reviewed data permits it. Missing location alone does not block a time-only conclusion.
9. Record a conflict preference only on explicit student action. Do not reinterpret it as removal of the mathematical overlap.
10. Invalidate the displayed result whenever underlying inputs change.

Comparison complexity: O(n) time for n busy intervals, O(k) output space for k overlaps, plus input storage. The rule extractor is a transparent baseline, not a trained model or a general language understanding system.

## 5. Milestones and Git checkpoints

M1 — docs: scope, source limits, contracts, plan, and evaluation protocol.
M2 — feat(core): tested local extraction and deterministic overlap engine, HTTP API.
M3 — feat(ui): responsive HTML workspace, editable review, local busy schedule and honest uncertainty states.
M4 — test: integrated browser checks, security/edge-case tests, startup instructions and evaluation evidence.

Commit each important stage separately. Push only to the user-designated repository https://github.com/1am1am/Agentic-Virtual-Assistant when authenticated. Fetch existing remote history before deciding how to publish; never overwrite it or force-push. Do not commit course PDFs, student messages, secrets, browser storage, or local runtime artifacts.

## 6. Computer-fit decision

Observed machine: Linux, approximately 14 GiB RAM and NVIDIA RTX 3050 with 6 GiB VRAM. Ollama was initially absent. The local deterministic service uses only Python's standard library; the HTML/CSS/JavaScript frontend has no remote dependencies. A user-local Ollama installation and the roughly 986 MB Qwen2.5 1.5B Q4_K_M model are selected for an initial resource-constrained experiment. Actual download, startup, inference latency and output validation must be recorded before claiming AI is working. No privileged system installation or changes to Hermes configuration are needed.

The bounded agent routes validate -> deterministic time extraction -> local semantic AI -> evidence validation -> student review -> deterministic comparison. AI handles language uncertainty in title/location, never trusted calendar arithmetic. Local reference search routes separately to page-grounded lexical retrieval. Model failure routes to a visible rules-only result; it does not satisfy a claim that AI ran. Evaluate at least 30 Vietnamese announcements before claiming field accuracy. A smaller model is a starting experiment, not a guarantee of correctness.

## 7. Acceptance and evaluation

Automated functional checks:
- Explicit Vietnamese event times and location are extracted with evidence.
- Missing year/end, malformed dates, ambiguous multiple event times, and registration/check-in distinctions never become invented values.
- Duration-derived end uses a real valid start; end must follow start.
- Overlap, containment, adjacency, overnight intervals, timezone equivalence, multiple busy items.
- Empty unreviewed calendar -> insufficient; explicitly reviewed empty calendar -> clear if event is complete.
- Invalid busy interval -> insufficient, not silently ignored.
- Missing location alone does not prevent a time-only result.
- Malformed payloads/URLs, excessive body size, cross-origin requests, and unknown paths fail safely.
- Student input is rendered as text, not executable markup.
- Every edit invalidates a stale result. Local-storage failure does not crash the page.

Browser checks: complete the core workflow on desktop and mobile viewports; inspect primary screenshot, focus/labels, loading/error/empty states, reload persistence, and conflict preferences. Record actual output separately from planned checks.

Human evaluation not yet performed: ask at least five consenting students to paste an announcement, correct its dates, add a busy class, interpret the overlap, and explain the insufficient-data state. Record completion time, errors, hesitation, and anonymized feedback. Never invent student results.

Proposed extractor evaluation: collect at least 30 consented or public Vietnamese announcements, manually label fields/evidence and ambiguous cases, measure per-field correctness and unsupported-value rate against the rule baseline and any later Ollama candidate. Synthetic regression examples prove behavior only; they do not establish real-world accuracy.

## 8. Course traceability

References are local lecture filenames with PDF page numbers, not links to republished material:
- Topic 1, Introduction: four pillars and project evaluation framing (pp. 5–6, 39; review exact slide labels before quoting).
- Topic 2, Problem Analysis: problem framing/root cause and well-defined constraints; use the student task rather than a wish to build a chatbot.
- Topic 3, Decomposition & Pattern Recognition: 3-level decomposition and riskiest-leaf PoC (final project-work slides).
- Topic 4, Abstraction: data attributes/types/formats (p. 22), JSON/CSV (p. 23), function contracts (p. 24), test AI on own data (p. 31), proposal/PoC (p. 36).
- Topic 5, Algorithm: structured steps (p. 18), pseudocode (p. 19), tracing (pp. 21–23), complexity and optimization (pp. 26–29).
- Topic 6, Prototype Development, Testing, and Critical Evaluation: core-value scope (p. 13), traceability (p. 14), functional testing (p. 19), usability (p. 20), accessibility (p. 21), trade-offs (p. 27), definition of done (p. 30).

## 9. Limits and safety

This is a single-user localhost PoC, not a production multi-student server. No authentication or institution-approved data policy is included. Browser-local storage is not encrypted and is inappropriate on shared computers without clearing data. Do not put sensitive identity or evidence documents into announcement text. No official logo is bundled; blue is a college-inspired design choice, not a verified brand-token specification.

Rule extraction intentionally leaves unfamiliar announcement formats unresolved. Review cannot establish that a source is truthful. Complete timestamps and no overlap do not mean the student can travel between campuses in time. Multi-session announcements should be split into one session per analysis until session disambiguation is implemented and tested.
