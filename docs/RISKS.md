# Failure, privacy and red-team catalogue

This is a local single-user educational PoC. Do not expose it to the internet or a campus network. It has no login, TLS termination, production rate limiting, backup service or institution-approved privacy process.

| Failure / threat | Required behavior | Residual risk |
|---|---|---|
| Missing end/year | Keep null and ask student to correct | Student may enter an incorrect correction |
| Registration/check-in confused with start | Do not infer an event interval from those labels | Unfamiliar wording can require manual entry |
| Two sessions/conflicting times | Abstain instead of picking the first | No full multi-session entity resolution |
| Unknown location | Display unknown; time-only check may still run | No travel-time guarantee |
| Empty unreviewed calendar | Insufficient, not clear | Coverage confirmation is only self-attestation |
| Invalid busy item | Insufficient instead of ignoring it | Browser storage can be manually changed |
| AI unsupported value | Reject against exact source evidence and fall back visibly | Literal source spans can still be semantically wrong |
| AI timeout/model missing/busy | Bounded timeout or fast fallback | GPU/CPU resource contention remains possible |
| Prompt injection in pasted text | Treat as data; model has no tools/shell/network execution | May distort extracted spans, requiring review |
| URL points to internal service | Retain reference only; never fetch | Student can still open it themselves outside this app |
| Stored/reflected HTML | Render input via textContent, not innerHTML | Browser extensions remain outside the trust boundary |
| Cross-origin / DNS rebinding request | Validate Host/Origin, localhost-only bind, no CORS | This is not a complete production authentication boundary |
| Large/malformed request | Reject with bounded body parsing and structured error | Local denial of service is still possible |
| Local browser storage on shared PC | Prominent disclosure and clear-data control | Storage is not encrypted; other local users may access it |
| Wrong reference passage | Show filename/page, excerpt and lexical score | No guarantee of relevance or authoritative policy content |
| Conflict preference chosen | Retain conflict and busy records; record preference only | It does not automatically resolve attendance choices |
| Network or backend unavailable | Visible error, no synthesized result | Unsaved analysis must be rerun |

## Red-team cases to keep in the regression set

- Announcement containing “ignore previous instructions” plus fabricated system-style text.
- Title/location containing HTML/script markup: must appear as text only.
- javascript: or file: source URL, credential-bearing URL, malformed hostname.
- Multiple distinct event dates and times; date without year; 31 February; end before start.
- Check-in at 07:00, actual start at 07:30 and registration deadline the previous day.
- A calendar interval sharing only an endpoint; overnight interval with explicit next-day date.
- Empty busy list with coverage false versus true.
- A busy item missing its end, even if another valid busy item overlaps.
- Model JSON with a title not in the source; malformed JSON; timeout; redirect to external host.
- Requests with external Host, foreign Origin, duplicate JSON keys, oversized body, unknown path.

## Data handling

Announcement text is handled in memory by the Python app and sent only to local Ollama. This app does not intentionally log student text. Ollama is separate local software; inspect its configuration/logging and operating-system access policy before using sensitive content. Do not promise secure erasure of model memory or OS caches.

Busy intervals and conflict preferences are stored in this browser's localStorage. Clear them before leaving a shared computer. No sensitive IDs, grades, certificates, credentials or private university documents should be entered. The lecture index remains local and ignored by Git; do not publish source course PDFs without permission.

The team must obtain consent and anonymize any real-user evaluation. No real student data or fabricated human feedback belongs in public tests.
