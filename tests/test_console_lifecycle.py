"""断线、线程退出、连续输入与旧读屏的行为回归；不连接模拟器。"""
import queue
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import console
from campus_state import RunState
from lepao.console_core import MotionEngine, RouteDocument
from lepao.geo import offset_meters
from lepao.sensors import StepFeeder
from screen_state import ScreenReader, read_screen_state


def state(name="图书馆", distance=100.0, punched=0):
    return RunState(400.0, 150, punched, "", name, distance, None, "")


class MotionFailureTests(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=100.0)
        self.clock.monotonic = lambda: self.clock.now
        self.client = Mock()
        self.client.set_wgs84.return_value = True
        self.feeder = Mock(paused=True, steps=0)
        self.engine = MotionEngine(client=self.client, feeder=self.feeder, clock=self.clock)
        self.engine.random_speed = False
        self.engine.natural_sway = False
        self.engine.set_speed(3.0)

    def test_continuous_drag_does_not_erase_motion_time(self):
        self.engine.set_joystick(0)
        for _ in range(40):
            self.clock.now += 0.025
            self.engine.set_joystick(0)
            self.clock.now += 0.025
            self.engine.step()
        self.assertAlmostEqual(self.engine.moved_m, 6.0)

    def test_failed_location_stops_without_counting_unsent_distance(self):
        for mode in ("joystick", "route", "face_slow"):
            with self.subTest(mode=mode):
                self.client.set_wgs84.side_effect = None
                if mode == "route":
                    p0 = (self.engine.lat, self.engine.lon)
                    route = RouteDocument([p0, offset_meters(*p0, 100, 0)]).build_route()
                    self.engine.start_route(route, snap_to_start=True)
                else:
                    self.engine.set_joystick(0)
                if mode == "face_slow":
                    self.engine.face_action = "slow"
                    self.engine.set_hold_reason("face")
                before = self.engine.snapshot()
                self.client.set_wgs84.side_effect = RuntimeError("ADB disconnected")
                self.clock.now += 1
                with self.assertRaises(RuntimeError):
                    self.engine.step()
                after = self.engine.snapshot()
                self.assertEqual((after.lat, after.lon, after.moved_m),
                                 (before.lat, before.lon, before.moved_m))
                self.assertEqual(after.route_progress_m, before.route_progress_m)
                self.assertEqual(self.engine.mode, "idle")
                self.feeder.pause.assert_called()
                self.engine.set_hold_reason(None)

    def test_failed_reset_keeps_last_confirmed_position(self):
        before = self.engine.snapshot()
        self.client.set_wgs84.return_value = False
        with self.assertRaises(RuntimeError):
            self.engine.set_position(31.2, 120.3)
        after = self.engine.snapshot()
        self.assertEqual((after.lat, after.lon), (before.lat, before.lon))

    def test_connect_does_not_resume_offline_motion(self):
        self.engine.set_joystick(90)
        self.engine.attach_client(self.client)
        self.clock.now += 1
        self.engine.step()
        self.assertEqual(self.engine.mode, "idle")
        self.client.set_wgs84.assert_not_called()
        self.feeder.stop.assert_called_once()

    def test_cancelled_navigation_cannot_override_manual_control(self):
        cancelled = threading.Event()
        cancelled.set()
        self.engine.set_joystick(270)
        self.engine.set_joystick(90, cancel_event=cancelled)
        self.engine.stop_motion(quiet=True, cancel_event=cancelled)
        self.assertEqual(self.engine.mode, "joystick")
        self.assertEqual(self.engine.bearing, 270)


class WatcherLifecycleTests(unittest.TestCase):
    def make_app(self):
        app = console.LepaoConsoleApp.__new__(console.LepaoConsoleApp)
        app.engine = MotionEngine()
        app.reader = SimpleNamespace(face_verify=False, run_paused=False, last_img=None, reset_session=Mock())
        app.client = Mock()
        app.client.adb_shell.return_value = "topResumedActivity=ActivityRecord{com.lptiyu.tanke/.activities.main.MainActivity}"
        app._conn_lock = threading.Lock()
        app._ocr_lock = threading.Lock()
        app._ui_queue = queue.Queue()
        app._ocr_stop = threading.Event()
        app._ocr_thread = None
        app._connection_generation = 1
        app._auto_cp_cancel = None
        app._ocr_state = state()
        app._ocr_stamp = time.monotonic()
        app._ocr_received_at = app._ocr_stamp
        app._ocr_last_cp_name = "图书馆"
        app._ocr_prev_cp_dist = 100
        app._ocr_cp_trend = "靠近"
        app._ocr_clock_str = "在线刷新"
        return app

    def test_unreadable_screen_invalidates_previous_target(self):
        app = self.make_app()
        stop = threading.Event()
        hold = app.engine.set_hold_reason

        def observed(reason):
            hold(reason)
            stop.set()

        with patch.object(app.engine, "set_hold_reason", side_effect=observed):
            with patch.object(console, "read_screen_state", return_value=None):
                app._ocr_loop(stop)
        self.assertIsNone(app._ocr_state)
        self.assertIsNone(app._current_ocr_state())
        self.assertEqual(app.engine.snapshot().hold_reason, "screen")
        app.reader.reset_session.assert_called_once()

    def test_failed_screenshot_stops_and_removes_stale_dashboard(self):
        app = self.make_app()
        app.engine.set_joystick(90)
        with patch.object(console, "read_screen_state", side_effect=RuntimeError("offline")):
            app._ocr_loop(threading.Event())
        self.assertEqual(app.engine.mode, "idle")
        self.assertEqual(app.engine.snapshot().hold_reason, "connection")
        self.assertIsNone(app._ocr_state)
        self.assertIn("ocr_error", [item[0] for item in list(app._ui_queue.queue)])

    def test_old_watcher_cannot_publish_after_reconnect(self):
        app = self.make_app()
        old_reader = app.reader
        old_started, old_release, new_seen = threading.Event(), threading.Event(), threading.Event()
        calls = []
        original_hold = app.engine.set_hold_reason

        def read(reader):
            calls.append(reader)
            if reader is old_reader:
                old_started.set()
                old_release.wait(2)
                return state()
            reader.face_verify = True
            return None

        def observe(reason):
            original_hold(reason)
            if reason == "face":
                new_seen.set()

        with patch.object(console, "read_screen_state", side_effect=read):
            with patch.object(app.engine, "set_hold_reason", side_effect=observe):
                app._start_ocr_watcher()
                old_thread = app._ocr_thread
                try:
                    self.assertTrue(old_started.wait(1))
                    app._stop_ocr_watcher()
                    app._invalidate_ocr("重连")
                    app.reader = SimpleNamespace(face_verify=False, run_paused=False, last_img=None)
                    app._start_ocr_watcher()
                    new_thread = app._ocr_thread
                    self.assertTrue(new_seen.wait(1))
                    old_release.set()
                    old_thread.join(1)
                    self.assertFalse(old_thread.is_alive())
                    self.assertIsNone(app._ocr_state)
                    self.assertEqual(app.engine.snapshot().hold_reason, "face")
                    self.assertEqual(sum(r is old_reader for r in calls), 1)
                finally:
                    old_release.set()
                    app._stop_ocr_watcher()
                    old_thread.join(2)
                    if "new_thread" in locals():
                        new_thread.join(2)

    def test_expired_target_is_not_available_for_navigation(self):
        app = self.make_app()
        app._ocr_stamp -= console.OCR_MAX_AGE_S + 1
        app._ocr_received_at -= console.OCR_MAX_AGE_S + 1
        self.assertIsNone(app._current_ocr_state())

    def test_slow_but_recently_completed_read_is_usable(self):
        app = self.make_app()
        app._ocr_stamp -= 3.5
        app._ocr_received_at = time.monotonic()
        self.assertIsNotNone(app._current_ocr_state())

    def test_missing_probe_reading_does_not_start_next_leg(self):
        for reading in (None, state(distance=None)):
            with self.subTest(reading=reading):
                app = self.make_app()
                app._drive_meters_for_auto = Mock(return_value=20)
                app._wait_fresh_ocr = Mock(return_value=reading)
                app._auto_cp_worker(threading.Event())
                self.assertEqual(app._drive_meters_for_auto.call_count, 1)
                self.assertEqual(app.engine.mode, "idle")
                logs = "\n".join(str(item) for item in list(app._ui_queue.queue))
                self.assertIn("未取得新的打卡点", logs)
                self.assertNotIn("已完成", logs)

    def test_new_target_during_probe_ends_old_navigation(self):
        app = self.make_app()
        app._drive_meters_for_auto = Mock(return_value=20)
        app._wait_fresh_ocr = Mock(return_value=state(name="体育馆", punched=1))
        app._auto_cp_worker(threading.Event())
        self.assertEqual(app._drive_meters_for_auto.call_count, 1)
        self.assertEqual(app.engine.mode, "idle")

    def test_screenshot_failure_does_not_leave_old_face_flags(self):
        reader = ScreenReader(adb_path="unused-adb")
        reader.face_verify = True
        reader.run_paused = True
        reader.last_img = object()
        with patch.object(reader, "shot", side_effect=RuntimeError("offline")):
            with self.assertRaises(RuntimeError):
                read_screen_state(reader)
        self.assertFalse(reader.face_verify)
        self.assertFalse(reader.run_paused)
        self.assertIsNone(reader.last_img)

    def test_single_frame_miss_in_map_run_does_not_pause_feeder_or_twitch_pace(self):
        app = self.make_app()
        app.client.adb_shell.return_value = "topResumedActivity=ActivityRecord{com.lptiyu.tanke/.activities.run.MapRunActivity}"
        app._ocr_display_state = app._ocr_state
        stop = threading.Event()
        calls = 0

        def fake_read(_reader):
            nonlocal calls
            calls += 1
            if calls == 1:
                return None  # 偶发单帧漏识
            if calls == 2:
                return state(distance=95.0)
            stop.set()
            return state(distance=95.0)

        with patch.object(console, "read_screen_state", side_effect=fake_read):
            app._ocr_loop(stop)
        self.assertIsNone(app.engine.snapshot().hold_reason)
        self.assertIsNotNone(app._ocr_display_state)
        self.assertAlmostEqual(app._ocr_display_state.cp_dist_m, 95.0)

    def test_online_dashboard_never_falls_back_to_target_speed_presets(self):
        import tempfile
        import tkinter as tk
        from pathlib import Path

        try:
            root = tk.Tk()
            root.withdraw()
        except tk.TclError as exc:
            self.skipTest("Tk GUI display unavailable: %s" % exc)

        with tempfile.TemporaryDirectory() as td:
            app = console.LepaoConsoleApp(root, config_path=Path(td) / "config.json", offline=True)
            try:
                app.offline = False
                app._connected = True
                app._set_speed_value(2.22)  # 7'30"
                app.engine.set_joystick(0.0, 1.0)
                app.engine.step()
                # 在线模式尚未读到或已清空 OCR 时，顶部配速必须显示 "--"，绝不能抽搐成下方 7'30"
                app._invalidate_ocr("等待读屏", clear_display=True)
                app._ui_tick()
                self.assertEqual(app.var_dash_pace.get(), "--")
                # 拿到一次有效 App 均速后，即使 _ocr_state 短暂缺失，顶部配速仍稳定保留原值
                real_st = RunState(2240.0, 848, 2, "", "", None, None, "")
                with app._ocr_lock:
                    app._ocr_state = real_st
                    app._ocr_display_state = real_st
                    app._ocr_stamp = time.monotonic()
                    app._ocr_received_at = time.monotonic()
                app._ui_tick()
                self.assertEqual(app.var_dash_pace.get(), "6'18\"")
                with app._ocr_lock:
                    app._ocr_state = None
                app._ui_tick()
                self.assertEqual(app.var_dash_pace.get(), "6'18\"")
            finally:
                app.on_close()


class StepFeederLifecycleTests(unittest.TestCase):
    def test_thread_can_stop_join_and_restart_as_new_instance(self):
        initial = StepFeeder._instances
        for _ in range(2):
            gateway = Mock()
            feeder = StepFeeder(gateway, start_delay=30, logger=lambda _: None)
            feeder.start()
            feeder.stop()
            feeder.join(timeout=1)
            self.assertFalse(feeder.is_alive())
            self.assertTrue(feeder.paused)
            gateway.shake.assert_not_called()
        self.assertEqual(StepFeeder._instances, initial)


if __name__ == "__main__":
    unittest.main()
