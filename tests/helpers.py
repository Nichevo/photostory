"""Made-up photos and stand-ins for the internet, so the tests need neither real photos nor a network."""
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest import mock

os.environ.setdefault("PHOTOSTORY_HOME", tempfile.mkdtemp(prefix="photostory-test-"))


from PIL import Image  # noqa: E402

from photostory import app, geo, maps, pipeline  # noqa: E402

AUCKLAND, SHANGHAI, BEIJING, RAROTONGA = (-36.85, 174.76), (31.23, 121.47), (39.9, 116.4), (-21.2, -159.77)
PLACES = {AUCKLAND: ("Auckland", "New Zealand"), SHANGHAI: ("Shanghai", "China"), BEIJING: ("Beijing", "China"),
          RAROTONGA: ("Rarotonga", "Cook Islands")}


def place(lat, lon):
    city, country = PLACES[min(PLACES, key=lambda p: geo.haversine_km((lat, lon), p))]
    return {"city": city, "region": "", "country": country}


def _dms(v):
    v = abs(v)
    d = int(v)
    m = int((v - d) * 60)
    return d, m, round(((v - d) * 60 - m) * 60, 3)


class Case(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="photostory-test-")
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.photos, self.out = os.path.join(self.root, "photos"), os.path.join(self.root, "out")
        os.makedirs(self.photos)
        self.count = 0
        for target, name, new in (
                (geo, "reverse", place), (geo, "surroundings", lambda lat, lon: {}),
                (geo, "detail", lambda lat, lon: {"poi": "Old Town", "area": "", "city": place(lat, lon)["city"]}),
                (geo, "search", lambda text: next((p for p, n in PLACES.items() if n[0] in text), None)),
                (maps, "_download", lambda z, x, y, path: Image.new("RGB", (256, 256), (200, 220, 200)))):
            self.patch(target, name, new)
        maps.start_over()

    def patch(self, target, name, new):
        p = mock.patch.object(target, name, new)
        p.start()
        self.addCleanup(p.stop)

    def photo(self, when, at=None, tz="+12:00", name=None):
        self.count += 1
        img = Image.new("RGB", (64, 48), (self.count * 37 % 255, self.count * 91 % 255, 120))
        img.paste((255, 255, 255), (8, 8, 30, 30))
        exif = Image.Exif()
        sub = exif.get_ifd(0x8769)
        sub[36867] = when.strftime("%Y:%m:%d %H:%M:%S")
        if tz:
            sub[36881] = tz
        if at:
            gps = exif.get_ifd(0x8825)
            gps[1], gps[2] = "N" if at[0] >= 0 else "S", _dms(at[0])
            gps[3], gps[4] = "E" if at[1] >= 0 else "W", _dms(at[1])
        path = os.path.join(self.photos, name or f"p{self.count:04d}.jpg")
        img.save(path, exif=exif)
        return path

    def china_trip(self):
        """At home, then 10 to 13 May in Shanghai and 14 to 17 May in Beijing, then home."""
        for d in (1, 2, 3, 20, 21, 22):
            self.photo(datetime(2025, 5, d, 10), AUCKLAND)
        for d in range(10, 18):
            for h in (9, 12, 18):
                self.photo(datetime(2025, 5, d, h), SHANGHAI if d < 14 else BEIJING, "+08:00")

    def scan(self, **settings):
        s = {**app.DEFAULTS, "photos": self.photos, "home": "Auckland", **settings}
        return pipeline.run(s, self.out)

    def project(self):
        return pipeline.load_project(self.out)

    def edit(self, **edits):
        a = app.App.__new__(app.App)
        return a.save_edits(self.out, edits)

    def edit_trip(self, trip_id="trip1", **fields):
        return self.edit(trips=[{"id": trip_id, **fields}])


class FakeMatcher:
    """Two people, both in every photo it can open."""
    reference_problems = []
    main, family = ["Alex", "Sam"], []

    def __init__(self, people_dir=None):
        pass

    def detect(self, path):
        return [{"box": [0.1, 0.1, 0.2, 0.2], "area": 0.04, "f": ""}] if os.path.exists(path) else None

    def identify(self, path, faces):
        return {"people": {"Alex": 0.04, "Sam": 0.04} if faces else {}, "unsure": []}
