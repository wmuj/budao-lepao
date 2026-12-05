import itertools
import json
import math
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import Mock, patch

from campus_run import CampusRunner
from campus_run_sim import stadium_points
from lepao.geo import haversine, offset_meters
from lepao.routes import (
    PreparedRoute, StadiumBand, build_polyline_route, convert_points_to_wgs84,
    load_track_config, make_plan, nearest_band_phase, normalize_stadium_anchors,
)


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.start = (30.0, 110.0)
        self.points = stadium_points(self.start)

    def test_all_720_permutations_have_same_geometry(self):
        expected = normalize_stadium_anchors(self.points)
        for order in itertools.permutations(self.points):
            self.assertEqual(normalize_stadium_anchors(order), expected)

    def test_rotated_stadiums_preserve_shape_and_heading(self):
        for angle in (0, 15, 37, 45, 89, 90, 135, 179, 180, 225, 270, 315):
            with self.subTest(angle=angle):
                points = stadium_points(self.start, angle)
                random.Random(1).shuffle(points)
                band = StadiumBand(points)
                self.assertAlmostEqual(band.straight, 100, delta=0.01)
                self.assertAlmostEqual(band.radius, 30, delta=0.01)
                self.assertAlmostEqual(band.perimeter, 200 + 60 * math.pi, delta=0.05)
                axis_error = (band.axis_bearing_deg - angle + 90) % 180 - 90
                self.assertAlmostEqual(axis_error, 0, delta=0.01)
                for i in range(36):
                    band.require_point(band.point(band.perimeter * i / 36, -1))

    def test_swapped_coordinates_rejected_for_stadium_and_road(self):
        swapped = [(lon, lat) for lat, lon in self.points]
        for convert in (normalize_stadium_anchors, convert_points_to_wgs84):
            with self.subTest(convert=convert.__name__):
                with self.assertRaisesRegex(ValueError, "填反"):
                    convert(swapped)

    def test_nonfinite_and_out_of_range_coordinates_rejected(self):
        for bad in ((float("nan"), 110), (30, float("inf")), (-91, 30), (30, 181)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                convert_points_to_wgs84([bad, self.start])

    def test_polyline_closed_visits_vertices_and_wraps(self):
        points = [self.start, offset_meters(*self.start, 100, 0),
                  offset_meters(*self.start, 100, 100)]
        route = build_polyline_route(points, "closed", corner_radius_m=0)
        lengths = [haversine(*a, *b) for a, b in zip(points, points[1:] + points[:1])]
        self.assertAlmostEqual(route.length, sum(lengths))
        self.assertEqual(route.position_at(0), points[0])
        self.assertLess(haversine(*route.position_at(lengths[0]), *points[1]), 0.01)
        self.assertLess(haversine(*route.position_at(sum(lengths[:2])), *points[2]), 0.01)
        self.assertEqual(route.position_at(route.length), points[0])

    def test_road_back_and_forth_retraces_without_diagonal(self):
        points = [self.start, offset_meters(*self.start, 100, 0),
                  offset_meters(*self.start, 100, 120)]
        route = build_polyline_route(points, "back_and_forth")
        outbound = sum(haversine(*a, *b) for a, b in zip(points, points[1:]))
        self.assertAlmostEqual(route.length, 2 * outbound)
        self.assertLess(haversine(*route.position_at(outbound), *points[-1]), 0.01)
        for d in (10, 50, 100, 180, outbound - 1):
            self.assertLess(haversine(*route.position_at(d), *route.position_at(route.length - d)), 0.01)

    def test_fixed_stadium_start_is_deterministic_and_near_reference(self):
        band = StadiumBand(self.points)
        reference = self.points[4]
        phase = nearest_band_phase(band, reference)
        plans = [make_plan(band, 2, rng=random.Random(seed), fixed_phase_m=phase) for seed in (1, 2)]
        self.assertEqual(plans[0]["start"], plans[1]["start"])
        self.assertLess(haversine(*plans[0]["start"], *reference), 2.0)
        route = PreparedRoute(band, plans[0])
        self.assertEqual(route.position_at(0), tuple(plans[0]["start"]))
        for point in route.path:
            band.require_point(point)

    def test_fixed_road_start_and_explicit_random_override(self):
        road = [self.start, offset_meters(*self.start, 100, 0)]
        config = {"mode": "polyline", "loop": "back_and_forth",
                  "points_wgs": road, "fixed_start": True}
        client = Mock()
        client.gps_status.return_value = {"location": self.start}
        with patch("campus_run.StepFeeder"), patch("campus_run.random.SystemRandom") as rng:
            rng.return_value.uniform.return_value = 50
            fixed = CampusRunner(client, 6, 2.05, 0, source="xml", watcher=False,
                                 log=Mock(), track_config=config)
            self.assertEqual(fixed.default_start, self.start)
            self.assertEqual(fixed.track_dist, 0)
            rng.return_value.uniform.assert_not_called()
            randomized = CampusRunner(client, 6, 2.05, 0, source="xml", watcher=False,
                                      log=Mock(), track_config=config, fixed_start=False)
            self.assertEqual(randomized.track_dist, 50)
            self.assertGreater(haversine(*randomized.default_start, *self.start), 49)

    def test_track_file_modes_defaults_and_explicit_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "track.json")
            road = [self.start, offset_meters(*self.start, 100, 0)]
            path.write_text(json.dumps({"points": road, "coord_system": "wgs84", "fixed_start": True}), encoding="utf-8")
            config = load_track_config(path)
            self.assertEqual(config["mode"], "polyline")
            self.assertEqual(config["loop"], "back_and_forth")
            self.assertTrue(config["fixed_start"])
            self.assertEqual(config["raw_first_wgs"], self.start)
            override = load_track_config(path, fixed_start=False, loop="closed")
            self.assertFalse(override["fixed_start"])
            self.assertEqual(override["loop"], "closed")
            path.write_text(json.dumps({"points": list(reversed(self.points)), "coord_system": "wgs84"}), encoding="utf-8")
            stadium = load_track_config(path)
            self.assertEqual(stadium["points_wgs"], normalize_stadium_anchors(self.points))
            self.assertEqual(stadium["raw_first_wgs"], self.points[-1])

    def test_track_file_accepts_cli_style_alias_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "track.json")
            road = [self.start, offset_meters(*self.start, 100, 0), offset_meters(*self.start, 100, 80)]
            path.write_text(json.dumps({
                "points": road,
                "track_coord": "wgs84",
                "track_mode": "polyline",
                "track_loop": "back_and_forth",
                "offset_north": 3.5,
                "offset_east": -2.0,
            }), encoding="utf-8")
            cfg = load_track_config(path)
            self.assertEqual(cfg["mode"], "polyline")
            self.assertEqual(cfg["loop"], "back_and_forth")
            self.assertEqual(cfg["coord_system"], "wgs84")
            self.assertAlmostEqual(cfg["offset_north_m"], 3.5)
            self.assertAlmostEqual(cfg["offset_east_m"], -2.0)


if __name__ == "__main__":
    unittest.main()
