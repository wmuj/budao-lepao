# -*- coding: utf-8 -*-
"""桌面控制台核心逻辑（lepao/console_core.py）与 GUI 冒烟回归测试。"""
from __future__ import annotations

import math
from pathlib import Path
import random
import tempfile
import unittest

import campus_run
from lepao.console_core import (
    FACE_SLOW_SPEED_MS,
    ConsoleSettings,
    MapProjection,
    MotionEngine,
    RouteDocument,
    keys_to_bearing,
    pace_min_to_speed,
    parse_lat_lon_pair,
    speed_to_pace_str,
    vector_to_bearing_strength,
)
from lepao.geo import haversine, offset_meters


class FakeClock:
    def __init__(self, t: float = 100.0):
        self.t = float(t)

    def monotonic(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += float(dt)


class FakeClient:
    def __init__(self):
        self.positions: list[tuple[float, float]] = []

    def set_wgs84(self, lat: float, lon: float):
        self.positions.append((float(lat), float(lon)))
        return True


class FakeFeeder:
    def __init__(self):
        self.started = False
        self.stopped = False
        self.paused = False
        self.cadences: list[float] = []
        self.steps = 0

    def start(self):
        self.started = True
        self.paused = False

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self):
        self.stopped = True
        self.paused = True

    def set_cadence(self, c: float):
        self.cadences.append(float(c))


class ConsoleHelperTests(unittest.TestCase):
    def test_speed_and_pace_conversions(self):
        self.assertEqual(speed_to_pace_str(1000.0 / 360.0), "6'00\"/km")
        self.assertEqual(speed_to_pace_str(0.0), "--")
        self.assertAlmostEqual(pace_min_to_speed(6.0), 1000.0 / 360.0, places=4)
        self.assertEqual(pace_min_to_speed(1.0), 5.5)

    def test_joystick_vector_to_bearing_and_strength(self):
        self.assertEqual(vector_to_bearing_strength(0.05, 0.05), (None, 0.0))
        b, s = vector_to_bearing_strength(0.0, 1.0)
        self.assertAlmostEqual(b, 0.0, places=3)
        self.assertAlmostEqual(s, 1.0, places=3)
        b2, s2 = vector_to_bearing_strength(1.0, 0.0)
        self.assertAlmostEqual(b2, 90.0, places=3)
        self.assertAlmostEqual(s2, 1.0, places=3)
        b3, s3 = vector_to_bearing_strength(-0.6, 0.6)
        self.assertAlmostEqual(b3, 315.0, places=2)
        self.assertAlmostEqual(s3, math.hypot(0.6, 0.6), places=3)

    def test_keys_to_bearing_combinations(self):
        self.assertIsNone(keys_to_bearing(set()))
        self.assertEqual(keys_to_bearing({"w"}), 0.0)
        self.assertEqual(keys_to_bearing({"Right"}), 90.0)
        self.assertEqual(keys_to_bearing({"s"}), 180.0)
        self.assertEqual(keys_to_bearing({"a"}), 270.0)
        self.assertAlmostEqual(keys_to_bearing({"w", "a"}), 315.0, places=3)
        self.assertAlmostEqual(keys_to_bearing({"Up", "Right"}), 45.0, places=3)
        self.assertIsNone(keys_to_bearing({"w", "s"}))

    def test_parse_lat_lon_pair_and_validation(self):
        lat, lon = parse_lat_lon_pair("31.638994", "118.896724", "wgs84")
        self.assertAlmostEqual(lat, 31.638994, places=6)
        self.assertAlmostEqual(lon, 118.896724, places=6)
        glat, glon = parse_lat_lon_pair("31.638994", "118.896724", "gcj02")
        self.assertNotAlmostEqual(glon, 118.896724, places=4)
        with self.assertRaises(ValueError):
            parse_lat_lon_pair("118.89", "31.63", "gcj02")


class ConsoleSettingsAndRouteTests(unittest.TestCase):
    def test_settings_save_strictly_compatible_with_campus_run_cli(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            extra_path = Path(td) / "console_settings.json"
            s = ConsoleSettings(
                vm_index=1,
                start_lat=31.23,
                start_lon=121.47,
                pace=5.8,
                km=2.5,
                cps=3,
                mumu_coord="gcj02",
                offset_north=4.5,
                offset_east=-2.0,
                face_action="slow",
                tick_interval_s=0.3,
                jitter_ratio=0.15,
            )
            s.save(cfg_path, extra_path)
            # campus_run._validate_config 严格拒绝未知字段，直接调用 parse_args 验证 100% 互通
            args = campus_run.parse_args(["--config", str(cfg_path)])
            self.assertEqual(args.vm_index, 1)
            self.assertAlmostEqual(args.pace, 5.8)
            self.assertAlmostEqual(args.km, 2.5)
            self.assertEqual(args.cps, 3)
            self.assertEqual(args.mumu_coord, "gcj02")
            self.assertEqual(args.face_action, "slow")

            reloaded = ConsoleSettings.load(cfg_path, extra_path)
            self.assertEqual(reloaded.vm_index, 1)
            self.assertAlmostEqual(reloaded.tick_interval_s, 0.3)
            self.assertAlmostEqual(reloaded.jitter_ratio, 0.15)

    def test_route_document_polyline_save_load_and_inspect(self):
        p0 = (31.6390, 118.8967)
        p1 = offset_meters(*p0, 100.0, 0.0)
        p2 = offset_meters(*p0, 100.0, 60.0)
        p3 = offset_meters(*p0, 0.0, 60.0)
        doc = RouteDocument([p0, p1, p2, p3], mode="polyline", loop="closed")
        self.assertGreater(doc.lap_length_m(), 300.0)
        info = doc.inspect(target_km=2.0, speed_ms=2.8)
        self.assertTrue(info["ok"])
        self.assertIn("轨迹有效", info["summary"])

        with tempfile.TemporaryDirectory() as td:
            out = doc.save_track_json(Path(td) / "track.json", coord_system="gcj02")
            loaded = RouteDocument.load_track_json(out)
            self.assertEqual(loaded.mode, "polyline")
            self.assertEqual(loaded.loop, "closed")
            self.assertEqual(len(loaded.points_wgs), 4)
            for orig, back in zip(doc.points_wgs, loaded.points_wgs):
                self.assertLess(haversine(*orig, *back), 0.3)

    def test_route_document_stadium_requires_six_points(self):
        p0 = (31.6390, 118.8967)
        doc = RouteDocument([p0, offset_meters(*p0, 80.0, 0.0)], mode="stadium")
        with self.assertRaises(ValueError):
            doc.build_route()

    def test_route_document_preview_path_caches_and_invalidates(self):
        p0 = (31.6390, 118.8967)
        p1 = offset_meters(*p0, 80.0, 0.0)
        p2 = offset_meters(*p0, 80.0, 50.0)
        doc = RouteDocument([p0, p1, p2], mode="polyline", loop="closed")
        first = doc.preview_path()
        second = doc.preview_path()
        self.assertIs(first, second)
        doc.add_point(*offset_meters(*p0, 0.0, 50.0))
        third = doc.preview_path()
        self.assertIsNot(first, third)
        self.assertGreater(len(third), 4)

    def test_map_projection_roundtrip_gcj02_and_wgs84(self):
        center = (31.638994, 118.896724)
        target = offset_meters(*center, 120.0, -85.0)
        for coord in ("gcj02", "wgs84"):
            sx, sy = MapProjection.wgs_to_canvas(target[0], target[1], center, 17, 640, 480, coord)
            lat2, lon2 = MapProjection.canvas_to_wgs(sx, sy, center, 17, 640, 480, coord)
            self.assertLess(haversine(target[0], target[1], lat2, lon2), 0.25)


class MotionEngineTests(unittest.TestCase):
    def test_joystick_moves_syncs_feeder_and_stops(self):
        clock = FakeClock()
        client = FakeClient()
        feeder = FakeFeeder()
        eng = MotionEngine(
            client=client, start_lat=31.6390, start_lon=118.8967,
            feeder=feeder, clock=clock, rng=random.Random(42),
        )
        eng.random_speed = False
        eng.natural_sway = False
        eng.set_speed(3.0)
        eng.set_joystick(90.0, 1.0)  # 正东

        clock.advance(1.0)
        snap = eng.step()
        self.assertEqual(snap.mode, "joystick")
        self.assertTrue(feeder.started)
        self.assertFalse(feeder.paused)
        self.assertGreater(snap.lon, 118.8967)
        self.assertAlmostEqual(snap.lat, 31.6390, places=5)
        self.assertAlmostEqual(snap.moved_m, 3.0, places=2)
        self.assertEqual(len(client.positions), 1)

        eng.stop_motion()
        self.assertTrue(feeder.paused)
        self.assertEqual(eng.snapshot().mode, "idle")

    def test_joystick_immediately_takes_over_from_route(self):
        clock = FakeClock()
        client = FakeClient()
        feeder = FakeFeeder()
        p0 = (31.6390, 118.8967)
        doc = RouteDocument([p0, offset_meters(*p0, 100.0, 0.0)], mode="polyline", loop="back_and_forth")
        eng = MotionEngine(
            client=client, start_lat=p0[0], start_lon=p0[1],
            feeder=feeder, clock=clock, rng=random.Random(1),
        )
        eng.random_speed = False
        eng.natural_sway = False
        eng.set_speed(3.0)
        eng.start_route(doc.build_route(), target_km=0.5, snap_to_start=True)
        clock.advance(1.0)
        eng.step()
        self.assertEqual(eng.snapshot().mode, "route")
        lat_after_north = eng.lat

        # 拖动摇杆朝南，瞬间接管路线巡航
        eng.set_joystick(180.0, 1.0)
        clock.advance(1.0)
        snap = eng.step()
        self.assertEqual(snap.mode, "joystick")
        self.assertLess(snap.lat, lat_after_north)

    def test_route_auto_stops_on_target_km(self):
        clock = FakeClock()
        feeder = FakeFeeder()
        p0 = (31.6390, 118.8967)
        doc = RouteDocument([p0, offset_meters(*p0, 60.0, 0.0)], mode="polyline", loop="back_and_forth")
        eng = MotionEngine(
            client=FakeClient(), start_lat=p0[0], start_lon=p0[1],
            feeder=feeder, clock=clock, rng=random.Random(2),
        )
        eng.random_speed = False
        eng.set_speed(5.0)
        eng.start_route(doc.build_route(), target_km=0.015, snap_to_start=True)  # 15m
        for _ in range(5):
            clock.advance(1.0)
            eng.step()
        snap = eng.snapshot()
        self.assertEqual(snap.mode, "idle")
        self.assertGreaterEqual(snap.moved_m, 15.0)
        self.assertTrue(feeder.paused)

        # 第二次重新沿路线跑 15m，不应因历史 moved_m >= 15m 而在第 1 帧秒停
        eng.start_route(doc.build_route(), target_km=0.015, snap_to_start=True)
        clock.advance(1.0)
        snap_mid = eng.step()
        self.assertEqual(snap_mid.mode, "route")
        for _ in range(3):
            clock.advance(1.0)
            eng.step()
        self.assertEqual(eng.snapshot().mode, "idle")
        self.assertGreaterEqual(eng.snapshot().moved_m, 30.0)

    def test_face_verify_and_manual_pause_halt_feeder_and_motion(self):
        clock = FakeClock()
        client = FakeClient()
        feeder = FakeFeeder()
        eng = MotionEngine(
            client=client, start_lat=31.6390, start_lon=118.8967,
            face_action="pause", feeder=feeder, clock=clock, rng=random.Random(3),
        )
        eng.random_speed = False
        eng.natural_sway = False
        eng.set_speed(3.0)
        eng.set_joystick(0.0, 1.0)
        clock.advance(1.0)
        eng.step()
        lat_before = eng.lat
        pos_count = len(client.positions)

        # 触发人脸验证（pause 策略）：停摇且冻结坐标，期间即使经过 10 秒也不跳点
        eng.set_hold_reason("face")
        self.assertTrue(feeder.paused)
        clock.advance(1.0)
        snap = eng.step()
        self.assertEqual(snap.mode, "hold")
        self.assertEqual(snap.hold_reason, "face")
        self.assertEqual(snap.lat, lat_before)
        self.assertEqual(len(client.positions), pos_count)

        # 解除人脸验证并推进 1 秒，位移应仅为 3m，绝无跨越暂停时长的跳变
        clock.advance(10.0)
        eng.set_hold_reason(None)
        clock.advance(1.0)
        snap2 = eng.step()
        self.assertEqual(snap2.mode, "joystick")
        self.assertFalse(feeder.paused)
        self.assertAlmostEqual(haversine(lat_before, eng.lon, snap2.lat, snap2.lon), 3.0, delta=0.15)

    def test_face_slow_stops_feeder_but_creeps_and_manual_pause_always_freezes(self):
        clock = FakeClock()
        feeder = FakeFeeder()
        eng = MotionEngine(
            client=FakeClient(), start_lat=31.6390, start_lon=118.8967,
            face_action="slow", feeder=feeder, clock=clock, rng=random.Random(4),
        )
        eng.random_speed = False
        eng.natural_sway = False
        eng.set_joystick(0.0, 1.0)
        eng.set_hold_reason("face")
        lat0 = eng.lat
        clock.advance(1.0)
        snap = eng.step()
        self.assertTrue(feeder.paused)
        self.assertAlmostEqual(snap.speed_ms, FACE_SLOW_SPEED_MS, places=3)
        self.assertAlmostEqual(haversine(lat0, eng.lon, snap.lat, snap.lon), FACE_SLOW_SPEED_MS, delta=0.1)

        # 手动暂停始终完全静止，不受 face_action="slow" 影响
        eng.set_hold_reason("paused")
        lat1 = eng.lat
        clock.advance(1.0)
        snap2 = eng.step()
        self.assertEqual(snap2.speed_ms, 0.0)
        self.assertEqual(snap2.lat, lat1)

    def test_reset_to_start_clears_motion_and_trail(self):
        clock = FakeClock()
        feeder = FakeFeeder()
        eng = MotionEngine(
            client=FakeClient(), start_lat=31.6390, start_lon=118.8967,
            feeder=feeder, clock=clock, rng=random.Random(5),
        )
        eng.set_joystick(45.0, 1.0)
        clock.advance(1.0)
        eng.step()
        eng.reset_to_start()
        snap = eng.snapshot()
        self.assertEqual(snap.mode, "idle")
        self.assertAlmostEqual(snap.lat, 31.6390, places=6)
        self.assertAlmostEqual(snap.lon, 118.8967, places=6)
        self.assertEqual(snap.moved_m, 0.0)
        self.assertEqual(len(eng.trail), 1)


class ConsoleGuiSmokeTests(unittest.TestCase):
    def test_console_gui_initializes_and_handles_basic_interactions(self):
        import tkinter as tk
        import console as console_mod

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest("Tk GUI display unavailable: %s" % exc)

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            app = console_mod.LepaoConsoleApp(root, config_path=cfg_path, offline=True)
            try:
                root.update_idletasks()
                root.update()
                # 验证三标签均已挂载
                self.assertEqual(len(app.notebook.tabs()), 3)
                # 测试快捷方向、速度档位、急停
                app._on_quick_dir("NE")
                self.assertEqual(app.engine.snapshot().mode, "joystick")
                app._set_speed_value(3.70)
                self.assertAlmostEqual(app.engine.target_speed_ms, 3.70, places=2)
                app.emergency_stop()
                self.assertEqual(app.engine.snapshot().mode, "idle")
                # 测试路线加点、体检与撤销
                app.route_doc.add_point(31.6390, 118.8967)
                app.route_doc.add_point(*offset_meters(31.6390, 118.8967, 80.0, 0.0))
                app.route_doc.add_point(*offset_meters(31.6390, 118.8967, 80.0, 60.0))
                app._refresh_route_stats()
                app.run_route_inspect()
                app.undo_route_point()
                self.assertEqual(len(app.route_doc.points_wgs), 2)
                # 测试配置页保存并验证生成合法 config.json
                app.save_config_form()
                self.assertTrue(cfg_path.exists())
                parsed = campus_run.parse_args(["--config", str(cfg_path)])
                self.assertEqual(parsed.vm_index, app.settings.vm_index)

                # 验证按钮禁用了键盘焦点（防止空格急停误触按钮）
                for btn in app._dir_buttons.values():
                    self.assertEqual(str(btn.cget("takefocus")), "0")

                # 验证 NaN / Inf 无法绕过校验污染 config.json
                from unittest import mock
                app.cfg_vars["pace"].set("inf")
                with mock.patch.object(console_mod.messagebox, "showwarning") as warn_mock:
                    app.save_config_form()
                    self.assertTrue(warn_mock.called)
                # 验证原有效配置未被破坏
                parsed2 = campus_run.parse_args(["--config", str(cfg_path)])
                self.assertTrue(math.isfinite(parsed2.pace))

                # 验证三个标签在最小窗口尺寸下不超宽、不撑高
                for idx in range(3):
                    app.notebook.select(idx)
                    root.update_idletasks()
                    tab = root.nametowidget(app.notebook.tabs()[idx])
                    self.assertLessEqual(tab.winfo_reqwidth(), 960)
                    self.assertLessEqual(tab.winfo_reqheight(), 640)
            finally:
                app.on_close()


if __name__ == "__main__":
    unittest.main()
