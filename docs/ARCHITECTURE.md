# Architecture and engineering defense

## Context

    Student browser on this computer
       | pasted announcement + manual calendar
       v
    Nhịp học localhost HTTP service
       |-> deterministic parser + interval algorithm
       |-> Ollama numeric-loopback endpoint -> local Qwen model
       |-> local course excerpt index
       v
    Reviewable fields, evidence, uncertainty, exact overlap

No connection is made to Facebook, a campus portal, Google Calendar, or cloud AI. The optional source URL is a reference string, not a fetch target. Model downloads are network setup traffic, not student-data upload. The service is a single-user PoC, not a university-hosted platform.

## Components

    web/index.html + styles.css + app.js
       | JSON requests                      | browser localStorage
       v                                    v
    server.py                            busy intervals / preferences
       |-> orchestration.py
       |     |-> assistant_core.py (time evidence, review warnings)
       |     |-> ai_provider.py (bounded local inference)
       |     `-> literal evidence validation / visible fallback
       |-> assistant_core.py (validated interval comparison)
       `-> knowledge.py -> data/knowledge.local.json

scripts/build_knowledge.py creates the ignored local index from user-owned lecture PDFs with exact filename, page and SHA-256 metadata. The public repository contains the builder, not the lecture PDFs or full generated index. Retrieval is lexical and returns source excerpts, not invented answers. English course material works best with its original terms; accent-folding helps token matching but does not translate queries.

## Sequence: announcement to schedule result

1. Browser sends text and optional source URL to /api/extract.
2. Input validation rejects malformed fields and excessive text.
3. Rules parse explicit dates/times and retain evidence; ambiguity becomes null.
4. AI receives quoted untrusted announcement data on localhost only. It proposes title/location and exact supporting spans, not authoritative timestamps.
5. The output must match the schema and its strings must literally occur in the input. It cannot execute tools or open URLs. This guards unsupported values, not semantic correctness.
6. If AI fails, times out, is busy, or returns unsupported evidence, the result is visibly rules-only.
7. Browser shows original text, evidence, warnings and editable fields. The student must review.
8. Browser sends the reviewed event, busy intervals and coverage confirmation to /api/check.
9. Missing/invalid/unreviewed data -> insufficient. Otherwise compute exact half-open interval overlaps. No-overlap is a time-only conclusion, not travel advice.
10. Browser invalidates the result whenever underlying fields or calendar data change.

## Data contracts

Event review:
    title: text, max 300
    start: offset-aware ISO 8601 timestamp or null
    end: offset-aware ISO 8601 timestamp or null
    location: text or null
    confirmed: boolean
    time_confirmed: boolean

Busy interval:
    id, title, start, end, location
    concrete dates, not recurring weekly rules

Extraction response:
    title, start, end, location, source_url
    evidence: field -> exact input span
    warnings: list
    engine: rules or ollama
    requires_review: true
    trace: processing steps, no hidden model reasoning

Comparison response:
    status: conflict | clear | insufficient
    reason, warnings, trace
    conflicts: busy item and exact overlap_start/overlap_end

## Deterministic pseudocode

    IF event times are missing, invalid, or unreviewed:
        RETURN insufficient
    IF calendar coverage is not confirmed:
        RETURN insufficient
    IF any busy interval is invalid:
        RETURN insufficient
    overlaps = []
    FOR each busy item B:
        IF E.start < B.end AND B.start < E.end:
            APPEND [max(E.start, B.start), min(E.end, B.end)]
    RETURN conflict if overlaps else clear

O(n) comparison time; O(k) overlap output for k matches. Source extraction is conservative and not a general natural-language date interpreter. Multi-session notices require explicit disambiguation, not an arbitrary first date.

## Why these technologies

- Plain HTML/CSS/JS: offline assets, browser-native accessibility, no build chain required.
- Python standard library: transparent small backend, no package-install burden for deterministic behavior.
- Qwen2.5 1.5B local experiment: small multilingual model with structured JSON output support through Ollama; this is a resource-conscious starting candidate, not an accuracy guarantee.
- Rules for dates and overlaps: correctness and repeatability matter more than fluent language.
- Lexical reference retrieval: inspectable ranking and stable source provenance without an embedding service.

## Main limitations

No production authentication, cloud deployment, multi-user isolation, official campus-data integration, training-point verification or registration automation. A localStorage record is user-entered data, not official evidence. A literal quoted title can still be the wrong title semantically. Student review remains essential. Human evaluation and a labeled representative corpus are separate work, not replaced by synthetic tests.
