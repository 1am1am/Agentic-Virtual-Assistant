# Academic requirements and delivery map

Authoritative source: 2026_Project_Virtual_Assistant_Academic.pdf, CSC10014 / Computational Thinking / 2026, supplied locally by the user. Page references below refer to its eight PDF pages. Do not republish the source PDF without permission.

## Minimum system requirements (p. 3)

| ID | Implementation / evidence | Remaining validation |
|---|---|---|
| R1 Problem boundary | PROJECT_PLAN.md and the ten use cases below | Validate actual pain point and targets with consenting students |
| R2 Deterministic capability | Time validation and half-open interval overlap engine with regression tests | Expand real-world calendar cases |
| R3 Data / retrieval | Local page-grounded course index, source filenames, page numbers, SHA-256 provenance, lexical ranking | Human relevance judgments; no claims of policy coverage |
| R4 AI-enabled capability | Local Ollama title/location extraction; literal source evidence checks; observable fallback | Real inference evidence and a labeled Vietnamese corpus; synthetic examples alone do not establish accuracy |
| R5 Routing / orchestration | Rules + AI + evidence validation + review gates; separate reference retrieval; missing information -> clarification | Compare failure modes on real announcements |
| R6 End-to-end interface | Vietnamese HTML connected to real localhost API | Browser verification and student usability sessions |
| R7 Safeguards | Validation, bounded payload/timeouts, localhost-only service, no source crawling, source-as-data prompts, text-only rendering, explicit local storage disclosure | Independent review and stronger security before shared deployment |
| R8 Evaluation | Unit/integration tests, benchmark cases, expected outputs, error taxonomy, documented improvement | Human study and representative real-data benchmark not yet complete |

## Ten representative use cases

1. Paste a complete single-session Vietnamese announcement and inspect its title, time, location and exact evidence.
2. Paste an announcement plus its source URL; retain the URL without crawling it or assuming it is trustworthy.
3. Distinguish registration deadline/check-in from actual activity start; ask for correction if unclear.
4. Receive a missing-end or missing-year announcement; see unknown fields, not invented values.
5. Correct ambiguous extraction manually and explicitly confirm the reviewed time.
6. Add a dated busy class with title/start/end/location; see it after reload on the same browser.
7. Check an activity against an overlapping busy class and inspect the exact intersection.
8. Check an adjacent class; touching endpoints are not a time overlap, but travel feasibility is not promised.
9. Check with an empty/unreviewed calendar; get insufficient information until coverage is confirmed explicitly.
10. Record a conflict preference, search source-grounded reference passages, and clear local data on a shared device.

## Proposed measurable targets, not measured results

- No unsupported timestamp generated in the labeled regression set.
- All deterministic overlap cases match expected status/intersections.
- Every successful AI title/location value has literal evidence in the supplied text.
- Model/network failure yields a visible fallback, never a fake AI success.
- At least 4 of 5 consenting student testers complete the paste -> review -> check task without assistance; record actual time and failures rather than assuming success.
- Before claiming practical extraction quality, label at least 30 representative announcements and report per-field accuracy, abstention rate, unsupported-value rate and latency.

## Submission pack (p. 6)

This repository is a runnable starting system and design/evaluation evidence, not a claim that the entire assessed submission is complete.

- Engineering report: develop a 12–18 page team-authored report from plan, architecture and measured evaluation; no fabricated team history.
- Source/demo: runnable local code, configuration defaults, setup instructions, no credentials or private student data.
- Design pack: system context, component and sequence diagrams, data contracts, routing pseudocode.
- Evaluation pack: repeatable test cases and script, expected outputs, metrics, error taxonomy and before/after evidence.
- Risk pack: failure catalogue, privacy/threat analysis, red-team cases and unresolved risks.
- Presentation: a concise demo script with limitations and measured evidence.
- Logbook: real weekly work allocation and contributions for the 5–7-person team; code generated during this session must be disclosed as AI-assisted and verified, not attributed to invented members.

## Milestone ownership

The assistant can generate and test code and draft documentation. The student team owns real-user interviews, consent, ground-truth labeling, final report and defense, weekly contributions and instructor approval. Do not mark the coursework complete merely because software runs.
