"""Official NSE Capital Market session calendar, transcribed from NSE circulars (refs below). It is DATA, not inferred from prices.
Coverage is explicit: any date outside COVERAGE, or any conflict between this calendar and retrieved bars, fails CLOSED (callers must treat as unverified).
Completeness of ad-hoc amendments beyond the circulars listed here is NOT proven; reconcile() surfaces data-vs-calendar conflicts for human review."""
import pandas as pd
CALENDAR_VERSION = "nse-cm-cal-v1"
COVERAGE = ("2025-01-01", "2026-12-31")
SOURCES = {
 "NSE/CMTR/65587": "2025 trading holidays (13 Dec 2024) https://nsearchives.nseindia.com/content/circulars/CMTR65587.pdf",
 "NSE/CMTR/71775": "2026 trading holidays (12 Dec 2025) https://nsearchives.nseindia.com/content/circulars/CMTR71775.pdf",
 "NSE/CMTR/72260": "Jan 15 2026 holiday, Maharashtra municipal election https://nsearchives.nseindia.com/content/circulars/CMTR72260.pdf",
 "NSE/CMTR/65729": "Live session Sat 2025-02-01 Union Budget https://nsearchives.nseindia.com/content/circulars/CMTR65729.pdf",
 "NSE/CMTR/70319": "Muhurat session Tue 2025-10-21 https://nsearchives.nseindia.com/content/circulars/CMTR70319.pdf",
 "NSE/CMTR/72349": "Live session Sun 2026-02-01 Union Budget https://nsearchives.nseindia.com/content/circulars/CMTR72349.pdf",
 "NSE/CMTR/76941": "Muhurat session Sun 2026-11-08 https://nsearchives.nseindia.com/content/circulars/CMTR76941.pdf",
}
# weekday holidays (CM segment). Weekend holidays are irrelevant (closed anyway). 2025-10-21 is listed as a holiday in 65587 but a Muhurat session was held (special below).
HOLIDAYS = {d: ref for ref, ds in {
 "NSE/CMTR/65587": ["2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10", "2025-04-14", "2025-04-18", "2025-05-01", "2025-08-15", "2025-08-27", "2025-10-02", "2025-10-21", "2025-10-22", "2025-11-05", "2025-12-25"],
 "NSE/CMTR/71775": ["2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25"],
 "NSE/CMTR/72260": ["2026-01-15"]}.items() for d in ds}
SPECIAL_SESSIONS = {"2025-02-01": "NSE/CMTR/65729", "2025-10-21": "NSE/CMTR/70319", "2026-02-01": "NSE/CMTR/72349", "2026-11-08": "NSE/CMTR/76941"}

class CalendarUnverified(ValueError): pass

def is_session(d):
    d = pd.Timestamp(d).normalize(); k = str(d.date())
    if not (COVERAGE[0] <= k <= COVERAGE[1]): raise CalendarUnverified(f"{k} outside official calendar coverage {COVERAGE}")
    if k in SPECIAL_SESSIONS: return True
    if d.weekday() >= 5: return False
    return k not in HOLIDAYS

def sessions(start, end):
    """Official sessions in [start,end]; raises CalendarUnverified if the range leaves COVERAGE."""
    s, e = pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize()
    for k in (s, e):
        if not (COVERAGE[0] <= str(k.date()) <= COVERAGE[1]): raise CalendarUnverified(f"{k.date()} outside official calendar coverage {COVERAGE}")
    return pd.DatetimeIndex([d for d in pd.date_range(s, e, freq="D") if is_session(d)])

def window(as_of, n):
    """The last n official sessions ending at as_of (as_of must itself be an official session)."""
    if not is_session(as_of): raise CalendarUnverified(f"{as_of} is not an official NSE session")
    start = pd.Timestamp(as_of) - pd.Timedelta(days=int(n * 1.6) + 20)
    start = max(start, pd.Timestamp(COVERAGE[0]))
    ss = sessions(start, as_of)
    if len(ss) < n: raise CalendarUnverified(f"only {len(ss)} official sessions available before {as_of} within coverage; need {n}")
    return ss[-n:]

def calendar_fingerprint():
    import hashlib, json
    return hashlib.sha256(json.dumps([CALENDAR_VERSION, COVERAGE, sorted(HOLIDAYS.items()), sorted(SPECIAL_SESSIONS.items())]).encode()).hexdigest()[:16]
