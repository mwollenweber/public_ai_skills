# NOLA council agenda data sources (manual workflow)

Use this when `scripts/search_agendas.py` breaks or you need to dig deeper.
Endpoints verified working November 2026.

## 1. Legistar web API (regular council meetings + legislation database)

Base: `https://webapi.legistar.com/v1/cityofno` — no auth, OData filters,
JSON via `Accept: application/json`.

- **Events** (regular meetings only):
  `GET /Events?$filter=EventDate ge datetime'2026-07-01'&$orderby=EventDate`
  Useful fields: `EventId`, `EventDate`, `EventTime`, `EventAgendaStatusName`
  (`Final` when published), `EventAgendaFile` (PDF URL on
  `cityofno.legistar1.com`), `EventInSiteURL`.
- **Agenda items for an event**:
  `GET /Events/{EventId}/EventItems` — search `EventItemTitle` and the whole
  JSON blob; titles alone can miss content.
- **Legislation search** (pending matters, whether or not scheduled):
  `GET /Matters?$filter=substringof('drone', MatterTitle) and MatterIntroDate ge datetime'2025-01-01'`
  Note: `substringof` is case-insensitive but matches raw substrings — short
  keywords false-positive (e.g. "uas" matches "q**uas**i-public"), so re-check
  results with a word-boundary regex client-side. Useful fields: `MatterFile` (TMP-####),
  `MatterTitle` (contains CAL. NO. and full brief), `MatterStatusName`,
  `MatterAgendaDate`, `MatterPassedDate`, `MatterIntroDate`.

## 2. Granicus archive (every meeting, including committees)

- **Meeting list**: `https://cityofno.granicus.com/ViewPublisher.php?view_id=42`
  — one large HTML page (~6 MB) with an "upcoming" table and the full
  archive. Each `<tr>` is a meeting: name, date as
  `Weekday, Month D, YYYY - H:MM AM` (Central time), and document links.
  - Upcoming meetings: `AgendaViewer.php?view_id=42&event_id=<int>`.
  - Archived meetings: `AgendaViewer.php?view_id=42&clip_id=<int>` and, once
    posted, `MinutesViewer.php?view_id=42&clip_id=<int>&doc_id=<guid>`.
  - A row with no AgendaViewer link has no agenda published yet.
- The viewer URLs return either the agenda as HTML (committees) or redirect
  to a PDF (regular meetings) — check the magic bytes (`%PDF`).
- The view also lists non-council bodies (City Planning Commission, HDLC,
  Civil Service, nuisance hearings); the script filters those out.
- Regular meetings are sometimes archived under odd names and upload dates
  (e.g. "Gov-10-15_City Council Meeting (Part One)" dated 10/23), so the
  same meeting can appear both there and under its Legistar date.

### council.nola.gov (fallback only)

- The calendar RSS (`/meetings/?rss=events`) **stopped serving RSS in fall
  2026** — it now returns the ordinary Meetings HTML page, which lists only
  a handful of recent meetings. Don't rely on it for coverage.
- Individual meeting pages
  (`/meetings/2026/committees/criminal-justice/20261130-criminal-justice/`)
  still link the Granicus agenda (unquoted `href`s) and `/getattachment/<guid>/file`
  attachments, and say "The agenda is forthcoming." when unpublished.

## 3. PDF text extraction

`pypdf` works on these agendas. Regular-meeting agendas run ~28 pages /
~40-65k chars. System pip is externally managed on macOS/Homebrew, so the
script creates `.venv/` beside `scripts/` and re-execs into it when pypdf is
missing (set `NOLA_SWEEP_NO_BOOTSTRAP=1` to disable).

## Known relevant matters (as of July 2026, for continuity)

- CAL. NO. 35,450 / 35,451 — NOPD 8th District Drone Program funding (French
  Quarter EDD), King by request, introduced 5/21/26, pending.
- CAL. NO. 35,133 — surveillance-technology public dashboard (NOPD +
  Real-Time Crime Center), Moreno/Morrell/Harris/King, introduced 6/12/25,
  held repeatedly, pending.
- CAL. NO. 35,137 — Ch. 147 surveillance-technology code amendments —
  withdrawn late 2025.
- NOPD Drone Annual Report — received into record 6/24/26.
