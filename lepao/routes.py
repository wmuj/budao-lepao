"""Prepare a continuous run inside an annular stadium, with local route history."""
import json
import errno
import math
import os
import random
import time
import uuid
from pathlib import Path

from .geo import bd09_to_wgs84, gcj02_to_wgs84, haversine, meters_per_degree
from .track import Track


def normalize_stadium_anchors(anchors):
    """将任意顺序输入的 6 个操场控制点归一化为严格顺时针标准序：
    [0: 北/长轴一端顶点, 1: 右上切点(NE), 2: 右下切点(SE),
     3: 南/长轴另一端顶点, 4: 左下切点(SW), 5: 左上切点(NW)]。

    对任意标准操场 (直道 L > 0, 弯道半径 R > 0)，恒有
    (L + 2R)^2 - (L^2 + (2R)^2) = 4LR > 0，
    因此两弯道顶点必然是 6 个点中欧氏距离最远的唯一点对。
    """
    if len(anchors) != 6:
        raise ValueError("跑道环带需要六个控制点")
    pts = [(float(p[0]), float(p[1])) for p in anchors]
    for lat, lon in pts:
        if not (math.isfinite(lat) and math.isfinite(lon)):
            raise ValueError("跑道控制点包含非法坐标值")
        if lat > 60.0 and -60.0 <= lon <= 60.0:
            raise ValueError(
                f"检测到经纬度顺序可能填反 ({lat}, {lon})：应为 [纬度, 经度]（中国区纬度通常 18~54，经度 73~135）"
            )
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"跑道控制点超出有效经纬度范围: ({lat}, {lon})")

    lat0 = sum(p[0] for p in pts) / 6.0
    lon0 = sum(p[1] for p in pts) / 6.0
    mlat, mlon = meters_per_degree(lat0)
    xy = [((lon - lon0) * mlon, (lat - lat0) * mlat) for lat, lon in pts]

    best_pair = None
    best_dist = -1.0
    for i in range(6):
        for j in range(i + 1, 6):
            d = math.dist(xy[i], xy[j])
            if d > best_dist:
                best_dist = d
                best_pair = (i, j)
    if best_pair is None or best_dist < 10.0:
        raise ValueError("操场控制点间距过小，无法识别长轴")

    i_a, i_b = best_pair
    if xy[i_a][1] > xy[i_b][1] + 1e-6 or (abs(xy[i_a][1] - xy[i_b][1]) <= 1e-6 and xy[i_a][0] >= xy[i_b][0]):
        i_north, i_south = i_a, i_b
    else:
        i_north, i_south = i_b, i_a

    p_n, p_s = xy[i_north], xy[i_south]
    axis_len = math.dist(p_n, p_s)
    up = ((p_n[0] - p_s[0]) / axis_len, (p_n[1] - p_s[1]) / axis_len)
    right = (up[1], -up[0])
    mid = ((p_n[0] + p_s[0]) / 2.0, (p_n[1] + p_s[1]) / 2.0)

    others = [k for k in range(6) if k not in (i_north, i_south)]
    scored = []
    for k in others:
        dx, dy = xy[k][0] - mid[0], xy[k][1] - mid[1]
        proj_r = dx * right[0] + dy * right[1]
        proj_u = dx * up[0] + dy * up[1]
        scored.append((proj_r, proj_u, k))

    scored.sort(key=lambda item: item[0])
    left_side = sorted(scored[:2], key=lambda item: item[1])
    right_side = sorted(scored[2:], key=lambda item: item[1])

    if left_side[1][0] >= 0 or right_side[0][0] <= 0:
        raise ValueError("六个控制点未能分布在跑道主轴两侧，请核对坐标是否构成闭合操场")

    order = [
        i_north,
        right_side[1][2],
        right_side[0][2],
        i_south,
        left_side[0][2],
        left_side[1][2],
    ]
    return [pts[k] for k in order]


def convert_points_to_wgs84(points, coord_system="gcj02"):
    """将任意数量 (N >= 2) 的路径点按原顺序校验并转换至 WGS-84（不重排点序，适用于马路折线轨迹）。"""
    if not isinstance(points, (list, tuple)) or len(points) < 2:
        raise ValueError("路径轨迹至少需要 2 个 [纬度, 经度] 坐标点")
    kind = str(coord_system or "gcj02").strip().lower()
    if kind not in ("wgs84", "gcj02", "bd09"):
        raise ValueError(f"不支持的坐标系：{coord_system}（可选 wgs84 / gcj02 / bd09）")
    out = []
    for p in points:
        lat, lon = float(p[0]), float(p[1])
        if not (math.isfinite(lat) and math.isfinite(lon)):
            raise ValueError("路径坐标包含非法数值")
        if lat > 60.0 and -60.0 <= lon <= 60.0:
            raise ValueError(
                f"检测到经纬度顺序可能填反 ({lat}, {lon})：应为 [纬度, 经度]（中国区纬度通常 18~54，经度 73~135）"
            )
        if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise ValueError(f"路径坐标超出有效经纬度范围: ({lat}, {lon})")
        if kind == "wgs84":
            out.append((lat, lon))
        elif kind == "gcj02":
            wlon, wlat = gcj02_to_wgs84(lon, lat)
            out.append((wlat, wlon))
        else:
            wlon, wlat = bd09_to_wgs84(lon, lat)
            out.append((wlat, wlon))
    return out


def convert_anchors_to_wgs84(anchors, coord_system="gcj02"):
    """将给定坐标系的 6 点列表统一校验、转换至 WGS-84 并自动归一化点序。"""
    raw_wgs = convert_points_to_wgs84(anchors, coord_system=coord_system)
    return normalize_stadium_anchors(raw_wgs)


def load_stadium_anchors(path, coord_system="gcj02"):
    """从 JSON 文件读取 6 点操场坐标，返回归一化后的 WGS-84 控制点列表。

    支持两种 JSON 格式：
      1) [[lat, lon], ...] 共 6 个点
      2) {"coord_system": "gcj02", "points": [[lat, lon], ...]}
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        pts = data.get("points") or data.get("anchors")
        coord_system = data.get("coord_system") or coord_system
    else:
        pts = data
    if not isinstance(pts, list):
        raise ValueError("跑道坐标文件格式错误：需要包含 6 个 [纬度, 经度] 坐标点")
    return convert_anchors_to_wgs84(pts, coord_system=coord_system)


def load_track_config(path, coord_system="gcj02", mode=None, loop=None, fixed_start=None):
    """读取轨迹 JSON 配置，统一支持标准操场 (stadium) 与沿马路折线 (polyline/road) 两种模式。

    JSON 示例（沿小区马路往返跑，固定从第 1 点起跑）：
      {
        "mode": "polyline",
        "loop": "back_and_forth",
        "coord_system": "gcj02",
        "fixed_start": true,
        "offset_north_m": 0,
        "offset_east_m": 0,
        "points": [[lat1, lon1], [lat2, lon2], ...]
      }
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        pts = data.get("points") or data.get("anchors")
        coord_system = data.get("coord_system") or data.get("track_coord") or coord_system
        file_mode = data.get("mode") or data.get("track_mode")
        file_loop = data.get("loop") or data.get("track_loop")
        file_fixed = data.get("fixed_start")
        corner_radius_m = data.get("corner_radius_m")
        offset_north_m = float(data.get("offset_north_m", data.get("offset_north", 0.0)) or 0.0)
        offset_east_m = float(data.get("offset_east_m", data.get("offset_east", 0.0)) or 0.0)
    else:
        pts = data
        file_mode = file_loop = file_fixed = corner_radius_m = None
        offset_north_m = offset_east_m = 0.0

    if not isinstance(pts, list) or len(pts) < 2:
        raise ValueError("轨迹文件格式错误：需要包含至少 2 个 [纬度, 经度] 坐标点")

    raw_mode = str(mode or file_mode or ("stadium" if len(pts) == 6 else "polyline")).strip().lower()
    if raw_mode in ("road", "path", "line", "polyline"):
        norm_mode = "polyline"
    elif raw_mode in ("stadium", "oval"):
        norm_mode = "stadium"
    else:
        raise ValueError(f"不支持的轨迹模式：{raw_mode}（可选 stadium / polyline）")

    raw_wgs = convert_points_to_wgs84(pts, coord_system=coord_system)
    if norm_mode == "stadium":
        if len(raw_wgs) != 6:
            raise ValueError("stadium 操场模式需要恰好 6 个控制点；若沿马路取了任意数量点请设 mode=polyline")
        points_wgs = normalize_stadium_anchors(raw_wgs)
    else:
        points_wgs = raw_wgs

    raw_loop = str(loop or file_loop or ("back_and_forth" if len(points_wgs) == 2 else "closed")).strip().lower()
    if raw_loop in ("back_and_forth", "back-and-forth", "shuttle", "pingpong", "open"):
        norm_loop = "back_and_forth"
    elif raw_loop in ("closed", "loop", "ring"):
        norm_loop = "closed"
    else:
        raise ValueError(f"不支持的循环方式：{raw_loop}（可选 closed / back_and_forth）")

    if fixed_start is not None:
        use_fixed = bool(fixed_start)
    elif file_fixed is not None:
        use_fixed = bool(file_fixed)
    else:
        # 沿马路折线模式默认固定从第 1 点起跑；标准操场模式默认保持随机起点
        use_fixed = (norm_mode == "polyline")

    if corner_radius_m is None:
        corner_radius_m = 0.0 if norm_loop == "back_and_forth" else 2.5
    else:
        corner_radius_m = max(0.0, float(corner_radius_m))

    return {
        "mode": norm_mode,
        "loop": norm_loop,
        "coord_system": str(coord_system).strip().lower(),
        "points_wgs": points_wgs,
        "raw_first_wgs": raw_wgs[0],
        "fixed_start": use_fixed,
        "corner_radius_m": corner_radius_m,
        "offset_north_m": offset_north_m,
        "offset_east_m": offset_east_m,
    }


def build_polyline_route(points_wgs, loop="closed", corner_radius_m=2.5):
    """按用户点序构建紧贴马路/校园道路的轨迹，绝不强行拟合椭圆。"""
    pts = [(float(p[0]), float(p[1])) for p in points_wgs]
    if len(pts) < 2:
        raise ValueError("折线轨迹至少需要 2 个点")
    if loop == "back_and_forth" or len(pts) == 2:
        # 去程 P0 -> ... -> Pn-1，再原路折返 Pn-2 -> ... -> P0
        seq = pts + list(reversed(pts[:-1]))
        route = Track(seq, closed=True, corner_radius_m=0.0)
        route.loop_type = "back_and_forth"
    else:
        route = Track(pts, closed=True, corner_radius_m=max(0.0, float(corner_radius_m)))
        route.loop_type = "closed"
    route.mode = "polyline"
    route.total_distance_m = route.length
    route.lap_length_m = route.length
    return route


def nearest_band_phase(band, target_wgs, samples=360):
    """在标准操场环带上找到离 target_wgs 最近的周长相位 (米)，用于 --fixed-start。"""
    best_s = 0.0
    best_d = float("inf")
    for i in range(samples):
        s = band.perimeter * (i / samples)
        p = band.point(s, -1.0)
        d = haversine(target_wgs[0], target_wgs[1], p[0], p[1])
        if d < best_d:
            best_d = d
            best_s = s
    return best_s


class StadiumBand:
    def __init__(self, anchors, inner_offset=-2.0, outer_offset=0.75, auto_normalize=True):
        if len(anchors) != 6:
            raise ValueError("跑道环带需要六个控制点")
        if auto_normalize:
            anchors = normalize_stadium_anchors(anchors)
        self.anchors = [(float(p[0]), float(p[1])) for p in anchors]
        self.origin = tuple(sum(p[i] for p in self.anchors) / 6 for i in (0, 1))
        self.scale = meters_per_degree(self.origin[0])
        p = [self.xy(v) for v in self.anchors]
        self.north = tuple((p[1][i] + p[5][i]) / 2 for i in (0, 1))
        self.south = tuple((p[2][i] + p[4][i]) / 2 for i in (0, 1))
        self.straight = math.dist(self.north, self.south)
        if self.straight < 5:
            raise ValueError("跑道中心轴无效")
        self.up = tuple((self.north[i] - self.south[i]) / self.straight for i in (0, 1))
        self.right = (self.up[1], -self.up[0])
        self.axis_bearing_deg = math.degrees(math.atan2(self.up[0], self.up[1])) % 360.0
        self.radius = min(math.dist(p[1], p[5]) / 2, math.dist(p[2], p[4]) / 2,
                          sum((p[0][i] - self.north[i]) * self.up[i] for i in (0, 1)),
                          sum((self.south[i] - p[3][i]) * self.up[i] for i in (0, 1)))
        if self.radius < 5 or not (-self.radius < inner_offset < outer_offset):
            raise ValueError(
                "跑道内外边界无效（若这 6 个点是沿马路取的而非标准操场，请使用 --track-mode polyline 或在 track.json 中设 \"mode\": \"polyline\"）"
            )
        self.inner, self.outer = self.radius + inner_offset, self.radius + outer_offset
        self.perimeter = 2 * self.straight + 2 * math.pi * self.radius

    def xy(self, p):
        return ((p[1] - self.origin[1]) * self.scale[1], (p[0] - self.origin[0]) * self.scale[0])

    def location(self, xy):
        return (self.origin[0] + xy[1] / self.scale[0], self.origin[1] + xy[0] / self.scale[1])

    def radial_distance(self, p):
        q = self.xy(p)
        t = sum((q[i] - self.south[i]) * self.up[i] for i in (0, 1))
        t = min(self.straight, max(0.0, t))
        return math.dist(q, tuple(self.south[i] + t * self.up[i] for i in (0, 1)))

    def require_point(self, p):
        d = self.radial_distance(p)
        if not math.isfinite(d) or not self.inner <= d <= self.outer:
            raise ValueError("定位离开跑道环带（进入草坪或超出外沿），已停止下发")

    def require_segment(self, a, b):
        # A valid pair of endpoints can still form a shortcut through the grass.
        n = max(1, math.ceil(haversine(*a, *b) / 0.5))
        for j in range(n + 1):
            t = j / n
            self.require_point(tuple(a[i] * (1 - t) + b[i] * t for i in (0, 1)))

    def point(self, distance, offset):
        s = distance % self.perimeter
        arc = math.pi * self.radius
        r = self.radius + offset
        if s < self.straight:
            centre = tuple(self.north[i] - s * self.up[i] for i in (0, 1))
            normal = self.right
        elif s < self.straight + arc:
            theta = (s - self.straight) / self.radius
            centre = self.south
            normal = tuple(self.right[i] * math.cos(theta) - self.up[i] * math.sin(theta) for i in (0, 1))
        elif s < 2 * self.straight + arc:
            t = s - self.straight - arc
            centre = tuple(self.south[i] + t * self.up[i] for i in (0, 1))
            normal = tuple(-v for v in self.right)
        else:
            theta = (s - 2 * self.straight - arc) / self.radius
            centre = self.north
            normal = tuple(-self.right[i] * math.cos(theta) + self.up[i] * math.sin(theta) for i in (0, 1))
        return self.location(tuple(centre[i] + r * normal[i] for i in (0, 1)))


def read_history(path):
    p = Path(path)
    if not p.exists():
        # Recover a completed staging file left by a failed Windows rename.
        p = p.with_suffix(".tmp")
        if not p.exists():
            return []
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("路线历史文件格式不正确，请保留文件并检查")
    return data


def save_plan(path, plan, status):
    records = read_history(path)
    item = dict(plan, status=status)
    records = [r for r in records if r.get("id") != plan["id"]] + [item]
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_suffix(".tmp")
    payload = json.dumps(records, ensure_ascii=False, indent=2)
    temp.write_text(payload, encoding="utf-8")
    try:
        temp.replace(p)
    except OSError as exc:
        if exc.errno != errno.EXDEV and getattr(exc, "winerror", None) != 17:
            raise
        # Some Windows encrypted/redirected folders reject even same-folder
        # renames. Retain the old file and staging file before a flushed copy.
        old = p.read_bytes() if p.exists() else None
        if old is not None:
            p.with_suffix(".backup.json").write_bytes(old)
        try:
            with p.open("w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            if json.loads(p.read_text(encoding="utf-8")) != records:
                raise OSError("路线历史写入校验失败")
        except Exception:
            if old is not None:
                p.write_bytes(old)
            raise


def make_plan(band, laps, history=(), rng=None, fixed_phase_m=None):
    rng = rng or random.SystemRandom()
    if not 0 < laps <= 200:
        raise ValueError("圈数应为 0～200")
    if fixed_phase_m is not None:
        phase = float(fixed_phase_m) % band.perimeter
    else:
        recent = [r["start"] for r in history[-8:] if "start" in r]
        choices = []
        for _ in range(128):
            start = rng.uniform(0, band.perimeter)
            p = band.point(start, -1.0)
            separation = min((haversine(*p, *old) for old in recent), default=999)
            choices.append((separation, start))
        separated = [c for c in choices if c[0] >= 20]
        phase = rng.choice(separated)[1] if separated else max(choices)[1]
    # Entire generated route stays inside the reference oval, including waves.
    if fixed_phase_m is not None:
        lo, hi = -1.25, -0.80
        wave1, wave2 = 0.0, 0.0
    else:
        lo, hi = rng.uniform(-1.75, -1.65), rng.uniform(-0.8, -0.7)
        if rng.choice((True, False)):
            lo, hi = hi, lo
        wave1, wave2 = rng.uniform(0, 2 * math.pi), rng.uniform(0, 2 * math.pi)
    plan = dict(id=uuid.uuid4().hex, created_at=time.time(), laps=laps, start_phase_m=phase,
                offset_start_m=lo, offset_end_m=hi, wave_phase=wave1,
                wave_phase2=wave2, direction=-1,
                route_profile="inner_counterclockwise_v2")
    plan["start"] = list(band.point(phase, route_offset(plan, phase, 0, band.perimeter)))
    return plan


def route_offset(plan, phase, progress, perimeter):
    # The same small wave repeats each lap; a monotone radial drift separates laps.
    theta = 2 * math.pi * phase / perimeter
    return (plan["offset_start_m"] + (plan["offset_end_m"] - plan["offset_start_m"]) * progress
            + 0.06 * math.sin(2 * theta + plan["wave_phase"])
            + 0.04 * math.sin(3 * theta + plan["wave_phase2"]))


class PreparedRoute(Track):
    def __init__(self, band, plan):
        # Negative phase travels north on the east straight: counterclockwise.
        if plan.get("direction") != -1 or plan.get("route_profile") != "inner_counterclockwise_v2":
            raise ValueError("旧路线不符合逆时针内圈设置，请重新准备")
        self.plan = plan
        self.band = band
        distance = plan["laps"] * band.perimeter
        count = max(2, math.ceil(distance / 0.8))
        pts = []
        for j in range(count + 1):
            progress = j / count
            phase = plan["start_phase_m"] + plan["direction"] * distance * progress
            point = band.point(phase, route_offset(plan, phase, progress, band.perimeter))
            band.require_point(point)
            if pts:
                band.require_segment(pts[-1], point)
            pts.append(point)
        super().__init__(pts, closed=False, corner_radius_m=0)
        self.total_distance_m = self.length
        self.lap_length_m = self.length / plan["laps"]
