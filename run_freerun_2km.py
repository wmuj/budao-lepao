# -*- coding: utf-8 -*-
"""步道乐跑 · 自由跑 2 公里（支持自定义 6 点标准操场，自动归一化点序与起跑 GPS 归位）。"""
import argparse
import math
import os
import random
import subprocess
import sys
import time

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
for _extra in (os.path.join(_ROOT, "assistant"), os.path.join(_ROOT, "assistant", "src")):
    if _extra not in sys.path:
        sys.path.append(_extra)

from lepao.geo import haversine, offset_meters
from lepao.mumu import MuMuLocationClient, discover_mumu
from lepao.routes import (
    PreparedRoute,
    StadiumBand,
    build_polyline_route,
    convert_anchors_to_wgs84,
    load_track_config,
    make_plan,
    nearest_band_phase,
)
from lepao.sensors import StepFeeder

DEFAULT_PTS_GCJ = [
    [31.638375, 118.901398],
    [31.637982, 118.901982],
    [31.637124, 118.901982],
    [31.636731, 118.901398],
    [31.637124, 118.900813],
    [31.637982, 118.900813],
]


def _settle_start_gps(client, start_pos, timeout=12.0, tol_m=15.0):
    """反复下发起点坐标并回读 GPS，确保起跑前脱离 MuMu 旧缓存坐标，消除首段大斜线。"""
    deadline = time.monotonic() + timeout
    last_dist = None
    while time.monotonic() < deadline:
        client.set_wgs84(*start_pos)
        try:
            fix = client.gps_status().get("location")
            if fix:
                last_dist = haversine(fix[0], fix[1], start_pos[0], start_pos[1])
                if last_dist <= tol_m:
                    return True, last_dist
        except Exception:
            pass
        time.sleep(0.8)
    return False, last_dist


def main():
    ap = argparse.ArgumentParser(description="步道乐跑 · 自定义跑道/马路自由跑")
    ap.add_argument("--vm-index", type=int, default=None, help="MuMu 多开实例编号（默认读 MUMU_VM_INDEX 或 0）")
    ap.add_argument("--mumu-dir", default=None, help="手动指定 MuMu 安装根目录（等价 MUMU_HOME）")
    ap.add_argument("--track-file", default=None, help="自定义轨迹 JSON 文件路径（支持操场 6 点或沿马路任意点数折线）")
    ap.add_argument("--coord-system", default="gcj02", choices=("gcj02", "wgs84", "bd09"),
                    help="轨迹坐标坐标系（默认 gcj02；JSON 内有 coord_system 时优先采用）")
    ap.add_argument("--track-mode", default=None, choices=("stadium", "polyline"),
                    help="轨迹模式：stadium=标准 6 点操场，polyline=严格沿马路/自定义点序")
    ap.add_argument("--track-loop", default=None, choices=("closed", "back_and_forth"),
                    help="polyline 循环方式：closed=首尾闭合环形，back_and_forth=沿单条马路往返折返")
    ap.add_argument("--fixed-start", action="store_true", help="固定从起跑点（第 1 点）起跑，不随机抽起点")
    ap.add_argument("--offset-north", type=float, default=0.0, help="位置微调：向北偏移米数（负数为向南）")
    ap.add_argument("--offset-east", type=float, default=0.0, help="位置微调：向东偏移米数（负数为向西）")
    ap.add_argument("--mumu-coord", default="bd09", choices=("bd09", "gcj02", "wgs84"),
                    help="MuMu 底层虚拟定位坐标系（默认 bd09）")
    ap.add_argument("--km", type=float, default=2.10, help="目标里程，公里（默认 2.10）")
    ap.add_argument("--pace", type=float, default=5.35, help="目标配速，分钟/公里（默认 5.35，即约 5'21\"/km）")
    args = ap.parse_args()

    if args.mumu_dir:
        os.environ["MUMU_HOME"] = args.mumu_dir
    vm_index = args.vm_index if args.vm_index is not None else int(os.environ.get("MUMU_VM_INDEX", "0"))
    os.environ["MUMU_VM_INDEX"] = str(vm_index)

    print("=" * 50, flush=True)
    print("      步道乐跑 · 自由跑轨迹闭环程序", flush=True)
    print("=" * 50, flush=True)

    disc = discover_mumu()
    client = MuMuLocationClient(vm_index=vm_index, manager_path=disc.get("manager"),
                                adb_path=disc.get("adb"), mumu_coord=args.mumu_coord)
    client.ensure_gps_enabled()

    target_dist_m = max(100.0, args.km * 1000.0)
    # 1. 加载轨迹：支持标准 6 点操场 (stadium) 与严格沿马路折线 (polyline)
    if args.track_file:
        cfg = load_track_config(
            args.track_file,
            coord_system=args.coord_system,
            mode=args.track_mode,
            loop=args.track_loop,
            fixed_start=True if args.fixed_start else None,
        )
    else:
        pts_wgs = convert_anchors_to_wgs84(DEFAULT_PTS_GCJ, coord_system="gcj02")
        cfg = {
            "mode": "stadium",
            "points_wgs": pts_wgs,
            "raw_first_wgs": pts_wgs[0],
            "fixed_start": bool(args.fixed_start),
            "offset_north_m": 0.0,
            "offset_east_m": 0.0,
        }

    off_n = args.offset_north + cfg.get("offset_north_m", 0.0)
    off_e = args.offset_east + cfg.get("offset_east_m", 0.0)
    if off_n != 0.0 or off_e != 0.0:
        client.set_offset_meters(off_n, off_e, ref_lat=cfg["raw_first_wgs"][0])
        print(f"[定位补偿] 已应用位置微调：北 {off_n:+.1f}m，东 {off_e:+.1f}m（模拟器坐标系：{args.mumu_coord}）", flush=True)

    if cfg["mode"] == "polyline":
        route = build_polyline_route(
            cfg["points_wgs"],
            loop=cfg.get("loop", "closed"),
            corner_radius_m=cfg.get("corner_radius_m", 2.5),
        )
        start_offset = 0.0 if cfg["fixed_start"] else random.SystemRandom().uniform(0.0, route.length)
        print(f"[1/4] 马路折线轨迹已就绪：{len(cfg['points_wgs'])} 点 | 单圈 {route.length:.1f}m | 循环={route.loop_type}", flush=True)
    else:
        band = StadiumBand(cfg["points_wgs"])
        laps = max(2.0, math.ceil((target_dist_m + 500.0) / band.perimeter))
        fixed_phase = nearest_band_phase(band, cfg["raw_first_wgs"]) if cfg["fixed_start"] else None
        plan = make_plan(band, laps=laps, fixed_phase_m=fixed_phase)
        route = PreparedRoute(band, plan)
        start_offset = 0.0
        print(f"[1/4] 操场跑道已就绪：单圈 {band.perimeter:.1f}m | 主轴方位 {band.axis_bearing_deg:.1f}°（已自动归一化点序）", flush=True)

    # 2. 提前下发起点并等待 GPS 收敛，防止首段从缓存坐标拉出大斜线
    start_pos = route.position_at(start_offset)
    ok_fix, err_m = _settle_start_gps(client, start_pos, timeout=10.0)
    fix_msg = f"已收敛 (偏差 {err_m:.1f}m)" if ok_fix and err_m is not None else "已预下发（将在进图后二次锁定）"
    print(f"[1/4] 起点定位 ({start_pos[0]:.6f}, {start_pos[1]:.6f})：{fix_msg}", flush=True)

    # 3. 调起自由跑页面
    top = client.adb_shell("dumpsys", "activity", "activities")
    if "MapRunActivity" not in top:
        print("[2/4] 正在模拟点击进入自由跑…", flush=True)
        client.adb_shell("input", "tap", "540", "1209")
        time.sleep(1.5)
        client.adb_shell("input", "tap", "735", "1165")
        time.sleep(2.0)

        for _ in range(10):
            top = client.adb_shell("dumpsys", "activity", "activities")
            if "MapRunActivity" in top:
                break
            time.sleep(1.0)

    # 进入跑步地图页后再做一次短时 GPS 锁定，确保首点精准落在跑道上
    _settle_start_gps(client, start_pos, timeout=6.0)
    print("[3/4] 步道乐跑记录界面已就绪，开始沿操场椭圆下发 GPS 轨迹与传感器步数…", flush=True)

    # 4. 配置运行参数
    pace_s = max(180.0, min(480.0, args.pace * 60.0))
    base_speed_mps = 1000.0 / pace_s
    cadence = 84
    lap_length = route.lap_length_m

    feeder = StepFeeder(client, cadence=cadence, logger=lambda _: None)
    feeder.start()

    dist = 0.0
    t0 = time.time()
    last_log = t0
    next_tick = t0
    drift_n, drift_e = 0.0, 0.0
    last_lap = -1

    try:
        while dist < target_dist_m:
            now = time.time()
            dt = 0.5 * (1.0 + random.uniform(-0.05, 0.05))
            speed = base_speed_mps * (1.0 + random.uniform(-0.05, 0.05))
            dist += speed * dt

            lap_now = int(dist // lap_length)
            if lap_now != last_lap:
                last_lap = lap_now
                ang = random.uniform(0, 2 * math.pi)
                r = random.uniform(0, 0.6)
                drift_n, drift_e = r * math.cos(ang), r * math.sin(ang)

            lat, lon = route.position_at(start_offset + dist)
            lat, lon = offset_meters(lat, lon,
                                     drift_n + random.gauss(0, 0.25),
                                     drift_e + random.gauss(0, 0.25))

            try:
                client.set_wgs84(lat, lon)
            except Exception:
                pass

            if now - last_log >= 15.0 or dist >= target_dist_m:
                elapsed = now - t0
                pct = min(100.0, dist / target_dist_m * 100.0)
                remaining = max(0.0, target_dist_m - dist)
                eta_s = int(remaining / speed)
                p_s = int(1000.0 / speed)
                pace_str = f"{p_s // 60}'{p_s % 60:02d}\""
                print(f"[进度] 已跑 {dist/1000.0:.2f} / {target_dist_m/1000.0:.2f} km ({pct:.1f}%) | "
                      f"配速: {pace_str} | 步数: {feeder.steps} | "
                      f"耗时: {int(elapsed)//60:02d}:{int(elapsed)%60:02d} | "
                      f"预计剩余: {eta_s//60:02d}:{eta_s%60:02d}", flush=True)
                last_log = now

            next_tick += dt
            sl = next_tick - time.time()
            if sl > 0:
                time.sleep(sl)
            else:
                next_tick = time.time()
    finally:
        feeder.stop()

    print(f"[4/4] {target_dist_m/1000.0:.2f} 公里已跑满，正在暂停并结束记录…", flush=True)
    client.adb_shell("input", "swipe", "540", "1812", "540", "1812", "2500")
    time.sleep(1.5)
    client.adb_shell("input", "swipe", "792", "1812", "792", "1812", "2500")
    time.sleep(1.5)
    client.adb_shell("input", "tap", "735", "1128")
    time.sleep(3.0)

    try:
        client.adb_shell("screencap", "-p", "/sdcard/freerun_done.png")
        adb_bin = client.adb_path
        serial = getattr(client, "_adb_serial", None)
        if adb_bin and serial:
            subprocess.run([adb_bin, "-s", serial, "pull", "/sdcard/freerun_done.png", "./freerun_done.png"],
                           capture_output=True)
    except Exception:
        pass
    print("=" * 50, flush=True)
    print(f"      测试自由跑 {target_dist_m/1000.0:.2f} 公里顺利完成！", flush=True)
    print(f"      总用时: {int(time.time() - t0)//60} 分钟 | 总步数: {feeder.steps}", flush=True)
    print("=" * 50, flush=True)


if __name__ == "__main__":
    main()
