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
    DEFAULT_SPEED_PRESETS,
    FACE_SLOW_SPEED_MS,
    ConsoleSettings,
    MapProjection,
    MotionEngine,
    RouteDocument,
    TileCache,
    format_pace_min_str,
    keys_to_bearing,
    pace_min_to_speed,
    parse_lat_lon_pair,
    parse_pace_input,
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
        self.assertEqual(format_pace_min_str(7.5), "7'30\"")
        self.assertAlmostEqual(parse_pace_input("6'30\""), 6.5, places=4)
        self.assertAlmostEqual(parse_pace_input("5:15"), 5.25, places=4)
        self.assertAlmostEqual(parse_pace_input("6.0"), 6.0, places=4)
        with self.assertRaises(ValueError):
            parse_pace_input("1'00\"")
        with self.assertRaises(ValueError):
            parse_pace_input("5:75")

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
                speed_ramp_rate=0.12,
                route_sway_m=2.0,
                speed_presets=[("热身", 7.25), ("巡航", 6.1), ("提速", 4.8), ("冲刺", 4.0)],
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
            self.assertAlmostEqual(reloaded.speed_ramp_rate, 0.12)
            self.assertAlmostEqual(reloaded.route_sway_m, 2.0)
            self.assertEqual(reloaded.speed_presets[0][0], "热身")
            self.assertAlmostEqual(reloaded.speed_presets[0][1], 7.25, places=3)

    def test_tile_cache_composites_satellite_and_label_layers(self):
        from PIL import Image
        from unittest import mock

        base = Image.new("RGBA", (256, 256), (20, 40, 20, 255))
        overlay = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
        overlay.putpixel((10, 10), (255, 255, 255, 255))

        tc = TileCache()
        with mock.patch.object(tc, "_download_image", side_effect=[base, overlay]):
            tc._fetch(("amap_sat", 17, 1, 2), None)
        tile = tc._cache.get(("amap_sat", 17, 1, 2))
        self.assertIsNotNone(tile)
        self.assertEqual(tile.mode, "RGB")
        self.assertEqual(tile.getpixel((10, 10)), (255, 255, 255))
        self.assertEqual(tile.getpixel((0, 0)), (20, 40, 20))

        # 叠层注记下载失败时仍保留卫星影像底图
        with mock.patch.object(tc, "_download_image", side_effect=[base, RuntimeError("label timeout")]):
            tc._fetch(("amap_sat", 17, 3, 4), None)
        fallback = tc._cache.get(("amap_sat", 17, 3, 4))
        self.assertIsNotNone(fallback)
        self.assertEqual(fallback.getpixel((0, 0)), (20, 40, 20))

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

    def test_speed_change_while_running_ramps_gradually(self):
        clock = FakeClock()
        eng = MotionEngine(
            client=FakeClient(), start_lat=31.6390, start_lon=118.8967,
            feeder=FakeFeeder(), clock=clock, rng=random.Random(9),
            speed_ramp_rate=0.20,
        )
        eng.random_speed = False
        eng.natural_sway = False
        eng.set_speed(2.22)  # 7'30"
        eng.set_joystick(0.0, 1.0)
        clock.advance(1.0)
        snap0 = eng.step()
        self.assertAlmostEqual(snap0.speed_ms, 2.22, places=3)

        # 运行中从慢跑 7'30" 切到快跑 4'30" (3.70 m/s)：1 秒后应缓慢加速到 2.42 m/s 而非瞬时跳变
        eng.set_speed(3.70)
        clock.advance(1.0)
        snap1 = eng.step()
        self.assertAlmostEqual(snap1.speed_ms, 2.42, places=3)
        self.assertAlmostEqual(snap1.ramped_speed_ms, 2.42, places=3)
        self.assertAlmostEqual(snap1.target_speed_ms, 3.70, places=3)

        # 持续推进最终平滑收敛到目标速度 3.70 m/s
        for _ in range(10):
            clock.advance(1.0)
            snap2 = eng.step()
        self.assertAlmostEqual(snap2.speed_ms, 3.70, places=3)

        # 切回慢跑同样缓慢减速，不发生阶跃
        eng.set_speed(2.22)
        clock.advance(1.0)
        snap3 = eng.step()
        self.assertAlmostEqual(snap3.speed_ms, 3.50, places=3)

    def test_route_lateral_sway_bounds_smoothness_and_multi_lap_variation(self):
        clock = FakeClock()
        client = FakeClient()
        feeder = FakeFeeder()
        p0 = (31.6390, 118.8967)
        p1 = offset_meters(*p0, 120.0, 0.0)
        p2 = offset_meters(*p0, 120.0, 80.0)
        p3 = offset_meters(*p0, 0.0, 80.0)
        route = RouteDocument([p0, p1, p2, p3], mode="polyline", loop="closed").build_route()
        eng = MotionEngine(
            client=client, start_lat=p0[0], start_lon=p0[1],
            feeder=feeder, clock=clock, rng=random.Random(2026),
            route_sway_m=2.0,
        )
        eng.random_speed = False
        eng.natural_sway = True
        eng.set_speed(2.8)
        eng.start_route(route, target_km=3.2, snap_to_start=True)  # 约 8 圈

        max_dev = 0.0
        max_step_m = 0.0
        prev_pos = (eng.lat, eng.lon)
        lap_samples: list[tuple[float, float]] = []
        last_lap = -1
        for _ in range(4600):
            clock.advance(0.25)
            snap = eng.step()
            if snap.mode == "idle":
                break
            base_lat, base_lon = route.position_at(snap.route_progress_m)
            dev = haversine(base_lat, base_lon, snap.lat, snap.lon)
            max_dev = max(max_dev, dev)
            max_step_m = max(max_step_m, haversine(prev_pos[0], prev_pos[1], snap.lat, snap.lon))
            prev_pos = (snap.lat, snap.lon)
            lap_idx = int(snap.moved_m // route.length)
            if lap_idx != last_lap and abs(snap.route_progress_m - 60.0) < 1.5:
                lap_samples.append((snap.lat, snap.lon))
                last_lap = lap_idx

        self.assertGreater(max_dev, 0.8)
        self.assertLessEqual(max_dev, 2.05)
        self.assertLess(max_step_m, 1.2)
        self.assertGreaterEqual(len(lap_samples), 6)
        # 多圈经过同一路线点时轨迹应自然错开，不应完全重合
        spread = max(haversine(*a, *b) for i, a in enumerate(lap_samples) for b in lap_samples[i + 1:])
        self.assertGreater(spread, 0.8)

        # 关闭 natural_sway 时严格贴线，无横向偏移
        eng2 = MotionEngine(
            client=FakeClient(), start_lat=p0[0], start_lon=p0[1],
            feeder=FakeFeeder(), clock=FakeClock(), rng=random.Random(2026),
            route_sway_m=2.0,
        )
        eng2.random_speed = False
        eng2.natural_sway = False
        eng2.set_speed(2.8)
        eng2.start_route(route, target_km=0.2, snap_to_start=True)
        for _ in range(50):
            eng2._clock.advance(0.25)
            s = eng2.step()
            blat, blon = route.position_at(s.route_progress_m)
            self.assertLess(haversine(blat, blon, s.lat, s.lon), 0.01)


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
                for btn in app._preset_buttons:
                    self.assertEqual(str(btn.cget("takefocus")), "0")
                self.assertEqual(str(app.btn_refresh_vms.cget("takefocus")), "0")
                self.assertEqual(str(app.btn_spawn_window.cget("takefocus")), "0")

                # 验证顶栏多虚拟机切换下拉框同步配置、标题与双开启动
                app._apply_vm_list([
                    {"index": 0, "name": "MuMu安卓设备", "running": True},
                    {"index": 1, "name": "MuMu安卓设备-1", "running": False},
                ])
                self.assertEqual(len(app.cmb_vm["values"]), 2)
                app.switch_vm(1)
                self.assertEqual(app.settings.vm_index, 1)
                self.assertEqual(app.cfg_vars["vm_index"].get(), "1")
                self.assertIn("#1", app.var_vm_pick.get())
                self.assertIn("[#1", root.title())
                parsed_vm = campus_run.parse_args(["--config", str(cfg_path)])
                self.assertEqual(parsed_vm.vm_index, 1)

                from unittest import mock as _mock
                with _mock.patch.object(console_mod.subprocess, "Popen") as popen_mock:
                    sibling_cfg = app.open_sibling_console()
                self.assertIsNotNone(sibling_cfg)
                self.assertTrue(sibling_cfg.exists())
                self.assertEqual(sibling_cfg.name, "config_vm0.json")
                popen_mock.assert_called_once()
                spawned_cmd = popen_mock.call_args.args[0]
                self.assertIn("--vm-index", spawned_cmd)
                self.assertIn("0", spawned_cmd)

                # 验证右下角摇杆命中与卫星图空白处拖拽互不干扰
                cx, cy = app._joy_center
                app._on_joy_press(type("E", (), {"x": cx + 25, "y": cy})())
                self.assertTrue(app._joy_dragging)
                self.assertEqual(app.engine.snapshot().mode, "joystick")
                app._on_joy_release(None)
                app._on_joy_press(type("E", (), {"x": 20, "y": 20})())
                self.assertFalse(app._joy_dragging)
                self.assertIsNotNone(app._joy_pan_anchor)
                self.assertFalse(app.var_joy_follow.get())
                app._on_joy_release(None)
                app.center_joy_on_current()
                self.assertTrue(app.var_joy_follow.get())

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
