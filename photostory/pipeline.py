"""Turn a folder of photos into a project file of trips with suggested photos."""
import os
import threading
from datetime import date, datetime

from . import geo, select, trips
from .scan import VIDEO_EXTS, scan_folder
from .util import Store, clean_path, load_json, number, save_json


# Held while reading-changing-writing the project file, since photo picking and the user's edits overlap.
LOCK = threading.RLock()


def project_path(out_dir):
    return os.path.join(out_dir, "project.json")


def load_project(out_dir):
    return load_json(project_path(out_dir), None)


def save_project(out_dir, project):
    save_json(project_path(out_dir), project)


def run(settings, out_dir, progress=lambda pct, msg: None, cache_dir=None):
    """settings: photos, people_dir, date_from, date_to (YYYY-MM-DD), home (text, one place per line),
    min_km, max_gap_hours, min_nights, photos_per_trip, title."""
    os.makedirs(out_dir, exist_ok=True)
    cache_dir = cache_dir or os.path.join(out_dir, "cache")
    min_km = number(settings.get("min_km"), 50)
    d_from = date.fromisoformat(settings["date_from"]) if settings.get("date_from") else None
    d_to = date.fromisoformat(settings["date_to"]) if settings.get("date_to") else None

    def scan_progress(done, total, msg):
        progress(int(40 * done / max(total, 1)), f"{msg}: {done} of {total}")

    stats = {}
    photos = scan_folder(settings["photos"], os.path.join(cache_dir, "scan.json"), d_from, d_to, scan_progress, stats)
    homes, notes = [], []
    from_timeline = add_timeline(photos, settings, cache_dir, notes, progress)
    with_gps = sum(1 for p in photos if p["lat"] is not None)
    progress(40, f"Found {len(photos)} photos in the date range ({with_gps} with a location)")

    for line in (settings.get("home") or "").splitlines():
        if line.strip():
            h = geo.search(line)
            if h:
                homes.append(h)
            else:
                notes.append(f"Couldn't find the home location “{line.strip()}”, so it was ignored.")
    if not homes:
        h = trips.guess_home(photos)
        if h:
            homes.append(h)
            place = geo.place_label(geo.reverse(*h))
            notes.append(f"Home was guessed from where most photos were taken: {place or h}.")

    found = trips.find_trips(photos, homes, min_km=min_km,
                             max_gap_hours=number(settings.get("max_gap_hours"), 36),
                             min_nights=int(number(settings.get("min_nights"), 1)))
    progress(45, f"Found {len(found)} trips; looking up place names")
    for t in found:
        trips.name_places(t)

    if stats.get("unreadable"):
        notes.append(f"{stats['unreadable']} photo files couldn't be read, e.g. {stats['unreadable_examples'][0]}."
                     + ("" if stats.get("heic_support") else " HEIC support (pillow-heif) isn't installed."))
    videos = sum(n for ext, n in stats.get("skipped", {}).items() if ext in VIDEO_EXTS)
    others = {ext: n for ext, n in stats.get("skipped", {}).items() if ext not in VIDEO_EXTS}
    if videos:
        notes.append(f"{videos} videos were skipped; trips are found from photos only.")
    if others:
        top = ", ".join(f"{n} {ext}" for ext, n in sorted(others.items(), key=lambda kv: -kv[1])[:5])
        notes.append(f"Other files that aren't photos were skipped: {top}.")
    if stats.get("undated"):
        notes.append(f"{stats['undated']} photos have no date in them (often screenshots or images saved from "
                     "messages), so they were left out.")
    if stats.get("screenshots"):
        notes.append(f"{stats['screenshots']} screenshots were left out.")
    stats["months"] = month_summary(photos, homes, found, min_km)

    # The scan above can take minutes, and the user may have carried on editing meanwhile. So read the
    # story only now, and hold the lock until the refreshed one is saved.
    with LOCK:
        project = _merge_old(load_project(out_dir), found, photos, settings)
        project.update(homes=homes, notes=notes + project["notes"], photo_total=len(photos),
                       timeline_used=from_timeline > 0, stats=stats)
        save_project(out_dir, project)
    progress(100, "Done")
    return project


def _merge_old(old, found, photos, settings):
    """The refreshed project: the trips just found, with everything the user did to the old ones."""
    notes = []
    # Trips split into parts last time are split the same way again.
    splits = (old or {}).get("splits", [])
    split_parents, kept = {}, []
    for t in found:
        parts = _resplit(t, splits)
        if parts:
            t.update(include=True, notes="", selected=[], analysed=False, parts=len(parts))
            split_parents[t["id"]] = t
        kept.extend(parts or [t])
    found = kept

    # Trips the user added by hand, and places typed in for trips whose photos have no location.
    manual = _unique_ids((old or {}).get("manual_trips", []))
    replaced = {}
    places = (old or {}).get("places", [])
    for m in manual:
        t = trips.manual_trip(photos, m["from"], m["to"])
        if t:
            t["id"], t["manual"] = m["id"], True
            out = [f for f in found if _overlap(f, t)]
            replaced[m["id"]] = [f for f in out if not f.get("manual")]
            found = [f for f in found if not _overlap(f, t)] + [t]
            for f in out:
                if not _within(f, m):
                    trips.name_places(f)
                    notes.append(f"“{f['title']}” ({f['start'][:10]} to {f['end'][:10]}) was left out because it "
                                 f"overlaps the trip you added for {m['from']} to {m['to']}. Remove the added trip "
                                 "to get it back.")
    found.sort(key=lambda t: t["start"])
    everything = found + [t for ts in replaced.values() for t in ts]
    for t in found:
        _apply_place(t, places)
    for t in everything:
        t["include"] = True
        t["notes"] = ""
        t["selected"] = []
        t["analysed"] = False
        t["parts"] = len(trips.segments(t))
    if old:
        carry_over(old, everything, bool(settings.get("people_dir")))
        for t in split_parents.values():
            _keep_title(max((o for o in old.get("split_parents", {}).values() if _overlap(o, t)),
                            key=lambda o: _overlap(o, t), default=None), t)

    project = {
        "version": 1,
        "settings": settings,
        "title": settings.get("title") or "",
        "people": [],
        "notes": notes,
        "trips": found,
        "splits": splits,
        "split_parents": split_parents,
        "manual_trips": manual,
        "replaced": replaced,
        "places": places,
    }
    if old:
        for k in ("title", "people", "family", "cover_note", "cover_photo", "cover_map_view"):
            if old.get(k):
                project[k] = old[k]
    return project


def _unique_ids(manual):
    """Older versions could give two added trips the same id."""
    out, seen, used = [], set(), {m["id"] for m in manual}
    for m in manual:
        mid = _new_id(used) if m["id"] in seen else m["id"]
        seen.add(mid)
        used.add(mid)
        out.append({**m, "id": mid})
    return out


def _new_id(used):
    n = 1
    while f"added{n}" in used:
        n += 1
    return f"added{n}"


def _within(t, m):
    return m["from"] <= t["start"][:10] and t["end"][:10] <= m["to"]


def _apply_place(t, places):
    """Use a place the user typed in for this trip, if its photos have no location of their own."""
    if t["stops"]:
        return
    for pl in places:
        if _overlap(t, pl):
            trips.manual_stop(t, pl["lat"], pl["lon"], pl["place"])
            trips.name_places(t)
            return


def load_photos(settings, cache_dir):
    """All photos in the story's date range (from the cache, so it's quick after a scan)."""
    d_from = date.fromisoformat(settings["date_from"]) if settings.get("date_from") else None
    d_to = date.fromisoformat(settings["date_to"]) if settings.get("date_to") else None
    photos = scan_folder(settings["photos"], os.path.join(cache_dir, "scan.json"), d_from, d_to)
    add_timeline(photos, settings, cache_dir, [])
    return photos


def add_timeline(photos, settings, cache_dir, notes, progress=lambda pct, msg: None):
    """Fill in locations from Google Maps Timeline for photos without GPS. Returns how many."""
    paths = [line for line in (settings.get("timeline") or "").splitlines() if line.strip()]
    if not paths:
        return 0
    from collections import Counter

    from . import timeline

    progress(38, "Reading your Google Timeline")
    for path in paths:
        if not os.path.exists(clean_path(path)):
            notes.append(f"Couldn't find the Google Timeline file “{path.strip()}”. Check the path, including the drive letter.")
    tl = timeline.load(paths, cache_dir)
    if not len(tl):
        if any(os.path.exists(clean_path(p)) for p in paths):
            notes.append("No locations were found in the Google Timeline file. Check it's the exported Timeline.json "
                         "(or Records.json / Semantic Location History from Google Takeout).")
        return 0
    zones = Counter(p["tz"] for p in photos if p.get("tz"))
    without = sum(1 for p in photos if p["lat"] is None)
    n = timeline.fill_locations(photos, tl, zones.most_common(1)[0][0] if zones else None)
    first, last = tl.span()
    notes.append(f"Google Timeline has {len(tl)} places from {first:%d %b %Y} to {last:%d %b %Y}. It gave a location "
                 f"to {n} of the {without} photos without GPS"
                 + (". Photos outside those dates, or when Timeline was off, can't be matched." if without - n else "."))
    return n


def set_place(out_dir, trip_id, text):
    """The user says where a trip was (its photos have no GPS). Returns False if the place isn't found."""
    pt = geo.search(text)
    if not pt:
        return False
    place = geo.reverse(*pt)
    if not any(place.values()):
        place = {"city": text.split(",")[0].strip(), "region": "", "country": ""}
    with LOCK:
        project = load_project(out_dir)
        t = next(t for t in project["trips"] if t["id"] == trip_id)
        trips.manual_stop(t, pt[0], pt[1], place)
        if not t.get("title_edited"):
            trips.name_places(t)
        project["places"] = [p for p in project.get("places", []) if not _overlap(p, t)] + [
            {"start": t["start"], "end": t["end"], "lat": pt[0], "lon": pt[1], "place": place, "text": text}]
        save_project(out_dir, project)
    return True


def add_trip(out_dir, cache_dir, day_from, day_to, place_text=""):
    """Add a trip by dates, for one PhotoStory didn't find. It takes the place of any found trip within
    those dates, keeping what the user did there; removing it brings them back.
    Returns (whether it was added, a message or None)."""
    if day_from > day_to:
        return False, "The first day is after the last day."
    with LOCK:
        project = load_project(out_dir)
        photos = load_photos(project["settings"], cache_dir)
        t = trips.manual_trip(photos, day_from, day_to)
        if not t:
            return False, "There are no photos between those dates."
        inside = [x for x in project["trips"] if _overlap(x, t)]
        clash = next((x for x in inside if x.get("manual") or not _within(x, {"from": day_from, "to": day_to})), None)
        if clash:
            return False, (f"Those dates overlap “{clash['title']}” ({clash['start'][:10]} to {clash['end'][:10]}). "
                           + ("Remove that trip first, or choose dates outside it." if clash.get("manual") else
                              "Choose dates outside it, or dates that cover all of it to replace it."))
        used = {x["id"] for x in project["trips"]} | {m["id"] for m in project.get("manual_trips", [])}
        t.update(id=_new_id(used), manual=True, include=True, notes="", selected=[], analysed=False, parts=0)
        trips.name_places(t)
        project.setdefault("manual_trips", []).append({"id": t["id"], "from": day_from, "to": day_to})
        if inside:
            _inherit(inside, t)
            project.setdefault("replaced", {})[t["id"]] = inside
        gone = {x["id"] for x in inside}
        project["trips"] = sorted([x for x in project["trips"] if x["id"] not in gone] + [t], key=lambda x: x["start"])
        save_project(out_dir, project)
    said = []
    if inside:
        said.append(f"The new trip replaces {', '.join('“' + x['title'] + '”' for x in inside)}, which was within those "
                    "dates. Remove the new trip to go back.")
    if place_text and not t["stops"]:
        if not set_place(out_dir, t["id"], place_text):
            said.append(f"Added the trip, but couldn't find the place “{place_text}”. Type it again under the trip.")
    return True, " ".join(said) or None


def remove_added_trip(out_dir, trip_id):
    with LOCK:
        project = load_project(out_dir)
        project["manual_trips"] = [m for m in project.get("manual_trips", []) if m["id"] != trip_id]
        project["trips"] = [t for t in project["trips"] if t["id"] != trip_id]
        back = [t for t in project.get("replaced", {}).pop(trip_id, [])
                if not any(_overlap(t, x) for x in project["trips"])]
        used = {t["id"] for t in project["trips"]}
        for t in back:
            if t["id"] in used:  # ids are given out afresh by each refresh
                t["id"] += "-" + trip_id
        project["trips"] = sorted(project["trips"] + back, key=lambda t: t["start"])
        save_project(out_dir, project)


def _overlap(a, b):
    s, e = max(a["start"], b["start"]), min(a["end"], b["end"])
    if s > e:
        return 0
    return (datetime.fromisoformat(e) - datetime.fromisoformat(s)).total_seconds() + 1


def _resplit(t, splits):
    if not any(_overlap(t, {"start": s, "end": e}) for s, e in splits):
        return None
    parts = trips.split_trip(t)
    for p in parts:
        trips.name_places(p)
    return parts


EDIT_KEYS = ("notes", "include", "selected", "events", "captions", "stars", "map_view", "edited")
PHOTO_KEYS = ("score", "people", "faces", "unsure", "boxes", "unopened")


def _keep_title(best, t):
    """Keep a title the user typed. One made from place names is made again, as they may be better now."""
    if best and trips.custom_title(best):
        t["title"], t["title_edited"] = best["title"], True


def _keep_scores(photos, t):
    """Reuse photo scores so photos don't need looking at again."""
    scored = {p["path"]: p for p in photos if "score" in p}
    for p in t["photos"]:
        if p["path"] in scored:
            for k in PHOTO_KEYS:
                if k in scored[p["path"]]:
                    p[k] = scored[p["path"]][k]


def _inherit(olds, t):
    """Give a trip the work done on the trips it is made from: photos, captions, highlights, stories."""
    t.update(selected=[s for o in olds for s in o.get("selected") or []],
             events={k: v for o in olds for k, v in (o.get("events") or {}).items()},
             captions={k: v for o in olds for k, v in (o.get("captions") or {}).items()},
             stars=[s for o in olds for s in o.get("stars") or []],
             notes="\n".join(o["notes"] for o in olds if o.get("notes")))
    if len(olds) == 1:
        _keep_title(olds[0], t)
    trips.carry_map_choices(olds, t)
    _keep_scores([p for o in olds for p in o["photos"]], t)


def carry_over(old, found, want_faces=False):
    """Keep what the user did last time (names, ticks, photos, highlights) for the same trips.
    want_faces: there are reference photos, so a trip whose faces were never checked needs doing again."""
    olds = old.get("trips", []) + [t for ts in old.get("replaced", {}).values() for t in ts]
    for t in found:
        # Of two that cover it equally, prefer the one of the same kind (found, or added by the user).
        best = max(olds, key=lambda o: (_overlap(o, t), bool(o.get("manual")) == bool(t.get("manual"))), default=None)
        if not best or not _overlap(best, t):
            continue
        paths = {p["path"] for p in t["photos"]}
        for k in EDIT_KEYS:
            if k in best:
                t[k] = best[k]
        _keep_title(best, t)
        trips.carry_map_choices([best], t)
        t["selected"] = [s for s in t.get("selected", []) if s in paths]
        t["events"] = {k: v for k, v in (t.get("events") or {}).items() if k in paths}
        t["captions"] = {k: v for k, v in (t.get("captions") or {}).items() if k in paths}
        t["stars"] = [s for s in t.get("stars", []) if s in paths]
        _keep_scores(best.get("photos", []), t)
        # Stories from before this was noted have people only if faces were checked.
        t["faces_checked"] = best.get("faces_checked", bool(best.get("analysed") and old.get("people")))
        t["analysed"] = (bool(best.get("analysed")) and paths <= {p["path"] for p in best.get("photos", [])}
                         and (t["faces_checked"] or not want_faces))


def split(out_dir, trip_id):
    """Replace a trip by its parts (one per area visited). Returns False if it can't be split."""
    with LOCK:
        project = load_project(out_dir)
        idx = next(i for i, t in enumerate(project["trips"]) if t["id"] == trip_id)
        t = project["trips"][idx]
        parts = trips.split_trip(t)
        if not parts:
            return False
        for n, p in enumerate(parts):
            trips.name_places(p)
            paths = {ph["path"] for ph in p["photos"]}
            # The story goes with the first part, where it can be seen and shared out.
            p.update(include=t.get("include", True), notes=(t.get("notes") or "") if n == 0 else "",
                     faces_checked=t.get("faces_checked", bool(project.get("people"))), analysed=t.get("analysed", False), edited=True,
                     selected=[s for s in t.get("selected", []) if s in paths],
                     events={k: v for k, v in (t.get("events") or {}).items() if k in paths},
                     captions={k: v for k, v in (t.get("captions") or {}).items() if k in paths},
                     stars=[s for s in t.get("stars", []) if s in paths],
                     parts=len(trips.segments(p)))
            trips.carry_map_choices([t], p)
        project.setdefault("split_parents", {})[trip_id] = t
        project.setdefault("splits", []).append([t["start"], t["end"]])
        project["trips"][idx:idx + 1] = parts
        save_project(out_dir, project)
        return True


def merge(out_dir, parent_id):
    """Undo a split: put the whole trip back."""
    with LOCK:
        project = load_project(out_dir)
        parent = project.get("split_parents", {}).get(parent_id)
        children = [t for t in project["trips"] if t.get("parent") == parent_id]
        others = [t for t in project["trips"] if t.get("parent") != parent_id]
        if parent is None or not children or any(_overlap(t, parent) for t in others):
            return False  # e.g. a trip the user added has taken the place of one of the parts
        # Keep the work done on the parts: chosen photos, highlights, notes and photo scores.
        title = parent.get("title")
        _inherit(children, parent)
        if title:
            parent["title"] = title
        parent.update(include=any(c.get("include", True) for c in children),
                      analysed=all(c.get("analysed") for c in children),
                      faces_checked=all(c.get("faces_checked") for c in children), edited=True)
        del project["split_parents"][parent_id]
        project["trips"] = sorted(others + [parent], key=lambda t: t["start"])
        # By overlap, since the trip may have grown since it was split.
        project["splits"] = [s for s in project.get("splits", []) if not _overlap({"start": s[0], "end": s[1]}, parent)]
        save_project(out_dir, project)
        return True


def month_summary(photos, homes, found, min_km):
    """Photos per month, with and without a location, to help spot a trip that wasn't found."""
    months = {}
    for p in photos:
        m = months.setdefault(p["time"][:7], {"month": p["time"][:7], "photos": 0, "gps": 0, "away": 0, "trips": 0})
        m["photos"] += 1
        if p["lat"] is not None:
            m["gps"] += 1
            if homes and all(geo.haversine_km((p["lat"], p["lon"]), h) > min_km for h in homes):
                m["away"] += 1
    for t in found:
        if t["start"][:7] in months:
            months[t["start"][:7]]["trips"] += 1
    return sorted(months.values(), key=lambda m: m["month"], reverse=True)


UNOPENED = "photos couldn't be opened to look at them"


def _note_problems(project, matcher):
    """Bring the project's notes about reference photos and photos that couldn't be opened up to date."""
    notes = [n for n in project.get("notes", []) if UNOPENED not in n]
    if matcher:
        about = ("No face found in reference photo", "No usable reference photos", "Couldn't open reference photo")
        notes = [n for n in notes if not n.startswith(about)] + matcher.reference_problems
    unopened = sum(1 for t in project["trips"] for p in t["photos"] if p.get("unopened"))
    if unopened:
        notes.append(f"{unopened} {UNOPENED}. If Dropbox keeps them online only, make the folder available offline, "
                     "then click “Check faces again”.")
    project["notes"] = notes


def choose_photos(out_dir, progress=lambda pct, msg: None, cache_dir=None):
    """Score photos and pick a few for every ticked trip that hasn't been done yet."""
    project = load_project(out_dir)
    settings = project["settings"]
    cache_dir = cache_dir or os.path.join(out_dir, "cache")
    todo = [t for t in project["trips"] if t.get("include", True) and not t.get("analysed")]

    matcher = None
    if settings.get("people_dir") and todo:
        progress(2, "Learning faces from your reference photos")
        from .faces import FaceMatcher

        matcher = FaceMatcher(settings["people_dir"])
        project["people"], project["family"] = sorted(matcher.main), sorted(matcher.family)

    store = Store(os.path.join(cache_dir, "photos.db"))
    for i, t in enumerate(todo):
        def trip_progress(done, total, i=i, t=t):
            pct = 5 + 93 * (i + done / max(total, 1)) / len(todo)
            progress(int(pct), f"Choosing photos for trip {i + 1} of {len(todo)}: {t['title']}")

        # A suggestion made before there were reference photos is made again, unless the user changed it.
        count = max(1, int(number(settings.get("photos_per_trip"), 4)))
        before = list(t.get("selected") or [])
        redo = bool(before and matcher and not t.get("faces_checked") and not t.get("stars") and not t.get("captions")
                    and before == select.best(t, count))
        select.analyse_trip(t, matcher, store, trip_progress)
        if redo or not before:
            select.pick(t, count)
        t["analysed"], t["faces_checked"] = True, matcher is not None
        # Save as we go: the user may be editing other trips at the same time.
        with LOCK:
            latest = load_project(out_dir) or project
            for lt in latest["trips"]:
                if lt["id"] == t["id"]:
                    lt["photos"], lt["analysed"], lt["faces_checked"] = t["photos"], True, t["faces_checked"]
                    if (lt.get("selected") or []) == before:
                        lt["selected"] = t["selected"]
            latest["people"], latest["family"] = project["people"], project.get("family", [])
            _note_problems(latest, matcher)
            save_project(out_dir, latest)
    store.close()
    progress(100, "Done")
    return load_project(out_dir)


def name_face(out_dir, cache_dir, path, box, name, family=False):
    """The user says a face PhotoStory wasn't sure about is `name` (or None: neither of you).
    Remember it, then re-check every analysed photo with what was learned."""
    from . import faces

    store = Store(os.path.join(cache_dir, "photos.db"))
    with LOCK:
        project = load_project(out_dir)
        photo = next((p for t in project["trips"] for p in t["photos"] if p["path"] == path), None)
        res = store.get(f"v2|{path}|{photo.get('w')}x{photo.get('h')}") if photo else None
        face = next((f for f in (res or {}).get("faces", []) if faces.box_key(path, f["box"]) == faces.box_key(path, box)), None)
        if face is None:
            return False
        faces.learn(path, face, name, family)
        matcher = faces.FaceMatcher(project["settings"]["people_dir"])
        project["people"], project["family"] = sorted(matcher.main), sorted(matcher.family)
        for t in project["trips"]:
            if t.get("analysed"):
                select.rescore(t, matcher, store)
        save_project(out_dir, project)
    return True


def recheck_faces(out_dir, cache_dir):
    """Re-check who is in each analysed photo, e.g. after adding reference photos."""
    from .faces import FaceMatcher

    store = Store(os.path.join(cache_dir, "photos.db"))
    matcher = FaceMatcher(load_project(out_dir)["settings"]["people_dir"])
    # Opening photos can be slow, so do it before taking the lock.
    for t in load_project(out_dir)["trips"]:
        if t.get("analysed"):
            select.relook(t, matcher, store)
    with LOCK:
        project = load_project(out_dir)
        project["people"], project["family"] = sorted(matcher.main), sorted(matcher.family)
        for t in project["trips"]:
            if t.get("analysed"):
                select.rescore(t, matcher, store)
        _note_problems(project, matcher)
        save_project(out_dir, project)
    store.close()


def write_stories(out_dir, trip_ids, overwrite, progress=lambda pct, msg: None):
    """Suggest captions for chosen photos and a story for each trip, from where photos were taken."""
    from . import story

    project = load_project(out_dir)
    todo = [t for t in project["trips"] if t["id"] in trip_ids]
    before = {t["id"]: (t.get("notes") or "").strip() for t in todo}
    for i, t in enumerate(todo):
        def step(done, total, i=i, t=t):
            progress(int(100 * (i + done / max(total, 1)) / len(todo)), f"Looking up places for {t['title']}")

        text = story.suggest(t, step)
        with LOCK:
            latest = load_project(out_dir)
            for lt in latest["trips"]:
                if lt["id"] == t["id"]:
                    caps = lt.setdefault("captions", {})
                    for k, v in t.get("captions", {}).items():
                        caps.setdefault(k, v)
                    lt.setdefault("closeup_names", {}).update(t.get("closeup_names") or {})
                    now = (lt.get("notes") or "").strip()
                    # Never write over something typed since the button was pressed.
                    if not now or (overwrite and now == before[t["id"]]):
                        lt["notes"] = text
                    lt["edited"] = True
            save_project(out_dir, latest)
    progress(100, "Done")
