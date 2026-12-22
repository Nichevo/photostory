"""A small local web app: choose folders and dates, review the trips and photos, make the PDF.

It only listens on this computer (127.0.0.1); nothing is uploaded anywhere.
"""
import hashlib
import json
import os
import queue
import socket
import threading
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, geo, maps, pipeline, report, trips
from .images import jpeg_bytes, open_upright
from .util import clean_path, load_json, save_json

STATIC = Path(__file__).with_name("static")
DEFAULTS = {"photos": "", "people_dir": "", "timeline": "", "date_from": "", "date_to": "", "home": "", "min_km": 50,
            "max_gap_hours": 36, "min_nights": 1, "photos_per_trip": 4, "title": ""}


class App:
    """Each story (a set of trips for one document) has its own folder under <out>/stories.
    Photo, face and thumbnail caches are shared by all stories, in <out>/cache."""

    def __init__(self, out_dir):
        self.root = out_dir
        self.cache_dir = os.path.join(out_dir, "cache")
        self.stories_dir = os.path.join(out_dir, "stories")
        self.state_path = os.path.join(out_dir, "app.json")
        self.job = {"running": False, "pct": 0, "msg": "", "error": ""}
        self.lock = threading.Lock()
        self._known = {}  # story folder -> (project file's stamp, photo paths)
        self.dialogs = queue.Queue()  # folder pickers must run on the main thread (macOS)
        self._migrate()
        current = load_json(self.state_path, {}).get("current")
        if not current or not os.path.isdir(os.path.join(self.stories_dir, current)):
            existing = self.stories()
            current = existing[0]["id"] if existing else self.new_story()
        self.open_story(current)

    def _migrate(self):
        """Before stories existed, the one project lived straight in the output folder."""
        if os.path.exists(os.path.join(self.root, "project.json")) and not os.path.isdir(self.stories_dir):
            dest = os.path.join(self.stories_dir, "story-1")
            os.makedirs(dest)
            for f in os.listdir(self.root):
                if f in ("project.json", "settings.json") or f.endswith(".pdf"):
                    os.replace(os.path.join(self.root, f), os.path.join(dest, f))

    def story_dir(self, story_id):
        """A story's folder, or None if there's no such story. Every request says which story it is
        for, as two browser tabs can have different ones open."""
        if not story_id or story_id != os.path.basename(story_id) or story_id in (".", ".."):
            return None
        d = os.path.join(self.stories_dir, story_id)
        return d if os.path.isdir(d) else None

    def open_story(self, story_id):
        self.current = story_id
        save_json(self.state_path, {"current": story_id})

    def new_story(self):
        os.makedirs(self.stories_dir, exist_ok=True)
        base = story_id = "story-" + datetime.now().strftime("%Y%m%d-%H%M%S")
        n = 1
        while os.path.exists(os.path.join(self.stories_dir, story_id)):
            n += 1
            story_id = f"{base}-{n}"
        os.makedirs(os.path.join(self.stories_dir, story_id))
        # Start from the last story's folders and home, which rarely change.
        last = getattr(self, "current", None)
        if last:
            prev = self.settings(os.path.join(self.stories_dir, last))
            save_json(os.path.join(self.stories_dir, story_id, "settings.json"),
                      {k: prev[k] for k in ("photos", "people_dir", "timeline", "home", "min_km", "min_nights",
                                            "photos_per_trip")})
        return story_id

    def stories(self):
        out = []
        if os.path.isdir(self.stories_dir):
            for sid in os.listdir(self.stories_dir):
                d = os.path.join(self.stories_dir, sid)
                if not os.path.isdir(d):
                    continue
                proj = load_json(os.path.join(d, "project.json"), None) or {}
                st = load_json(os.path.join(d, "settings.json"), {})
                ts = [t for t in proj.get("trips", []) if t.get("include", True)]
                out.append({"id": sid, "title": proj.get("title") or "", "trips": len(ts),
                            "from": st.get("date_from", ""), "to": st.get("date_to", ""),
                            "updated": os.path.getmtime(os.path.join(d, "project.json")) if proj else os.path.getmtime(d)})
        return sorted(out, key=lambda s: -s["updated"])

    def settings(self, out):
        return {**DEFAULTS, **load_json(os.path.join(out, "settings.json"), {})}

    def save_settings(self, out, settings):
        save_json(os.path.join(out, "settings.json"), settings)

    def start_job(self, fn):
        with self.lock:
            if self.job["running"]:
                return False
            self.job = {"running": True, "pct": 0, "msg": "Starting", "error": ""}

        def work():
            try:
                fn()
            except Exception as e:
                traceback.print_exc()
                self.job["error"] = f"{type(e).__name__}: {e}"
            finally:
                self.job["running"] = False

        threading.Thread(target=work, daemon=True).start()
        return True

    def start_scan(self, out, settings):
        self.save_settings(out, settings)
        return self.start_job(lambda: pipeline.run(settings, out, self._progress, self.cache_dir))

    def start_choose(self, out):
        return self.start_job(lambda: pipeline.choose_photos(out, self._progress, self.cache_dir))

    def _progress(self, pct, msg):
        self.job["pct"], self.job["msg"] = pct, msg

    def save_edits(self, out, edits):
        """Apply what the page changed: only those trips and fields, so nothing else is disturbed."""
        with pipeline.LOCK:
            return self._save_edits(out, edits)

    def _save_edits(self, out, edits):
        proj = pipeline.load_project(out)
        if not proj:
            return None
        for k in ("title", "people", "cover_note", "cover_photo", "cover_map_view"):
            if k in edits:
                proj[k] = edits[k]
        by_id = {t["id"]: t for t in proj["trips"]}
        for e in edits.get("trips", []):
            t = by_id.get(e.get("id"))
            if not t:
                continue
            paths = {p["path"] for p in t["photos"]}
            if "title" in e and e["title"] != t.get("title"):
                t["title_edited"] = bool(e["title"].strip())
            for k in ("title", "notes", "include", "map_view", "hidden_stops", "closeups_off"):
                if k in e:
                    t[k] = e[k]
            if "selected" in e:
                t["selected"] = [s for s in e["selected"] if s in paths]
            if "events" in e:
                t["events"] = {k: v.strip()[:80] for k, v in e["events"].items() if k in paths and v.strip()}
            if "captions" in e:
                t["captions"] = {k: v.strip()[:100] for k, v in e["captions"].items() if k in paths and v.strip()}
            if "stars" in e:
                t["stars"] = [s for s in e["stars"] if s in paths]
            t["edited"] = True
        pipeline.save_project(out, proj)
        return proj

    def build(self, out):
        """Make the PDF. Returns its path and a warning, or None, if some map pieces are missing."""
        proj = pipeline.load_project(out)
        path = os.path.join(out, "Travel together " + datetime.now().strftime("%Y-%m-%d %H%M") + ".pdf")
        report.build_pdf(proj, path)
        return path, ("Some pieces of the maps couldn't be downloaded, so they may look blank. Check your internet "
                      "connection, then make the PDF again." if maps.missing else None)

    def known_photo(self, out, path):
        # Asked for every thumbnail, so the photo list is kept until the project file changes.
        try:
            st = os.stat(pipeline.project_path(out))
        except OSError:
            return False
        stamp = (st.st_mtime_ns, st.st_size)
        hit = self._known.get(out)
        if not hit or hit[0] != stamp:
            proj = pipeline.load_project(out) or {"trips": []}
            hit = self._known[out] = (stamp, {p["path"] for t in proj["trips"] for p in t["photos"]})
        return path in hit[1]

    def thumb(self, path, size):
        key = hashlib.sha1(f"{path}|{size}".encode()).hexdigest()
        cached = Path(self.cache_dir, "thumbs", key + ".jpg")
        if cached.exists():
            return cached.read_bytes()
        data = jpeg_bytes(open_upright(path, size), 80)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_bytes(data)
        return data

    def face_crop(self, path, box):
        from .faces import ANALYSE_SIDE

        img = open_upright(path, ANALYSE_SIDE)
        w, h = img.size
        x, y, bw, bh = box
        pad = 0.35
        crop = img.crop((max(0, int((x - bw * pad) * w)), max(0, int((y - bh * pad) * h)),
                         min(w, int((x + bw * (1 + pad)) * w)), min(h, int((y + bh * (1 + pad)) * h))))
        crop.thumbnail((200, 200))
        return jpeg_bytes(crop, 85)

    def pick_folder(self, start=""):
        reply = queue.Queue()
        self.dialogs.put((start, reply))
        return reply.get()


def _open_folder(folder):
    import subprocess
    import sys

    if sys.platform.startswith("win"):
        os.startfile(folder)  # noqa: S606 (opens Explorer)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", folder])
    else:
        subprocess.Popen(["xdg-open", folder])


def _ask_directory(start):
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(initialdir=start or str(Path.home()), title="Choose a folder")
        root.destroy()
        return path or ""
    except Exception:
        return None  # no folder picker available; the page asks for the path to be typed


def make_handler(app, port):
    # Only this app's own page may use it. Checking Host stops another website from pointing its own name
    # at this computer to read stories; checking Origin stops one from sending changes.
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if port == 80:
        hosts |= {"127.0.0.1", "localhost"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json", keep=False):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=3600" if keep else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def body(self):
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")

        def allowed(self):
            origin = self.headers.get("Origin")
            return (self.headers.get("Host", "").lower() in hosts
                    and (not origin or origin.lower() in {"http://" + h for h in hosts}))

        def do_GET(self):
            if not self.allowed():
                return self.send(403, {"error": "This page isn't allowed to use PhotoStory."})
            try:
                self.get()
            except (BrokenPipeError, ConnectionError):
                pass  # the page moved on before the picture arrived
            except Exception as e:
                traceback.print_exc()
                self.send(500, {"error": f"{type(e).__name__}: {e}"})

        def get(self):
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            if u.path == "/":
                return self.send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            story = q.get("story", [app.current])[0]
            out = app.story_dir(story)
            if u.path == "/api/version":
                return self.send(200, {"app": "PhotoStory", "version": __version__})
            if not out:
                return self.send(404, {"error": "No such story"})
            if u.path == "/api/state":
                return self.send(200, {"version": __version__, "settings": app.settings(out), "job": app.job,
                                       "project": pipeline.load_project(out),
                                       "out_dir": out, "story": story, "stories": app.stories()})
            if u.path == "/api/mapinfo":
                # A trip's places (which can be unticked) and its close-up maps, for the map panel.
                proj = pipeline.load_project(out)
                t = next((t for t in (proj or {}).get("trips", []) if t["id"] == q.get("trip", [""])[0]), None)
                if not t:
                    return self.send(404, {"error": "unknown trip"})
                hidden = set(t.get("hidden_stops") or [])
                off = set(t.get("closeups_off") or [])
                stops = sorted(t["stops"], key=lambda s: s["first"])
                return self.send(200, {
                    "stops": [{"key": trips.stop_key(s), "count": s["count"], "first": s["first"], "last": s["last"],
                               "label": geo.place_label(s.get("place") or {}) or f"{s['lat']:.4f}, {s['lon']:.4f}",
                               "shown": trips.stop_key(s) not in hidden} for s in stops],
                    "closeups": [{"key": c["key"], "count": c["count"], "first": c["first"], "last": c["last"],
                                  "name": report.closeup_name(t, c), "include": c["key"] not in off}
                                 for c in trips.closeups(t)]})
            if u.path == "/api/job":
                return self.send(200, app.job)
            if u.path == "/thumb":
                path = q.get("p", [""])[0]
                size = min(int(q.get("s", ["360"])[0]), 1600)
                if not app.known_photo(out, path):
                    return self.send(404, {"error": "unknown photo"})
                try:
                    return self.send(200, app.thumb(path, size), "image/jpeg", keep=True)
                except Exception as e:
                    return self.send(500, {"error": str(e)})
            if u.path in ("/map", "/api/mapview"):
                proj = pipeline.load_project(out) or {"trips": []}
                ts = [t for t in proj["trips"] if t.get("include", True)]
                which = q.get("trip", [""])[0]
                if which == "cover":
                    spec, box = report.cover_map(ts), report.COVER_MAP_BOX
                else:
                    t = next((t for t in proj["trips"] if t["id"] == which), None)
                    if not t:
                        return self.send(404, {"error": "unknown trip"})
                    spec, box = report.trip_map(t), report.TRIP_MAP_BOX
                    key = q.get("closeup", [""])[0]
                    if key:
                        c = next((c for c in trips.closeups(t) if c["key"] == key), None)
                        if not c:
                            return self.send(404, {"error": "unknown close-up"})
                        spec, box = report.closeup_map(c), report.CLOSEUP_BOX
                if not spec["points"]:
                    return self.send(404, {"error": "no locations to map"})
                if u.path == "/api/mapview":
                    return self.send(200, {**maps.fit(spec["points"], report.map_px(box), spec["max_zoom"]),
                                           "width": report.map_px(box)[0], "height": report.map_px(box)[1]})
                view = None
                if q.get("z"):
                    view = {"zoom": int(q["z"][0]), "lat": float(q["lat"][0]), "lon": float(q["lon"][0])}
                img = report.render_map(spec, box, view)
                return self.send(200, jpeg_bytes(img, 85), "image/jpeg")
            if u.path == "/face":
                path = q.get("p", [""])[0]
                if not app.known_photo(out, path):
                    return self.send(404, {"error": "unknown photo"})
                try:
                    return self.send(200, app.face_crop(path, [float(v) for v in q.get("b", [""])[0].split(",")]),
                                     "image/jpeg", keep=True)
                except Exception as e:
                    return self.send(500, {"error": str(e)})
            if u.path == "/pdf":
                path = q.get("p", [""])[0]
                if os.path.dirname(os.path.abspath(path)) != os.path.abspath(out) or not path.endswith(".pdf"):
                    return self.send(404, {"error": "not found"})
                return self.send(200, Path(path).read_bytes(), "application/pdf")
            self.send(404, {"error": "not found"})

        def do_POST(self):
            if not self.allowed():
                return self.send(403, {"error": "This page isn't allowed to use PhotoStory."})
            u = urllib.parse.urlparse(self.path)
            try:
                data = self.body()
                if u.path == "/api/pick-folder":
                    path = app.pick_folder(clean_path(data.get("start", "")))
                    return self.send(200, {"path": path, "available": path is not None})
                if u.path in ("/api/story/new", "/api/story/open"):
                    if app.job["running"]:
                        return self.send(409, {"error": "Please wait until the current step has finished."})
                    sid = app.new_story() if u.path.endswith("new") else data.get("id", "")
                    if not app.story_dir(sid):
                        return self.send(404, {"error": "No such story"})
                    app.open_story(sid)
                    return self.send(200, {"story": sid})
                # Everything else changes a story, so the page must say which one it is showing.
                out = app.story_dir(data.get("story"))
                if not out:
                    return self.send(409, {"error": "Please reload this page."})

                def project():
                    return pipeline.load_project(out)

                if data.get("edits"):
                    app.save_edits(out, data["edits"])
                if u.path == "/api/scan":
                    s = {**app.settings(out), **{k: v for k, v in data.get("settings", {}).items() if k in DEFAULTS}}
                    for k in ("photos", "people_dir"):
                        s[k] = clean_path(s[k])
                    if not os.path.isdir(s["photos"]):
                        return self.send(400, {"error": "That photo folder doesn't exist."})
                    if s["people_dir"] and not os.path.isdir(s["people_dir"]):
                        return self.send(400, {"error": "That reference photo folder doesn't exist."})
                    ok = app.start_scan(out, s)
                    return self.send(200 if ok else 409, app.job)
                if u.path == "/api/choose":
                    ok = app.start_choose(out)
                    return self.send(200 if ok else 409, app.job)
                if u.path == "/api/project":
                    return self.send(200, {"ok": True})  # the edits are saved above
                if u.path == "/api/build":
                    path, warning = app.build(out)
                    return self.send(200, {"path": path, "warning": warning, "url": "/pdf?" + urllib.parse.urlencode(
                        {"story": data["story"], "p": path})})
                if u.path == "/api/write":
                    ids, over = data.get("ids", []), bool(data.get("overwrite"))
                    ok = app.start_job(lambda: pipeline.write_stories(out, ids, over, app._progress))
                    return self.send(200 if ok else 409, app.job)
                if u.path == "/api/settings":
                    # Remember what's typed in the settings as it's typed, not only when trips are found.
                    s = {**app.settings(out), **{k: v for k, v in data.get("settings", {}).items() if k in DEFAULTS}}
                    app.save_settings(out, s)
                    return self.send(200, {"ok": True})
                if u.path == "/api/place":
                    ok = pipeline.set_place(out, data["id"], data.get("text", ""))
                    if not ok:
                        return self.send(400, {"error": f"Couldn't find “{data.get('text', '')}”. Try adding the country."})
                    return self.send(200, {"project": project()})
                if u.path == "/api/add-trip":
                    added, said = pipeline.add_trip(out, app.cache_dir, data["from"], data["to"], data.get("place", ""))
                    if not added:
                        return self.send(400, {"error": said})
                    return self.send(200, {"project": project(), "warning": said})
                if u.path == "/api/remove-trip":
                    pipeline.remove_added_trip(out, data["id"])
                    return self.send(200, {"project": project()})
                if u.path == "/api/face":
                    ok = pipeline.name_face(out, app.cache_dir, data["path"], data["box"], data.get("name"),
                                            bool(data.get("family")))
                    return self.send(200 if ok else 400, {"ok": ok, "project": project()})
                if u.path == "/api/forget":
                    from . import faces

                    faces.forget(data.get("name", ""))
                    pipeline.recheck_faces(out, app.cache_dir)
                    return self.send(200, {"project": project()})
                if u.path == "/api/recheck":
                    pipeline.recheck_faces(out, app.cache_dir)
                    return self.send(200, {"project": project()})
                if u.path == "/api/open-people":
                    folder = clean_path(app.settings(out).get("people_dir"))
                    if not folder or not os.path.isdir(folder):
                        return self.send(400, {"error": "Set the reference photos folder first."})
                    _open_folder(folder)
                    return self.send(200, {"ok": True})
                if u.path in ("/api/split", "/api/merge"):
                    fn = pipeline.split if u.path.endswith("split") else pipeline.merge
                    if not fn(out, data.get("id", "")):
                        return self.send(400, {"error": "This trip only covers one area, so it can't be split."
                                               if u.path.endswith("split") else
                                               "These parts can't be joined, because a trip you added now covers some of "
                                               "the same days. Remove that trip first."})
                    return self.send(200, {"project": project()})
            except Exception as e:
                traceback.print_exc()
                return self.send(500, {"error": f"{type(e).__name__}: {e}"})
            self.send(404, {"error": "not found"})

    return Handler


class Server(ThreadingHTTPServer):
    # On Windows "reuse address" would let two copies of PhotoStory share the port, with either answering.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def running_version(url):
    """The version of PhotoStory already answering at url: "" for one too old to say, None if it isn't one."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url + "api/version", timeout=5) as r:
            data = json.loads(r.read())
        return data.get("version", "") if data.get("app") == "PhotoStory" else None
    except urllib.error.HTTPError as e:
        return "" if b"not found" in e.read(200) else None
    except (OSError, ValueError):
        return None


def serve(out_dir, port=8765, open_browser=True):
    os.makedirs(out_dir, exist_ok=True)
    url = f"http://127.0.0.1:{port}/"
    app = App(out_dir)
    try:
        server = Server(("127.0.0.1", port), make_handler(app, port))
    except OSError:
        version = running_version(url)
        if version == __version__:
            print(f"PhotoStory is already running at {url}, so this copy isn't needed. You can close this window.")
            if open_browser:
                webbrowser.open(url)
            return
        if version is not None:
            raise SystemExit("An older version of PhotoStory is still running. Close its black window, then start this again.")
        raise SystemExit(f"Another program is using port {port}. Close it, or start PhotoStory with:  "
                         f"python -m photostory app --port {port + 1}")
    print(f"PhotoStory is running at {url}")
    print(f"Files are saved in {out_dir}")
    print("Press Ctrl+C here to stop it.")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        while True:
            try:
                start, reply = app.dialogs.get(timeout=0.5)
            except queue.Empty:
                continue
            reply.put(_ask_directory(start))
    except KeyboardInterrupt:
        print("\nStopped.")
        server.shutdown()
