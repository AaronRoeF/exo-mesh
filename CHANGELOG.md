# Changelog

Releases of exo-mesh. Each entry names the source commit it was exported from.

---

## [2026-12-27] — v0.7.1 — Fix: exo-imsg takes its snapshot lock with flock, so a snapshot that is interrupted no longer leaves a lock behind that makes every later snapshot skip. The old .snapshot.lock.d directory is removed on the next run.
- Source commit: b396f20


## [2026-12-06] — v0.7.0 — Breaking: whom over MCP and exo-mesh whom answer FORBIDDEN until the caller is named. Start the server as exo-mail mcp --as <tool>, pass --as on the command line, and give each tool a level (none, record or file) in ~/.config/exo-mail/whom-access.json; a tool with no level gets nothing (see whom-access.example.json). New: one gateway opens every WHOM and people file, records each access, and writes through the WHOM 0.2 merge. Contact-card labels are kept on addresses and numbers; when two cards disagree the most recently edited wins; each change is dated and the old value stays in History. On the first save over a file written by an earlier version, a name, role or organization that differs from the card is kept and logged as your edit; it changes when that field changes on the card. A draft check (off unless set per tool) blocks a draft that repeats a line, or eight adjacent words, of a Private section three words or longer.
- Source commit: c865d93


## [2026-12-03] — v0.6.5 — sync: the job lock is an flock the kernel holds for as long as the sync runs, so a lock can no longer be left behind; the pid file and takeover from 0.6.4 are gone
- Source commit: a4b4ba4


## [2026-12-03] — v0.6.4 — sync: a lock left behind by a reboot or a killed run is taken over instead of blocking every later sync; the holder records its pid and a running sync keeps its lock
- Source commit: 82ef887


## [2026-12-01] — v0.6.3 — Security: private notes in a WHOM.md file under a slightly wrong heading (### Private, " ## Private", ##Private, # Private) were served by exo-mesh-whom and the whom MCP tool as part of the section above them, so any program or agent that called whom may already have received them. The bundled WHOM reader is now format 0.2, which withholds them. A file that fails 0.2's stricter lint, or that names another owner, is not used and --save refuses it; python3 bin/whom_md.py lint --file <file> says why. The first save marks a file whom: 0.2, adds since, and logs each address it adds.
- Source commit: 5e2e033


## [2026-11-30] — v0.6.2 — sync: an account listed in EXO_MAIL_SYNC_RETIRED is skipped by the mail and calendar pulls and keeps its local mail and events; one account's failed calendar pull no longer stops the next
- Source commit: 231d922


## [2026-11-30] — v0.6.1 — whom: the WHOM.md reader at d6880ab (a header value with a comma, colon or bracket is quoted; leading blank lines and a byte-order mark are skipped; a known person's record holds no stray text)
- Source commit: 0fc9864


## [2026-11-29] — v0.6.0 — whom: one person as a WHOM.md record (https://github.com/AaronRoeF/whom), read-only over MCP with a default size limit of 8000 characters you can change (EXO_MAIL_MCP_WHOM_MAX_CHARS); exo-mesh whom on the command line, --save refreshes your own file; fourteen MCP tools
- Source commit: 1fb13d8


## [2026-11-29] — v0.5.2 — MCP server: a bad call is an error for that call and no longer ends the server; the thread tool returns the thread; --read-only serves no tool that writes; the server reports its release version
- Source commit: 051b4cf


## [2026-10-06] — v0.5.1 — Contacts: a people file's personal_email / email_personal keys now count when merging one person across address books.
- Source commit: 8d9b15b


## [2026-09-25] — v0.5.0 — Prep: a brief for one meeting (exo-mesh prep <meeting-id>) — who is coming, standing, recent touchpoints, open loops, promises and one suggested action, full detail for up to 15 attendees, served read-only through the mesh door; exo-day no longer crashes when the people folder is unreadable.
- Source commit: 01d711d


## [2026-09-25] — v0.4.1 — Readers wait up to 30 s for the sync's writes instead of failing with 'database is locked' (exo-cal and the mesh resolver)
- Source commit: 1cb1275


## [2026-09-24] — v0.4.0 — Mesh v1: one record per person across mail, iMessage and calendar, with conversation and relationship views; the day view reports what it cannot read as unknown; the data-flow chart uses the standard palette
- Source commit: 0c3c300


## [2026-09-24] — v0.3.4 — the data-flow chart uses the OPAQUE node types: Sand external sources, a green security boundary, one focal pair
- Source commit: 8fc8164


## [2026-09-24] — v0.3.3 — the data-flow chart uses the OPAQUE palette
- Source commit: 60b25dd


## [2026-09-23] — v0.3.2 — the README frames the governance link as building verifiable security and governance into AI agents
- Source commit: 5a622b1


## [2026-09-23] — v0.3.1 — the README links the study guide on running an unattended agent that reads your mail inside a kernel sandbox
- Source commit: db5906f


## [2026-09-20] — v0.3.0 — since: what changed in your relationships this week — new people, drifted people, meetings ahead — in one read; every meeting on your day arrives with who is in the room and where each relationship stands; the owner never becomes an identity through either seeding door
- Source commit: 27acfc9


## [2026-09-19] — v0.2.1 — every MCP tool declares its effect class (readOnlyHint / openWorldHint) so a harness can wire its gates from the declaration; reply --dry-run names a reply's recipient without creating anything
- Source commit: 101fe83


## [2026-09-19] — v0.2.0 — one row per person, literally — every two-way correspondent becomes an identity, not only the people your address book already knew
- Source commit: e25319e


## [2026-09-12] — v0.1.0 — the whole relationship in one local record, instead of the fragment one inbox remembers
- Source commit: 6d2ccdf
- README rewritten for a builder audience; adds `assets/exo-mesh.svg`, the four-channels-to-one-person data flow.
