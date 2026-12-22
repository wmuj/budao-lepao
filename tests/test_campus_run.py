import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

import campus_run as cr
from campus_state import RunState
from campus_run_sim import VirtualClock
from screen_state import parse_wm_size, scale_point


def valid_state(distance=2050, punched=3):
    return RunState(distance, 738, punched)


class CompletionTests(unittest.TestCase):
    def test_two_distinct_qualified_reads_required(self):
        gate = cr.FinishConfirmation(3, 2.05)
        first = valid_state()
        self.assertFalse(gate.observe(first))
        for _ in range(5):
            self.assertFalse(gate.observe(first))
        self.assertTrue(gate.observe(valid_state()))

    def test_missing_or_unqualified_read_breaks_streak(self):
        for middle in (None, valid_state(distance=2040), valid_state(punched=2)):
            with self.subTest(middle=middle):
                gate = cr.FinishConfirmation(3, 2.05)
                self.assertFalse(gate.observe(valid_state()))
                self.assertFalse(gate.observe(middle))
                self.assertFalse(gate.observe(valid_state()))
                self.assertTrue(gate.observe(valid_state()))

    def test_background_misses_break_streak_even_when_not_polled(self):
        gate = cr.FinishConfirmation(3, 2.05)
        self.assertFalse(gate.observe(valid_state(), generation=0))
        self.assertFalse(gate.observe(valid_state(), generation=1))
        self.assertTrue(gate.observe(valid_state(), generation=1))

    def runner(self, auto_finish=True):
        client = Mock()
        client.gps_status.return_value = {"location": (30.0, 110.0)}
        runner = cr.CampusRunner(client, 6, 2.05, 3, source="xml", watcher=False,
                                 auto_finish=auto_finish, log=Mock())
        runner.feeder = Mock()
        runner.cruise = Mock()
        runner.move_for = Mock()
        runner.auto_finish_record = Mock()
        return runner

    def test_main_loop_only_saves_after_consecutive_valid_states(self):
        runner = self.runner()
        states = [valid_state(), None, valid_state(), valid_state(distance=2040),
                  valid_state(), valid_state(), valid_state()]
        with patch.object(cr, "read_run_xml", side_effect=states) as read:
            runner.run()
        self.assertEqual(read.call_count, 7)
        runner.auto_finish_record.assert_called_once()
        self.assertEqual(runner.cruise.call_count, 3)

    def test_local_punch_inference_cannot_trigger_save(self):
        runner = self.runner()
        runner.punched = 3
        with patch.object(cr, "read_run_xml", side_effect=[
                valid_state(punched=2), valid_state(distance=10000, punched=2)]):
            with self.assertRaisesRegex(RuntimeError, "尚未连续两次"):
                runner.run()
        runner.auto_finish_record.assert_not_called()
        runner.feeder.stop.assert_called()

    def test_every_read_participates_even_between_main_loop_polls(self):
        runner = self.runner()
        with patch.object(cr, "read_run_xml", side_effect=[
                valid_state(), valid_state(distance=2040), valid_state()]):
            runner._read()
            runner._read()
            last = runner._read()
        self.assertFalse(runner.finish_confirmation.confirmed_for(last))

    def test_empty_target_does_not_count_as_punch(self):
        runner = self.runner()
        self.assertEqual(runner._punch_signal(RunState(), "图书馆", None), (False, None))
        self.assertTrue(runner._punch_signal(RunState(pending_m=0), "图书馆", None)[0])

    def test_startup_failure_stops_background_reader(self):
        runner = self.runner()
        runner.watcher = Mock()
        with patch.object(runner, "state", side_effect=RuntimeError("无法读取")):
            with self.assertRaisesRegex(RuntimeError, "无法读取"):
                runner.run()
        runner.watcher.stop.assert_called()


class WatcherTests(unittest.TestCase):
    def test_missing_read_invalidates_latest_and_thread_can_join(self):
        seen = []
        watcher = cr.StateWatcher(lambda: None, interval=0)
        values = iter([valid_state(), None, valid_state()])

        def read():
            seen.append(watcher.latest)
            value = next(values)
            if len(seen) == 3:
                watcher.stop()
            return value

        watcher.read_fn = read
        watcher.fatal = "old failure"
        watcher.start()
        watcher.join(timeout=2)
        self.assertFalse(watcher.is_alive())
        self.assertIsNone(seen[0])
        self.assertIsNotNone(seen[1])
        self.assertIsNone(seen[2])
        self.assertEqual(watcher.failed_reads, 1)
        self.assertIsNone(watcher.fatal)

    def test_wait_fresh_does_not_return_stale_on_timeout(self):
        watcher = cr.StateWatcher(Mock())
        watcher.latest = valid_state()
        watcher.stamp = 999
        with patch.object(cr, "time", VirtualClock()):
            self.assertIsNone(watcher.wait_fresh(1001, timeout=1))


class ClickTests(unittest.TestCase):
    def setUp(self):
        self.runner = cr.CampusRunner.__new__(cr.CampusRunner)
        self.runner.c = Mock()
        self.runner.log = Mock()
        self.runner.reader = Mock()
        self.runner.reader.screen_size = None
        self.runner.c.adb_shell.return_value = "Physical size: 1080x1920\nOverride size: 720x1280"

    def test_default_taps_and_long_press_scale_at_all_resolutions(self):
        for size in ((720, 1280), (1080, 1920), (1080, 2340)):
            with self.subTest(size=size):
                img = Image.new("RGB", size)
                self.runner._tap(540, 1209, img)
                xy = scale_point(size, 540, 1209)
                self.runner.c.adb_shell.assert_called_with("input", "tap", *map(str, xy))
                self.runner._long_press(559, 1812, 2500, img)
                xy = scale_point(size, 559, 1812)
                self.runner.c.adb_shell.assert_called_with("input", "swipe", *map(str, xy), *map(str, xy), "2500")

    def test_all_key_buttons_use_ocr_center_without_rescaling(self):
        img = Image.new("RGB", (720, 1280))
        for label in ("开始乐跑", "进入乐跑", "暂不开启", "我知道了", "继续"):
            with self.subTest(label=label):
                self.runner.reader.find_text_center.return_value = (300, 777)
                self.assertTrue(self.runner._tap_text(label, (540, 1209), img))
                self.runner.c.adb_shell.assert_called_with("input", "tap", "300", "777")
                self.runner.reader.find_text_center.assert_called_with(img, label, None)

    def test_ocr_miss_and_error_fall_back_to_current_resolution(self):
        img = Image.new("RGB", (720, 1280))
        self.runner.reader.shot.return_value = img
        for error in (None, RuntimeError("OCR unavailable")):
            with self.subTest(error=error):
                self.runner.reader.find_text_center.return_value = None
                self.runner.reader.find_text_center.side_effect = error
                self.assertFalse(self.runner._tap_text("开始乐跑", (540, 1209)))
                self.runner.c.adb_shell.assert_called_with("input", "tap", "360", "806")

    def test_no_reader_scales_using_wm_size(self):
        self.runner.reader = None
        self.runner._tap_text("开始乐跑", (540, 1209))
        self.runner.c.adb_shell.assert_called_with("input", "tap", "360", "806")

    def test_failed_tap_is_not_retried_at_another_coordinate(self):
        img = Image.new("RGB", (720, 1280))
        self.runner.reader.find_text_center.return_value = (300, 800)
        self.runner.c.adb_shell.side_effect = RuntimeError("device offline")
        with self.assertRaisesRegex(RuntimeError, "device offline"):
            self.runner._tap_text("开始乐跑", (540, 1209), img)
        self.runner.c.adb_shell.assert_called_once_with("input", "tap", "300", "800")

    def test_auto_start_home_permission_entry_and_acknowledgement(self):
        runner = self.runner
        runner.cp_needed = 3
        runner.default_start = (30, 110)
        runner.reader.shot.return_value = Image.new("RGB", (720, 1280))
        runner.reader._ocr_crop.side_effect = [["必要权限 暂不开启"], ["进入乐跑"], ["我知道了"]]
        runner.reader.find_text_center.return_value = (300, 800)
        runner._top_activity = Mock(side_effect=[
            "com.lptiyu.tanke/.MainActivity", "com.lptiyu.tanke/.MainActivity",
            "com.lptiyu.tanke/.MapRunActivity"])
        runner._wait_home_ready = Mock(return_value=True)
        runner._settle_start_gps = Mock(return_value=True)
        runner._ensure_screen_awake = Mock()
        with patch.object(cr.time, "sleep"):
            runner.auto_start_if_needed()
        labels = [call.args[1] for call in runner.reader.find_text_center.call_args_list]
        for required in ("开始乐跑", "暂不开启", "进入乐跑", "我知道了"):
            self.assertIn(required, labels)

    def test_paused_run_uses_continue_text_center(self):
        runner = self.runner
        runner._ensure_screen_awake = Mock()
        runner._top_activity = Mock(return_value="com.lptiyu.tanke/.MapRunActivity")
        runner.reader.shot.return_value = Image.new("RGB", (1080, 2340))
        runner.reader._ocr_crop.return_value = ["继续", "结束"]
        runner.reader.find_text_center.return_value = (300, 2150)
        with patch.object(cr.time, "sleep"):
            runner.auto_start_if_needed()
        runner.c.adb_shell.assert_called_with("input", "tap", "300", "2150")

    def test_launcher_or_game_center_reports_root_and_version(self):
        for package in ("com.android.launcher3/.Launcher", "com.netease.mumu.cloner/.GameCenter"):
            with self.subTest(package=package):
                with self.assertRaisesRegex(RuntimeError, "闪退回桌面/游戏中心.*ROOT.*App"):
                    self.runner._raise_if_app_left(package)

    def test_launcher_main_activity_is_not_app_home(self):
        runner = self.runner
        runner.default_start = (30, 110)
        runner._top_activity = Mock(return_value="com.mumu.launcher/.MainActivity")
        with patch.object(cr.time, "sleep"), self.assertRaisesRegex(RuntimeError, "ROOT.*App"):
            runner._launch_main_activity()
        self.assertFalse(cr.is_app_activity("com.mumu.launcher/.MainActivity", "MainActivity"))
        self.assertTrue(cr.is_app_activity("com.lptiyu.tanke/.activities.MainActivity", "MainActivity"))

    def test_auto_finish_never_claims_success_on_crash_or_stuck_page(self):
        runner = self.runner
        runner.reader = None
        runner._long_press = Mock()
        for top in ("com.mumu.launcher/.MainActivity", "com.lptiyu.tanke/.MapRunActivity"):
            with self.subTest(top=top), patch.object(cr.time, "sleep"):
                runner._top_activity = Mock(return_value=top)
                runner.log.reset_mock()
                self.assertFalse(runner.auto_finish_record())
                self.assertIn("自动结束失败", runner.log.call_args.args[0])

    def test_auto_finish_acknowledges_result_page_without_asserting_upload(self):
        runner = self.runner
        runner.reader = None
        runner._long_press = Mock()
        runner._top_activity = Mock(return_value="com.lptiyu.tanke/.RunResultActivity")
        with patch.object(cr.time, "sleep"):
            self.assertTrue(runner.auto_finish_record())
        self.assertIn("核对保存结果", runner.log.call_args.args[0])


class PreflightTests(unittest.TestCase):
    def check(self, size, orientation="0"):
        data = {
            ("getprop", "ro.build.version.release"): "12",
            ("getprop", "ro.build.version.sdk"): "31",
            ("getprop", "ro.product.brand"): "example",
            ("getprop", "ro.product.model"): "phone",
            ("getprop", "ro.hardware"): "example",
            ("settings", "get", "secure", "android_id"): "example",
            ("dumpsys", "sensorservice"): "accelerometer",
            ("dumpsys", "package", "com.lptiyu.tanke"): "versionName=4.3.1 versionCode=231",
            ("wm", "size"): size,
            ("dumpsys", "input"): "SurfaceOrientation: " + orientation,
        }
        client = Mock()
        client.adb_shell.side_effect = lambda *args: data.get(args, "")
        client.location_enabled.return_value = True
        return cr.run_preflight_check(client, log=Mock())

    def test_supported_portrait_sizes(self):
        for size in ("720x1280", "1080x1920", "1080x2340"):
            with self.subTest(size=size):
                result = self.check("Physical size: " + size)
                self.assertTrue(result["ok"])
                self.assertTrue(result["info"]["portrait"])

    def test_override_size_wins(self):
        self.assertEqual(parse_wm_size("Physical size: 1920x1080\nOverride size: 720x1280"), (720, 1280))
        self.assertTrue(self.check("Physical size: 1920x1080\nOverride size: 720x1280")["ok"])

    def test_landscape_rotation_and_missing_size_are_errors(self):
        for size, rotation in (("1920x1080", "0"), ("1080x1920", "1"), ("", "0"), ("0x1920", "0")):
            with self.subTest(size=size, rotation=rotation):
                self.assertFalse(self.check(size, rotation)["ok"])

    def test_unusual_portrait_ratio_warns(self):
        result = self.check("Physical size: 720x2400")
        self.assertTrue(result["ok"])
        self.assertTrue(any("比例异常" in warning for warning in result["warnings"]))

    def test_preflight_catches_flat_accelerometer_and_passes_active_shake_pulse(self):
        flat_dump = (
            "3-axis Accelerometer: last 50 events\n"
            + "\n".join(f"\t {i} (ts=100.{i}, wall=16:00:0{i}.000) 0.10, 9.80, 0.20," for i in range(1, 8))
            + "\nActive sensors:\n"
        )
        pulse_dump = (
            "3-axis Accelerometer: last 50 events\n"
            "\t 1 (ts=100.1, wall=16:00:01.000) 0.10, 9.80, 0.20,\n"
            "\t 2 (ts=100.2, wall=16:00:01.100) 15.00, 32.00, 12.00,\n"
            "\t 3 (ts=100.3, wall=16:00:01.200) 8.00, 22.00, 5.00,\n"
            "\t 4 (ts=100.4, wall=16:00:01.300) 0.10, 9.80, 0.20,\n"
            "\t 5 (ts=100.5, wall=16:00:01.400) 0.10, 9.80, 0.20,\n"
            "Active sensors:\n"
        )
        base = {
            ("getprop", "ro.build.version.release"): "12",
            ("getprop", "ro.build.version.sdk"): "31",
            ("getprop", "ro.product.brand"): "example",
            ("getprop", "ro.product.model"): "phone",
            ("getprop", "ro.hardware"): "example",
            ("settings", "get", "secure", "android_id"): "example",
            ("dumpsys", "package", "com.lptiyu.tanke"): "versionName=4.3.1 versionCode=231",
            ("wm", "size"): "Physical size: 1080x1920",
            ("dumpsys", "input"): "SurfaceOrientation: 0",
        }
        # 1) 摇一摇后加速度计仍持续静止 ~9.80 -> 必须报错拦下
        c_flat = Mock()
        c_flat.adb_shell.side_effect = lambda *args: flat_dump if args == ("dumpsys", "sensorservice") else base.get(args, "")
        c_flat.location_enabled.return_value = True
        with patch.object(cr.time, "sleep"):
            res_flat = cr.run_preflight_check(c_flat, vm_index=0, log=Mock())
        self.assertFalse(res_flat["ok"])
        self.assertFalse(res_flat["info"]["shake_accel_ok"])
        self.assertTrue(any("未触发加速度计脉冲" in err for err in res_flat["errors"]))

        # 2) 摇一摇后产生明显加速度计波峰 -> 通过
        calls = {"n": 0}
        def _sensor_side(*args):
            if args == ("dumpsys", "sensorservice"):
                calls["n"] += 1
                return flat_dump if calls["n"] == 1 else pulse_dump
            return base.get(args, "")
        c_ok = Mock()
        c_ok.adb_shell.side_effect = _sensor_side
        c_ok.location_enabled.return_value = True
        with patch.object(cr.time, "sleep"):
            res_ok = cr.run_preflight_check(c_ok, vm_index=0, log=Mock())
        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["info"]["shake_accel_ok"])
        self.assertGreater(res_ok["info"]["accel_peak_ms2"], 30.0)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        previous = os.getcwd()
        os.chdir(self.temp.name)
        self.addCleanup(os.chdir, previous)

    def write(self, data, filename="config.json"):
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_no_config_keeps_legacy_defaults(self):
        args = cr.parse_args([])
        self.assertEqual((args.pace, args.km, args.cps), (6.0, 2.05, 2))
        self.assertIsNone(args.vm_index)
        self.assertIsNone(args.fixed_start)
        self.assertFalse(args.auto_finish)

    def test_default_config_and_cli_precedence(self):
        self.write({"pace": 5.5, "km": 3, "cps": 5, "vm_index": 2,
                    "offset_north": 8, "fixed_start": True, "auto_finish": True})
        args = cr.parse_args(["--pace", "6", "--cps", "3", "--offset-north", "0",
                              "--no-fixed-start", "--no-auto-finish"])
        self.assertEqual((args.pace, args.km, args.cps, args.vm_index), (6, 3, 3, 2))
        self.assertEqual(args.offset_north, 0)
        self.assertFalse(args.fixed_start)
        self.assertFalse(args.auto_finish)

    def test_explicit_config_and_relative_paths(self):
        path = self.write({"track_file": "track.json", "mumu_dir": "MuMu",
                           "track_mode": "polyline", "track_loop": "back_and_forth",
                           "start_lat": 30, "start_lon": 110, "mumu_coord": "wgs84",
                           "offset_east": -5}, "school/settings.json")
        args = cr.parse_args(["--config", str(path)])
        self.assertEqual(args.track_file, str(path.resolve().parent / "track.json"))
        self.assertEqual(args.mumu_dir, str(path.resolve().parent / "MuMu"))
        self.assertEqual((args.start_lat, args.start_lon, args.offset_east), (30, 110, -5))
        self.assertEqual(cr.parse_args(["--config", str(path), "--track-file", "cli.json"]).track_file, "cli.json")

    def test_example_config_loads_without_personal_coordinates(self):
        args = cr.parse_args(["--config", str(Path(cr._ROOT, "config.example.json"))])
        self.assertIsNone(args.start_lat)
        self.assertIsNone(args.start_lon)
        self.assertIsNone(args.track_file)

    def test_utf8_bom_configuration(self):
        Path("config.json").write_text('{"cps": 3}', encoding="utf-8-sig")
        self.assertEqual(cr.parse_args([]).cps, 3)

    def test_help_works_even_when_local_config_is_broken(self):
        Path("config.json").write_text("invalid", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as exit_info:
            cr.parse_args(["--help"])
        self.assertEqual(exit_info.exception.code, 0)

    def test_bad_configs_fail_before_device_access(self):
        invalid = [{"cp": 3}, {"cps": True}, {"vm_index": -1}, {"fixed_start": "false"},
                   {"pace": "6"}, {"km": float("nan")}, {"track_mode": "triangle"}, [],
                   {"start_lat": 118.5, "start_lon": 30}, {"mumu_coord": "bad"},
                   {"face_action": "teleport"}]
        for data in invalid:
            with self.subTest(data=data):
                self.write(data)
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    cr.parse_args([])
        # 误把 track.json 的 mode/loop 写进 config.json 时应给出明确提示
        for wrong, expected in (("mode", "track_mode"), ("loop", "track_loop")):
            with self.subTest(wrong=wrong):
                self.write({wrong: "polyline"})
                err = io.StringIO()
                with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                    cr.parse_args([])
                self.assertIn(expected, err.getvalue())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cr.parse_args(["--config", "missing.json"])

    def test_invalid_cli_ranges_rejected(self):
        for args in (["--km", "-1"], ["--pace", "inf"], ["--offset-east", "nan"], ["--cps", "-2"]):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cr.parse_args(args)

    def test_wizard_creates_local_config_and_never_overwrites(self):
        answers = iter(["1", "", "6", "2.05", "3", "", "30", "110"])
        path = cr.init_config(input_fn=lambda _: next(answers), log=Mock())
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((data["vm_index"], data["cps"], data["start_lat"], data["start_lon"]), (1, 3, 30, 110))
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "配置已存在"):
            cr.init_config(input_fn=Mock(), log=Mock())
        self.assertEqual(path.read_bytes(), before)


class ProbingAndHoldTests(unittest.TestCase):
    def _make_runner(self, face_action="pause"):
        client = Mock()
        client.gps_status.return_value = {"location": (31.64, 118.90)}
        runner = cr.CampusRunner(client, 6.0, 2.05, 2, source="xml", watcher=False,
                                 log=Mock(), face_action=face_action)
        runner.feeder = Mock()
        return runner

    def test_second_quadrant_probing_primary_and_secondary_sign(self):
        # 打卡点位于第二象限（西北方向：北 +220m，西 -220m，真方位角 315°）
        from lepao.geo import haversine, offset_meters

        for force_secondary in (False, True):
            with self.subTest(force_secondary=force_secondary):
                runner = self._make_runner()
                target = offset_meters(runner.lat, runner.lon, 220.0, -220.0)
                clock = VirtualClock()
                reads = {"n": 0}

                def fake_read():
                    reads["n"] += 1
                    # 强制模拟首次探测(北/东)未刷新出距离变化，验证二次探测(南/西)符号正确不反转 180°
                    if force_secondary and reads["n"] <= 2:
                        return RunState(1000, 360, 0, "", "5号公寓", 311.1, None, "")
                    d = haversine(runner.lat, runner.lon, *target)
                    return RunState(1000, 360, 0, "", "5号公寓", d, None, "")

                with patch.object(cr, "time", clock), patch.object(runner, "_read", side_effect=fake_read):
                    d0 = haversine(runner.lat, runner.lon, *target)
                    bearing = runner.bearing_to_checkpoint(d0)
                self.assertIsNotNone(bearing)
                # 方位角必须落在第二象限西北附近（约 315° ± 15°），绝不能反算成 135°
                err = abs((bearing - 315.0 + 180.0) % 360.0 - 180.0)
                self.assertLess(err, 15.0)

    def test_face_verify_pauses_feeder_and_motion_then_resumes_without_jump(self):
        runner = self._make_runner(face_action="pause")
        clock = VirtualClock()
        runner.last = clock.monotonic()
        start_pos = (runner.lat, runner.lon)
        ticks = {"count": 0}

        def fake_read():
            ticks["count"] += 1
            if ticks["count"] <= 3:
                runner._hold_reason = "face"
                return None
            runner._hold_reason = None
            return RunState(1000, 360, 0, "", "目标点", 120.0, None, "")

        runner._hold_reason = "face"
        with patch.object(cr, "time", clock), patch.object(runner, "_read", side_effect=fake_read):
            held = runner.wait_while_held()
        self.assertTrue(held)
        runner.feeder.pause.assert_called()
        runner.feeder.resume.assert_called_once()
        # pause 模式下不发送位移坐标，且恢复时重置了 self.last
        self.assertEqual((runner.lat, runner.lon), start_pos)
        runner.c.set_wgs84.assert_not_called()
        self.assertEqual(runner.last, clock.monotonic())

    def test_face_verify_slow_mode_pauses_feeder_and_moves_slowly(self):
        runner = self._make_runner(face_action="slow")
        clock = VirtualClock()
        runner.last = clock.monotonic()
        ticks = {"count": 0}

        def fake_read():
            ticks["count"] += 1
            if ticks["count"] <= 3:
                runner._hold_reason = "face"
                return None
            runner._hold_reason = None
            return RunState(1000, 360, 0, "", "目标点", 120.0, None, "")

        runner._hold_reason = "face"
        with patch.object(cr, "time", clock), patch.object(runner, "_read", side_effect=fake_read):
            held = runner.wait_while_held()
        self.assertTrue(held)
        runner.feeder.pause.assert_called()
        runner.feeder.resume.assert_called_once()
        self.assertGreater(runner.c.set_wgs84.call_count, 0)

    def test_manual_pause_blocks_startup_until_resumed(self):
        runner = self._make_runner()
        states = [
            RunState(1000, 360, 0, "", "目标", 200.0, None, "继续/结束"),
            RunState(2050, 738, 2, "", "", None, None, "长按暂停"),
            RunState(2050, 740, 2, "", "", None, None, "长按暂停"),
            RunState(2050, 742, 2, "", "", None, None, "长按暂停"),
        ]
        clock = VirtualClock()
        with patch.object(cr, "time", clock), patch.object(cr, "read_run_xml", side_effect=states):
            runner.run()
        runner.feeder.start.assert_called_once()
        self.assertTrue(any("暂停状态" in str(call.args[0]) for call in runner.log.call_args_list))

    def test_possible_face_activity_classification(self):
        self.assertTrue(cr.is_possible_face_activity("topResumedActivity=ActivityRecord{com.lptiyu.tanke/.face.FaceVerifyActivity}"))
        self.assertFalse(cr.is_possible_face_activity("topResumedActivity=ActivityRecord{com.lptiyu.tanke/.MapRunActivity}"))
        self.assertFalse(cr.is_possible_face_activity("topResumedActivity=ActivityRecord{com.lptiyu.tanke/.activities.MainActivity}"))
        self.assertFalse(cr.is_possible_face_activity("topResumedActivity=ActivityRecord{com.lptiyu.tanke/.RunResultActivity}"))
        self.assertFalse(cr.is_possible_face_activity("topResumedActivity=ActivityRecord{com.android.launcher3/.Launcher}"))

    def test_approach_slices_stop_early_when_entering_radius(self):
        runner = self._make_runner()
        clock = VirtualClock()
        # 初始距 55m，跑过第 1 片(15m)后屏幕已显示 18m，应立刻早停进入打卡停留，不再跑满 55m
        states = iter([
            RunState(1000, 360, 0, "", "5号公寓", 55.0, None, ""),   # loop check
            RunState(1015, 366, 0, "", "5号公寓", 18.0, None, ""),   # 1st slice mid check -> early break
            RunState(1018, 368, 1, "", "", None, None, ""),          # dwell confirm 1
            RunState(1020, 370, 1, "", "", None, None, ""),          # dwell confirm 2 -> punched
        ])
        runner.bearing = 315.0
        move_calls = []

        def fake_move(meters, bearing=None):
            move_calls.append(meters)
            from lepao.geo import offset_meters
            runner.lat, runner.lon = offset_meters(runner.lat, runner.lon, meters, 0.0)

        with patch.object(cr, "time", clock), \
                patch.object(runner, "bearing_to_checkpoint", return_value=315.0), \
                patch.object(runner, "fresh_state", return_value=RunState(1000, 360, 0, "", "5号公寓", 55.0, None, "")), \
                patch.object(runner, "state", side_effect=lambda: next(states)), \
                patch.object(runner, "move_meters", side_effect=fake_move), \
                patch.object(runner, "move_for"):
            ok = runner.go_to_checkpoint(RunState(1000, 360, 0, "", "5号公寓", 55.0, None, ""))
        self.assertTrue(ok)
        self.assertEqual(move_calls, [cr.APPROACH_SLICE_M])

    def test_run_lock_isolates_different_vm_indices(self):
        with tempfile.TemporaryDirectory() as td:
            fh0 = cr._acquire_run_lock(vm_index=0, lock_dir=td)
            fh1 = cr._acquire_run_lock(vm_index=1, lock_dir=td)
            try:
                if cr.sys.platform == "win32":
                    with self.assertRaisesRegex(RuntimeError, "实例 #0"):
                        cr._acquire_run_lock(vm_index=0, lock_dir=td)
            finally:
                fh0.close()
                fh1.close()


if __name__ == "__main__":
    unittest.main()
