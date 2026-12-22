"""The PDF, and the local web app."""
import http.client
import json
import os
import threading
from datetime import datetime

from pypdf import PdfReader

from photostory import app, maps, pipeline, report

from .helpers import Case


class Pdf(Case):
    def text(self):
        path = os.path.join(self.root, "x.pdf")
        report.build_pdf(self.project(), path)
        return "\n".join(p.extract_text() for p in PdfReader(path).pages)

    def setUp(self):
        super().setUp()
        self.china_trip()
        self.scan()
        pipeline.choose_photos(self.out)

    def test_a_long_story_is_printed_in_full(self):
        self.edit_trip(notes=" ".join(f"word{n}" for n in range(1500)))
        text = self.text().split()
        self.assertEqual([n for n in range(1500) if f"word{n}" not in text], [])

    def test_all_highlights_and_places_are_listed(self):
        p = self.project()
        t = p["trips"][0]
        s = t["stops"][0]
        t["stops"] = [{**s, "lat": s["lat"] + n, "first": f"2025-05-10T09:{n:02d}:00",
                       "place": {"city": f"City{n}x", "region": "", "country": ""}} for n in range(30)]
        paths = [ph["path"] for ph in t["photos"]]
        t.update(stars=paths, captions={k: f"Moment{n}x" for n, k in enumerate(paths)})
        pipeline.save_project(self.out, p)
        trip = self.text().split("TRIP 1", 1)[1]
        for n in range(30):
            self.assertIn(f"City{n}x", trip)
        for n in range(len(paths)):
            self.assertIn(f"Moment{n}x", trip)

    def test_cover(self):
        self.edit(title="Travelling together: Alexandra Montgomery-Smith & Samuel Featherstonehaugh")
        text = self.text()
        self.assertIn("1 trip, 7 nights", text)
        r = report.Report(self.project(), os.path.join(self.root, "y.pdf"))
        for line in r.wrap(self.project()["title"], 16, 500, bold=True):
            self.assertLessEqual(r.width(line, 16, True), 500)

    def test_chinese_wraps_and_uses_a_font_that_has_it(self):
        r = report.Report(self.project(), os.path.join(self.root, "y.pdf"))
        self.assertNotEqual(r.runs("上海")[0][0], r.font)
        self.assertEqual("".join(t for _, t in r.runs("At 上海 ok")), "At 上海 ok")
        lines = r.wrap("上海" * 200, 9, 500)
        self.assertTrue(len(lines) > 1 and all(r.width(line, 9) <= 500 for line in lines))

    def test_says_where_places_and_dates_came_from(self):
        self.assertNotIn("entered by hand", self.text())
        for d in range(1, 5):
            self.photo(datetime(2025, 8, d, 12), None, "+08:00")
        self.scan()
        t = self.project()["trips"][1]
        pipeline.set_place(self.out, t["id"], "Shanghai, China")
        pipeline.choose_photos(self.out)
        text = self.text()
        self.assertIn("Any entered by hand are marked.", text)
        self.assertEqual(text.count("·  place entered by hand"), 4)

    def test_missing_map_pieces_are_reported(self):
        a = app.App.__new__(app.App)
        self.assertIsNone(a.build(self.out)[1])
        self.patch(maps, "_download", lambda *a: None)
        self.assertIn("maps", a.build(self.out)[1])


class Web(Case):
    def setUp(self):
        super().setUp()
        self.app = app.App(self.root)
        self.server = app.Server(("127.0.0.1", 0), None)
        self.port = self.server.server_port
        self.server.RequestHandlerClass = app.make_handler(self.app, self.port)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, path, body=None, **headers):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), headers)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, json.loads(data) if "json" in r.getheader("Content-Type") else data

    def test_only_its_own_page_may_use_it(self):
        self.assertEqual(self.ask("/api/state")[0], 200)
        self.assertEqual(self.ask("/", Host=f"localhost:{self.port}")[0], 200)
        self.assertEqual(self.ask("/api/state", Host=f"evil.example:{self.port}")[0], 403)
        body = {"story": self.app.current, "settings": {"home": "x"}}
        for origin in ("https://evil.example", "null", f"http://127.0.0.1:{self.port + 1}"):
            self.assertEqual(self.ask("/api/settings", body, Origin=origin)[0], 403, origin)
        self.assertEqual(self.app.settings(self.app.story_dir(self.app.current))["home"], "")
        self.assertEqual(self.ask("/api/settings", body, Origin=f"http://127.0.0.1:{self.port}")[0], 200)

    def test_each_request_is_for_the_story_it_names(self):
        one = self.app.current
        two = self.ask("/api/story/new", {})[1]["story"]
        self.assertNotEqual(one, two)
        self.ask("/api/settings", {"story": one, "settings": {"home": "One"}})
        self.assertEqual(self.ask(f"/api/state?story={one}")[1]["settings"]["home"], "One")
        self.assertEqual(self.ask(f"/api/state?story={two}")[1]["settings"]["home"], "")
        self.assertEqual(self.ask("/api/settings", {"settings": {"home": "Lost"}})[0], 409)
        for bad in ("..", "../x", ".", "/etc"):
            self.assertIsNone(self.app.story_dir(bad))

    def test_maps_arent_kept_by_the_browser(self):
        self.china_trip()
        out = self.app.story_dir(self.app.current)
        pipeline.run({**app.DEFAULTS, "photos": self.photos, "home": "Auckland"}, out)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        c.request("GET", "/map?trip=trip1")
        r = c.getresponse()
        r.read()
        self.assertEqual((r.status, r.getheader("Cache-Control")), (200, "no-store"))
        c.close()

    def test_a_second_copy_knows_about_the_first(self):
        self.assertEqual(app.running_version(f"http://127.0.0.1:{self.port}/"), app.__version__)
        with self.assertRaises(OSError):
            app.Server(("127.0.0.1", self.port), None)
