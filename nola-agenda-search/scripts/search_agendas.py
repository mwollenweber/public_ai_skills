#!/usr/bin/env python3
"""Sweep New Orleans City Council meetings (current date forward) for keywords.

The current date is read fresh at the start of every run (dt.date.today())
and is the floor for everything below - nothing before it is in scope.

Covers BOTH publishing systems (see references/data-sources.md):
  1. Granicus archive (cityofno.granicus.com ViewPublisher, view 42) ->
     every upcoming and archived meeting with its agenda (and, for past
     meetings, minutes) document. This is the ONLY source for committee
     agendas (Criminal Justice, Governmental Affairs, Joint Utility/Telecom,
     Quality of Life, Budget, etc.). The council.nola.gov RSS calendar this
     script used before stopped serving RSS in fall 2026.
  2. Legistar API (cityofno) -> regular-meeting agenda PDFs + item JSON.
     Hits here are merged into the matching calendar meeting by date so
     regular meetings aren't double-reported.
  3. Legistar Matters -> pending legislation matching keywords, merged into
     a meeting's hits ONLY when that matter is actually calendared for a
     meeting today or later (MatterAgendaDate >= today). Matters with no
     current-or-future meeting date attached are not reported standalone -
     pass --show-pending-legislation to also dump the full pending-matters
     list (useful for debugging, noisy for routine runs since most of it
     is old/dormant).

Output is concise, matches-only markdown: meetings from today forward that
have a keyword hit, whether from their own agenda text or from pending
legislation calendared onto them. Use --json FILE to also write structured
match data (for calendaring/alerting), --verbose for the full per-meeting
listing.
"""
import argparse
import datetime as dt
import email.utils
import html
import io
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import zoneinfo

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None


def _bootstrap_pypdf():
    """Regular-meeting agendas are PDFs, so a run without pypdf silently
    misses them. System pip is externally managed on this machine, so keep a
    private venv beside the skill and re-exec into it."""
    if PdfReader is not None or os.environ.get("NOLA_SWEEP_NO_BOOTSTRAP"):
        return
    venv = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".venv")
    py = os.path.join(venv, "bin", "python")
    try:
        if not os.path.exists(py):
            subprocess.run([sys.executable, "-m", "venv", venv], check=True,
                           stdout=subprocess.DEVNULL)
        subprocess.run([py, "-m", "pip", "-q", "install", "pypdf"], check=True,
                       stdout=subprocess.DEVNULL)
    except Exception as e:
        print(f"warning: could not set up pypdf venv ({e})", file=sys.stderr)
        return
    os.environ["NOLA_SWEEP_NO_BOOTSTRAP"] = "1"
    os.execv(py, [py, os.path.abspath(__file__)] + sys.argv[1:])

UA = {"User-Agent": "Mozilla/5.0 (CouncilWatch agenda sweep)"}
LEGISTAR = "https://webapi.legistar.com/v1/cityofno"
GRANICUS = "https://cityofno.granicus.com/"
GRANICUS_LIST = GRANICUS + "ViewPublisher.php?view_id=42"
CENTRAL = zoneinfo.ZoneInfo("America/Chicago")
# The Granicus view also carries bodies that are not the City Council.
NON_COUNCIL = re.compile(
    r"planning commission|landmarks commission|civil service|nuisance hearing|"
    r"board of zoning|vieux carr", re.I)

DEFAULT_KEYWORDS = [
    "drone", "uav", "suas", "unmanned",
    "facial recognition", "face recognition", "biometric",
    "project nola", "surveillance",
    "license plate", "alpr",
    "real-time crime", "real time crime",
    "oipm", "police monitor",  # "police monitor" also catches "independent police monitor"
    "flock",   # Flock Safety ALPR vendor (also matches "Flock Group")
    "camera",  # also matches "cameras"; noisier but the user wants it
]


def fetch(url, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    return urllib.request.urlopen(req, timeout=timeout).read()


def fetch_json(url):
    return json.loads(fetch(url).decode("utf-8"))


def strip_html(raw):
    raw = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw)))


def pdf_text(data):
    if PdfReader is None:
        return None
    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages)


def keyword_pattern(kw):
    # Short tokens like "uas"/"alpr" false-positive inside words ("quasi"),
    # so anchor them at word boundaries.
    esc = re.escape(kw)
    return re.compile(r"\b%s\b" % esc if len(kw) <= 4 else esc, re.I)


def find_hits(text, patterns, context=120, per_kw=2):
    """Return {keyword: [snippet, ...]} with overlapping snippets deduped."""
    hits = {}
    for kw, pat in patterns:
        seen = set()
        for m in pat.finditer(text):
            lo, hi = max(0, m.start() - context), m.end() + context
            snippet = re.sub(r"\s+", " ", text[lo:hi]).strip()
            key = snippet[:60]
            if key in seen:
                continue
            seen.add(key)
            hits.setdefault(kw, []).append(snippet)
            if len(hits[kw]) >= per_kw:
                break
    return hits


def merge_hits(into, new):
    for kw, snips in new.items():
        cur = into.setdefault(kw, [])
        for s in snips:
            if s[:60] not in {c[:60] for c in cur}:
                cur.append(s)


def calendar_meetings(lookback_days, horizon_days):
    """Parse the Granicus meeting list into meeting dicts within the window.

    Each table row is one meeting: name, "Weekday, Month D, YYYY - H:MM AM"
    (local time) and, once published, AgendaViewer / MinutesViewer links.
    Upcoming meetings link by event_id, archived ones by clip_id.
    """
    page = fetch(GRANICUS_LIST, timeout=90).decode("utf-8", "ignore")
    today = dt.date.today()
    lo, hi = today - dt.timedelta(days=lookback_days), today + dt.timedelta(days=horizon_days)
    rows = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        text = strip_html(row).strip()
        m = re.search(r"([A-Z][a-z]+ \d{1,2}, \d{4})\s*-\s*(\d{1,2}:\d{2} [AP]M)", text)
        if not m:
            continue
        try:
            when = dt.datetime.strptime(" ".join(m.groups()), "%B %d, %Y %I:%M %p")
        except ValueError:
            continue
        if not (lo <= when.date() <= hi):
            continue
        title = re.sub(r"^Meeting,\s*", "", text.split(" Date,")[0]).strip()
        if NON_COUNCIL.search(title):
            continue
        links = sorted({html.unescape(l) for l in re.findall(
            r"((?:AgendaViewer|MinutesViewer)\.php\?[^\"'> ]+)", row)})
        agenda = [GRANICUS + l for l in links if l.startswith("Agenda")]
        minutes = [GRANICUS + l for l in links if l.startswith("Minutes")]
        mtg = {"date": when.date(),
               "start_utc": when.replace(tzinfo=CENTRAL).astimezone(dt.timezone.utc).isoformat(),
               "title": title, "url": (agenda or [GRANICUS_LIST])[0],
               "docs": agenda + minutes, "hits": {}, "sources": []}
        # The list shows some meetings twice (a bare placeholder row plus the
        # row carrying the agenda); keep the one with documents.
        key = (when.date(), agenda[0] if agenda else when.time())
        dup = next((k for k, r in rows.items()
                    if k[0] == when.date() and "City Council" in r["title"]
                    and "City Council" in title and bool(r["docs"]) != bool(mtg["docs"])), None)
        if dup is not None:
            if rows[dup]["docs"]:
                continue
            del rows[dup]
        rows[key] = mtg
    return sorted(rows.values(), key=lambda r: (r["date"], r["start_utc"]))


def meeting_agenda_texts(mtg):
    """Return (texts, unpublished, errors) for one meeting's Granicus docs."""
    texts, errors = [], []
    for url in mtg["docs"]:
        label = "minutes" if "MinutesViewer" in url else "agenda"
        try:
            data = fetch(url, timeout=90)
        except Exception as e:
            errors.append(f"{label} fetch failed: {e}")
            continue
        if data[:4] == b"%PDF":
            t = pdf_text(data)
            if t is None:
                errors.append(f"{label} PDF skipped: pypdf not installed")
            else:
                texts.append((label, t))
        else:
            texts.append((label, strip_html(data.decode("utf-8", "ignore"))))
    unpublished = not texts and not errors
    return texts, unpublished, errors


def legistar_events(lookback_days, horizon_days):
    today = dt.date.today()
    lo = (today - dt.timedelta(days=lookback_days)).isoformat()
    hi = (today + dt.timedelta(days=horizon_days)).isoformat()
    q = urllib.parse.quote(f"EventDate ge datetime'{lo}' and EventDate le datetime'{hi}'")
    return fetch_json(f"{LEGISTAR}/Events?$filter={q}&$orderby=EventDate")


def search_matters(keywords, since, include_resolved):
    found = {}
    for kw in keywords:
        safe = kw.replace("'", "''")
        q = urllib.parse.quote(
            f"substringof('{safe}', MatterTitle) and MatterIntroDate ge datetime'{since}'")
        try:
            matters = fetch_json(f"{LEGISTAR}/Matters?$filter={q}")
        except Exception as e:
            print(f"warning: matters query failed for {kw!r}: {e}", file=sys.stderr)
            continue
        pat = keyword_pattern(kw)
        for m in matters:
            title = m.get("MatterTitle") or ""
            if not pat.search(title):  # drop loose server-side matches ("quasi" for uas)
                continue
            resolved = m.get("MatterPassedDate") or (m.get("MatterStatusName") == "Withdrawn")
            if resolved and not include_resolved:
                continue
            found.setdefault(m["MatterId"], (m, set()))[1].add(kw)
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--keywords", nargs="+", default=DEFAULT_KEYWORDS)
    ap.add_argument("--extra-keywords", nargs="+", default=[])
    ap.add_argument("--lookback-days", type=int, default=0,
                    help="days before today to still include (default: 0 - today forward only)")
    ap.add_argument("--horizon-days", type=int, default=120)
    ap.add_argument("--matters-since", default=None,
                    help="YYYY-MM-DD floor for legislation search (default: 18 months ago); "
                         "this only controls which matters are checked for calendaring onto a "
                         "today-or-later meeting, not standalone reporting")
    ap.add_argument("--include-resolved", action="store_true",
                    help="also match passed/withdrawn legislation when calendaring onto meetings")
    ap.add_argument("--show-pending-legislation", action="store_true",
                    help="also print/JSON the full pending-legislation list, including matters "
                         "with no current-or-future meeting date (off by default: noisy, mostly "
                         "old/dormant items with no bearing on today forward)")
    ap.add_argument("--json", metavar="FILE", help="write structured matches to FILE")
    ap.add_argument("--verbose", action="store_true",
                    help="list every meeting checked, not just matches")
    args = ap.parse_args()

    keywords = [k.lower() for k in args.keywords + args.extra_keywords]
    patterns = [(k, keyword_pattern(k)) for k in keywords]
    since = args.matters_since or (dt.date.today() - dt.timedelta(days=548)).isoformat()

    _bootstrap_pypdf()
    if PdfReader is None:
        print("warning: pypdf not installed - PDF agendas skipped (pip install pypdf)",
              file=sys.stderr)

    # --- Sweep all calendar meetings (committees + regular + hearings) ---
    meetings = calendar_meetings(args.lookback_days, args.horizon_days)
    if not meetings:
        # An empty list means the source broke, not that the calendar is clear.
        print("warning: Granicus meeting list returned no meetings in the window - "
              "the page layout may have changed (see references/data-sources.md)",
              file=sys.stderr)
    searched = unpublished = 0
    for mtg in meetings:
        try:
            texts, unpub, errors = meeting_agenda_texts(mtg)
        except Exception as e:
            mtg["error"] = str(e)
            continue
        mtg["errors"] = errors
        if errors and not texts:
            mtg["error"] = "; ".join(errors)
            continue
        if unpub:
            unpublished += 1
            mtg["unpublished"] = True
            continue
        searched += 1
        for label, text in texts:
            merge_hits(mtg["hits"], find_hits(text, patterns))
        if mtg["hits"]:
            mtg["sources"].append("agenda")

    # --- Legistar regular-meeting agendas; merge hits by date ---
    # Keyed by date -> list, since Regular Meetings and Budget hearings can
    # both land on the same date (a single dict entry would silently drop one).
    by_date = {}
    for m in meetings:
        if "City Council" in m["title"] or "Budget" in m["title"]:
            by_date.setdefault(m["date"], []).append(m)
    for ev in legistar_events(args.lookback_days, args.horizon_days):
        date = dt.date.fromisoformat(ev["EventDate"][:10])
        blobs = []
        if ev.get("EventAgendaFile"):
            try:
                t = pdf_text(fetch(ev["EventAgendaFile"]))
                if t:
                    blobs.append(t)
            except Exception:
                pass
        try:
            blobs.append(json.dumps(fetch_json(f"{LEGISTAR}/Events/{ev['EventId']}/EventItems")))
        except Exception:
            pass
        hits = {}
        for text in blobs:
            merge_hits(hits, find_hits(text, patterns))
        if not hits:
            continue
        candidates = by_date.get(date)
        if not candidates:
            mtg = {"date": date, "start_utc": None, "title": f"City Council {ev.get('EventTime') or ''}".strip(),
                   "url": ev.get("EventInSiteURL", ""), "hits": {}, "sources": []}
            meetings.append(mtg)
            candidates = [mtg]
        for mtg in candidates:
            merge_hits(mtg["hits"], hits)
            if "legistar" not in mtg["sources"]:
                mtg["sources"].append("legistar")

    # Legistar stores one snapshot per agenda appearance, so a held ordinance
    # shows up once per meeting it was on. Collapse by CAL. NO., keeping the
    # most recent snapshot.
    matters = []
    seen_cal = {}
    for m, kws in sorted(search_matters(keywords, since, args.include_resolved).values(),
                         key=lambda x: x[0].get("MatterAgendaDate") or "", reverse=True):
        cal = re.search(r"CAL\.\s*NO\.\s*([\d,]+)", m.get("MatterTitle") or "")
        key = cal.group(1) if cal else m["MatterId"]
        if key in seen_cal:
            seen_cal[key].update(kws)
        else:
            seen_cal[key] = set(kws)
            matters.append((m, seen_cal[key]))

    # A pending Matter's MatterAgendaDate can name a future meeting it's
    # slated for even when that meeting's agenda hasn't been published yet
    # (so the full-text sweep above found nothing there). Surface those into
    # the meeting's hits too, so they show up in meeting_matches and get
    # calendared in Step 2 instead of only appearing as a legislation match.
    today_date = dt.date.today()
    for m, kws in matters:
        ad = (m.get("MatterAgendaDate") or "")[:10]
        try:
            ad_date = dt.date.fromisoformat(ad)
        except ValueError:
            continue
        if ad_date < today_date:
            continue
        for mtg in by_date.get(ad_date, []):
            title = re.sub(r"\s+", " ", (m.get("MatterTitle") or ""))
            mtg["hits"].setdefault(f"legislation:{m.get('MatterFile')}", [title[:220]])
            if "legislation" not in mtg["sources"]:
                mtg["sources"].append("legislation")

    matched = sorted((m for m in meetings if m["hits"]), key=lambda m: m["date"])
    matters_calendared = {key for m in meetings for key in m["hits"]
                           if key.startswith("legislation:")}
    matters_uncalendared = [(m, kws) for m, kws in matters
                             if f"legislation:{m.get('MatterFile')}" not in matters_calendared]

    # --- Report: meetings from today forward only (matches only unless --verbose) ---
    today = dt.date.today().isoformat()
    since_note = (f"{(dt.date.today() - dt.timedelta(days=args.lookback_days)).isoformat()} forward"
                  if args.lookback_days else f"{today} forward")
    print(f"# NOLA agenda sweep {since_note} - {len(matched)} meeting match(es)")
    print(f"({searched} published agendas searched incl. committees; "
          f"{unpublished} upcoming meetings have no agenda yet)\n")

    if matched:
        print("## Meetings with matches")
        for m in matched:
            print(f"- **{m['date']} {m['title']}** <{m['url']}>")
            for kw, snips in m["hits"].items():
                print(f"    - [{kw}] ...{snips[0][:220]}...")
    else:
        print("No matches on any meeting in the window.")

    if args.show_pending_legislation and matters_uncalendared:
        print("\n## Pending legislation not yet calendared onto a today-or-later meeting"
              " (informational only, not part of the meeting-match count)")
        for m, kws in matters_uncalendared:
            title = re.sub(r"\s+", " ", (m.get("MatterTitle") or ""))
            print(f"- {m.get('MatterFile')} | {m.get('MatterStatusName')} | "
                  f"last agenda {(m.get('MatterAgendaDate') or 'n/a')[:10]} | [{', '.join(sorted(kws))}]")
            print(f"    {title[:200]}")

    if args.verbose:
        print("\n## All meetings checked")
        for m in sorted(meetings, key=lambda m: m["date"]):
            status = ("ERROR: " + m["error"]) if m.get("error") else \
                     "agenda not published yet" if m.get("unpublished") else \
                     f"{len(m['hits'])} keyword(s) matched" if m["hits"] else "no hits"
            print(f"- {m['date']} {m['title']} - {status}")

    if args.json:
        out = {
            "generated": today, "keywords": keywords,
            "agendas_searched": searched, "agendas_unpublished": unpublished,
            "meeting_matches": [
                {"date": m["date"].isoformat(), "start_utc": m["start_utc"],
                 "title": m["title"], "url": m["url"], "hits": m["hits"]}
                for m in matched],
        }
        if args.show_pending_legislation:
            out["pending_legislation_uncalendared"] = [
                {"file": m.get("MatterFile"), "status": m.get("MatterStatusName"),
                 "last_agenda": (m.get("MatterAgendaDate") or "")[:10] or None,
                 "keywords": sorted(kws),
                 "title": re.sub(r"\s+", " ", (m.get("MatterTitle") or ""))}
                for m, kws in matters_uncalendared]
        with open(args.json, "w") as f:
            json.dump(out, f, indent=2)
        print(f"\n(structured matches written to {args.json})")


if __name__ == "__main__":
    main()
