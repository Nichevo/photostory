"""Which time zone offset home has on a given day, allowing for daylight saving.

Photos without GPS still record the phone's offset (e.g. "+13:00"), which shows a trip abroad when it
isn't home's. Home has two offsets a year where clocks change, so one fixed offset isn't enough.
"""
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from . import geo

NEAR_KM = 1500  # how far home may be from the city its time zone is named after


def _table():
    """[(lat, lon, zone name)] from the time zone database, or [] where it isn't installed."""
    import zoneinfo

    places = [Path(p) for p in zoneinfo.TZPATH]
    try:
        import tzdata

        places.insert(0, Path(tzdata.__file__).parent / "zoneinfo")
    except ImportError:
        pass
    for folder in places:
        for name in ("zone.tab", "zone1970.tab"):
            try:
                lines = (folder / name).read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            rows = [line.split("\t") for line in lines if line and not line.startswith("#")]
            return [(*_position(r[1]), r[2].strip()) for r in rows if len(r) >= 3]
    return []


def _position(text):
    """"-3652+17446" (degrees and minutes, perhaps seconds) as (lat, lon)."""
    out = []
    for sign, digits in re.findall(r"([+-])(\d+)", text):
        whole = len(digits) - (4 if len(digits) >= 6 else 2)
        value = int(digits[:whole]) + int(digits[whole:whole + 2]) / 60
        out.append(-value if sign == "-" else value)
    return out[0], out[1]


def offset_text(delta):
    minutes = int(delta.total_seconds() // 60)
    return f"{'-' if minutes < 0 else '+'}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


def _offset(zone, day):
    """The zone's offset at midday that day, as a photo would record it."""
    return offset_text(datetime.fromisoformat(day + "T12:00:00").replace(tzinfo=zone).utcoffset())


def home_offsets(photos, homes):
    """{(day, offset)} seen in the photos that fit home's time zone on that day. The zone is the one near
    home (or, if home isn't known, anywhere) that fits the most days. Empty if there's no way to tell."""
    from zoneinfo import ZoneInfo

    seen = Counter()
    for day, tz in {(p["time"][:10], p["tz"]) for p in photos if p.get("tz")}:
        seen[(day, tz)] += 1
    if not seen:
        return set()
    table = _table()
    if homes:
        ranked = sorted((min(geo.haversine_km((lat, lon), h) for h in homes), name) for lat, lon, name in table)
        names = [name for km, name in ranked if km <= NEAR_KM]
    else:
        names = [name for _, _, name in table]
    best, done = set(), set()
    for name in names:
        try:
            zone = ZoneInfo(name)
        except Exception:
            continue
        fits = frozenset(k for k in seen if _offset(zone, k[0]) == k[1])
        if fits in done:
            continue
        done.add(fits)
        if len(fits) > len(best):  # the nearest wins a tie
            best = fits
    if best or table:
        return set(best)
    return _without_table(seen)


def _without_table(seen):
    """No time zone database: the commonest offset is home's, and so is one an hour either side that was
    used for a month or more without a break, which is daylight saving rather than a trip."""
    main = Counter(tz for _, tz in seen).most_common(1)[0][0]
    m = re.match(r"([+-])(\d\d):(\d\d)", main)
    if not m:
        return {k for k in seen if k[1] == main}
    base = timedelta(hours=int(m[2]), minutes=int(m[3])) * (-1 if m[1] == "-" else 1)
    siblings = {offset_text(base + timedelta(hours=h)) for h in (-1, 1)}
    home = {k for k in seen if k[1] == main}
    run = []
    for day, tz in sorted(seen) + [("9999-12-31", "")]:
        if run and tz != run[-1][1]:
            first, last = (datetime.fromisoformat(d) for d in (run[0][0], run[-1][0]))
            if run[0][1] in siblings and last - first >= timedelta(days=30):
                home.update(run)
            run = []
        run.append((day, tz))
    return home
