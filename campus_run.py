# -*- coding: utf-8 -*-
"""校园定向打卡跑：按 App 随机分配的打卡点导航，并锁定有效配速区间。

规则（本校 2026-2027 上学期，见 App「跑步规则说明」）：
  * 单次里程 2.00 ~ 10.00 公里
  * 平均配速 3'00" ~ 8'00" / 公里
  * 必须完成 2 个打卡点（定向打卡：跑满 250 米分配第一个，打完再分配下一个）

两个核心问题：
  1. 随机打卡点：读取当前目标（名称 + 距你米数），用两次正交位移估距离梯度，
     沿负梯度方向跑，每 60 米复核；进入 20 米内原地停留等系统自动打卡。
  2. 配速：以 App 计时器与里程闭环控速，目标 6'00"/km，瞬时速度锁 2.30~4.40 m/s，
     打卡停留损失的时间由随后加速补回。

重要：跑步页计时器每秒刷新，`uiautomator dump` 会被系统杀掉（实测 rc=137），
所以状态读取走截图 + 离线 OCR（screen_state.py），放后台线程，不阻塞定位下发。

只做定位与步数注入，不代替 App 结束记录。
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import random
import re
import subprocess
import sys
import threading
import time

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
for _extra in (os.path.join(_ROOT, "assistant"), os.path.join(_ROOT, "assistant", "src")):
    if _extra not in sys.path:
        sys.path.append(_extra)

from lepao.geo import haversine, offset_meters           # noqa: E402
from lepao.mumu import MuMuLocationClient, discover_mumu # noqa: E402
from lepao.routes import (                               # noqa: E402
    PreparedRoute,
    StadiumBand,
    build_polyline_route,
    load_stadium_anchors,
    load_track_config,
    make_plan,
    nearest_band_phase,
)
from lepao.sensors import StepFeeder, cadence_for_speed  # noqa: E402

from campus_state import RunState, read_run_xml          # noqa: E402
from screen_state import (ScreenReader, is_face_verify_text, parse_wm_size,
                          read_screen_state, scale_box, scale_point)  # noqa: E402

MANAGER = r"D:\Program Files\Netease\MuMu\nx_main\MuMuManager.exe"

PACE_MIN_S = 180.0
PACE_MAX_S = 480.0
V_MIN, V_MAX = 2.30, 4.40

PROBE_M = 20.0
STEP_MAX_M = 60.0
APPROACH_SLICE_M = 15.0
PROBE_SETTLE_S = 1.0
PROBE_EXTRA_WAIT_S = 0.8
FACE_SLOW_V = 0.65
CP_ARRIVE_M = 20.0
CP_DWELL_S = 12.0
READ_INTERVAL_S = 0.5
LAST_ERROR = None
MAX_STATE_AGE_S = 15.0

_NON_FACE_ACTIVITIES = (
    "MapRunActivity",
    "MainActivity",
    "SplashActivity",
    "RunResult",
    "RunRecord",
    "ResultActivity",
    "RecordActivity",
    "Finish",
    "Summary",
    "Login",
)


def is_app_activity(top, *activities):
    """桌面/游戏中心也可能叫 MainActivity，必须同时匹配包名和 Activity。"""
    return any("com.lptiyu.tanke/" in line and any(name in line for name in activities)
               for line in top.splitlines())


def is_possible_face_activity(top: str) -> bool:
    """判断前台是否位于步道乐跑内、但离开了跑步页/首页/结算页的子页面（如人脸/活体/相机验证页）。"""
    if not top:
        return False
    components = re.findall(r"com\.lptiyu\.tanke/([^\s}]+)", top)
    if not components:
        return False
    return not any(any(name in comp for name in _NON_FACE_ACTIVITIES) for comp in components)


class FinishConfirmation:
    """只有两个不同的有效观测都达标才能收尾；漏读会中断连续性。"""

    def __init__(self, cp_needed, target_km):
        self.cp_needed = cp_needed
        self.target_m = target_km * 1000.0
        self.count = 0
        self._last = None
        self._generation = 0

    def observe(self, st, generation=0):
        if generation != self._generation:
            self.count = 0
            self._generation = generation
        if st is None:
            self.count, self._last = 0, None
            return False
        if st is self._last:
            return self.count >= 2
        self._last = st
        qualified = (st.punched >= self.cp_needed and st.distance_m >= self.target_m
                     and math.isfinite(st.distance_m) and st.elapsed_s > 0)
        self.count = self.count + 1 if qualified else 0
        return self.count >= 2

    def confirmed_for(self, st):
        return st is not None and st is self._last and self.count >= 2


class StateWatcher(threading.Thread):
    """后台持续读取跑步页，主循环只取最新快照。"""

    def __init__(self, read_fn, interval=READ_INTERVAL_S):
        super().__init__(daemon=True)
        self.read_fn = read_fn
        self.interval = interval
        self.latest = None
        self.stamp = 0.0
        self.fatal = None
        self.failed_reads = 0
        self._stop_event = threading.Event()

    def run(self):
        misses = 0
        while not self._stop_event.is_set():
            shot_at = time.monotonic()
            try:
                st = self.read_fn()
            except Exception as exc:
                st = None
                self.fatal = "%s: %s" % (type(exc).__name__, exc) if misses >= 4 else None
            if st is not None:
                self.latest, self.stamp = st, shot_at
                misses = 0
                self.fatal = None
            else:
                self.latest = None
                self.failed_reads += 1
                misses += 1
                if misses >= 12 and self.fatal:
                    return
            self._stop_event.wait(self.interval)

    def stop(self):
        self._stop_event.set()

    def wait_fresh(self, since: float, timeout: float = 10.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.stamp >= since and self.latest is not None:
                return self.latest
            if self.fatal:
                raise RuntimeError("界面读取失败：%s" % self.fatal)
            time.sleep(0.2)
        return None


class CampusRunner:
    def __init__(self, client, pace_min_km: float, target_km: float, cp_needed: int,
                 log=lambda s: print(s, flush=True), watcher: bool = True, source: str = "screen",
                 auto_start: bool = False, auto_finish: bool = False,
                 start_lat: float | None = None, start_lon: float | None = None,
                 adb_serial: str | None = None, track_anchors_wgs84=None,
                 track_config: dict | None = None, fixed_start: bool | None = None,
                 face_action: str = "pause"):
        self.c = client
        self.log = log
        self.target_pace_s = max(PACE_MIN_S + 30, min(PACE_MAX_S - 30, pace_min_km * 60.0))
        self.base_v = 1000.0 / self.target_pace_s
        self.v = self.base_v
        self.target_km = target_km
        self.cp_needed = cp_needed
        self.finish_confirmation = FinishConfirmation(cp_needed, target_km)
        self.punched = 0
        self.source = source
        self.auto_start = auto_start
        self.auto_finish = auto_finish
        self.face_action = face_action if face_action in ("pause", "slow") else "pause"
        self._hold_reason: str | None = None
        self._active_hold: str | None = None
        self._interrupted_by_hold = False
        self._last_activity_check = 0.0
        self._last_dialog_fallback_check = 0.0
        self._stalled_elapsed = None
        self._stalled_since = 0.0
        self.reader = ScreenReader(
            adb_path=getattr(client, "adb_path", None),
            serial=adb_serial,
        ) if source == "screen" else None

        # 可选轨迹：支持 6 点标准操场 (stadium) 与沿马路/小区自定义折线 (polyline)
        self.band = None
        self.track_plan = None
        self.track_route = None
        self.track_dist = 0.0
        if track_config is None and track_anchors_wgs84 is not None:
            track_config = {
                "mode": "stadium",
                "points_wgs": list(track_anchors_wgs84),
                "raw_first_wgs": tuple(track_anchors_wgs84[0]),
                "fixed_start": bool(fixed_start) if fixed_start is not None else False,
            }
        if track_config is not None:
            tmode = track_config.get("mode", "stadium")
            use_fixed = fixed_start if fixed_start is not None else bool(track_config.get("fixed_start", tmode == "polyline"))
            if tmode == "polyline":
                self.track_route = build_polyline_route(
                    track_config["points_wgs"],
                    loop=track_config.get("loop", "closed"),
                    corner_radius_m=track_config.get("corner_radius_m", 2.5),
                )
                self.track_dist = 0.0 if use_fixed else random.SystemRandom().uniform(0.0, self.track_route.length)
                self.default_start = self.track_route.position_at(self.track_dist)
                self.log("已加载马路/自定义折线轨迹：%d 个点，单圈 %.1f m，循环=%s，起跑点=%s" % (
                    len(track_config["points_wgs"]),
                    self.track_route.length,
                    self.track_route.loop_type,
                    "固定(第1点)" if use_fixed else "随机",
                ))
            else:
                self.band = StadiumBand(track_config["points_wgs"])
                laps = max(2.0, math.ceil((target_km * 1000.0 + 800.0) / self.band.perimeter))
                fixed_phase = None
                if use_fixed:
                    ref_pt = (start_lat, start_lon) if (start_lat is not None and start_lon is not None) else track_config.get("raw_first_wgs")
                    fixed_phase = nearest_band_phase(self.band, ref_pt) if ref_pt is not None else 0.0
                self.track_plan = make_plan(self.band, laps=laps, fixed_phase_m=fixed_phase)
                self.track_route = PreparedRoute(self.band, self.track_plan)
                self.default_start = self.track_route.position_at(0)
                self.log("已加载 6 点操场跑道：单圈 %.1f m，主轴方位 %.1f°，起跑点=%s（自动归一化点序）" % (
                    self.band.perimeter,
                    self.band.axis_bearing_deg,
                    "固定" if use_fixed else "随机",
                ))
        else:
            # 默认校园田径场起点 (支持参数传入或环境变量，默认提供示例坐标)
            def_lat = start_lat if start_lat is not None else float(os.environ.get("LEPAO_START_LAT", "31.638994"))
            def_lon = start_lon if start_lon is not None else float(os.environ.get("LEPAO_START_LON", "118.896724"))
            self.default_start = (def_lat, def_lon)
        already_in_run = False
        if source == "screen":
            try:
                top_lines = [l for l in client.adb_shell("dumpsys", "activity", "activities").splitlines()
                             if "topResumedActivity" in l or "mResumedActivity" in l]
                already_in_run = is_app_activity("\n".join(top_lines), "MapRunActivity")
            except Exception:
                pass
        if source == "screen" and not already_in_run:
            client.set_wgs84(*self.default_start)
            self.lat, self.lon = self.default_start
        else:
            fix = client.gps_status().get("location") or self.default_start
            self.lat, self.lon = fix
        self.bearing = 0.0
        self.last = time.monotonic()
        self.cruise_heading = 0.0
        self.cruise_left = 120.0
        self.feeder = StepFeeder(client, cadence=cadence_for_speed(self.v * 3.6),
                                 logger=lambda *_: None)
        self.watcher = StateWatcher(self._read) if watcher else None

    # ---------- 状态 ----------
    def _update_hold_reason_from_read(self, st: RunState | None):
        """根据视觉识别与前台 Activity 更新挂起原因（face / paused / None）。"""
        now = time.monotonic()
        if self.reader is None:
            self._hold_reason = "paused" if (st is not None and st.paused) else None
            return st
        if getattr(self.reader, "face_verify", False):
            self._hold_reason = "face"
            return None
        if st is not None and (st.paused or getattr(self.reader, "run_paused", False)):
            self._hold_reason = "paused"
            return st
        if st is None:
            if now - self._last_activity_check >= 1.5:
                self._last_activity_check = now
                try:
                    top = self._top_activity()
                except Exception:
                    top = ""
                if is_possible_face_activity(top):
                    self._hold_reason = "face"
                    return None
                if top and is_app_activity(top, "MapRunActivity") and self._hold_reason == "face":
                    # 已切回跑步页但本帧未读到仪表盘，再扫一次中部确认是否仍有弹窗
                    last_img = getattr(self.reader, "last_img", None)
                    if last_img is not None and self.reader.detect_face_verify(last_img):
                        self._hold_reason = "face"
                        return None
                    self._hold_reason = None
            return None

        # 正常读到仪表盘：若计时连续停滞 >= 3s，做一次兜底弹窗/暂停检查（兼容无暗蒙层版本）
        if self._stalled_elapsed != st.elapsed_s:
            self._stalled_elapsed = st.elapsed_s
            self._stalled_since = now
            self._hold_reason = None
        elif (now - self._stalled_since >= 3.0
              and now - self._last_dialog_fallback_check >= 3.0
              and getattr(self.reader, "last_img", None) is not None):
            self._last_dialog_fallback_check = now
            last_img = self.reader.last_img
            try:
                if self.reader.detect_face_verify(last_img):
                    self.reader.face_verify = True
                    self._hold_reason = "face"
                    return None
                if self.reader.detect_paused(last_img):
                    self.reader.run_paused = True
                    self._hold_reason = "paused"
                    return RunState(st.distance_m, st.elapsed_s, st.punched, st.point_text,
                                    st.cp_name, st.cp_dist_m, st.pending_m, "继续/结束")
            except Exception:
                pass
            self._hold_reason = None
        return st

    def _read(self):
        try:
            st = read_screen_state(self.reader) if self.reader is not None else read_run_xml(self.c)
        except Exception:
            self.finish_confirmation.observe(None)
            raise
        st = self._update_hold_reason_from_read(st)
        # 每次实际读取都参与确认，不能漏掉主循环两次轮询之间的异常/不达标帧。
        self.finish_confirmation.observe(st)
        return st

    def _pause_feeder(self):
        if hasattr(self.feeder, "pause"):
            self.feeder.pause()

    def _resume_feeder(self):
        if hasattr(self.feeder, "resume"):
            self.feeder.resume()

    def _set_hold_state(self, reason: str | None):
        if reason == self._active_hold:
            return
        prev = self._active_hold
        self._active_hold = reason
        if reason == "face":
            self._pause_feeder()
            if self.face_action == "slow":
                self.log("检测到人脸验证，已停止 MuMu 摇一摇并切换低速微移，请完成验证…")
            else:
                self.log("检测到人脸验证，已停止 MuMu 摇一摇并暂停移动，请完成验证…")
        elif reason == "paused":
            self._pause_feeder()
            self.log("检测到 App 处于暂停状态，已停止 MuMu 摇一摇并暂停移动，点击「继续」后自动恢复…")
        elif prev is not None:
            self.last = time.monotonic()
            self._resume_feeder()
            self.log("已恢复正常跑步状态，继续 MuMu 摇一摇与导航。")

    def _current_hold_reason(self) -> str | None:
        if self._hold_reason is not None:
            return self._hold_reason
        if self.watcher is not None and self.watcher.latest is not None and self.watcher.latest.paused:
            return "paused"
        return None

    def wait_while_held(self) -> bool:
        """若当前处于人脸验证或手动暂停态，立即停摇一摇并阻塞等待恢复；返回是否发生过挂起。"""
        reason = self._current_hold_reason()
        if reason is None:
            if self._active_hold is not None:
                self._set_hold_state(None)
            return False
        self._interrupted_by_hold = True
        next_app_check = time.monotonic() + 12.0
        while True:
            if self.watcher is None:
                self._read()
            elif self.watcher.fatal:
                raise RuntimeError("界面读取失败：%s" % self.watcher.fatal)
            reason = self._current_hold_reason()
            if reason is None:
                break
            self._set_hold_state(reason)
            now = time.monotonic()
            if reason == "face" and self.face_action == "slow":
                dt = min(max(0.0, now - self.last), 0.5)
                self.last = now
                if dt > 0:
                    dn = math.cos(math.radians(self.bearing)) * FACE_SLOW_V * dt
                    de = math.sin(math.radians(self.bearing)) * FACE_SLOW_V * dt
                    self.lat, self.lon = offset_meters(self.lat, self.lon, dn, de)
                    self.c.set_wgs84(self.lat, self.lon)
            else:
                self.last = now
            if now >= next_app_check:
                try:
                    self._raise_if_app_left()
                except Exception as exc:
                    if "已离开前台" in str(exc):
                        raise
                next_app_check = now + 12.0
            time.sleep(0.25)
        self._set_hold_state(None)
        return True

    def state(self):
        if self.watcher is not None:
            if self.watcher.fatal:
                raise RuntimeError("界面读取失败：%s" % self.watcher.fatal)
            if time.monotonic() - self.watcher.stamp > MAX_STATE_AGE_S:
                return None
            return self.watcher.latest
        return self._read()

    def fresh_state(self, since: float, timeout: float = 10.0):
        if self.watcher is not None:
            return self.watcher.wait_fresh(since, timeout=timeout)
        return self._read()

    # ---------- 运动学 ----------
    def _apply(self, dt: float):
        dn = math.cos(math.radians(self.bearing)) * self.v * dt
        de = math.sin(math.radians(self.bearing)) * self.v * dt
        self.lat, self.lon = offset_meters(self.lat, self.lon, dn, de)
        self.c.set_wgs84(self.lat, self.lon)

    def move_for(self, seconds: float, control: bool = True):
        self._interrupted_by_hold = False
        if self.wait_while_held():
            return
        self.last = time.monotonic()
        end = self.last + max(0.0, seconds)
        next_ctrl = 0.0
        while True:
            if self._current_hold_reason() is not None:
                self.wait_while_held()
                return
            now = time.monotonic()
            dt = now - self.last
            self.last = now
            if dt > 0:
                self._apply(min(dt, 2.0))
            if control and now >= next_ctrl:
                st = self.state()
                if st is not None:
                    if st.paused:
                        self.wait_while_held()
                        return
                    self.update_speed(st)
                next_ctrl = now + 2.0
            if now >= end:
                break
            time.sleep(max(0.0, min(0.2, end - now)))

    def move_meters(self, meters: float, bearing: float | None = None):
        if bearing is not None:
            self.bearing = bearing % 360.0
        self.move_for(abs(meters) / max(self.v, 0.5))

    # ---------- 配速闭环 ----------
    def update_speed(self, st: RunState):
        if st.elapsed_s <= 2:
            return
        desired_m = st.elapsed_s * self.base_v
        err = desired_m - st.distance_m
        v = self.base_v + max(-0.9, min(1.6, err / 25.0))
        avg = st.avg_pace_s
        if avg is not None:
            if avg < PACE_MIN_S + 30:
                v = min(v, self.base_v * 0.90)
            elif avg > PACE_MAX_S - 45:
                v = max(v, 4.15)
        self.v = max(V_MIN, min(V_MAX, v))
        self.feeder.set_cadence(cadence_for_speed(self.v * 3.6))

    # ---------- 导航 ----------
    def _read_probe_dist(self, prev_dist: float | None = None) -> float | None:
        """探测位移后等待 App 距离刷新稳定；若期间被暂停/人脸打断则返回 None。"""
        if self._current_hold_reason() is not None:
            self.wait_while_held()
            return None
        if self.watcher is None:
            st = self._read()
            if st is None or st.paused:
                return None
            return st.cp_dist_m
        t_done = time.monotonic()
        st = self.fresh_state(t_done + PROBE_SETTLE_S, timeout=5.0)
        if self._current_hold_reason() is not None:
            self.wait_while_held()
            return None
        if st is None or st.cp_dist_m is None:
            return None
        # 若读数与移动前完全相同，再给 App 一次短刷新机会，避免 UI 延迟导致 Δ=0 串台
        if prev_dist is not None and abs(st.cp_dist_m - prev_dist) < 1e-3:
            st2 = self.fresh_state(time.monotonic() + PROBE_EXTRA_WAIT_S, timeout=3.0)
            if self._current_hold_reason() is not None:
                self.wait_while_held()
                return None
            if st2 is not None and st2.cp_dist_m is not None:
                st = st2
        return st.cp_dist_m

    def _probe_leg(self, heading_deg: float, prev_dist: float | None) -> tuple[float | None, float]:
        lat0, lon0 = self.lat, self.lon
        self.move_meters(PROBE_M, heading_deg)
        if self._interrupted_by_hold:
            return None, 0.0
        actual_m = haversine(lat0, lon0, self.lat, self.lon)
        d_end = self._read_probe_dist(prev_dist=prev_dist)
        if self._interrupted_by_hold:
            return None, 0.0
        return d_end, actual_m

    def bearing_to_checkpoint(self, dist: float) -> float | None:
        if self.wait_while_held():
            return None
        s0 = self.fresh_state(time.monotonic() + 0.1, timeout=4.0) if self.watcher else None
        if self._current_hold_reason() is not None:
            self.wait_while_held()
            return None
        d0 = s0.cp_dist_m if s0 and s0.cp_dist_m is not None else dist

        d1, step_n = self._probe_leg(0.0, d0)
        if self._interrupted_by_hold:
            return None
        d2, step_e = self._probe_leg(90.0, d1 if d1 is not None else d0)
        if self._interrupted_by_hold:
            return None

        if d1 is not None and d2 is not None and step_n >= 1.0 and step_e >= 1.0:
            g_n = (d1 - d0) / step_n
            g_e = (d2 - d1) / step_e
            log_dn, log_de = d1 - d0, d2 - d1
        else:
            g_n = g_e = 0.0
            log_dn = log_de = 0.0

        used_second = False
        if math.hypot(g_n, g_e) < 0.08:
            d_base = d2 if d2 is not None else self._read_probe_dist()
            if self._interrupted_by_hold:
                return None
            if d_base is None:
                d_base = d0
            d3, step_s = self._probe_leg(180.0, d_base)
            if self._interrupted_by_hold:
                return None
            d4, step_w = self._probe_leg(270.0, d3 if d3 is not None else d_base)
            if self._interrupted_by_hold:
                return None
            if d3 is not None and d4 is not None and step_s >= 1.0 and step_w >= 1.0:
                # 向南(180°)为 -N、向西(270°)为 -E，北向/东向梯度必须取负号
                g_n = -(d3 - d_base) / step_s
                g_e = -(d4 - d3) / step_w
                log_dn, log_de = -(d3 - d_base), -(d4 - d3)
                used_second = True

        if math.hypot(g_n, g_e) < 0.05:
            b = (self.bearing + 137.0) % 360.0
        else:
            b = math.degrees(math.atan2(-g_e, -g_n)) % 360.0
        tag = " [二次探测]" if used_second else ""
        self.log("探测方位：%.1f° (ΔN=%+.1fm, ΔE=%+.1fm)%s" % (b, log_dn, log_de, tag))
        return b

    def _settle_start_gps(self, target, timeout: float = 6.0, tol_m: float = 15.0) -> bool:
        """起跑前反复下发起点并等待 GPS 归位，避免从 MuMu 旧缓存坐标拉出首段大斜线。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while time.monotonic() < deadline:
            self.c.set_wgs84(*target)
            try:
                fix = self.c.gps_status().get("location")
                if fix and haversine(fix[0], fix[1], target[0], target[1]) <= tol_m:
                    self.lat, self.lon = target
                    return True
            except Exception:
                pass
            time.sleep(0.8)
        self.c.set_wgs84(*target)
        self.lat, self.lon = target
        return False

    def _nearest_track_dist(self, lat: float, lon: float) -> float:
        """在当前跑道一圈范围内寻找距离 (lat, lon) 最近的里程位置，实现平滑切回跑道。"""
        lap = self.track_route.lap_length_m
        base_lap = math.floor(self.track_dist / lap) * lap
        samples = max(36, int(lap / 3.0))
        best_d = self.track_dist
        best_err = float("inf")
        for i in range(samples):
            d = min(self.track_route.total_distance_m - 1.0, base_lap + lap * (i / samples))
            p = self.track_route.position_at(d)
            err = haversine(lat, lon, p[0], p[1])
            if err < best_err:
                best_err = err
                best_d = d
        return best_d

    def move_along_track(self, meters: float, control: bool = True):
        """沿已加载的 6 点标准操场跑道平滑推进指定距离（逆时针椭圆闭环）。"""
        self._interrupted_by_hold = False
        if self.wait_while_held():
            return
        rem = max(0.0, meters)
        self.last = time.monotonic()
        next_ctrl = 0.0
        while rem > 1e-3:
            if self._current_hold_reason() is not None:
                self.wait_while_held()
                return
            now = time.monotonic()
            dt = now - self.last
            self.last = now
            if dt > 0:
                step_m = min(rem, self.v * min(dt, 2.0))
                self.track_dist += step_m
                if self.track_dist >= self.track_route.total_distance_m:
                    self.track_dist %= self.track_route.lap_length_m
                self.lat, self.lon = self.track_route.position_at(self.track_dist)
                self.bearing = self.track_route.bearing_at(self.track_dist)
                self.c.set_wgs84(self.lat, self.lon)
                rem -= step_m
            if control and now >= next_ctrl:
                st = self.state()
                if st is not None:
                    if st.paused:
                        self.wait_while_held()
                        return
                    self.update_speed(st)
                next_ctrl = now + 2.0
            if rem <= 1e-3:
                break
            time.sleep(max(0.01, min(0.2, rem / max(self.v, 0.5))))

    def cruise(self, meters: float):
        if self.track_route is not None:
            on_track = self.track_route.position_at(self.track_dist)
            off_m = haversine(self.lat, self.lon, on_track[0], on_track[1])
            if off_m > 12.0:
                self.track_dist = self._nearest_track_dist(self.lat, self.lon)
                rejoin = self.track_route.position_at(self.track_dist)
                d_rejoin = haversine(self.lat, self.lon, rejoin[0], rejoin[1])
                if d_rejoin > 1.0:
                    dlat = (rejoin[0] - self.lat) * 111320.0
                    dlon = (rejoin[1] - self.lon) * 111320.0 * math.cos(math.radians(self.lat))
                    b = math.degrees(math.atan2(dlon, dlat)) % 360.0
                    approach = min(meters, d_rejoin)
                    self.move_meters(approach, b)
                    meters -= approach
            if meters > 0:
                self.move_along_track(meters)
            return

        if haversine(self.lat, self.lon, *self.default_start) > 450.0:
            # 如果当前偏离起点过远（>450m），自动朝起点中心方向折返，适配任意高校
            dlat = (self.default_start[0] - self.lat) * 111320.0
            dlon = (self.default_start[1] - self.lon) * 111320.0 * math.cos(math.radians(self.lat))
            self.cruise_heading = math.degrees(math.atan2(dlon, dlat)) % 360.0

        while meters > 0:
            step = min(self.cruise_left, meters)
            self.move_meters(step, self.cruise_heading)
            meters -= step
            self.cruise_left -= step
            if self.cruise_left <= 1:
                self.cruise_heading = (self.cruise_heading + 60.0) % 360.0
                self.cruise_left = 100.0

    def _punch_signal(self, st: RunState, name: str, cand):
        """仅接受明确的打卡/待分配/新目标信号，目标漏识本身不代表打卡成功。"""
        if st is None:
            return False, cand
        if st.punched > self.punched:
            return True, cand
        if st.pending_m is not None:
            return True, cand
        if st.cp_name and st.cp_name != name:
            return (cand == st.cp_name), st.cp_name
        if "全部打卡完成" in st.point_text:
            return True, cand
        return False, cand

    def go_to_checkpoint(self, st: RunState) -> bool:
        name, dist = st.cp_name, st.cp_dist_m
        self.log("→ 前往打卡点「%s」，距 %.1f 米" % (name, dist))
        confirm, cand = 0, None
        last_confirm_state = None
        need_probe = True
        for _ in range(60):
            if self.wait_while_held():
                need_probe = True
                continue
            cur = self.state()
            if cur is None:
                if self.wait_while_held():
                    need_probe = True
                    continue
                self.move_for(2.0)
                continue
            if cur.paused:
                self.wait_while_held()
                need_probe = True
                continue
            if cur is not last_confirm_state:
                hit, cand = self._punch_signal(cur, name, cand)
                confirm = confirm + 1 if hit else 0
                last_confirm_state = cur
            if confirm >= 2:
                self.punched = max(self.punched + 1, cur.punched)
                self.log("✔ 打卡成功（%s），累计 %d 个" % (name, self.punched))
                return True
            if dist is not None and dist <= CP_ARRIVE_M:
                break
            if cur.cp_dist_m is None:
                self.move_for(2.0)
                continue
            dist = cur.cp_dist_m
            if dist <= CP_ARRIVE_M:
                break
            if need_probe:
                probed = self.bearing_to_checkpoint(dist)
                if probed is None:
                    need_probe = True
                    continue
                self.bearing = probed
                need_probe = False
                cur_after_probe = self.fresh_state(time.monotonic() + (0.2 if self.watcher else 0.0), timeout=4.0)
                if cur_after_probe and cur_after_probe.cp_dist_m is not None:
                    dist = cur_after_probe.cp_dist_m
                if dist <= CP_ARRIVE_M:
                    break
            step = min(max(dist - CP_ARRIVE_M * 0.6, 15.0), STEP_MAX_M)
            leg_start_dist = dist
            best_dist = dist
            moved = 0.0
            aborted_early = False
            while moved < step - 0.5:
                slice_m = min(APPROACH_SLICE_M, step - moved)
                lat0, lon0 = self.lat, self.lon
                self.move_meters(slice_m)
                moved += haversine(lat0, lon0, self.lat, self.lon)
                if self._interrupted_by_hold:
                    need_probe = True
                    aborted_early = True
                    break
                mid = self.state()
                if mid is None:
                    continue
                if mid.paused:
                    self.wait_while_held()
                    need_probe = True
                    aborted_early = True
                    break
                if mid is not last_confirm_state:
                    hit, cand = self._punch_signal(mid, name, cand)
                    confirm = confirm + 1 if hit else 0
                    last_confirm_state = mid
                if confirm >= 2:
                    self.punched = max(self.punched + 1, mid.punched)
                    self.log("✔ 打卡成功（%s），累计 %d 个" % (name, self.punched))
                    return True
                if mid.cp_dist_m is not None:
                    dist = mid.cp_dist_m
                    if dist < best_dist:
                        best_dist = dist
                    if moved < step - 0.5:
                        pace_s = mid.avg_pace_s
                        pace_str = "%d'%02d\"" % (pace_s // 60, pace_s % 60) if pace_s else "--"
                        self.log("→ 追踪「%s」：距 %.1f m | %.2fkm 均速%s" % (
                            name, mid.cp_dist_m, mid.distance_m / 1000.0, pace_str))
                    if dist <= CP_ARRIVE_M:
                        aborted_early = True
                        break
                    if moved >= APPROACH_SLICE_M * 0.8 and dist > best_dist + 12.0:
                        self.log("距离明显反增 (%.1f -> %.1f)，立即重新校准方向" % (best_dist, dist))
                        need_probe = True
                        aborted_early = True
                        break
            if aborted_early:
                if dist <= CP_ARRIVE_M:
                    break
                continue
            nxt = self.fresh_state(time.monotonic() + (0.4 if self.watcher else 0.0), timeout=5.0)
            if self._current_hold_reason() is not None:
                self.wait_while_held()
                need_probe = True
                continue
            if nxt is not None and nxt.cp_dist_m is not None:
                pace_s = nxt.avg_pace_s
                pace_str = "%d'%02d\"" % (pace_s // 60, pace_s % 60) if pace_s else "--"
                self.log("→ 逼近「%s」：距 %.1f m (原 %.1f m) | %.2fkm 均速%s" % (
                    name, nxt.cp_dist_m, leg_start_dist, nxt.distance_m / 1000.0, pace_str))
                dist = nxt.cp_dist_m
                if nxt.cp_dist_m > leg_start_dist - (max(moved, 1.0) * 0.3):
                    self.log("距离未明显缩短 (%.1f -> %.1f)，重新校准方向" % (leg_start_dist, nxt.cp_dist_m))
                    need_probe = True

        self.log("已进入打卡半径，原地停留 %.0f 秒等待系统打卡" % CP_DWELL_S)
        end = time.monotonic() + CP_DWELL_S
        while time.monotonic() < end:
            if self.wait_while_held():
                end = time.monotonic() + CP_DWELL_S
                continue
            cur = self.state()
            if cur is not last_confirm_state:
                hit, cand = self._punch_signal(cur, name, cand)
                confirm = confirm + 1 if hit else 0
                last_confirm_state = cur
            if confirm >= 2:
                self.punched = max(self.punched + 1, cur.punched)
                self.log("✔ 打卡成功（%s），累计 %d 个" % (name, self.punched))
                return True
            self.move_for(1.0)
        return False

    # ---------- 辅助操作 ----------
    def _screen_size(self, img=None):
        if img is not None:
            return img.size
        if self.reader is not None and self.reader.screen_size:
            return self.reader.screen_size
        return parse_wm_size(self.c.adb_shell("wm", "size"))

    def _tap(self, x, y, img=None):
        x, y = scale_point(self._screen_size(img), x, y)
        self.c.adb_shell("input", "tap", str(x), str(y))

    def _long_press(self, x, y, duration_ms, img=None):
        x, y = scale_point(self._screen_size(img), x, y)
        self.c.adb_shell("input", "swipe", str(x), str(y), str(x), str(y), str(duration_ms))

    def _ui_text(self, img, box):
        return " ".join(self.reader._ocr_crop(img, scale_box(img.size, box)))

    def _tap_text(self, labels, fallback, img=None, box=None):
        center = None
        if self.reader is not None:
            try:
                img = img if img is not None else self.reader.shot()
                center = self.reader.find_text_center(
                    img, labels, scale_box(img.size, box) if box else None)
            except Exception as exc:
                self.log("按钮 OCR 未能完成，按当前分辨率回退点击：%s" % exc)
        if center is not None:
            # 点击结果未知时不能重试另一个坐标，否则可能重复操作已经切换的页面。
            self.c.adb_shell("input", "tap", *(str(v) for v in center))
            return True
        self._tap(*fallback, img=img)
        return False

    def _raise_if_app_left(self, top=None):
        top = self._top_activity() if top is None else top
        if top and "com.lptiyu.tanke" not in top:
            raise RuntimeError(
                "步道乐跑已离开前台，可能已闪退回桌面/游戏中心（当前：%s）。"
                "请排查 MuMu 的 ROOT 开关与 App/Android 版本兼容性，"
                "运行 python campus_run.py --check 查看环境诊断。" % top.strip()
            )

    def _top_activity(self):
        lines = [l for l in self.c.adb_shell("dumpsys", "activity", "activities").splitlines()
                 if "topResumedActivity" in l or "mResumedActivity" in l]
        return "\n".join(lines)

    def _ensure_screen_awake(self):
        try:
            pw = self.c.adb_shell("dumpsys", "power")
            if "mWakefulness=Awake" not in pw:
                self.log("检测到模拟器屏幕未唤醒，正在唤醒屏幕…")
                self.c.adb_shell("input", "keyevent", "224")
                time.sleep(1.0)
        except Exception:
            pass

    def _launch_main_activity(self) -> str:
        """启动步道乐跑并确认进入 MainActivity（解决 SplashActivity 偶发闪退回桌面）。"""
        for launch_try in range(3):
            self.c.set_wgs84(*self.default_start)
            self.lat, self.lon = self.default_start
            self.c.adb_shell("am", "force-stop", "com.lptiyu.tanke")
            time.sleep(1.0)
            try:
                self.c.adb_shell("am", "start", "-W", "-n", "com.lptiyu.tanke/.activities.splash.SplashActivity")
            except Exception:
                self.c.adb_shell("monkey", "-p", "com.lptiyu.tanke", "-c", "android.intent.category.LAUNCHER", "1")
            ad_skipped = False
            for tick in range(16):
                time.sleep(1.5)
                top = self._top_activity()
                if is_app_activity(top, "MainActivity", "MapRunActivity"):
                    time.sleep(1.5)
                    return top
                # 若掉回桌面或未在前台，说明开屏闪退，立即重试启动
                if "com.lptiyu.tanke" not in top and tick >= 1:
                    self.log("检测到步道乐跑闪退回桌面/游戏中心；请检查 ROOT 与 App 版本（启动尝试 %d/3）。" % (launch_try + 1))
                    break
                # 若长时间停留在开屏页（广告），尝试点右上角跳过
                if is_app_activity(top, "SplashActivity") and tick >= 4 and not ad_skipped:
                    ad_skipped = True
                    self._tap_text("跳过", (960, 120))
            else:
                top = self._top_activity()
                if is_app_activity(top, "MainActivity", "MapRunActivity"):
                    return top
        self._raise_if_app_left()
        raise RuntimeError("连续 3 次启动步道乐跑均未进入 MainActivity，请检查 ROOT 与 App 版本（当前：%s）" % self._top_activity())

    def _wait_home_ready(self, timeout: float = 25.0) -> bool:
        """等待 MainActivity 首页脱离「加载中...」并渲染出「开始乐跑」按钮。"""
        if self.reader is None:
            time.sleep(3.0)
            return True
        end = time.monotonic() + timeout
        logged_loading = False
        while time.monotonic() < end:
            if not is_app_activity(self._top_activity(), "MainActivity"):
                return False
            try:
                img = self.reader.shot()
                home_txt = self._ui_text(img, (100, 700, 980, 1450))
                if "开始乐跑" in home_txt:
                    return True
                if "加载中" in home_txt and not logged_loading:
                    self.log("首页仍在「加载中...」，等待界面渲染完成…")
                    logged_loading = True
            except Exception:
                pass
            time.sleep(1.5)
        return False

    def _check_run_anomaly(self) -> str | None:
        """长时间读不到跑步数据时，检查是否弹出「跑步行为异常」等风控终止提示。"""
        self._raise_if_app_left()
        if self.reader is None:
            return None
        try:
            img = self.reader.shot()
            txt = self._ui_text(img, (60, 450, 1020, 1550))
            if "跑步行为异常" in txt or "行为异常" in txt or "已结束跑步" in txt:
                return txt
        except Exception:
            pass
        return None

    def _wait_prestart_face_verify(self):
        """开跑前若弹出人脸验证提示框，等待用户完成验证后再继续点击开始。"""
        self.log("检测到开跑前人脸验证弹窗，请在模拟器中完成人脸验证（验证完将自动继续）…")
        while True:
            time.sleep(1.5)
            top = self._top_activity()
            if is_possible_face_activity(top):
                continue
            self._raise_if_app_left(top)
            if self.reader is None:
                return
            img = self.reader.shot()
            dlg = self._ui_text(img, (50, 500, 1030, 1700))
            if is_face_verify_text(dlg):
                continue
            return

    def auto_start_if_needed(self):
        self._ensure_screen_awake()
        top = self._top_activity()
        if is_app_activity(top, "MapRunActivity"):
            if self.reader is not None:
                img = self.reader.shot()
                btns = self._ui_text(img, (150, 1740, 950, 1890))
                if "继续" in btns:
                    self.log("检测到跑步处于暂停状态，点击继续恢复记录…")
                    self._tap_text("继续", (290, 1813), img, (150, 1740, 950, 1890))
                    time.sleep(1.0)
                    return
                if "长按暂停" in btns:
                    self.log("检测到跑步正在进行中，直接接管控制…")
                    return
            self.c.set_wgs84(*self.default_start)
            self.lat, self.lon = self.default_start
            time.sleep(1.0)
            if self.reader is not None:
                img = self.reader.shot()
                dlg = self._ui_text(img, (50, 500, 1030, 1700))
                if "我知道了" in dlg:
                    self._tap_text("我知道了", (540, 1349), img)
                    time.sleep(1.0)
                elif is_face_verify_text(dlg):
                    self._wait_prestart_face_verify()
            self._tap_text(("开始乐跑", "开始"), (559, 1812), box=(150, 1740, 950, 1890))
            time.sleep(1.0)
            return

        if not is_app_activity(top, "MainActivity"):
            self.log("未在乐跑主页面，正在启动步道乐跑 App…")
            top = self._launch_main_activity()

        if is_app_activity(top, "MainActivity"):
            self.c.set_wgs84(*self.default_start)
            self.lat, self.lon = self.default_start
            self.log("检测到在乐跑首页，等待首页加载完成…")
            if not self._wait_home_ready(timeout=25.0):
                self._raise_if_app_left()
                self.log("首页按钮尚未确认，尝试切换乐跑标签页…")
            else:
                self.log("首页已就绪，正在自动进入乐跑…")
            entered = False
            for attempt in range(3):
                if not is_app_activity(self._top_activity(), "MainActivity"):
                    top = self._launch_main_activity()
                    if is_app_activity(top, "MapRunActivity"):
                        entered = True
                        break
                    self._wait_home_ready(timeout=20.0)
                # 先确保切到「乐跑」标签页，等待按钮就绪后再点击「开始乐跑」
                self._tap_text("乐跑", (540, 1833), box=(50, 1730, 1030, 1900))
                time.sleep(1.0)
                self._wait_home_ready(timeout=10.0)
                self._tap_text("开始乐跑", (540, 1209))
                time.sleep(2.0)
                if self.reader is not None:
                    img = self.reader.shot()
                    dlg = self._ui_text(img, (50, 500, 1030, 1880))
                    if "加载中" in dlg and "进入乐跑" not in dlg:
                        time.sleep(2.5)
                        img = self.reader.shot()
                        dlg = self._ui_text(img, (50, 500, 1030, 1880))
                    if "暂不开启" in dlg or "必要权限" in dlg or "重要提示" in dlg:
                        self.log("检测到权限提示弹窗，自动点击「暂不开启继续跑步」…")
                        if "重要提示" in dlg:
                            self._tap_text("暂不开启", (540, 1320), img)
                        else:
                            self._tap_text("暂不开启", (540, 1525), img)
                        time.sleep(1.2)
                        img = self.reader.shot()
                        dlg = self._ui_text(img, (50, 500, 1030, 1880))
                        if "暂不开启" in dlg or "重要提示" in dlg:
                            self._tap_text("暂不开启", (540, 1320), img)
                            time.sleep(1.2)
                            img = self.reader.shot()
                            dlg = self._ui_text(img, (50, 500, 1030, 1880))

                    if "进入乐跑" in dlg:
                        self._tap_text("进入乐跑", (690, 1775), img)
                    elif "自由跑" in dlg:
                        if self.cp_needed == 0:
                            self._tap_text(("确定", "继续"), (735, 1165), img)
                        else:
                            self._tap_text("取消", (344, 1165), img)
                            raise RuntimeError("当前不在学校规定锻炼时段（弹窗为自由跑），停止自动起跑")
                    elif "发现新版本" in dlg or "立即更新" in dlg or "版本更新" in dlg:
                        raise RuntimeError("检测到 App 版本更新弹窗（%s），请使用官方 v4.3.1 版本" % dlg[:80])
                    elif attempt < 2:
                        self._raise_if_app_left()
                        self.log("未检测到「进入乐跑」弹窗（当前OCR：%s），尝试返回消除遮挡后重试…" % (dlg[:60] or "空"))
                        self.c.adb_shell("input", "keyevent", "4")
                        time.sleep(1.5)
                        continue
                    else:
                        self._raise_if_app_left()
                        raise RuntimeError("未能触发「进入乐跑」弹窗，当前可能被弹窗/公告遮挡（OCR：%s）" % (dlg[:80] or "空"))
                else:
                    self._tap(690, 1775)
                # 等待 MapRunActivity 加载完成
                for _ in range(10):
                    time.sleep(1.0)
                    if is_app_activity(self._top_activity(), "MapRunActivity"):
                        entered = True
                        break
                if entered:
                    break
                self._raise_if_app_left()
                if attempt < 2:
                    self.log("未成功进入跑步页，返回重试一次…")
                    self.c.adb_shell("input", "keyevent", "4")
                    time.sleep(1.5)
            if not entered:
                self._raise_if_app_left()
                raise RuntimeError("点击后未能进入 MapRunActivity 跑步页")
            time.sleep(1.5)
            self._settle_start_gps(self.default_start, timeout=6.0)
            if self.reader is not None:
                img = self.reader.shot()
                dlg = self._ui_text(img, (50, 500, 1030, 1700))
                if "我知道了" in dlg:
                    self._tap_text("我知道了", (540, 1349), img)
                    time.sleep(1.0)
                elif is_face_verify_text(dlg):
                    self._wait_prestart_face_verify()
            self._tap_text(("开始乐跑", "开始"), (559, 1812), box=(150, 1740, 950, 1890))
            time.sleep(1.0)

    def auto_finish_record(self):
        self.log("正在自动长按结束跑步并保存…")
        try:
            for _ in range(2):
                self._long_press(559, 1812, 2500)
                time.sleep(1.5)
                if self.reader is None:
                    break
                img = self.reader.shot()
                btns = self._ui_text(img, (50, 1730, 1030, 1900))
                if "继续" in btns or "结束" in btns:
                    break

            for _ in range(2):
                self._long_press(792, 1812, 2600)
                time.sleep(2.0)
                top = self._top_activity()
                self._raise_if_app_left(top)
                if not is_app_activity(top, "MapRunActivity"):
                    break
                if self.reader is not None:
                    img = self.reader.shot()
                    dlg = self._ui_text(img, (150, 800, 950, 1300))
                    if "结束" in dlg or "确定" in dlg:
                        self._tap_text("确定", (735, 1165), img)
                        time.sleep(3.0)
                        break
                    btns = self._ui_text(img, (50, 1730, 1030, 1900))
                    if "结束" not in btns and "继续" not in btns:
                        break
            else:
                time.sleep(2.0)
            top = self._top_activity()
            self._raise_if_app_left(top)
            if not top or is_app_activity(top, "MapRunActivity"):
                raise RuntimeError("尚未确认退出跑步页，请在 App 检查结束按钮与保存状态")
            try:
                if self.reader is not None:
                    self.reader.shot().save(os.path.join(os.path.dirname(os.path.abspath(__file__)), "last_run_finish.png"))
            except Exception:
                pass
            self.log("已退出跑步页，请在 App 成绩页面核对保存结果。")
            return True
        except Exception as exc:
            self.log("自动结束失败，请手动在手机上长按结束：%s" % exc)
            return False

    # ---------- 主循环 ----------
    def run(self):
        try:
            self._run()
        finally:
            self.feeder.stop()
            if self.watcher is not None:
                self.watcher.stop()

    def _run(self):
        if self.auto_start:
            self.auto_start_if_needed()
        if self.watcher is not None:
            self.watcher.start()
        self.log("等待 App 开始记录（请在乐跑点「开始乐跑」）…")
        next_diagnostic = time.monotonic() + 12.0
        waiting_hold_logged = None
        while True:
            st = self.state()
            hold = self._current_hold_reason()
            if hold == "face":
                if waiting_hold_logged != "face":
                    self.log("检测到开跑前人脸验证，请先完成人脸验证…")
                    waiting_hold_logged = "face"
                time.sleep(0.5)
                continue
            if hold == "paused" or (st is not None and st.paused):
                if waiting_hold_logged != "paused":
                    self.log("检测到跑步当前处于暂停状态，请先点击「继续」恢复跑步…")
                    waiting_hold_logged = "paused"
                time.sleep(0.5)
                continue
            waiting_hold_logged = None
            if st is not None and st.elapsed_s >= 1:
                break
            if self.watcher is not None and self.watcher.fatal:
                raise RuntimeError("界面读取失败：%s" % self.watcher.fatal)
            if time.monotonic() >= next_diagnostic:
                self._check_run_anomaly()
                next_diagnostic = time.monotonic() + 12.0
            time.sleep(0.5)

        self.log("记录已开始：%s" % st)
        self.log("目标配速 %d'%02d\"/km，目标里程 %.2f km，需打卡 %d 个" % (
            self.target_pace_s // 60, self.target_pace_s % 60,
            self.target_km, self.cp_needed))
        self.last = time.monotonic()
        self.feeder.start()
        none_since = None
        try:
            while True:
                if self.wait_while_held():
                    none_since = None
                    continue
                st = self.state()
                if self.wait_while_held():
                    none_since = None
                    continue
                confirmed = self.finish_confirmation.confirmed_for(st)
                if st is None:
                    now = time.monotonic()
                    if none_since is None:
                        none_since = now
                    elif now - none_since >= 12.0:
                        anomaly = self._check_run_anomaly()
                        if anomaly:
                            raise RuntimeError(
                                "检测到 App 弹出异常终止提示（%s）。请运行 `python campus_run.py --check` 检查模拟器环境、"
                                "Android 12 版本、ROOT/模拟定位开关及加速度计步频注入状态。" % anomaly[:80]
                            )
                        none_since = now
                    self.move_for(2.0, control=False)
                    continue
                none_since = None

                if st.punched > self.punched:
                    self.punched = st.punched
                self.update_speed(st)
                if st.cp_dist_m is not None and self.punched < self.cp_needed:
                    if self.go_to_checkpoint(st):
                        continue

                if confirmed:
                    pace = st.avg_pace_s
                    if pace is not None:
                        if pace > PACE_MAX_S - 30:  # 大于 7'30"/km，偏慢
                            self.log("里程已达标但均速偏慢 (当前 %d'%02d\"/km)，正在加速拉低平均配速…" % (pace // 60, pace % 60))
                            self.v = V_MAX
                            self.cruise(25.0)
                            continue
                        elif pace < PACE_MIN_S + 20:  # 小于 3'20"/km，偏快
                            self.log("里程已达标但均速偏快 (当前 %d'%02d\"/km)，正在减速稳定配速…" % (pace // 60, pace % 60))
                            self.v = V_MIN
                            self.cruise(25.0)
                            continue
                    self.log("✔ 打卡点数已满 (%d/%d)、里程达标 (%.2fkm)、平均配速在合格区间！" % (
                        self.punched, self.cp_needed, st.distance_m / 1000.0))
                    break
                if st.distance_m >= max(9900, self.target_km * 1000 + 100):
                    raise RuntimeError("已到里程上限但尚未连续两次确认打卡与里程达标，停止自动控制，请在 App 核对记录。")

                self.log(str(st))
                self.cruise(8.0)
        finally:
            self.feeder.stop()
            if self.watcher is not None:
                self.watcher.stop()

        st = self.state() or st
        self.log("=" * 46)
        self.log("收尾状态：%s" % st)
        pace = st.avg_pace_s
        if pace:
            self.log("平均配速：%d'%02d\"" % (pace // 60, pace % 60))
        if self.auto_finish:
            self.auto_finish_record()
        else:
            self.log("里程与打卡点已满足规则，请回到 App 长按结束记录（本脚本不代按）。")


def _acquire_run_lock(vm_index=None, lock_dir=None):
    base_dir = lock_dir or os.path.dirname(os.path.abspath(__file__))
    lock_name = "campus_run.lock" if vm_index is None else ("campus_run_vm%d.lock" % int(vm_index))
    lock_path = os.path.join(base_dir, lock_name)
    fh = open(lock_path, "a+", encoding="utf-8")
    try:
        if sys.platform == "win32":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        fh.seek(0)
        fh.truncate()
        fh.write("%d\n" % os.getpid())
        fh.flush()
    except OSError:
        holder = ""
        try:
            fh.seek(0)
            holder = fh.read().strip()
        except OSError:
            pass
        finally:
            fh.close()
        target = ("实例 #%d 的 " % int(vm_index)) if vm_index is not None else ""
        raise RuntimeError("已有另一份%scampus_run.py 正在运行 (PID=%s)，已阻止重复启动" % (target, holder or "unknown"))
    return fh


def _parse_vm_info(raw: str, vm_index: int) -> dict:
    """兼容 MuMuManager.exe info 返回的单对象、字典映射或列表结构。"""
    data = json.loads(raw)
    if isinstance(data, list):
        for item in data:
            if str(item.get("index")) == str(vm_index):
                return item
        return data[0] if data else {}
    if isinstance(data, dict) and "index" not in data:
        return data.get(str(vm_index), {})
    return data if isinstance(data, dict) else {}


def _android_major_version(ver_str: str) -> int | None:
    try:
        return int(str(ver_str).strip().split(".")[0])
    except Exception:
        return None


def _version_tuple(ver_str: str) -> tuple[int, ...] | None:
    nums = re.findall(r"\d+", str(ver_str or ""))
    return tuple(int(n) for n in nums[:3]) if nums else None


def _parse_accel_magnitudes(sensors_dump: str) -> list[float]:
    """从 dumpsys sensorservice 中提取 3-axis Accelerometer 最近事件的合加速度幅值列表 (m/s^2)。"""
    if not sensors_dump:
        return []
    m = re.search(r"accelerometer[^\n]*last\s+\d+\s+events[^\n]*\n", sensors_dump, re.I)
    if not m:
        return []
    mags: list[float] = []
    for line in sensors_dump[m.end():].splitlines():
        if not line.strip():
            break
        ev = re.search(r"\)\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)", line)
        if not ev:
            if mags or not line.startswith(("\t", " ")):
                break
            continue
        x, y, z = float(ev.group(1)), float(ev.group(2)), float(ev.group(3))
        mags.append(math.sqrt(x * x + y * y + z * z))
    return mags


def run_preflight_check(client, vm_index: int = 0, log=lambda s: print(s, flush=True)) -> dict:
    """启动前环境与设备特征自检（Android 版本、App 版本、ROOT、模拟定位、传感器、设备指纹）。"""
    warnings: list[str] = []
    errors: list[str] = []
    info: dict = {"vm_index": vm_index}

    try:
        release = client.adb_shell("getprop", "ro.build.version.release").strip()
    except Exception as exc:
        err = f"无法通过 ADB 连接到 MuMu 实例 #{vm_index}（{exc}），请确认该实例已启动完成。"
        log("=" * 56)
        log(f"[错误] {err}")
        log("=" * 56)
        return {"ok": False, "warnings": [], "errors": [err], "info": info}

    def _safe_shell(*cmd_args) -> str:
        try:
            return client.adb_shell(*cmd_args).strip()
        except Exception:
            return ""

    try:
        width, height = parse_wm_size(_safe_shell("wm", "size"))
        info["screen_size"] = (width, height)
        info["portrait"] = height > width
        if height <= width:
            errors.append(f"当前屏幕为横屏或方屏 {width}×{height}，请将 MuMu 切换为手机竖屏后重试。")
        elif not 1.4 <= height / width <= 2.5:
            warnings.append(f"屏幕比例异常 {width}×{height}（高宽比 {height / width:.2f}），"
                            "请检查页面是否完整显示；建议采用 720×1280、1080×1920 或 1080×2340 竖屏。")
        # wm size 描述的是自然/覆盖尺寸；运行时旋转还需读取显示方向。
        display = _safe_shell("dumpsys", "input")
        rotation = re.search(r"SurfaceOrientation:\s*([0-3])", display)
        if rotation and int(rotation[1]) % 2 and height > width:
            info["portrait"] = False
            errors.append("屏幕当前已旋转为横屏（SurfaceOrientation），请关闭自动旋转并恢复竖屏。")
    except ValueError:
        errors.append("无法读取屏幕分辨率（adb shell wm size），请检查模拟器连接和屏幕设置。")

    sdk_raw = _safe_shell("getprop", "ro.build.version.sdk")
    sdk = int(sdk_raw) if sdk_raw.isdigit() else None
    abi = _safe_shell("getprop", "ro.product.cpu.abilist")
    brand = _safe_shell("getprop", "ro.product.brand")
    model = _safe_shell("getprop", "ro.product.model")
    hardware = _safe_shell("getprop", "ro.hardware")
    fingerprint = _safe_shell("getprop", "ro.build.fingerprint")
    qemu = _safe_shell("getprop", "ro.kernel.qemu")
    debuggable = _safe_shell("getprop", "ro.debuggable")
    android_id = _safe_shell("settings", "get", "secure", "android_id")
    su_path = _safe_shell("which", "su")
    mock_setting = _safe_shell("settings", "get", "secure", "mock_location")
    mock_ops = _safe_shell("cmd", "appops", "query-op", "--user", "0", "MOCK_LOCATION", "allow")
    sensors_dump = _safe_shell("dumpsys", "sensorservice")
    pkg_dump = _safe_shell("dumpsys", "package", "com.lptiyu.tanke")

    ver_m = re.search(r"versionName=([^\s]+)", pkg_dump)
    code_m = re.search(r"versionCode=(\d+)", pkg_dump)
    app_ver = ver_m.group(1) if ver_m else None
    app_code = int(code_m.group(1)) if code_m else None
    has_accel = "accelerometer" in sensors_dump.lower()
    shake_accel_ok: bool | None = None
    accel_peak: float | None = None
    accel_spread: float | None = None
    shake_err: str | None = None
    if has_accel and callable(getattr(client, "shake", None)):
        before_mags = _parse_accel_magnitudes(sensors_dump)
        try:
            client.shake()
        except Exception as exc:
            shake_err = str(exc)
            shake_accel_ok = False
        if shake_err is None and before_mags:
            time.sleep(0.45)
            after_dump = _safe_shell("dumpsys", "sensorservice")
            after_mags = _parse_accel_magnitudes(after_dump)
            if len(after_mags) >= 5:
                accel_peak = max(after_mags)
                accel_spread = accel_peak - min(after_mags)
                shake_accel_ok = (accel_spread >= 1.5) or (accel_peak >= 13.0)

    try:
        loc_on = client.location_enabled()
    except Exception:
        loc_on = None

    info.update({
        "android": release,
        "sdk": sdk,
        "abi": abi,
        "brand": brand,
        "model": model,
        "hardware": hardware,
        "fingerprint": fingerprint,
        "android_id_present": bool(android_id and android_id.lower() != "null"),
        "app_version": app_ver,
        "app_version_code": app_code,
        "root_detected": bool(su_path) or debuggable == "1",
        "mock_location_active": mock_setting == "1" or (
            bool(mock_ops) and "no operations" not in mock_ops.lower() and "error" not in mock_ops.lower()
        ),
        "has_accelerometer": has_accel,
        "shake_accel_ok": shake_accel_ok,
        "accel_peak_ms2": round(accel_peak, 2) if accel_peak is not None else None,
        "accel_spread_ms2": round(accel_spread, 2) if accel_spread is not None else None,
        "location_enabled": loc_on,
    })

    if sdk is not None and sdk >= 35:
        warnings.append(
            f"当前系统为 Android {release} (API {sdk})：官方包易因 ART ABI 变更闪退或触发更高风控，"
            f"强烈建议切换为 MuMu Android 12 实例。"
        )

    if not app_ver:
        errors.append("未检测到步道乐跑 (com.lptiyu.tanke)，请在 MuMu Android 12 实例中安装官方 v4.3.1。")
    else:
        vt = _version_tuple(app_ver)
        if (app_code is not None and app_code >= 233) or (vt is not None and vt >= (4, 3, 3)):
            warnings.append(
                f"检测到步道乐跑 v{app_ver} (versionCode={app_code})：4.3.3+ 新增 libkadp.so 壳与 KwProtectSDK "
                f"模拟器检测（UniverseSecNo2 -> SIGKILL），即使在 Android 12 + DirectX + 关闭 ROOT 下官方原版也会闪退！"
                f"建议卸载后安装官方历史版本 v4.3.1 (versionCode=231)。"
            )
        elif (app_code is not None and app_code <= 226) or (vt is not None and vt <= (4, 2, 6)):
            warnings.append(
                f"检测到步道乐跑旧版 v{app_ver} (versionCode={app_code})：服务端已强制弹窗要求更新，"
                f"建议安装官方 v4.3.1 (versionCode=231)。"
            )

    if info["root_detected"]:
        warnings.append("检测到 ROOT 或调试模式（su/ro.debuggable=1），易触发风控或闪退，请在 MuMu 设置中关闭 ROOT。")

    if info["mock_location_active"]:
        warnings.append(
            "检测到系统启用了模拟定位（Mock Location / addTestProvider）：定位会携带 isFromMockProvider 标记，"
            "极易在跑步数分钟后触发「跑步行为异常」。请关闭第三方模拟定位，仅使用本项目 MuMu 网关定位 + 步频脉冲。"
        )

    emu_tokens = ("generic", "goldfish", "ranchu", "vbox", "sdk_gphone", "emulator", "test-keys")
    fp_blob = f"{brand} {model} {hardware} {fingerprint}".lower()
    if qemu == "1" or any(tok in fp_blob for tok in emu_tokens) or not info["android_id_present"]:
        warnings.append(
            f"设备特征疑似暴露模拟器标识（brand={brand!r}, model={model!r}, hw={hardware!r}, qemu={qemu!r}），"
            f"建议在 MuMu 设备设置中选择常见真机型号并生成随机 IMEI。"
        )

    if not has_accel:
        warnings.append(
            "未检测到加速度计传感器（TYPE_ACCELEROMETER）：步数为 0 / MAD 静止会触发「跑步行为异常」，"
            "请确认模拟器传感器正常并保持 StepFeeder 摇一摇步频注入开启。"
        )
    elif shake_err is not None:
        errors.append(
            f"摇一摇指令下发失败（{shake_err}）：无法注入加速度计步频脉冲，请检查 MuMu 网关或重启实例 #{vm_index}。"
        )
    elif shake_accel_ok is False:
        errors.append(
            f"摇一摇未触发加速度计脉冲（峰值 {accel_peak:.2f} m/s²，波动 {accel_spread:.2f} m/s²，传感器持续静止）："
            f"继续跑步极易被判定「跑步行为异常」，请在 MuMu 多开器重启实例 #{vm_index} 后再自检。"
        )

    if loc_on is False:
        warnings.append("模拟器定位总开关未开启（脚本运行前将自动尝试开启）。")

    log("=" * 56)
    log(
        f"[自检] 实例 #{vm_index} | Android {release or '?'} (API {sdk or '?'}) | "
        f"步道乐跑 {app_ver or '未安装'} (code={app_code or '?'})"
    )
    if info.get("screen_size"):
        log("[自检] 屏幕：%d×%d | %s" % (*info["screen_size"], "竖屏" if info["portrait"] else "横屏/方屏"))
    if not has_accel:
        accel_label = "异常"
    elif shake_accel_ok is True and accel_peak is not None:
        accel_label = f"正常(摇一摇峰值 {accel_peak:.1f} m/s²)"
    elif shake_accel_ok is False:
        accel_label = "静止无脉冲(异常)"
    else:
        accel_label = "正常(待跑步页采样)"
    log(
        f"[自检] 机型: {brand or '?'} {model or '?'} | ROOT: {'是' if info['root_detected'] else '否'} | "
        f"Mock定位: {'是' if info['mock_location_active'] else '否'} | "
        f"加速度计: {accel_label} | GPS开关: {'开' if loc_on else '关'}"
    )
    for err in errors:
        log(f"[错误] {err}")
    for w in warnings:
        log(f"[警告] {w}")
    if not errors and not warnings:
        log("[自检] ✔ 全部关键项通过（Android 12 + v4.3.1 + 无ROOT + 无Mock标记 + 传感器正常）")
    log("=" * 56)
    return {"ok": len(errors) == 0, "warnings": warnings, "errors": errors, "info": info}


def build_parser():
    ap = argparse.ArgumentParser(description="校园定向打卡 + 配速闭环")
    ap.add_argument("--config", help="读取 JSON 配置；默认读取当前目录的 config.json，CLI 优先")
    ap.add_argument("--init-config", action="store_true", help="交互生成本地配置后退出，不启动模拟器")
    ap.add_argument("--pace", type=float, default=6.0, help="目标平均配速，分钟/公里（默认 6.0）")
    ap.add_argument("--km", type=float, default=2.05, help="目标里程（默认 2.05）")
    ap.add_argument("--cps", type=int, default=2, help="需要完成的打卡点数（默认 2）")
    ap.add_argument("--auto-start", action=argparse.BooleanOptionalAction, default=False,
                    help="若在首页则自动点击开始乐跑（--no-auto-start 可覆盖配置）")
    ap.add_argument("--auto-finish", action=argparse.BooleanOptionalAction, default=False,
                    help="达标后自动长按结束并保存（--no-auto-finish 可覆盖配置）")
    ap.add_argument("--start-lat", type=float, default=None, help="起始点纬度（WGS-84，默认读环境变量 LEPAO_START_LAT 或内置示例）")
    ap.add_argument("--start-lon", type=float, default=None, help="起始点经度（WGS-84，默认读环境变量 LEPAO_START_LON 或内置示例）")
    ap.add_argument("--track-file", default=None, help="自定义轨迹 JSON 文件路径（支持 6 点标准操场或沿马路任意点数折线）")
    ap.add_argument("--track-coord", default="gcj02", choices=("gcj02", "wgs84", "bd09"),
                    help="跑道坐标文件的坐标系（默认 gcj02；JSON 内含 coord_system 时优先生效）")
    ap.add_argument("--track-mode", default=None, choices=("stadium", "polyline"),
                    help="轨迹模式：stadium=标准 6 点操场椭圆，polyline=严格沿马路/自定义点序（不拟合椭圆）")
    ap.add_argument("--track-loop", default=None, choices=("closed", "back_and_forth"),
                    help="polyline 模式循环方式：closed=首尾闭合环形，back_and_forth=沿单条马路往返折返")
    ap.add_argument("--fixed-start", action=argparse.BooleanOptionalAction, default=None,
                    help="固定从起跑点（track.json 第 1 点）开始，不再每次随机选起点（polyline 模式默认已开启）")
    ap.add_argument("--offset-north", type=float, default=0.0, help="定位微调：向北偏移米数（负数为向南，默认 0）")
    ap.add_argument("--offset-east", type=float, default=0.0, help="定位微调：向东偏移米数（负数为向西，默认 0）")
    ap.add_argument("--mumu-coord", default="bd09", choices=("bd09", "gcj02", "wgs84"),
                    help="MuMu 模拟器虚拟定位底层坐标系（默认 bd09；若老版本偏差约数百米可试 gcj02/wgs84）")
    ap.add_argument("--vm-index", type=int, default=None, help="MuMu 模拟器多开实例编号（默认读环境变量 MUMU_VM_INDEX，未设置则为 0）")
    ap.add_argument("--mumu-dir", default=None, help="手动指定 MuMu 模拟器安装根目录（等价设置环境变量 MUMU_HOME）")
    ap.add_argument("--face-action", default="pause", choices=("pause", "slow"),
                    help="检测到人脸验证时的运动策略：pause=停止摇一摇并暂停移动（默认），slow=停止摇一摇并极低速微移")
    ap.add_argument("--check", action="store_true", help="仅执行启动前环境与设备特征自检，不启动跑步")
    ap.add_argument("--skip-check", action="store_true", help="跳过启动前环境与设备特征自检")
    return ap


_CONFIG_KEY_HINTS = {
    "mode": "track_mode",
    "loop": "track_loop",
    "coord_system": "track_coord",
    "offset_north_m": "offset_north",
    "offset_east_m": "offset_east",
}


def _validate_config(data, parser, config_path):
    if not isinstance(data, dict):
        parser.error("配置文件顶层必须是 JSON 对象")
    actions = {a.dest: a for a in parser._actions
               if a.dest not in ("help", "config", "init_config", "check", "skip_check")}
    for key, value in data.items():
        if key not in actions:
            hint = _CONFIG_KEY_HINTS.get(key)
            if hint:
                parser.error("未知配置项：%s（config.json 中请改写为 %s；%s 仅用于 track.json）" % (key, hint, key))
            parser.error("未知配置项：%s" % key)
        action = actions[key]
        if value is None and action.default is None:
            continue
        if isinstance(action, argparse.BooleanOptionalAction):
            valid = type(value) is bool
        elif action.type is int:
            valid = type(value) is int
        elif action.type is float:
            valid = type(value) in (int, float) and math.isfinite(value)
        else:
            valid = isinstance(value, str) and bool(value.strip())
        if not valid or (action.choices is not None and value not in action.choices):
            parser.error("配置项 %s 的类型或取值无效：%r" % (key, value))
        if key in ("track_file", "mumu_dir") and value:
            path = Path(value).expanduser()
            data[key] = str(path if path.is_absolute() else config_path.parent / path)
    return data


def parse_args(argv=None):
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--help" in argv or "-h" in argv:
        return parser.parse_args(argv)
    locator = argparse.ArgumentParser(add_help=False)
    locator.add_argument("--config")
    locator.add_argument("--init-config", action="store_true")
    location, _ = locator.parse_known_args(argv)
    path = Path(location.config or "config.json").resolve()
    if not location.init_config and (location.config is not None or path.exists()):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError) as exc:
            parser.error("无法读取配置 %s：%s" % (path, exc))
        parser.set_defaults(**_validate_config(data, parser, path))
    args = parser.parse_args(argv)
    for key in ("pace", "km"):
        value = getattr(args, key)
        if not math.isfinite(value) or value <= 0:
            parser.error("--%s 必须为有限正数" % key)
    for key in ("vm_index", "cps"):
        value = getattr(args, key)
        if value is not None and value < 0:
            parser.error("--%s 不能为负数" % key.replace("_", "-"))
    for key in ("start_lat", "start_lon", "offset_north", "offset_east"):
        value = getattr(args, key)
        if value is not None and not math.isfinite(value):
            parser.error("--%s 必须为有限数值" % key.replace("_", "-"))
    if args.start_lat is not None and not -90 <= args.start_lat <= 90:
        parser.error("纬度必须在 -90～90 之间，请检查经纬度是否填反（先纬度，后经度）")
    if args.start_lon is not None and not -180 <= args.start_lon <= 180:
        parser.error("经度必须在 -180～180 之间")
    return args


def init_config(path="config.json", input_fn=input, log=print):
    """交互创建本地配置，使用独占写入以保护已有个人参数。"""
    target = Path(path).resolve()
    if target.exists():
        raise ValueError("配置已存在：%s；请编辑此文件或用 --config 指定新路径。" % target)
    data = json.loads(Path(_ROOT, "config.example.json").read_text(encoding="utf-8"))
    prompts = [
        ("vm_index", "MuMu 实例编号", int),
        ("mumu_dir", "MuMu 安装目录（回车自动发现）", str),
        ("pace", "配速（分钟/公里）", float),
        ("km", "目标公里数", float),
        ("cps", "打卡点数（纯轨迹跑填 0）", int),
        ("track_file", "轨迹 JSON 路径（回车使用起点坐标）", str),
    ]
    for key, label, cast in prompts:
        answer = input_fn("%s [%s]：" % (label, data[key] if data[key] is not None else "")).strip()
        if answer:
            data[key] = cast(answer)
    if not data["track_file"]:
        for key, label in (("start_lat", "起点纬度 WGS-84"), ("start_lon", "起点经度 WGS-84")):
            data[key] = float(input_fn("%s：" % label).strip())
    parser = build_parser()
    validated = _validate_config(dict(data), parser, target)
    # 同时使用 CLI 的范围校验；此时尚未写入文件，也未接触模拟器。
    validation_args = []
    for key in ("vm_index", "pace", "km", "cps", "start_lat", "start_lon"):
        if validated[key] is not None:
            validation_args.extend(["--" + key.replace("_", "-"), str(validated[key])])
    parse_args(["--init-config", *validation_args])
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    log("已创建 %s。先运行 python campus_run.py --config \"%s\" --check。" % (target, target))
    return target


def main():
    args = parse_args()
    if args.init_config:
        init_config(args.config or "config.json")
        return

    if args.mumu_dir:
        os.environ["MUMU_HOME"] = args.mumu_dir

    track_cfg = load_track_config(
        args.track_file,
        coord_system=args.track_coord,
        mode=args.track_mode,
        loop=args.track_loop,
        fixed_start=args.fixed_start,
    ) if args.track_file else None
    vm_index = args.vm_index if args.vm_index is not None else int(os.environ.get("MUMU_VM_INDEX", "0"))
    os.environ["MUMU_VM_INDEX"] = str(vm_index)
    _lock_fh = None if args.check else _acquire_run_lock(vm_index)

    disc = discover_mumu()
    manager = disc.get("manager") or (MANAGER if os.path.exists(MANAGER) else None)

    # 1. 检测实例版本并确保模拟器已启动
    adb_host = "127.0.0.1"
    adb_port = 16384 + vm_index * 32
    if manager:
        try:
            chk = subprocess.run([manager, "info", "-v", str(vm_index)], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=15)
            info = _parse_vm_info(chk.stdout, vm_index)
            android_ver = str(info.get("android_version") or "").strip()
            major = _android_major_version(android_ver)
            if major is not None and major >= 15:
                print(
                    f"[警告] 当前 MuMu 实例 #{vm_index} 的系统版本为 Android {android_ver}。\n"
                    f"       官方版步道乐跑在 Android 15 上因加固壳 ART ABI 变更极易闪退！\n"
                    f"       强烈建议在 MuMu 多开器中新建 Android 12 实例（关闭 ROOT），并通过 --vm-index <编号> 指定该实例。",
                    flush=True,
                )
            adb_host = info.get("adb_host_ip") or adb_host
            adb_port = info.get("adb_port") or adb_port
            if not info.get("is_android_started"):
                ver_label = f"Android {android_ver}" if android_ver else "Android"
                if not info.get("is_process_started"):
                    print(f"正在唤醒 MuMu 模拟器实例 #{vm_index} ({ver_label})…", flush=True)
                    subprocess.run([manager, "control", "-v", str(vm_index), "launch"], capture_output=True, timeout=30)
                else:
                    print(f"MuMu 模拟器实例 #{vm_index} ({ver_label}) 正在启动中，等待就绪…", flush=True)
                for _ in range(60):
                    time.sleep(2)
                    chk = subprocess.run([manager, "info", "-v", str(vm_index)], capture_output=True, text=True,
                                         encoding="utf-8", errors="replace", timeout=15)
                    info = _parse_vm_info(chk.stdout, vm_index)
                    if info.get("is_android_started"):
                        adb_host = info.get("adb_host_ip") or adb_host
                        adb_port = info.get("adb_port") or adb_port
                        break
                time.sleep(3)
        except Exception as exc:
            print(f"[提示] 查询或唤醒 MuMu 实例 #{vm_index} 异常：{exc}", flush=True)

    # 2. 确保 ADB 已连接且系统启动完成
    adb_bin = disc.get("adb")
    serial = f"{adb_host}:{adb_port}"
    if adb_bin:
        for _ in range(30):
            try:
                subprocess.run([adb_bin, "connect", serial], capture_output=True, timeout=15)
                boot = subprocess.run([adb_bin, "-s", serial, "shell", "getprop", "sys.boot_completed"],
                                      capture_output=True, text=True, timeout=15)
                if boot.stdout.strip() == "1":
                    break
            except (subprocess.TimeoutExpired, Exception):
                pass
            time.sleep(2)

    client = MuMuLocationClient(vm_index=vm_index, manager_path=manager, adb_path=adb_bin, mumu_coord=args.mumu_coord)
    off_n = args.offset_north + (track_cfg["offset_north_m"] if track_cfg else 0.0)
    off_e = args.offset_east + (track_cfg["offset_east_m"] if track_cfg else 0.0)
    if off_n != 0.0 or off_e != 0.0:
        ref_lat = (track_cfg["raw_first_wgs"][0] if track_cfg else (args.start_lat or 31.64))
        client.set_offset_meters(off_n, off_e, ref_lat=ref_lat)
        print(f"[定位补偿] 已应用位置微调：北 {off_n:+.1f}m，东 {off_e:+.1f}m（模拟器坐标系：{args.mumu_coord}）", flush=True)
    if args.check:
        res = run_preflight_check(client, vm_index=vm_index)
        raise SystemExit(0 if res["ok"] else 1)
    if not args.skip_check:
        res = run_preflight_check(client, vm_index=vm_index)
        if not res["ok"]:
            raise RuntimeError("启动前自检未通过：%s" % "；".join(res["errors"]))
    client.ensure_gps_enabled()
    runner = CampusRunner(client, args.pace, args.km, args.cps,
                          auto_start=args.auto_start, auto_finish=args.auto_finish,
                          start_lat=args.start_lat, start_lon=args.start_lon,
                          adb_serial=serial, track_config=track_cfg,
                          fixed_start=args.fixed_start,
                          face_action=args.face_action)
    try:
        runner.run()
    except KeyboardInterrupt:
        runner.feeder.stop()
        if runner.watcher:
            runner.watcher.stop()
        print("\n已中断，定位停留在当前位置。")
    finally:
        if _lock_fh is not None:
            try:
                _lock_fh.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
