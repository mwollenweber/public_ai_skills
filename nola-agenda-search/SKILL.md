---
name: nola-agenda-search
description: >
  Sweep New Orleans City Council AND committee meeting agendas (current and
  future) for surveillance-related topics — drones, UAV/sUAS, facial
  recognition, Project NOLA, ALPR/license plate readers, Flock Safety,
  cameras, biometrics, Real-Time Crime Center, the OIPM/Independent Police
  Monitor, or any custom keyword list — and, when something matches, put the meeting on the user's
  Google Calendar and alert them with a summary. Use this whenever the user
  asks what's on upcoming NOLA council or committee agendas, whether a topic
  (especially surveillance or policing tech) is before the council, to "check
  the agendas", or to re-run the CouncilWatch sweep. Also use it for
  questions about pending NOLA legislation on these topics even when no
  meeting is named.
compatibility: Requires network access, Python 3 with `pypdf`, a Google Calendar connector for event creation, and PushNotification for alerts.
---

# NOLA Council Agenda Search

Get the current date fresh at the start of every run, then sweep every
published New Orleans City Council MEETING — regular meetings AND
committees (Criminal Justice, Governmental Affairs, Joint Utility/Telecom,
Quality of Life, Budget, ABCB hearings) — dated **today or later** for a
keyword list. Pending legislation is only in scope when it's actually
calendared onto one of those today-or-later meetings; dormant matters with
no current-or-future meeting date are not reported. When something matches:
calendar it, alert the user, summarize.

## Step 1 — Run the sweep

```bash
python3 scripts/search_agendas.py --json matches.json   # default surveillance+OIPM keywords, today forward
python3 scripts/search_agendas.py --keywords "short term rental" --json matches.json
```

The script reads today's date at runtime (never hardcode or reuse a stale
date) and uses it as the floor for both the meeting window and legislation
calendaring. It covers committees and regular meetings via the Granicus
meeting archive (agenda documents, plus minutes for past meetings when
`--lookback-days` is used) and regular meetings again via Legistar, merged
and deduped. Output is concise and matches-only; `--verbose` lists every meeting
checked if the user asks for the full audit trail. `--show-pending-legislation`
additionally lists pending matters that match keywords but aren't yet on any
today-or-later meeting — informational only, not part of the match count,
and off by default because it's mostly old/dormant noise.

`pypdf` is required for the PDF agendas regular meetings use — when it is
missing the script builds a private `.venv` beside itself and re-runs there,
so plain `python3` works. If the script errors, or warns that the Granicus
list returned no meetings, the site layout may have changed (a sweep that
checks zero meetings is a broken sweep, not a clear calendar): consult `references/data-sources.md` for the manual workflow, fix
the script, continue.

## Step 2 — Calendar matched meetings (upcoming only)

`meeting_matches` includes both meetings matched by full agenda text AND
pending legislation whose `MatterAgendaDate` names a today-or-later meeting
(merged in under a `legislation:<file>` hit key even when that meeting's own
agenda isn't published yet) — the script does this merge itself, so treat
every entry in `meeting_matches` the same way.

For each entry in `meeting_matches` whose date is today or later, ALWAYS
check the user's Google Calendar first (search/list events for that day) —
never skip this check:

1. Look for an existing event that day matching the meeting title.
2. If absent, create it: title `NOLA Council: <meeting title>`, start from
   `start_utc` (convert to America/Chicago; council meetings are typically
   1.5–3 h, default 2 h), description containing the matched keywords, a hit
   snippet or note for each agenda item/legislation match (e.g. calendar
   number and brief), and the meeting-page URL plus any legislation link.
3. If an event already exists but is missing a hit that's now present
   (e.g. a new legislation match landed on an already-calendared date),
   update its description rather than skipping it.

Only past meetings are excluded from calendaring. If no calendar tool is
available, say so and give the user the meeting details to add manually.

## Step 3 — Alert + summary

When there are matches, send a push notification (PushNotification tool) —
one line, e.g. "NOLA agenda hit: drone item on 8/6 council agenda". Then give
a summary structured as:

1. **Bottom line** — what matched, one sentence.
2. **Matched meetings** — date, meeting, keyword(s), one-line description of
   the agenda item (including any legislation calendared onto it), link.
   Note "added to your calendar" per event.

When nothing matches, no notification and no calendar events — reply with a
single line like "No matches; N published agendas searched (M upcoming
meetings have no agenda posted yet)" and the date of the next unpublished
regular-meeting agenda worth re-checking.

Don't separately report pending legislation that has no current-or-future
meeting date — it's out of scope for this routine (the user only wants
meetings from today forward). If curious about the dormant/uncalendared
backlog, rerun with `--show-pending-legislation`, but treat it as
informational, not something to alert or calendar on.

## Why both sources matter

Legistar only hosts regular council meetings; committee agendas exist solely
in the Granicus archive (`cityofno.granicus.com`, view 42). The
council.nola.gov RSS calendar the script first used stopped serving RSS in
fall 2026. Agendas typically publish only days before a meeting, so "no
match" on a far-future meeting means "not published yet", not "clear" — the
unpublished count in the script output captures this. Pending legislation
(status Regular Agenda/Held, no passed date) only enters the report once
Legistar actually calendars it onto a meeting dated today or later.
