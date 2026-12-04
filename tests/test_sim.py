import contextlib
import io
import unittest

import campus_run as cr
import campus_run_sim as sim
from lepao.geo import haversine


class SimulationTests(unittest.TestCase):
    def test_existing_directional_cases_remain_compatible(self):
        previous_time = cr.time
        for case in sim.CASES:
            with self.subTest(case=case[0]), contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(sim.run_case(*case))
            self.assertIs(cr.time, previous_time)

    def test_all_new_track_checkpoint_and_cross_campus_cases(self):
        for title, cps, idle, options in sim.extra_cases():
            with self.subTest(case=title):
                app, client, runner = sim.simulate_case(cps, idle, **options)
                self.assertGreaterEqual(app.punched, len(cps))
                self.assertGreaterEqual(app.path, runner.target_km * 1000 - 5)
                self.assertLess(app.path, runner.target_km * 1000 + 100)
                self.assertTrue(180 <= app.elapsed() / (app.path / 1000) <= 480)
                self.assertGreaterEqual(runner.finish_confirmation.count, 2)
                self.assertGreater(client.sets, 100)
                # 相邻定位无飞线；操场点必须始终位于跑道环带内。
                self.assertLess(max(haversine(*a, *b) for a, b in zip(
                    client.positions, client.positions[1:])), 10)
                if runner.band:
                    for point in client.positions:
                        runner.band.require_point(point)

    def test_full_simulation_cli_main(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(sim.main(), 0)
        self.assertEqual(output.getvalue().count("通过"), 11)


if __name__ == "__main__":
    unittest.main()
