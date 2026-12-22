"""What the user did to a story survives refreshing, splitting, joining, adding trips and background work."""
import json
import os
from datetime import datetime

from photostory import faces, geo, pipeline, trips

from .helpers import BEIJING, SHANGHAI, Case, FakeMatcher


class Refresh(Case):
    def test_edits_made_during_a_refresh_are_kept(self):
        self.china_trip()
        self.scan()
        real = geo.reverse

        def slow(lat, lon):
            self.edit_trip(notes="Typed during the refresh")
            return real(lat, lon)

        self.patch(geo, "reverse", slow)
        self.scan()
        self.assertEqual(self.project()["trips"][0]["notes"], "Typed during the refresh")

    def test_title_from_places_improves_but_a_typed_one_stays(self):
        self.china_trip()
        real = geo.reverse
        geo.reverse = lambda lat, lon: {"city": "", "region": "", "country": ""}
        self.scan()
        geo.reverse = real
        self.assertEqual(self.project()["trips"][0]["title"], "Trip May 2025")
        self.edit_trip(include=True)
        self.scan()
        self.assertEqual(self.project()["trips"][0]["title"], "Shanghai & Beijing, China")
        self.edit_trip(title="Our first trip")
        self.scan()
        self.scan()
        self.assertEqual(self.project()["trips"][0]["title"], "Our first trip")

    def test_a_title_typed_in_an_older_version_stays(self):
        self.china_trip()
        self.scan()
        p = self.project()
        p["trips"][0].update(title="Our first trip", edited=True)
        pipeline.save_project(self.out, p)
        self.scan()
        self.assertEqual(self.project()["trips"][0]["title"], "Our first trip")

    def test_chosen_photos_stay_even_if_nothing_was_edited(self):
        self.china_trip()
        self.scan()
        chosen = pipeline.choose_photos(self.out)["trips"][0]["selected"]
        self.assertEqual(len(chosen), 4)
        self.scan()
        self.assertEqual(self.project()["trips"][0]["selected"], chosen)

    def test_an_unticked_place_stays_unticked_when_photos_are_added(self):
        self.china_trip()
        t = self.scan()["trips"][0]
        self.edit_trip(hidden_stops=[trips.stop_key(t["stops"][0])])
        for h in (13, 14, 15):
            self.photo(datetime(2025, 5, 11, h), (SHANGHAI[0] + .02, SHANGHAI[1] + .02), "+08:00")
        self.scan()
        self.assertEqual(trips.shown_stops(self.project()["trips"][0]), [1])

    def test_blank_number_boxes_use_the_usual_values(self):
        self.china_trip()
        self.scan(min_km="", min_nights="", photos_per_trip="")
        self.assertEqual(len(pipeline.choose_photos(self.out)["trips"][0]["selected"]), 4)


class SplitAndJoin(Case):
    def setUp(self):
        super().setUp()
        self.china_trip()
        self.scan()

    def test_the_story_survives(self):
        self.edit_trip(notes="My story")
        pipeline.split(self.out, "trip1")
        self.assertEqual([t["notes"] for t in self.project()["trips"]], ["My story", ""])
        pipeline.merge(self.out, "trip1")
        self.assertEqual([t["notes"] for t in self.project()["trips"]], ["My story"])

    def test_joined_trips_stay_joined(self):
        pipeline.split(self.out, "trip1")
        self.photo(datetime(2025, 5, 18, 9), BEIJING, "+08:00")
        self.scan()
        self.assertEqual(len(self.project()["trips"]), 2)
        self.assertTrue(pipeline.merge(self.out, "trip1"))
        self.scan()
        self.assertEqual(len(self.project()["trips"]), 1)


class AddedTrips(Case):
    def setUp(self):
        super().setUp()
        self.china_trip()
        self.scan()
        self.cache = os.path.join(self.out, "cache")

    def add(self, a, b):
        return pipeline.add_trip(self.out, self.cache, a, b)

    def titles(self):
        return [t["title"] for t in self.project()["trips"]]

    def test_replacing_a_trip_keeps_its_work_and_can_be_undone(self):
        self.edit_trip(title="Our first trip", notes="My story")
        added, said = self.add("2025-05-09", "2025-05-20")
        self.assertTrue(added)
        self.assertIn("Our first trip", said)
        t, = self.project()["trips"]
        self.assertEqual((t["title"], t["notes"]), ("Our first trip", "My story"))
        self.scan()
        self.edit_trip(t["id"], notes="My longer story")
        pipeline.remove_added_trip(self.out, t["id"])
        back, = self.project()["trips"]
        self.assertEqual((back["title"], back["notes"], back["nights"]), ("Our first trip", "My story", 7))

    def test_part_of_a_trip_is_refused(self):
        added, said = self.add("2025-05-17", "2025-05-20")
        self.assertFalse(added)
        self.assertIn("overlap", said)
        self.assertEqual(self.titles(), ["Shanghai & Beijing, China"])

    def test_no_photos_or_dates_the_wrong_way_round(self):
        self.assertEqual(self.add("2019-01-01", "2019-01-02"), (False, "There are no photos between those dates."))
        self.assertFalse(self.add("2025-05-03", "2025-05-01")[0])

    def test_each_has_its_own_id(self):
        self.add("2025-05-01", "2025-05-01")
        self.add("2025-05-02", "2025-05-02")
        pipeline.remove_added_trip(self.out, "added1")
        self.add("2025-05-03", "2025-05-03")
        self.assertEqual(sorted(t["id"] for t in self.project()["trips"]), ["added1", "added2", "trip1"])

    def test_repeated_ids_from_older_versions_are_mended(self):
        p = self.project()
        p["manual_trips"] = [{"id": "added2", "from": d, "to": d} for d in ("2025-05-01", "2025-05-02")]
        pipeline.save_project(self.out, p)
        self.scan()
        self.assertEqual(len({t["id"] for t in self.project()["trips"]}), 3)


class WritingStories(Case):
    def test_edits_to_another_trip_dont_undo_a_written_story(self):
        self.china_trip()
        self.scan()
        pipeline.choose_photos(self.out)
        pipeline.split(self.out, "trip1")
        pipeline.write_stories(self.out, ["trip1-1"], True)
        self.edit_trip("trip1-2", notes="Something else")
        self.assertIn("Shanghai", self.project()["trips"][0]["notes"])

    def test_something_typed_meanwhile_isnt_written_over(self):
        self.china_trip()
        self.scan()
        pipeline.choose_photos(self.out)
        self.edit_trip(notes="Old")
        self.patch(geo, "surroundings", lambda lat, lon: self.edit_trip(notes="Typed just now") and {})
        pipeline.write_stories(self.out, ["trip1"], True)
        self.assertEqual(self.project()["trips"][0]["notes"], "Typed just now")


class Faces(Case):
    def setUp(self):
        super().setUp()
        self.patch(faces, "FaceMatcher", FakeMatcher)
        self.china_trip()

    def test_reference_photos_added_later_are_used(self):
        self.scan()
        pipeline.choose_photos(self.out)
        self.scan(people_dir=self.root)
        self.assertFalse(self.project()["trips"][0]["analysed"])
        p = pipeline.choose_photos(self.out)
        self.assertEqual(p["people"], ["Alex", "Sam"])
        self.assertTrue(any(ph.get("people") for ph in p["trips"][0]["photos"]))
        self.scan(people_dir=self.root)
        self.assertTrue(self.project()["trips"][0]["analysed"])

    def test_photos_the_user_chose_arent_chosen_again(self):
        self.scan()
        pipeline.choose_photos(self.out)
        mine = [p["path"] for p in self.project()["trips"][0]["photos"][:2]]
        self.edit_trip(selected=mine)
        self.scan(people_dir=self.root)
        self.assertEqual(pipeline.choose_photos(self.out)["trips"][0]["selected"], mine)

    def test_a_photo_that_couldnt_be_opened_is_tried_again(self):
        self.scan(people_dir=self.root)
        path = self.project()["trips"][0]["photos"][0]["path"]
        os.rename(path, path + ".away")
        p = pipeline.choose_photos(self.out)
        self.assertTrue(p["trips"][0]["photos"][0]["unopened"])
        self.assertTrue(any(pipeline.UNOPENED in n for n in p["notes"]))
        os.rename(path + ".away", path)
        pipeline.recheck_faces(self.out, os.path.join(self.out, "cache"))
        p = self.project()
        self.assertEqual(p["trips"][0]["photos"][0]["people"], ["Alex", "Sam"])
        self.assertFalse(any(pipeline.UNOPENED in n for n in p["notes"]))


class Files(Case):
    def test_a_file_that_cant_be_opened_isnt_taken_for_an_empty_story(self):
        from unittest import mock

        from photostory import util

        path = os.path.join(self.root, "x.json")
        util.save_json(path, {"a": 1})
        busy = [PermissionError()] * 3
        real = open

        def sometimes(*a, **k):
            if busy:
                raise busy.pop()
            return real(*a, **k)

        with mock.patch("builtins.open", sometimes):
            self.assertEqual(util.load_json(path, None), {"a": 1})
        with mock.patch("builtins.open", side_effect=PermissionError), mock.patch("time.sleep"):
            self.assertRaises(PermissionError, util.load_json, path, None)

    def test_only_what_was_sent_is_changed(self):
        self.china_trip()
        self.scan()
        self.edit_trip(notes="Mine")
        self.edit(title="Title")
        with open(os.path.join(self.out, "project.json"), encoding="utf-8") as f:
            p = json.load(f)
        self.assertEqual((p["title"], p["trips"][0]["notes"]), ("Title", "Mine"))
