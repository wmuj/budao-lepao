# -*- coding: utf-8 -*-
"""步道乐跑桌面控制台核心引擎（纯逻辑层，无 GUI 依赖，便于独立测试）。

包含四大组件：
  1. ConsoleConfig  — 与 campus_run.py 互通的 config.json 读写与校验
  2. RouteDocument  — 交互式路线点集、操场/折线预检与 track.json 导入导出
  3. MapProjection / TileCache — Web Mercator 坐标换算、异步瓦片缓存与地标搜索
  4. MotionEngine   — 360° 摇杆 / 路线巡航 / 动静同步步频 / 人脸与暂停自动护航
"""
from __future__ import annotations

from dataclasses import dataclass
import io
import json
import math
import os
from pathlib import Path
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from PIL import Image

from .geo import (
    bd09_to_wgs84,
    gcj02_to_wgs84,
    haversine,
    meters_per_degree,
    offset_meters,
    wgs84_to_gcj02,
)
from .routes import (
    PreparedRoute,
    StadiumBand,
    build_polyline_route,
    load_track_config,
    make_plan,
    normalize_stadium_anchors,
)
from .sensors import StepFeeder, cadence_for_speed


DEFAULT_START_LAT = 31.638994
DEFAULT_START_LON = 118.896724

MIN_SPEED_MS = 1.0
MAX_SPEED_MS = 5.5
FACE_SLOW_SPEED_MS = 0.65
DEFAULT_SPEED_RAMP_RATE = 0.16  # 运行中平滑变速最大加速度 (m/s^2)，约 3.5s 从 7'30" 过渡到 6'00"
DEFAULT_ROUTE_SWAY_M = 2.0      # 沿路线巡航默认左右随机晃动最大半径 (米)
MAX_ROUTE_SWAY_M = 8.0

DEFAULT_SPEED_PRESETS: tuple[tuple[str, float], ...] = (
    ("慢跑", 7.5),
    ("标准", 6.0),
    ("快跑", 4.5),
    ("补速", 3.0 + 50.0 / 60.0),
)

# 8 方向按键/按钮标准方位角（度，正北=0，顺时针）
DIRECTION_BEARINGS = {
    "N": 0.0,
    "NE": 45.0,
    "E": 90.0,
    "SE": 135.0,
    "S": 180.0,
    "SW": 225.0,
    "W": 270.0,
    "NW": 315.0,
}

# 高德卫星（含路网注记叠层）、高德街道与 OSM 公开瓦片（按需异步拉取，失败自动回退离线网格）
TILE_SOURCES = {
    "amap_sat": (
        (
            "https://webst01.is.autonavi.com/appmaptile?style=6&x={x}&y={y}&z={z}",
            "https://webst01.is.autonavi.com/appmaptile?style=8&x={x}&y={y}&z={z}",
        ),
        "gcj02",
    ),
    "amap": (
        "https://webrd01.is.autonavi.com/appmaptile?lang=zh_cn&size=1&scale=1&style=8&x={x}&y={y}&z={z}",
        "gcj02",
    ),
    "osm": (
        "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
        "wgs84",
    ),
}


def speed_to_pace_str(speed_ms: float) -> str:
    """将 m/s 转换为配速文案（如 2.78 -> 6'00\"/km）。"""
    if not math.isfinite(speed_ms) or speed_ms <= 0.05:
        return "--"
    pace_s = 1000.0 / speed_ms
    mins = int(pace_s // 60)
    secs = int(round(pace_s % 60))
    if secs == 60:
        mins += 1
        secs = 0
    return "%d'%02d\"/km" % (mins, secs)


def pace_min_to_speed(pace_min_km: float) -> float:
    if not math.isfinite(pace_min_km) or pace_min_km <= 0:
        return 1000.0 / 360.0
    return max(MIN_SPEED_MS, min(MAX_SPEED_MS, 1000.0 / (pace_min_km * 60.0)))


def format_pace_min_str(pace_min_km: float) -> str:
    """将分钟/公里数值格式化为配速文本（如 7.5 -> 7'30\"）。"""
    if not math.isfinite(pace_min_km) or pace_min_km <= 0:
        return "--"
    total_s = int(round(pace_min_km * 60.0))
    mins, secs = divmod(max(1, total_s), 60)
    return "%d'%02d\"" % (mins, secs)


def parse_pace_input(text: str) -> float:
    """解析用户输入的配速（支持 6'30\" / 6:30 / 6.5），返回分钟/公里并校验合法速度范围。"""
    s = str(text or "").strip().replace("′", "'").replace("’", "'").replace("：", ":").replace("″", "\"").replace("”", "\"")
    s = s.replace("/km", "").replace("min/km", "").strip()
    if not s:
        raise ValueError("配速不能为空")
    if "'" in s or ":" in s:
        sep = "'" if "'" in s else ":"
        parts = s.split(sep, 1)
        mins = int(parts[0].strip())
        sec_part = parts[1].replace("\"", "").strip()
        secs = float(sec_part) if sec_part else 0.0
        if mins < 0 or not (0.0 <= secs < 60.0):
            raise ValueError("配速秒数需在 0～59 之间：%r" % text)
        pace_min = mins + secs / 60.0
    else:
        pace_min = float(s)
    if not math.isfinite(pace_min) or pace_min <= 0:
        raise ValueError("配速必须为正数：%r" % text)
    min_pace = 1000.0 / (MAX_SPEED_MS * 60.0)
    max_pace = 1000.0 / (MIN_SPEED_MS * 60.0)
    if not (min_pace - 0.05 <= pace_min <= max_pace + 0.05):
        raise ValueError("配速需在 %s～%s 之间" % (format_pace_min_str(min_pace), format_pace_min_str(max_pace)))
    return max(min_pace, min(max_pace, pace_min))


def vector_to_bearing_strength(dx: float, dy_up: float, deadzone: float = 0.12) -> tuple[float | None, float]:
    """摇杆向量 (dx 右正, dy_up 上正) -> (方位角 0~360°, 归一化强度 0~1)。"""
    mag = math.hypot(dx, dy_up)
    if mag < deadzone:
        return None, 0.0
    bearing = math.degrees(math.atan2(dx, dy_up)) % 360.0
    return bearing, min(1.0, mag)


def keys_to_bearing(pressed_keys: set[str]) -> float | None:
    """将同时按下的 WASD / 方向键集合合成为 8 方向方位角。"""
    dx = 0.0
    dy = 0.0
    norm = {k.lower() for k in pressed_keys}
    if norm & {"w", "up"}:
        dy += 1.0
    if norm & {"s", "down"}:
        dy -= 1.0
    if norm & {"d", "right"}:
        dx += 1.0
    if norm & {"a", "left"}:
        dx -= 1.0
    if dx == 0.0 and dy == 0.0:
        return None
    return math.degrees(math.atan2(dx, dy)) % 360.0


def parse_lat_lon_pair(lat_str: str, lon_str: str, coord_system: str = "gcj02") -> tuple[float, float]:
    """解析输入坐标并统一转换为内部 WGS-84 (lat, lon)。"""
    lat = float(str(lat_str).strip())
    lon = float(str(lon_str).strip())
    if not (math.isfinite(lat) and math.isfinite(lon)):
        raise ValueError("坐标必须为有限数值")
    if lat > 60.0 and -60.0 <= lon <= 60.0:
        raise ValueError("经纬度顺序可能填反（请先填纬度，后填经度）")
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        raise ValueError("经纬度超出有效范围")
    kind = str(coord_system or "gcj02").strip().lower()
    if kind == "wgs84":
        return lat, lon
    if kind == "gcj02":
        wlon, wlat = gcj02_to_wgs84(lon, lat)
        return wlat, wlon
    if kind == "bd09":
        wlon, wlat = bd09_to_wgs84(lon, lat)
        return wlat, wlon
    raise ValueError("不支持的坐标系：%s" % coord_system)


# -------------------- 配置管理 --------------------


@dataclass
class ConsoleSettings:
    vm_index: int = 0
    mumu_dir: str = ""
    start_lat: float = DEFAULT_START_LAT
    start_lon: float = DEFAULT_START_LON
    pace: float = 6.0
    km: float = 2.05
    cps: int = 2
    track_file: str = ""
    track_coord: str = "gcj02"
    track_mode: str = ""
    track_loop: str = ""
    mumu_coord: str = "bd09"
    offset_north: float = 0.0
    offset_east: float = 0.0
    face_action: str = "pause"
    tick_interval_s: float = 0.25
    jitter_ratio: float = 0.12
    speed_ramp_rate: float = DEFAULT_SPEED_RAMP_RATE
    route_sway_m: float = DEFAULT_ROUTE_SWAY_M
    speed_presets: list[tuple[str, float]] | None = None

    def __post_init__(self):
        if not self.speed_presets:
            self.speed_presets = list(DEFAULT_SPEED_PRESETS)
        else:
            self.speed_presets = [(str(lbl), float(pm)) for lbl, pm in self.speed_presets]

    @classmethod
    def load(cls, config_path: str | Path, console_extra_path: str | Path | None = None) -> "ConsoleSettings":
        cfg = cls()
        p = Path(config_path)
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(data, dict):
                    if data.get("vm_index") is not None:
                        cfg.vm_index = int(data["vm_index"])
                    if data.get("mumu_dir"):
                        cfg.mumu_dir = str(data["mumu_dir"])
                    if data.get("start_lat") is not None:
                        cfg.start_lat = float(data["start_lat"])
                    if data.get("start_lon") is not None:
                        cfg.start_lon = float(data["start_lon"])
                    if data.get("pace") is not None:
                        cfg.pace = float(data["pace"])
                    if data.get("km") is not None:
                        cfg.km = float(data["km"])
                    if data.get("cps") is not None:
                        cfg.cps = int(data["cps"])
                    if data.get("track_file"):
                        cfg.track_file = str(data["track_file"])
                    if data.get("track_coord"):
                        cfg.track_coord = str(data["track_coord"])
                    if data.get("track_mode"):
                        cfg.track_mode = str(data["track_mode"])
                    if data.get("track_loop"):
                        cfg.track_loop = str(data["track_loop"])
                    if data.get("mumu_coord"):
                        cfg.mumu_coord = str(data["mumu_coord"])
                    if data.get("offset_north") is not None:
                        cfg.offset_north = float(data["offset_north"])
                    if data.get("offset_east") is not None:
                        cfg.offset_east = float(data["offset_east"])
                    if data.get("face_action") in ("pause", "slow"):
                        cfg.face_action = str(data["face_action"])
            except Exception:
                pass
        if console_extra_path:
            ep = Path(console_extra_path)
            if ep.exists():
                try:
                    extra = json.loads(ep.read_text(encoding="utf-8-sig"))
                    if isinstance(extra, dict):
                        if extra.get("tick_interval_s") is not None:
                            cfg.tick_interval_s = max(0.10, min(1.0, float(extra["tick_interval_s"])))
                        if extra.get("jitter_ratio") is not None:
                            cfg.jitter_ratio = max(0.0, min(0.35, float(extra["jitter_ratio"])))
                        if extra.get("speed_ramp_rate") is not None:
                            cfg.speed_ramp_rate = max(0.0, min(2.0, float(extra["speed_ramp_rate"])))
                        if extra.get("route_sway_m") is not None:
                            cfg.route_sway_m = max(0.0, min(MAX_ROUTE_SWAY_M, float(extra["route_sway_m"])))
                        raw_presets = extra.get("speed_presets")
                        if isinstance(raw_presets, list) and len(raw_presets) == 4:
                            parsed_presets = []
                            for idx, item in enumerate(raw_presets):
                                if isinstance(item, dict):
                                    lbl = str(item.get("label") or DEFAULT_SPEED_PRESETS[idx][0]).strip()[:8]
                                    pm = float(item["pace_min"])
                                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                                    lbl = str(item[0] or DEFAULT_SPEED_PRESETS[idx][0]).strip()[:8]
                                    pm = float(item[1])
                                else:
                                    raise ValueError("invalid preset")
                                min_p = 1000.0 / (MAX_SPEED_MS * 60.0)
                                max_p = 1000.0 / (MIN_SPEED_MS * 60.0)
                                if math.isfinite(pm) and min_p - 0.05 <= pm <= max_p + 0.05:
                                    parsed_presets.append((lbl or DEFAULT_SPEED_PRESETS[idx][0], max(min_p, min(max_p, pm))))
                            if len(parsed_presets) == 4:
                                cfg.speed_presets = parsed_presets
                except Exception:
                    pass
        return cfg

    def save(self, config_path: str | Path, console_extra_path: str | Path | None = None) -> None:
        """只把 campus_run.py 合法识别的字段写入 config.json，控制台扩展参数另存以避免污染。"""
        p = Path(config_path)
        existing: dict = {}
        if p.exists():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    existing = loaded
            except Exception:
                existing = {}
        existing.update({
            "vm_index": int(self.vm_index),
            "mumu_dir": self.mumu_dir.strip() or None,
            "pace": float(self.pace),
            "km": float(self.km),
            "cps": int(self.cps),
            "start_lat": float(self.start_lat),
            "start_lon": float(self.start_lon),
            "track_file": self.track_file.strip() or None,
            "track_coord": self.track_coord or "gcj02",
            "track_mode": self.track_mode.strip() or None,
            "track_loop": self.track_loop.strip() or None,
            "offset_north": float(self.offset_north),
            "offset_east": float(self.offset_east),
            "mumu_coord": self.mumu_coord or "bd09",
            "face_action": self.face_action if self.face_action in ("pause", "slow") else "pause",
        })
        existing.setdefault("fixed_start", None)
        existing.setdefault("auto_start", False)
        existing.setdefault("auto_finish", False)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        if console_extra_path:
            ep = Path(console_extra_path)
            ep.parent.mkdir(parents=True, exist_ok=True)
            ep.write_text(
                json.dumps({
                    "tick_interval_s": round(max(0.10, min(1.0, float(self.tick_interval_s))), 3),
                    "jitter_ratio": round(max(0.0, min(0.35, float(self.jitter_ratio))), 3),
                    "speed_ramp_rate": round(max(0.0, min(2.0, float(self.speed_ramp_rate))), 3),
                    "route_sway_m": round(max(0.0, min(MAX_ROUTE_SWAY_M, float(self.route_sway_m))), 2),
                    "speed_presets": [
                        {"label": str(lbl), "pace_min": round(float(pm), 4)}
                        for lbl, pm in (self.speed_presets or DEFAULT_SPEED_PRESETS)
                    ],
                }, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )


# -------------------- 路线文档与几何预检 --------------------


class RouteDocument:
    """内部一律以 WGS-84 保存点集，导出 track.json 默认以 GCJ-02 存储以便和高德/腾讯对齐。"""

    def __init__(self, points_wgs: list[tuple[float, float]] | None = None,
                 mode: str = "polyline", loop: str = "closed"):
        self.points_wgs: list[tuple[float, float]] = list(points_wgs or [])
        self.mode: str = mode if mode in ("polyline", "stadium") else "polyline"
        self.loop: str = loop if loop in ("closed", "back_and_forth") else "closed"
        self.source_path: str | None = None
        self._preview_key: tuple | None = None
        self._preview_cache: list[tuple[float, float]] = []

    def preview_path(self) -> list[tuple[float, float]]:
        """返回用于地图渲染的缓存采样路径（仅点集/模式变更时重算，操场模式只建单圈）。"""
        key = (tuple(self.points_wgs), self.mode, self.loop)
        if key == self._preview_key:
            return self._preview_cache
        pts: list[tuple[float, float]] = list(self.points_wgs)
        if len(self.points_wgs) >= 2:
            try:
                if self.mode == "stadium" and len(self.points_wgs) == 6:
                    band = StadiumBand(self.points_wgs)
                    plan = make_plan(band, laps=1.0, fixed_phase_m=0.0)
                    pts = list(PreparedRoute(band, plan).path)
                elif self.mode == "polyline":
                    pts = list(build_polyline_route(self.points_wgs, loop=self.loop).path)
            except Exception:
                pts = list(self.points_wgs)
        self._preview_key = key
        self._preview_cache = pts
        return pts

    def add_point(self, lat: float, lon: float) -> None:
        self.points_wgs.append((float(lat), float(lon)))

    def pop_point(self) -> tuple[float, float] | None:
        return self.points_wgs.pop() if self.points_wgs else None

    def clear(self) -> None:
        self.points_wgs.clear()

    def move_point(self, index: int, lat: float, lon: float) -> None:
        if 0 <= index < len(self.points_wgs):
            self.points_wgs[index] = (float(lat), float(lon))

    def build_route(self, target_km: float = 2.05):
        if len(self.points_wgs) < 2:
            raise ValueError("路线至少需要 2 个点")
        if self.mode == "stadium":
            if len(self.points_wgs) != 6:
                raise ValueError("标准操场模式需要恰好 6 个控制点（当前 %d 个），沿马路跑请切换为折线模式" % len(self.points_wgs))
            band = StadiumBand(self.points_wgs)
            laps = max(2.0, math.ceil((target_km * 1000.0 + 400.0) / band.perimeter))
            plan = make_plan(band, laps=laps, fixed_phase_m=0.0)
            return PreparedRoute(band, plan)
        return build_polyline_route(self.points_wgs, loop=self.loop)

    def lap_length_m(self) -> float:
        if len(self.points_wgs) < 2:
            return 0.0
        try:
            route = self.build_route()
            return float(getattr(route, "lap_length_m", route.length))
        except Exception:
            total = sum(haversine(*a, *b) for a, b in zip(self.points_wgs, self.points_wgs[1:]))
            if self.loop == "back_and_forth":
                return total * 2.0
            if len(self.points_wgs) >= 3:
                total += haversine(*self.points_wgs[-1], *self.points_wgs[0])
            return total

    def inspect(self, target_km: float = 2.05, speed_ms: float = 2.8) -> dict:
        """轨迹几何预检：返回总长、包围盒、估算圈数、预估用时与体检结论。"""
        n = len(self.points_wgs)
        if n < 2:
            return {"ok": False, "summary": "当前点数不足 2 个，无法构成路线。", "points": n}
        route = self.build_route(target_km=target_km)
        lap_m = float(getattr(route, "lap_length_m", route.length))
        lats = [p[0] for p in route.path]
        lons = [p[1] for p in route.path]
        lat_mid = (min(lats) + max(lats)) / 2.0
        mlat, mlon = meters_per_degree(lat_mid)
        height_m = (max(lats) - min(lats)) * mlat
        width_m = (max(lons) - min(lons)) * mlon
        laps_needed = (target_km * 1000.0) / max(lap_m, 1.0)
        est_s = (target_km * 1000.0) / max(speed_ms, 0.5)
        issues = []
        if lap_m < 40.0:
            issues.append("单圈长度过短（%.1fm），建议扩大取点范围" % lap_m)
        if width_m > 3000 or height_m > 3000:
            issues.append("包围盒超过 3km（%.0fm × %.0fm），请检查是否混入错误坐标" % (width_m, height_m))
        return {
            "ok": len(issues) == 0,
            "mode": self.mode,
            "loop": self.loop,
            "points": n,
            "lap_m": lap_m,
            "width_m": width_m,
            "height_m": height_m,
            "laps_needed": laps_needed,
            "est_seconds": est_s,
            "issues": issues,
            "summary": (
                "模式: %s (%s)\n"
                "控制点: %d 个 | 单圈长: %.1f m\n"
                "包围盒: %.0f m × %.0f m\n"
                "目标 %.2f km 约需 %.1f 圈，按 %s 预计用时 %d 分 %02d 秒\n"
                "结论: %s"
                % (
                    self.mode,
                    self.loop,
                    n,
                    lap_m,
                    width_m,
                    height_m,
                    target_km,
                    laps_needed,
                    speed_to_pace_str(speed_ms),
                    int(est_s // 60),
                    int(est_s % 60),
                    "✔ 轨迹有效，可以直接开跑" if not issues else "⚠ " + "；".join(issues),
                )
            ),
        }

    def save_track_json(self, path: str | Path, coord_system: str = "gcj02", fixed_start: bool = True) -> Path:
        if len(self.points_wgs) < 2:
            raise ValueError("至少需要 2 个点才能保存路线")
        pts_wgs = normalize_stadium_anchors(self.points_wgs) if (self.mode == "stadium" and len(self.points_wgs) == 6) else self.points_wgs
        pts_out = []
        for lat, lon in pts_wgs:
            if coord_system == "gcj02":
                glon, glat = wgs84_to_gcj02(lon, lat)
                pts_out.append([round(glat, 6), round(glon, 6)])
            else:
                pts_out.append([round(lat, 6), round(lon, 6)])
        payload = {
            "mode": self.mode,
            "loop": self.loop,
            "coord_system": coord_system,
            "fixed_start": bool(fixed_start),
            "offset_north_m": 0,
            "offset_east_m": 0,
            "points": pts_out,
        }
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.source_path = str(p)
        return p

    @classmethod
    def load_track_json(cls, path: str | Path) -> "RouteDocument":
        cfg = load_track_config(path)
        doc = cls(points_wgs=list(cfg["points_wgs"]), mode=cfg["mode"], loop=cfg["loop"])
        doc.source_path = str(Path(path).resolve())
        return doc


# -------------------- 地图投影、瓦片缓存与地标搜索 --------------------


class MapProjection:
    """Web Mercator (EPSG:3857) 精确投影：支持 WGS-84 与底图瓦片坐标系互转。"""

    TILE_SIZE = 256.0

    @classmethod
    def latlon_to_world_px(cls, lat: float, lon: float, zoom: int) -> tuple[float, float]:
        lat = max(-85.05112878, min(85.05112878, float(lat)))
        n = 2.0 ** zoom
        x = (float(lon) + 180.0) / 360.0 * n * cls.TILE_SIZE
        rad = math.radians(lat)
        y = (1.0 - math.log(math.tan(rad) + 1.0 / math.cos(rad)) / math.pi) / 2.0 * n * cls.TILE_SIZE
        return x, y

    @classmethod
    def world_px_to_latlon(cls, x: float, y: float, zoom: int) -> tuple[float, float]:
        n = 2.0 ** zoom
        lon = (x / (n * cls.TILE_SIZE)) * 360.0 - 180.0
        lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / (n * cls.TILE_SIZE))))
        return math.degrees(lat_rad), lon

    @classmethod
    def wgs_to_display(cls, lat: float, lon: float, map_coord: str) -> tuple[float, float]:
        if map_coord == "gcj02":
            glon, glat = wgs84_to_gcj02(lon, lat)
            return glat, glon
        return lat, lon

    @classmethod
    def display_to_wgs(cls, lat: float, lon: float, map_coord: str) -> tuple[float, float]:
        if map_coord == "gcj02":
            wlon, wlat = gcj02_to_wgs84(lon, lat)
            return wlat, wlon
        return lat, lon

    @classmethod
    def wgs_to_canvas(cls, lat: float, lon: float, center_wgs: tuple[float, float],
                      zoom: int, width: float, height: float, map_coord: str = "gcj02") -> tuple[float, float]:
        dlat, dlon = cls.wgs_to_display(lat, lon, map_coord)
        clat, clon = cls.wgs_to_display(center_wgs[0], center_wgs[1], map_coord)
        px, py = cls.latlon_to_world_px(dlat, dlon, zoom)
        cx, cy = cls.latlon_to_world_px(clat, clon, zoom)
        return width / 2.0 + (px - cx), height / 2.0 + (py - cy)

    @classmethod
    def canvas_to_wgs(cls, sx: float, sy: float, center_wgs: tuple[float, float],
                      zoom: int, width: float, height: float, map_coord: str = "gcj02") -> tuple[float, float]:
        clat, clon = cls.wgs_to_display(center_wgs[0], center_wgs[1], map_coord)
        cx, cy = cls.latlon_to_world_px(clat, clon, zoom)
        dlat, dlon = cls.world_px_to_latlon(cx + (sx - width / 2.0), cy + (sy - height / 2.0), zoom)
        return cls.display_to_wgs(dlat, dlon, map_coord)


class TileCache:
    """线程安全的异步地图瓦片缓存；支持单层与卫星+路网双层合成，离线静默返回 None。"""

    def __init__(self, max_entries: int = 288, timeout: float = 4.0):
        self.max_entries = max_entries
        self.timeout = timeout
        self._cache: dict[tuple[str, int, int, int], Image.Image] = {}
        self._inflight: set[tuple[str, int, int, int]] = set()
        self._failed_until: dict[tuple[str, int, int, int], float] = {}
        self._lock = threading.Lock()
        self._opener = urllib.request.build_opener()
        self._opener.addheaders = [("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) LepaoConsole/2.2")]

    def get_tile(self, source: str, z: int, x: int, y: int, on_ready=None) -> Image.Image | None:
        if source not in TILE_SOURCES:
            return None
        key = (source, z, x, y)
        now = time.monotonic()
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            if key in self._inflight or self._failed_until.get(key, 0.0) > now:
                return None
            self._inflight.add(key)
        threading.Thread(target=self._fetch, args=(key, on_ready), daemon=True).start()
        return None

    def _download_image(self, url: str, mode: str = "RGB") -> Image.Image:
        with self._opener.open(url, timeout=self.timeout) as resp:
            data = resp.read()
        return Image.open(io.BytesIO(data)).convert(mode)

    def _fetch(self, key, on_ready) -> None:
        source, z, x, y = key
        url_tpl, _ = TILE_SOURCES[source]
        img = None
        try:
            if isinstance(url_tpl, (tuple, list)):
                base = self._download_image(url_tpl[0].format(z=z, x=x, y=y), mode="RGBA")
                for overlay_tpl in url_tpl[1:]:
                    try:
                        overlay = self._download_image(overlay_tpl.format(z=z, x=x, y=y), mode="RGBA")
                        if overlay.size == base.size:
                            base = Image.alpha_composite(base, overlay)
                    except Exception:
                        # 透明路网注记拉取偶发失败时保留卫星影像底图
                        pass
                img = base.convert("RGB")
            else:
                img = self._download_image(url_tpl.format(z=z, x=x, y=y), mode="RGB")
        except Exception:
            img = None
        with self._lock:
            self._inflight.discard(key)
            if img is not None:
                if len(self._cache) >= self.max_entries:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[key] = img
            else:
                self._failed_until[key] = time.monotonic() + 30.0
        if img is not None and on_ready is not None:
            try:
                on_ready()
            except Exception:
                pass


def search_place(query: str, timeout: float = 5.0) -> list[dict]:
    """免 Key 地点搜索（返回 [{'name': ..., 'lat': wgs_lat, 'lon': wgs_lon}]）。"""
    q = str(query or "").strip()
    if not q:
        return []
    url = (
        "https://nominatim.openstreetmap.org/search?"
        + urllib.parse.urlencode({"q": q, "format": "json", "limit": 6, "accept-language": "zh-CN"})
    )
    req = urllib.request.Request(url, headers={"User-Agent": "LepaoConsole/2.1 (campus-running-tool)"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        items = json.loads(resp.read().decode("utf-8", "replace"))
    results = []
    for item in items or []:
        try:
            results.append({
                "name": str(item.get("display_name") or q),
                "lat": float(item["lat"]),
                "lon": float(item["lon"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return results


# -------------------- 统一运动控制与护航引擎 --------------------


@dataclass
class EngineSnapshot:
    mode: str                 # idle | joystick | route | hold
    hold_reason: str | None   # None | face | paused
    lat: float
    lon: float
    bearing: float
    speed_ms: float
    target_speed_ms: float
    moved_m: float
    route_progress_m: float
    route_lap_m: float
    feeder_active: bool
    steps: int
    random_speed: bool
    natural_sway: bool
    ramped_speed_ms: float = 0.0


class MotionEngine:
    """支持 360° 摇杆、路线自动巡航、动静同步步频、缓慢变速过渡与人脸/暂停自动护航的统一控制核心。"""

    def __init__(self, client=None, start_lat: float = DEFAULT_START_LAT, start_lon: float = DEFAULT_START_LON,
                 tick_interval_s: float = 0.25, jitter_ratio: float = 0.12,
                 face_action: str = "pause", feeder=None, logger=None,
                 clock=None, rng=None, speed_ramp_rate: float = DEFAULT_SPEED_RAMP_RATE,
                 route_sway_m: float = DEFAULT_ROUTE_SWAY_M):
        self.client = client
        self.lat = float(start_lat)
        self.lon = float(start_lon)
        self.start_lat = float(start_lat)
        self.start_lon = float(start_lon)
        self.tick_interval_s = max(0.10, min(1.0, float(tick_interval_s)))
        self.jitter_ratio = max(0.0, min(0.35, float(jitter_ratio)))
        self.speed_ramp_rate = max(0.0, min(2.0, float(speed_ramp_rate)))
        self.route_sway_m = max(0.0, min(MAX_ROUTE_SWAY_M, float(route_sway_m)))
        self.face_action = face_action if face_action in ("pause", "slow") else "pause"
        self.log = logger or (lambda _s: None)
        self._clock = clock or time
        self._rng = rng or random.Random()

        self.mode = "idle"           # idle | joystick | route
        self._hold_reason: str | None = None
        self.bearing = 0.0
        self.target_speed_ms = 2.8
        self._base_speed_ms = self.target_speed_ms
        self.current_speed_ms = 0.0
        self.joystick_strength = 0.0
        self.random_speed = True
        self.natural_sway = True

        self._speed_noise = 0.0
        self._sway_noise = 0.0
        self.moved_m = 0.0
        self.trail: list[tuple[float, float]] = [(self.lat, self.lon)]

        self._route = None
        self._route_dist = 0.0
        self._route_run_m = 0.0
        self._route_target_m: float | None = None
        self._route_sway_n = 0.0
        self._route_sway_e = 0.0
        self._route_sway_target_m = 0.0
        self._route_sway_retarget_m = 0.0

        self._feeder = feeder
        self._feeder_started = False
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_tick = self._clock.monotonic()

    # ---------- 绑定 / 生命周期 ----------
    def attach_client(self, client, feeder=None) -> None:
        with self._lock:
            self.stop_motion(quiet=True)
            self._stop_feeder()
            self.client = client
            self._feeder = feeder
            self._feeder_started = False
            self._hold_reason = None

    def start_loop(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._last_tick = self._clock.monotonic()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        with self._lock:
            self.mode = "idle"
            self.current_speed_ms = 0.0
            self._stop_feeder()

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.step()
            except Exception as exc:
                self.log("运动循环异常：%s" % exc)
            self._stop_event.wait(self.tick_interval_s)

    # ---------- 步频动静同步 ----------
    def _ensure_feeder_running(self, speed_ms: float) -> None:
        if self.client is None and self._feeder is None:
            return
        if self._feeder is None:
            self._feeder = StepFeeder(self.client, cadence=cadence_for_speed(speed_ms * 3.6), logger=lambda *_: None)
        if not self._feeder_started:
            self._feeder.start()
            self._feeder_started = True
        if hasattr(self._feeder, "set_cadence"):
            self._feeder.set_cadence(cadence_for_speed(speed_ms * 3.6))
        if hasattr(self._feeder, "resume"):
            self._feeder.resume()

    def _pause_feeder(self) -> None:
        if self._feeder is not None and hasattr(self._feeder, "pause"):
            self._feeder.pause()

    def _stop_feeder(self) -> None:
        if self._feeder is not None and hasattr(self._feeder, "stop"):
            try:
                self._feeder.stop()
            except Exception:
                pass
        self._feeder = None
        self._feeder_started = False

    @property
    def feeder_active(self) -> bool:
        if self._feeder is None or not self._feeder_started:
            return False
        return not bool(getattr(self._feeder, "paused", False))

    # ---------- 外部操控接口 ----------
    def set_position(self, lat: float, lon: float, push_to_client: bool = True, reset_trail: bool = False) -> None:
        with self._lock:
            lat, lon = float(lat), float(lon)
            self._send_position(lat, lon, enabled=push_to_client)
            self.lat = lat
            self.lon = lon
            if reset_trail:
                self.trail = [(self.lat, self.lon)]
                self.moved_m = 0.0
            else:
                self._append_trail(self.lat, self.lon)
            self._last_tick = self._clock.monotonic()

    def _send_position(self, lat: float, lon: float, enabled: bool = True) -> None:
        """发送成功后调用方才提交本地位置；断线时停止运动和脉冲。"""
        if enabled and self.client is not None:
            try:
                if self.client.set_wgs84(lat, lon) is False:
                    raise RuntimeError("模拟器未接受定位")
            except Exception:
                self.stop_motion(quiet=True)
                raise

    def reset_to_start(self) -> None:
        with self._lock:
            self.stop_motion(quiet=True)
            self.set_position(self.start_lat, self.start_lon, push_to_client=True, reset_trail=True)
            self.log("已复位到起点 (%.6f, %.6f)" % (self.start_lat, self.start_lon))

    def set_start(self, lat: float, lon: float) -> None:
        with self._lock:
            self.start_lat = float(lat)
            self.start_lon = float(lon)

    def clear_trail(self) -> None:
        with self._lock:
            self.trail = [(self.lat, self.lon)]

    def set_speed(self, speed_ms: float, instant: bool = False) -> None:
        """更新目标速度；运行中按 speed_ramp_rate 缓慢平滑过渡，待机或显式 instant 时直接对齐。"""
        with self._lock:
            self.target_speed_ms = max(MIN_SPEED_MS, min(MAX_SPEED_MS, float(speed_ms)))
            if instant or self.mode == "idle" or self.speed_ramp_rate <= 0.0:
                self._base_speed_ms = self.target_speed_ms

    def _ramp_speed(self, desired_v: float, dt: float) -> float:
        """限制单位时间内的速度变化率，避免切档/拖滑块时发生瞬时配速跳变。"""
        if self.speed_ramp_rate <= 0.0 or dt <= 0.0:
            self._base_speed_ms = desired_v
            return desired_v
        diff = desired_v - self._base_speed_ms
        max_step = self.speed_ramp_rate * dt
        if abs(diff) <= max_step:
            self._base_speed_ms = desired_v
        elif diff > 0.0:
            self._base_speed_ms += max_step
        else:
            self._base_speed_ms -= max_step
        return self._base_speed_ms

    def set_joystick(self, bearing_deg: float | None, strength: float = 1.0, cancel_event=None) -> None:
        """设置摇杆方向；一旦操作摇杆，自动从路线巡航无缝切为手控摇杆。"""
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                return
            if bearing_deg is None or strength <= 0.0:
                if self.mode == "joystick":
                    self.mode = "idle"
                    self.joystick_strength = 0.0
                    self.current_speed_ms = 0.0
                    self._base_speed_ms = self.target_speed_ms
                    self._pause_feeder()
                return
            was_route = (self.mode == "route")
            was_idle = (self.mode == "idle")
            self.mode = "joystick"
            self.bearing = float(bearing_deg) % 360.0
            self.joystick_strength = max(0.15, min(1.0, float(strength)))
            if was_idle:
                self._base_speed_ms = max(MIN_SPEED_MS * 0.5, self.target_speed_ms * self.joystick_strength)
                self._last_tick = self._clock.monotonic()
            if was_route:
                self.log("摇杆接管控制：已切换为手动方向 %.0f°" % self.bearing)

    def start_route(self, route, target_km: float | None = None, snap_to_start: bool = False) -> None:
        with self._lock:
            was_idle = (self.mode == "idle")
            self._route = route
            self._route_target_m = float(target_km) * 1000.0 if (target_km and target_km > 0) else None
            self._route_run_m = 0.0
            self._route_sway_n = 0.0
            self._route_sway_e = 0.0
            amp = max(0.0, min(MAX_ROUTE_SWAY_M, float(self.route_sway_m)))
            self._route_sway_target_m = self._rng.uniform(-0.85 * amp, 0.85 * amp) if amp > 0.0 else 0.0
            self._route_sway_retarget_m = self._rng.uniform(25.0, 60.0)
            if snap_to_start or self._route_dist <= 0.0:
                self._route_dist = 0.0
                lat, lon = route.position_at(0.0)
                self.set_position(lat, lon, push_to_client=True, reset_trail=False)
            if was_idle:
                self._base_speed_ms = self.target_speed_ms
            self.mode = "route"
            self._last_tick = self._clock.monotonic()
            sway_desc = ("，左右随机晃动 ±%.1fm" % amp) if (self.natural_sway and amp > 0.0) else "，贴线巡航"
            self.log("开始沿路线自动巡航（单圈 %.1f m，目标速度 %.2f m/s · %s%s）" % (
                getattr(route, "lap_length_m", route.length),
                self.target_speed_ms,
                speed_to_pace_str(self.target_speed_ms),
                sway_desc,
            ))

    def stop_motion(self, quiet: bool = False, cancel_event=None) -> None:
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                return
            was_moving = self.mode != "idle"
            self.mode = "idle"
            self.joystick_strength = 0.0
            self.current_speed_ms = 0.0
            self._base_speed_ms = self.target_speed_ms
            self._pause_feeder()
            self._last_tick = self._clock.monotonic()
            if was_moving and not quiet:
                self.log("已停止移动与摇一摇（累计 %.0f m）" % self.moved_m)

    def set_hold_reason(self, reason: str | None) -> None:
        """由后台状态监测同步人脸验证 / 手动暂停护航状态。"""
        with self._lock:
            if reason == self._hold_reason:
                return
            prev = self._hold_reason
            self._hold_reason = reason
            self._last_tick = self._clock.monotonic()
            if reason == "face":
                self._pause_feeder()
                if self.face_action == "slow":
                    self.log("检测到人脸验证：已停止 MuMu 摇一摇并切换低速微移")
                else:
                    self.current_speed_ms = 0.0
                    self.log("检测到人脸验证：已停止 MuMu 摇一摇与定位移动")
            elif reason == "paused":
                self._pause_feeder()
                self.current_speed_ms = 0.0
                self.log("检测到 App 手动暂停：已停止 MuMu 摇一摇与定位移动")
            elif reason is not None:
                self._pause_feeder()
                self.current_speed_ms = 0.0
                self.log("暂未取得有效跑步画面：已停止 MuMu 摇一摇与定位移动")
            elif prev is not None:
                self.log("人脸验证/暂停已解除，恢复控制。")

    # ---------- 单步推进（可直接单测） ----------
    def _effective_speed(self, base_v: float) -> float:
        if not self.random_speed or self.jitter_ratio <= 0.0:
            return base_v
        # 平滑随机游走（均值回归），避免生硬的帧间阶跃
        self._speed_noise = self._speed_noise * 0.78 + self._rng.uniform(-1.0, 1.0) * 0.22
        factor = 1.0 + max(-self.jitter_ratio, min(self.jitter_ratio, self._speed_noise * self.jitter_ratio * 1.6))
        return max(MIN_SPEED_MS * 0.8, min(MAX_SPEED_MS, base_v * factor))

    def _effective_bearing(self, bearing: float) -> float:
        if not self.natural_sway:
            return bearing
        self._sway_noise = self._sway_noise * 0.80 + self._rng.uniform(-1.0, 1.0) * 0.20
        return (bearing + self._sway_noise * 2.5) % 360.0

    def _step_route_sway(self, bearing_deg: float, dist_m: float, dt: float) -> tuple[float, float]:
        """沿路线巡航时的 2D 平滑横向随机偏移（北/东米数），兼顾拐弯平滑与多圈自然错开。"""
        amp = max(0.0, min(MAX_ROUTE_SWAY_M, float(self.route_sway_m)))
        if not self.natural_sway or amp <= 0.0:
            target_n = 0.0
            target_e = 0.0
        else:
            self._route_sway_retarget_m -= dist_m
            if self._route_sway_retarget_m <= 0.0:
                self._route_sway_target_m = self._rng.uniform(-amp, amp)
                self._route_sway_retarget_m = self._rng.uniform(30.0, 85.0)
            self._sway_noise = self._sway_noise * 0.85 + self._rng.uniform(-1.0, 1.0) * 0.15
            desired_lat = max(-amp, min(amp, self._route_sway_target_m + self._sway_noise * amp * 0.25))
            perp_rad = math.radians((bearing_deg + 90.0) % 360.0)
            target_n = math.cos(perp_rad) * desired_lat
            target_e = math.sin(perp_rad) * desired_lat

        dn = target_n - self._route_sway_n
        de = target_e - self._route_sway_e
        gap = math.hypot(dn, de)
        if gap > 1e-6:
            alpha = 1.0 - math.exp(-dt / 3.0)
            max_step = min(0.45 * dt, 0.20 * dist_m + 0.06)
            step_len = min(gap * alpha, max_step)
            self._route_sway_n += dn / gap * step_len
            self._route_sway_e += de / gap * step_len
        if amp > 0.0:
            mag = math.hypot(self._route_sway_n, self._route_sway_e)
            if mag > amp:
                scale = amp / mag
                self._route_sway_n *= scale
                self._route_sway_e *= scale
        elif gap <= 1e-6:
            self._route_sway_n = 0.0
            self._route_sway_e = 0.0
        return self._route_sway_n, self._route_sway_e

    def _append_trail(self, lat: float, lon: float) -> None:
        if not self.trail or haversine(self.trail[-1][0], self.trail[-1][1], lat, lon) >= 1.5:
            self.trail.append((lat, lon))
            if len(self.trail) > 4000:
                self.trail = self.trail[-3000:]

    def step(self) -> EngineSnapshot:
        with self._lock:
            now = self._clock.monotonic()
            dt = min(max(0.0, now - self._last_tick), 1.5)
            self._last_tick = now

            if self._hold_reason is not None:
                self._pause_feeder()
                if self._hold_reason == "face" and self.face_action == "slow" and self.mode != "idle" and dt > 0:
                    dn = math.cos(math.radians(self.bearing)) * FACE_SLOW_SPEED_MS * dt
                    de = math.sin(math.radians(self.bearing)) * FACE_SLOW_SPEED_MS * dt
                    lat, lon = offset_meters(self.lat, self.lon, dn, de)
                    self._send_position(lat, lon)
                    self.lat, self.lon = lat, lon
                    self.current_speed_ms = FACE_SLOW_SPEED_MS
                    self.moved_m += FACE_SLOW_SPEED_MS * dt
                    self._append_trail(self.lat, self.lon)
                else:
                    self.current_speed_ms = 0.0
                return self.snapshot()

            if self.mode == "idle" or dt <= 0.0:
                if self.mode == "idle":
                    self.current_speed_ms = 0.0
                    self._pause_feeder()
                return self.snapshot()

            if self.mode == "joystick":
                desired_v = max(MIN_SPEED_MS * 0.5, self.target_speed_ms * self.joystick_strength)
                base_v = self._ramp_speed(desired_v, dt)
                v = self._effective_speed(base_v)
                b = self._effective_bearing(self.bearing)
                dist_m = v * dt
                dn = math.cos(math.radians(b)) * dist_m
                de = math.sin(math.radians(b)) * dist_m
                lat, lon = offset_meters(self.lat, self.lon, dn, de)
                self._send_position(lat, lon)
                self.lat, self.lon = lat, lon
                self.current_speed_ms = v
                self.moved_m += dist_m
                self._append_trail(self.lat, self.lon)
                self._ensure_feeder_running(v)
                return self.snapshot()

            if self.mode == "route" and self._route is not None:
                base_v = self._ramp_speed(self.target_speed_ms, dt)
                v = self._effective_speed(base_v)
                dist_m = v * dt
                next_dist = self._route_dist + dist_m
                total_len = float(getattr(self._route, "total_distance_m", self._route.length))
                lap_len = float(getattr(self._route, "lap_length_m", self._route.length))
                if next_dist >= total_len and lap_len > 0:
                    next_dist %= lap_len
                base_lat, base_lon = self._route.position_at(next_dist)
                bearing = float(self._route.bearing_at(next_dist))
                sway_n, sway_e = self._step_route_sway(bearing, dist_m, dt)
                lat, lon = offset_meters(base_lat, base_lon, sway_n, sway_e) if (sway_n or sway_e) else (base_lat, base_lon)
                self._send_position(lat, lon)
                self._route_dist = next_dist
                self.bearing = bearing
                self.lat, self.lon = lat, lon
                self.current_speed_ms = v
                self.moved_m += dist_m
                self._route_run_m += dist_m
                self._append_trail(self.lat, self.lon)
                self._ensure_feeder_running(v)
                if self._route_target_m is not None and self._route_run_m >= self._route_target_m:
                    self.log("✔ 路线巡航已达到设定里程 %.2f km，已自动停下。" % (self._route_run_m / 1000.0))
                    self.stop_motion(quiet=True)
                return self.snapshot()

            return self.snapshot()

    def snapshot(self) -> EngineSnapshot:
        with self._lock:
            lap_m = float(getattr(self._route, "lap_length_m", self._route.length)) if self._route is not None else 0.0
            return EngineSnapshot(
                mode="hold" if self._hold_reason else self.mode,
                hold_reason=self._hold_reason,
                lat=self.lat,
                lon=self.lon,
                bearing=self.bearing,
                speed_ms=self.current_speed_ms,
                target_speed_ms=self.target_speed_ms,
                moved_m=self.moved_m,
                route_progress_m=self._route_dist,
                route_lap_m=lap_m,
                feeder_active=self.feeder_active,
                steps=int(getattr(self._feeder, "steps", 0)) if self._feeder is not None else 0,
                random_speed=self.random_speed,
                natural_sway=self.natural_sway,
                ramped_speed_ms=self._base_speed_ms,
            )
