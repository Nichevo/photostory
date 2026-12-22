"""Finding trips, time zones, Google Timeline and maps."""
import os
from datetime import datetime, timedelta, timezone
from unittest import mock

from PIL import Image

from photostory import maps, scan, timeline, zones
from photostory.util import clean_path

from .helpers import AUCKLAND, RAROTONGA, SHANGHAI, Case


class Trips(Case):
    def a_year_without_gps(self):
        """At home in Auckland all year, with daylight saving until 6 April and from 28 September."""
        d = datetime(2025, 1, 1, 10)
        while d.year == 2025:
            if not datetime(2025, 7, 1) <= d < datetime(2025, 7, 12):
                summer = d < datetime(2025, 4, 6) or d > datetime(2025, 9, 28)
                self.photo(d, None, "+13:00" if summer else "+12:00")
            d += timedelta(days=2)
        for n in range(1, 11):
            self.photo(datetime(2025, 7, n, 12), None, "+08:00")

    def test_daylight_saving_isnt_a_trip(self):
        self.a_year_without_gps()
        for home in ("Auckland", ""):
            found = self.scan(home=home)["trips"]
            self.assertEqual([(t["start"][:10], t["end"][:10]) for t in found], [("2025-07-01", "2025-07-10")], home)

    def test_daylight_saving_without_a_time_zone_database(self):
        self.a_year_without_gps()
        self.patch(zones, "_table", lambda: [])
        self.assertEqual([t["nights"] for t in self.scan()["trips"]], [9])

    def test_nights_at_each_place_add_up_when_days_have_no_photos(self):
        for d in (1, 2, 5, 6, 9):
            self.photo(datetime(2025, 6, d, 12), SHANGHAI, "+08:00")
        t = self.scan()["trips"][0]
        self.assertEqual((t["nights"], sum(s["nights"] for s in t["stops"])), (8, 8))

    def test_screenshots_are_left_out(self):
        self.china_trip()
        Image.new("RGB", (40, 90)).save(os.path.join(self.photos, "Screenshot_20250512_143321_Chrome.png"))
        p = self.scan()
        self.assertEqual(p["trips"][0]["photo_count"], 24)
        self.assertIn("1 screenshots were left out.", p["notes"])

    def test_where_the_date_came_from(self):
        path = os.path.join(self.photos, "IMG_20250512_143321.jpg")
        Image.new("RGB", (40, 40)).save(path)
        self.assertEqual(scan.read_photo(path)["time_src"], "name")
        self.assertEqual(scan.read_photo(self.photo(datetime(2025, 5, 1)))["time_src"], "exif")
        self.assertFalse(scan._cached_info_ok({"time": "2025-05-12T14:33:21", "camera": "", "tz": ""}))
        self.assertTrue(scan._cached_info_ok({"time": "2025-05-12T14:33:21", "camera": "Phone", "tz": ""}))

    def test_paths_as_people_type_them(self):
        self.assertEqual(clean_path('"~/Dropbox/Camera Uploads"'), os.path.expanduser("~/Dropbox/Camera Uploads"))
        self.assertRaises(FileNotFoundError, scan.scan_folder, "~/no such folder", os.path.join(self.root, "c.json"))


class Timeline(Case):
    def test_travel_ends_when_the_journey_does(self):
        start = datetime(2025, 1, 1, tzinfo=timezone.utc)
        tl = timeline.Timeline()
        tl.moves = [(start + timedelta(days=n), start + timedelta(days=n, hours=3), "plane") for n in range(50)]
        tl.finish()
        self.assertEqual(tl.travel(start + timedelta(days=20, hours=2)), "plane")
        self.assertEqual(tl.travel(start + timedelta(days=20, hours=3, minutes=8)), "")
        self.assertEqual(tl.travel(start - timedelta(minutes=5)), "")


class Maps(Case):
    def test_across_the_date_line(self):
        view = maps.fit([AUCKLAND, RAROTONGA], (1185, 460))
        self.assertGreaterEqual(view["zoom"], 4)
        self.assertTrue(view["lon"] > 174 or view["lon"] < -160, view)
        self.assertEqual(maps._unwrap([10, 20, 15]), [10, 20, 15])
        img = maps.render([AUCKLAND, RAROTONGA], (1185, 460), route=[0, 1])
        reds = [x for x in range(0, 1185, 3) for y in range(0, 460, 3) if img.getpixel((x, y)) == maps.ACCENT]
        self.assertTrue(min(reds) > 50 and max(reds) < 1135)  # both markers and the route are on the map

    def test_one_failed_tile_doesnt_stop_the_rest(self):
        asked = []

        def flaky(z, x, y, path):
            asked.append((x, y))
            return None if len(asked) == 2 else Image.new("RGB", (256, 256))

        self.patch(maps, "_download", flaky)
        maps.start_over()
        maps.render([SHANGHAI], (1185, 529))
        self.assertEqual(maps.missing, 0)
        self.assertGreater(len(asked), 10)

    def test_no_network_doesnt_mean_a_long_wait_but_is_tried_again(self):
        asked = []
        self.patch(maps, "_download", lambda *a: asked.append(a))
        maps.start_over()
        maps.render([SHANGHAI], (1185, 529))
        self.assertEqual(len(asked), maps.MAX_FAILS)
        self.assertGreater(maps.missing, 0)
        with mock.patch.object(maps.time, "time", lambda: maps._paused_until + 1):
            maps._tile(5, 1, 1)
        self.assertGreater(len(asked), maps.MAX_FAILS)
