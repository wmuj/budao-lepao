# -*- coding: utf-8 -*-
"""步道乐跑桌面控制台（三标签一体化：摇杆 / 路线 / 工具）。

核心亮点：
  1. 摇杆页：实时 RapidOCR 仪表盘（距离/用时/均速安全配色/打卡数/打卡点实时逼近趋势）+
     360° 虚拟摇杆（支持松手停/定速巡航切换）+ WASD/方向键 8 向组合 + 空格急停 +
     速度/配速联动滑块 + 随机变速/自然微抖 + 「一键自动寻点（触碰摇杆秒级接管）」。
  2. 路线页：支持高德/OSM 在线底图与离线网格回退的交互地图，左键画点/拖拽改点、右键删点、
     中键或 Shift+左键拖动、滚轮定点缩放；支持地点搜索、GCJ-02/WGS-84/BD-09 坐标跳转、
     折线闭合/单路往返/6点标准操场实时曲线预览、track.json 保存加载与沿线巡航。
  3. 工具页：与 campus_run.py 共享 config.json 配置热保存，内置环境风控自检（--check）、
     当前路线几何体检、11 场景离线仿真预演、GPS 强制刷新与完整日志面板。
  4. 全局护航：动静同步 MuMu 摇一摇步频、后台防抖隐藏模拟器窗口、人脸验证/手动暂停自动停摇。
"""
from __future__ import annotations

import argparse
import contextlib
from datetime import datetime
import io
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import campus_run  # noqa: E402
from campus_state import RunState  # noqa: E402
from lepao.console_core import (  # noqa: E402
    DEFAULT_SPEED_PRESETS,
    DIRECTION_BEARINGS,
    MAX_SPEED_MS,
    MIN_SPEED_MS,
    TILE_SOURCES,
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
    search_place,
    speed_to_pace_str,
    vector_to_bearing_strength,
)
from lepao.geo import haversine, meters_per_degree  # noqa: E402
from lepao.mumu import MuMuLocationClient, discover_mumu, list_mumu_vms  # noqa: E402
from screen_state import ScreenReader, read_screen_state  # noqa: E402


# -------------------- 视觉调色板 --------------------

BG_APP = "#F3F5F8"
BG_CARD = "#FFFFFF"
BG_HEADER = "#1E293B"
BG_HEADER_SUB = "#334155"
BORDER_CARD = "#DCE3EC"
TEXT_PRIMARY = "#0F172A"
TEXT_SECONDARY = "#475569"
TEXT_MUTED = "#94A3B8"
ACCENT_GREEN = "#10B981"
ACCENT_GREEN_DARK = "#059669"
ACCENT_BLUE = "#2563EB"
ACCENT_RED = "#DC2626"
ACCENT_RED_DARK = "#B91C1C"
ACCENT_AMBER = "#D97706"

FONT_UI = "Microsoft YaHei UI" if sys.platform == "win32" else "TkDefaultFont"
FONT_MONO = "Consolas" if sys.platform == "win32" else "Courier"
# 实机单帧截屏+OCR 常见 1.5~4s（含轮询间隔）；放宽断流阈值避免误停摇一摇，
# 人脸弹窗与手动暂停仍保持首帧 0 延迟立即停摇。
OCR_MAX_AGE_S = 12.0

ROUTE_MODE_CHOICES = [
    ("沿路闭合环形 (polyline · closed)", "polyline", "closed"),
    ("沿路单路往返 (polyline · back_and_forth)", "polyline", "back_and_forth"),
    ("6点标准操场 (stadium)", "stadium", "closed"),
]

MAP_LAYER_CHOICES = [
    ("高德卫星+路网 (GCJ-02)", "amap_sat", "gcj02"),
    ("高德街道 (GCJ-02)", "amap", "gcj02"),
    ("OSM底图 (WGS-84)", "osm", "wgs84"),
    ("离线网格 (GCJ-02)", "offline", "gcj02"),
]

JOY_LAYER_CHOICES = [
    ("卫星", "amap_sat", "gcj02"),
    ("街道", "amap", "gcj02"),
    ("离线", "offline", "gcj02"),
]

DIR_LABELS = [
    ("↖ 西北", "NW"), ("↑ 正北", "N"), ("↗ 东北", "NE"),
    ("← 正西", "W"),  ("■ 停", None),  ("→ 正东", "E"),
    ("↙ 西南", "SW"), ("↓ 正南", "S"), ("↘ 东南", "SE"),
]


def _enable_high_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            import ctypes
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _format_duration(seconds: int) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return "%02d:%02d:%02d" % (h, m, sec) if h > 0 else "%02d:%02d" % (m, sec)


def _bearing_compass(deg: float) -> str:
    names = ("正北", "东北", "正东", "东南", "正南", "西南", "正西", "西北")
    idx = int(((deg % 360.0) + 22.5) // 45.0) % 8
    return names[idx]


def _is_text_input_widget(widget) -> bool:
    if widget is None:
        return False
    if isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox, tk.Text, tk.Spinbox, ttk.Spinbox)):
        return True
    try:
        cls = str(widget.winfo_class())
        return cls in ("Entry", "TEntry", "TCombobox", "Text", "Spinbox", "TSpinbox")
    except Exception:
        return False


class LepaoConsoleApp:
    """步道乐跑三标签桌面控制台主窗体。"""

    def __init__(self, root: tk.Tk, config_path: str | Path = "config.json",
                 offline: bool = False, vm_index: int | None = None):
        self.root = root
        self.config_path = Path(config_path).resolve()
        if self.config_path.name.lower() == "config.json":
            self.extra_config_path = self.config_path.parent / "console_settings.json"
        else:
            self.extra_config_path = self.config_path.parent / ("console_settings_%s.json" % self.config_path.stem)
        self.offline = bool(offline)

        load_extra = self.extra_config_path if self.extra_config_path.exists() else (self.config_path.parent / "console_settings.json")
        self.settings = ConsoleSettings.load(self.config_path, load_extra)
        if vm_index is not None:
            self.settings.vm_index = max(0, int(vm_index))
        self.route_doc = RouteDocument()
        self.tile_cache = TileCache()

        # 连接与监测状态
        self.client: MuMuLocationClient | None = None
        self.reader: ScreenReader | None = None
        self._adb_serial: str | None = None
        self._connected = False
        self._window_parked = False
        self._conn_lock = threading.Lock()
        self._connection_generation = 0
        self._connecting = False

        # 后台 OCR / 自动寻点状态
        self._ocr_stop = threading.Event()
        self._ocr_thread: threading.Thread | None = None
        self._ocr_state: RunState | None = None
        self._ocr_display_state: RunState | None = None
        self._ocr_stamp: float = 0.0
        self._ocr_received_at: float = 0.0
        self._ocr_clock_str: str = "未刷新"
        self._ocr_last_cp_name: str = ""
        self._ocr_prev_cp_dist: float | None = None
        self._ocr_cp_trend: str = ""
        self._ocr_lock = threading.Lock()
        self._auto_cp_cancel: threading.Event | None = None
        self._auto_cp_thread: threading.Thread | None = None

        # UI 线程消息队列
        self._ui_queue: queue.Queue = queue.Queue()

        # 运动引擎
        self.engine = MotionEngine(
            client=None,
            start_lat=self.settings.start_lat,
            start_lon=self.settings.start_lon,
            tick_interval_s=self.settings.tick_interval_s,
            jitter_ratio=self.settings.jitter_ratio,
            face_action=self.settings.face_action,
            speed_ramp_rate=self.settings.speed_ramp_rate,
            route_sway_m=self.settings.route_sway_m,
            logger=lambda msg: self._post_log(msg, route=True),
        )
        self.engine.set_speed(pace_min_to_speed(self.settings.pace), instant=True)

        # 摇杆与卫星背景地图交互状态
        self._joy_center = (350.0, 260.0)
        self._joy_radius = 62.0
        self._joy_dragging = False
        self._joy_vec = (0.0, 0.0)
        self._joy_map_center = (self.settings.start_lat, self.settings.start_lon)
        self._joy_map_zoom = 17
        self._joy_map_layer = "amap_sat"
        self._joy_map_coord = "gcj02"
        self._joy_pan_anchor: tuple[float, float, float, float] | None = None
        self._joy_map_dirty = True
        self._joy_tile_tk_refs: list[ImageTk.PhotoImage] = []
        self._active_dir_key: str | None = None
        self._pressed_keys: set[str] = set()
        self._dir_buttons: dict[str, tk.Button] = {}
        self._preset_buttons: list[tk.Button] = []

        # 路线页地图交互状态
        self._map_center = (self.settings.start_lat, self.settings.start_lon)
        self._map_zoom = 17
        self._map_layer = "amap_sat"
        self._map_coord = "gcj02"
        self._map_pan_anchor: tuple[float, float, float, float] | None = None
        self._map_drag_pt_idx: int | None = None
        self._map_dirty = True
        self._last_drawn_pos: tuple[float, float, float] | None = None
        self._last_joy_state: tuple | None = None
        self._tile_tk_refs: list[ImageTk.PhotoImage] = []
        self._search_results: list[dict] = []
        self._vm_choices: list[dict] = []
        self._vm_label_to_index: dict[str, int] = {}
        self._syncing_speed = False
        self._closing = False

        # 如果 config.json 配有有效轨迹文件，自动加载并居中地图
        self._autoload_configured_track()

        # 构建界面
        self._setup_window()
        self._setup_styles()
        self._build_header()
        self._build_tabs()
        self._build_statusbar()
        self._configure_non_text_focus(self.root)
        self._bind_global_keys()

        # 启动运动循环与 UI 定时刷新
        self.engine.start_loop()
        self._refresh_route_stats()
        self._post_log("控制台已就绪。拖动摇杆、按 WASD/方向键或加载路线即可开始；空格键随时急停。", route=True)
        if self.offline:
            self._set_conn_badge("离线演示模式（未连接模拟器）", "#94A3B8")
        else:
            self.reconnect_async()

        self.root.after(80, self._ui_tick)

    # -------------------- 启动初始化 --------------------

    def _autoload_configured_track(self) -> None:
        tf = (self.settings.track_file or "").strip()
        if not tf:
            return
        p = Path(tf)
        if not p.is_absolute():
            p = self.config_path.parent / p
        if not p.exists():
            return
        try:
            self.route_doc = RouteDocument.load_track_json(p)
            if self.route_doc.points_wgs:
                lat0, lon0 = self.route_doc.points_wgs[0]
                self.engine.set_start(lat0, lon0)
                self.engine.set_position(lat0, lon0, push_to_client=False, reset_trail=True)
                self._map_center = (lat0, lon0)
                self._joy_map_center = (lat0, lon0)
        except Exception:
            pass

    def _update_window_title(self) -> None:
        tag = "#%d 离线" % self.settings.vm_index if self.offline else "#%d" % self.settings.vm_index
        self.root.title("步道乐跑控制台 [%s] · 摇杆 / 路线 / 护航" % tag)

    def _setup_window(self) -> None:
        self._update_window_title()
        self.root.geometry("1140x780")
        self.root.minsize(960, 640)
        self.root.configure(bg=BG_APP)
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", font=(FONT_UI, 9), background=BG_APP, foreground=TEXT_PRIMARY)
        style.configure("TNotebook", background=BG_APP, borderwidth=0, tabmargins=[10, 6, 10, 0])
        style.configure(
            "TNotebook.Tab",
            font=(FONT_UI, 10, "bold"),
            padding=[18, 7],
            background="#E2E8F0",
            foreground=TEXT_SECONDARY,
            borderwidth=0,
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", BG_CARD)],
            foreground=[("selected", TEXT_PRIMARY)],
        )
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("TScale", background=BG_CARD, troughcolor="#E2E8F0")
        style.configure("TCheckbutton", background=BG_CARD, foreground=TEXT_PRIMARY, font=(FONT_UI, 9))
        style.configure("TCombobox", fieldbackground="#FFFFFF", background="#FFFFFF")

    # -------------------- 顶栏与底栏 --------------------

    def _build_header(self) -> None:
        header = tk.Frame(self.root, bg=BG_HEADER, height=52)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        left = tk.Frame(header, bg=BG_HEADER)
        left.pack(side="left", padx=16, fill="y")
        tk.Label(
            left, text="步道乐跑控制台", bg=BG_HEADER, fg="#FFFFFF",
            font=(FONT_UI, 13, "bold"),
        ).pack(side="left", pady=10)
        tk.Label(
            left, text="v2.2 Pro", bg=BG_HEADER_SUB, fg="#34D399",
            font=(FONT_UI, 8, "bold"), padx=7, pady=2,
        ).pack(side="left", padx=(10, 0), pady=14)

        self.var_vm_pick = tk.StringVar(value="#%d" % self.settings.vm_index)
        self.cmb_vm = ttk.Combobox(
            left, textvariable=self.var_vm_pick, state="readonly", width=16,
            font=(FONT_UI, 8),
        )
        self.cmb_vm.pack(side="left", padx=(10, 3), pady=13)
        self.cmb_vm.bind("<<ComboboxSelected>>", self._on_vm_selected)
        self.btn_refresh_vms = tk.Button(
            left, text="⟳", command=self.refresh_vm_list_async,
            bg=BG_HEADER_SUB, fg="#E2E8F0", activebackground="#475569", activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=6, pady=2, font=(FONT_UI, 9, "bold"), cursor="hand2",
        )
        self.btn_refresh_vms.pack(side="left", padx=(0, 3), pady=13)
        self.btn_spawn_window = tk.Button(
            left, text="+双开", command=self.open_sibling_console,
            bg=BG_HEADER_SUB, fg="#34D399", activebackground="#475569", activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=7, pady=2, font=(FONT_UI, 8, "bold"), cursor="hand2",
        )
        self.btn_spawn_window.pack(side="left", pady=13)
        self._sync_vm_combo_selection()

        right = tk.Frame(header, bg=BG_HEADER)
        right.pack(side="right", padx=14, fill="y")

        self.var_conn = tk.StringVar(value="● 正在连接 MuMu…")
        self.lbl_conn = tk.Label(
            right, textvariable=self.var_conn, bg=BG_HEADER, fg="#CBD5E1",
            font=(FONT_UI, 9),
        )
        self.lbl_conn.pack(side="left", padx=(0, 12))

        self.var_feeder = tk.StringVar(value="步频: 静止")
        self.lbl_feeder = tk.Label(
            right, textvariable=self.var_feeder, bg=BG_HEADER_SUB, fg="#CBD5E1",
            font=(FONT_UI, 8), padx=8, pady=3,
        )
        self.lbl_feeder.pack(side="left", padx=(0, 8))

        self.var_guard = tk.StringVar(value="护航: 待命")
        self.lbl_guard = tk.Label(
            right, textvariable=self.var_guard, bg=BG_HEADER_SUB, fg="#34D399",
            font=(FONT_UI, 8, "bold"), padx=8, pady=3,
        )
        self.lbl_guard.pack(side="left", padx=(0, 10))

        self.btn_park = tk.Button(
            right, text="隐藏窗口", command=self.toggle_park_window,
            bg=BG_HEADER_SUB, fg="#E2E8F0", activebackground="#475569", activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=10, pady=4, font=(FONT_UI, 9), cursor="hand2",
        )
        self.btn_park.pack(side="left", padx=(0, 6))

        self.btn_reconnect = tk.Button(
            right, text="重新连接", command=self.reconnect_async,
            bg="#FFFFFF", fg=TEXT_PRIMARY, activebackground="#E2E8F0",
            relief="flat", bd=0, padx=10, pady=4, font=(FONT_UI, 9, "bold"), cursor="hand2",
        )
        self.btn_reconnect.pack(side="left")

    def _build_statusbar(self) -> None:
        bar = tk.Frame(self.root, bg="#E8EDF3", height=26)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)

        self.var_status_left = tk.StringVar(value="模式: 待机 | 坐标: -- | 累计位移: 0 m")
        tk.Label(
            bar, textvariable=self.var_status_left, bg="#E8EDF3", fg=TEXT_SECONDARY,
            font=(FONT_MONO, 8), anchor="w",
        ).pack(side="left", padx=12)

        self.var_status_right = tk.StringVar(value="未刷新")
        tk.Label(
            bar, textvariable=self.var_status_right, bg="#E8EDF3", fg=TEXT_SECONDARY,
            font=(FONT_UI, 8), anchor="e",
        ).pack(side="right", padx=12)

    # -------------------- 三标签页搭建 --------------------

    def _build_tabs(self) -> None:
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(4, 6))

        self.tab_joy = tk.Frame(self.notebook, bg=BG_APP)
        self.tab_route = tk.Frame(self.notebook, bg=BG_APP)
        self.tab_tools = tk.Frame(self.notebook, bg=BG_APP)

        self.notebook.add(self.tab_joy, text="  摇杆  ")
        self.notebook.add(self.tab_route, text="  路线  ")
        self.notebook.add(self.tab_tools, text="  工具  ")

        self._build_joystick_tab()
        self._build_route_tab()
        self._build_tools_tab()

    def _make_card(self, parent, title: str | None = None, **pack_kw) -> tk.Frame:
        outer = tk.Frame(parent, bg=BG_CARD, highlightbackground=BORDER_CARD, highlightthickness=1)
        if pack_kw:
            outer.pack(**pack_kw)
        if title:
            tk.Label(
                outer, text=title, bg=BG_CARD, fg=TEXT_PRIMARY,
                font=(FONT_UI, 10, "bold"), anchor="w",
            ).pack(fill="x", padx=14, pady=(8, 3))
        return outer

    # ========== Tab 1: 摇杆 ==========

    def _build_joystick_tab(self) -> None:
        # 1) 顶部实时仪表盘卡片
        dash = self._make_card(self.tab_joy, fill="x", padx=8, pady=(6, 6))
        grid = tk.Frame(dash, bg=BG_CARD)
        grid.pack(fill="x", padx=16, pady=(8, 4))
        for col in range(4):
            grid.columnconfigure(col, weight=1)

        self.var_dash_dist = tk.StringVar(value="0.00 km")
        self.var_dash_time = tk.StringVar(value="00:00")
        self.var_dash_pace = tk.StringVar(value="--")
        self.var_dash_cp = tk.StringVar(value="0 / %d" % self.settings.cps)

        metrics = [
            ("距离", self.var_dash_dist, "lbl_dash_dist"),
            ("用时", self.var_dash_time, "lbl_dash_time"),
            ("配速", self.var_dash_pace, "lbl_dash_pace"),
            ("已打卡", self.var_dash_cp, "lbl_dash_cp"),
        ]
        for col, (label, var, attr) in enumerate(metrics):
            cell = tk.Frame(grid, bg=BG_CARD)
            cell.grid(row=0, column=col, sticky="w", padx=(0, 12))
            tk.Label(cell, text=label, bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 9)).pack(anchor="w")
            lbl = tk.Label(cell, textvariable=var, bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 18, "bold"))
            lbl.pack(anchor="w")
            setattr(self, attr, lbl)

        sep = tk.Frame(dash, bg="#EEF2F6", height=1)
        sep.pack(fill="x", padx=14, pady=(2, 4))

        cp_row = tk.Frame(dash, bg=BG_CARD)
        cp_row.pack(fill="x", padx=16, pady=(0, 7))

        self.var_cp_info = tk.StringVar(value="打卡点：等待连接模拟器或 App 开始跑步")
        self.lbl_cp_info = tk.Label(
            cp_row, textvariable=self.var_cp_info, bg=BG_CARD, fg=TEXT_SECONDARY,
            font=(FONT_UI, 9), anchor="w",
        )
        self.lbl_cp_info.pack(side="left", fill="x", expand=True)

        self.var_cp_trend = tk.StringVar(value="")
        self.lbl_cp_trend = tk.Label(
            cp_row, textvariable=self.var_cp_trend, bg=BG_CARD, fg=ACCENT_GREEN_DARK,
            font=(FONT_UI, 9, "bold"),
        )
        self.lbl_cp_trend.pack(side="left", padx=(6, 12))

        self.btn_auto_cp = tk.Button(
            cp_row, text="🧭 自动寻当前打卡点", command=self.toggle_auto_checkpoint,
            bg=ACCENT_BLUE, fg="#FFFFFF", activebackground="#1D4ED8", activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=12, pady=4, font=(FONT_UI, 9, "bold"), cursor="hand2",
        )
        self.btn_auto_cp.pack(side="right")

        # 2) 主体左右分栏
        body = tk.Frame(self.tab_joy, bg=BG_APP)
        body.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        # 左侧：卫星图实时轨迹 + 右下角悬浮 360° 摇杆
        joy_card = self._make_card(body)
        joy_card.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        joy_hdr = tk.Frame(joy_card, bg=BG_CARD)
        joy_hdr.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(
            joy_hdr, text="卫星图 · 摇杆", bg=BG_CARD, fg=TEXT_PRIMARY,
            font=(FONT_UI, 10, "bold"), anchor="w",
        ).pack(side="left")

        self.var_joy_follow = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            joy_hdr, text="跟随", variable=self.var_joy_follow,
            command=self._on_joy_follow_toggled,
        ).pack(side="right", padx=(4, 0))

        self.var_joy_layer = tk.StringVar(value=JOY_LAYER_CHOICES[0][0])
        cmb_jlayer = ttk.Combobox(
            joy_hdr, textvariable=self.var_joy_layer,
            values=[c[0] for c in JOY_LAYER_CHOICES], state="readonly", width=5,
        )
        cmb_jlayer.pack(side="right", padx=(4, 2))
        cmb_jlayer.bind("<<ComboboxSelected>>", self._on_joy_layer_changed)

        for txt, cmd in (
            ("+", lambda: self._adjust_joy_zoom(1)),
            ("-", lambda: self._adjust_joy_zoom(-1)),
            ("定位", self.center_joy_on_current),
            ("清迹", self.clear_trail_marks),
        ):
            tk.Button(
                joy_hdr, text=txt, command=cmd,
                bg="#F8FAFC", fg=TEXT_PRIMARY, relief="solid", bd=1,
                padx=5, pady=1, font=(FONT_UI, 8), cursor="hand2",
            ).pack(side="right", padx=(0, 3))

        self.var_joy_heading = tk.StringVar(value="待机 · 右下角拖动摇杆或按 WASD")

        self.joy_canvas = tk.Canvas(
            joy_card, width=420, height=280, bg="#1E293B", highlightthickness=0, cursor="hand2",
        )
        self.joy_canvas.pack(fill="both", expand=True, padx=6, pady=(0, 2))
        self.joy_canvas.bind("<Configure>", lambda _e: self._mark_joy_map_dirty())
        self.joy_canvas.bind("<ButtonPress-1>", self._on_joy_press)
        self.joy_canvas.bind("<B1-Motion>", self._on_joy_drag)
        self.joy_canvas.bind("<ButtonRelease-1>", self._on_joy_release)
        self.joy_canvas.bind("<MouseWheel>", self._on_joy_wheel)
        self.joy_canvas.bind("<Button-3>", lambda _e: self.center_joy_on_current())

        joy_opts = tk.Frame(joy_card, bg=BG_CARD)
        joy_opts.pack(fill="x", padx=12, pady=(2, 6))
        self.var_joy_hold = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            joy_opts, text="松手保持方向 (定速巡航)", variable=self.var_joy_hold,
        ).pack(side="left")
        tk.Label(
            joy_opts,
            text="拖空白处看地图 · 滚轮缩放 · 空格急停",
            bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8),
        ).pack(side="right")
        self._draw_joystick()

        # 右侧：快捷方向 + 速度与操控
        right_col = tk.Frame(body, bg=BG_APP)
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        # 快捷方向 3×3
        dir_card = self._make_card(right_col, title="快捷方向（点击即持续行进）", fill="x", pady=(0, 6))
        dir_grid = tk.Frame(dir_card, bg=BG_CARD)
        dir_grid.pack(fill="x", padx=14, pady=(2, 8))
        for c in range(3):
            dir_grid.columnconfigure(c, weight=1)

        for idx, (label, dkey) in enumerate(DIR_LABELS):
            r, c = divmod(idx, 3)
            if dkey is None:
                btn = tk.Button(
                    dir_grid, text=label, command=self.emergency_stop,
                    bg="#FEE2E2", fg=ACCENT_RED_DARK, activebackground="#FECACA",
                    relief="solid", bd=1, pady=5, font=(FONT_UI, 9, "bold"), cursor="hand2",
                )
            else:
                btn = tk.Button(
                    dir_grid, text=label, command=lambda k=dkey: self._on_quick_dir(k),
                    bg="#F8FAFC", fg=TEXT_PRIMARY, activebackground="#DCFCE7",
                    relief="solid", bd=1, pady=5, font=(FONT_UI, 9), cursor="hand2",
                )
                self._dir_buttons[dkey] = btn
            btn.grid(row=r, column=c, sticky="ew", padx=3, pady=3)

        # 速度与动作控制卡片
        spd_card = self._make_card(right_col, title="速度与拟人抖动（平缓变速）", fill="both", expand=True)

        spd_top = tk.Frame(spd_card, bg=BG_CARD)
        spd_top.pack(fill="x", padx=14, pady=(2, 2))
        self.var_speed_val = tk.DoubleVar(value=round(self.engine.target_speed_ms, 2))
        self.var_speed_text = tk.StringVar(value=self._format_speed_text(self.engine.target_speed_ms))
        tk.Label(
            spd_top, textvariable=self.var_speed_text, bg=BG_CARD, fg=TEXT_PRIMARY,
            font=(FONT_UI, 11, "bold"),
        ).pack(side="left")
        self.var_speed_ramp = tk.StringVar(value="")
        self.lbl_speed_ramp = tk.Label(
            spd_top, textvariable=self.var_speed_ramp, bg=BG_CARD, fg=ACCENT_BLUE,
            font=(FONT_UI, 8, "bold"),
        )
        self.lbl_speed_ramp.pack(side="right")

        slider_row = tk.Frame(spd_card, bg=BG_CARD)
        slider_row.pack(fill="x", padx=14, pady=(4, 4))
        tk.Button(
            slider_row, text="−", command=lambda: self._nudge_speed(-0.05),
            bg="#F1F5F9", fg=TEXT_PRIMARY, activebackground="#E2E8F0",
            relief="solid", bd=1, width=2, pady=0, font=(FONT_UI, 9, "bold"), cursor="hand2",
        ).pack(side="left", padx=(0, 4))
        tk.Label(slider_row, text="%.1f" % MIN_SPEED_MS, bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(side="left")
        self.scale_joy_speed = ttk.Scale(
            slider_row, from_=MIN_SPEED_MS, to=MAX_SPEED_MS,
            variable=self.var_speed_val, command=self._on_speed_changed,
        )
        self.scale_joy_speed.pack(side="left", fill="x", expand=True, padx=6)
        tk.Label(slider_row, text="%.1f" % MAX_SPEED_MS, bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(side="left")
        tk.Button(
            slider_row, text="+", command=lambda: self._nudge_speed(0.05),
            bg="#F1F5F9", fg=TEXT_PRIMARY, activebackground="#E2E8F0",
            relief="solid", bd=1, width=2, pady=0, font=(FONT_UI, 9, "bold"), cursor="hand2",
        ).pack(side="left", padx=(4, 0))

        # 配速快捷档位（支持高亮、运行中平滑过渡及自定义编辑）
        preset_row = tk.Frame(spd_card, bg=BG_CARD)
        preset_row.pack(fill="x", padx=14, pady=(2, 8))
        self._preset_buttons = []
        for idx in range(4):
            btn = tk.Button(
                preset_row, text="", command=lambda i=idx: self._on_preset_clicked(i),
                bg="#F1F5F9", fg=TEXT_SECONDARY, activebackground="#E2E8F0",
                relief="flat", bd=0, padx=7, pady=3, font=(FONT_UI, 8), cursor="hand2",
            )
            btn.bind("<Button-3>", lambda _e: self.open_speed_presets_dialog())
            btn.pack(side="left", padx=(0, 5))
            self._preset_buttons.append(btn)
        tk.Button(
            preset_row, text="自定义", command=self.open_speed_presets_dialog,
            bg="#FFFFFF", fg=ACCENT_BLUE, activebackground="#EFF6FF",
            relief="solid", bd=1, padx=6, pady=2, font=(FONT_UI, 8), cursor="hand2",
        ).pack(side="right")
        self._refresh_preset_buttons()

        # 拟人随机变速 & 航向微抖
        chk_row = tk.Frame(spd_card, bg=BG_CARD)
        chk_row.pack(fill="x", padx=14, pady=(0, 6))
        self.var_random_speed = tk.BooleanVar(value=self.engine.random_speed)
        self.var_natural_sway = tk.BooleanVar(value=self.engine.natural_sway)
        ttk.Checkbutton(
            chk_row, text="随机变速（拟人配速波动）",
            variable=self.var_random_speed, command=self._on_motion_flags_changed,
        ).pack(side="left", padx=(0, 14))
        ttk.Checkbutton(
            chk_row, text="自然航向微抖",
            variable=self.var_natural_sway, command=self._on_motion_flags_changed,
        ).pack(side="left")

        # 急停与复位行
        act_row = tk.Frame(spd_card, bg=BG_CARD)
        act_row.pack(fill="x", padx=14, pady=(2, 8))
        tk.Button(
            act_row, text="立即停下 (Space)", command=self.emergency_stop,
            bg=ACCENT_RED, fg="#FFFFFF", activebackground=ACCENT_RED_DARK, activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=14, pady=6, font=(FONT_UI, 9, "bold"), cursor="hand2",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            act_row, text="复位到起点", command=self.reset_to_start,
            bg="#F1F5F9", fg=TEXT_PRIMARY, activebackground="#E2E8F0",
            relief="solid", bd=1, padx=12, pady=5, font=(FONT_UI, 9), cursor="hand2",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            act_row, text="当前点设为起点", command=self.set_current_as_start,
            bg="#F1F5F9", fg=TEXT_PRIMARY, activebackground="#E2E8F0",
            relief="solid", bd=1, padx=10, pady=5, font=(FONT_UI, 9), cursor="hand2",
        ).pack(side="left")

    # ========== Tab 2: 路线 ==========

    def _build_route_tab(self) -> None:
        container = tk.Frame(self.tab_route, bg=BG_APP)
        container.pack(fill="both", expand=True, padx=8, pady=8)
        container.columnconfigure(0, weight=3)
        container.columnconfigure(1, weight=2)
        container.rowconfigure(0, weight=1)

        # 左侧：检索栏 + 交互式地图画布
        left_pane = tk.Frame(container, bg=BG_APP)
        left_pane.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        bar_card = self._make_card(left_pane, fill="x", pady=(0, 6))

        # 地点搜索行
        r1 = tk.Frame(bar_card, bg=BG_CARD)
        r1.pack(fill="x", padx=10, pady=(8, 4))
        tk.Label(r1, text="搜索地点", bg=BG_CARD, fg=TEXT_SECONDARY, width=8, anchor="w").pack(side="left")
        self.var_search_q = tk.StringVar()
        ent_search = ttk.Entry(r1, textvariable=self.var_search_q, width=16)
        ent_search.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ent_search.bind("<Return>", lambda _e: self.on_search_place())
        self.btn_search = tk.Button(
            r1, text="搜索", command=self.on_search_place,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=10, pady=2, cursor="hand2",
        )
        self.btn_search.pack(side="left", padx=(0, 8))
        self.var_search_pick = tk.StringVar(value="搜索结果将显示在此")
        self.cmb_search = ttk.Combobox(r1, textvariable=self.var_search_pick, state="readonly", width=16)
        self.cmb_search.pack(side="left", fill="x", expand=True)
        self.cmb_search.bind("<<ComboboxSelected>>", self._on_search_selected)

        # 坐标跳转行
        r2 = tk.Frame(bar_card, bg=BG_CARD)
        r2.pack(fill="x", padx=10, pady=(2, 4))
        tk.Label(r2, text="坐标跳转", bg=BG_CARD, fg=TEXT_SECONDARY, width=8, anchor="w").pack(side="left")
        self.var_jump_lat = tk.StringVar()
        self.var_jump_lon = tk.StringVar()
        ttk.Entry(r2, textvariable=self.var_jump_lat, width=12).pack(side="left", padx=(0, 4))
        tk.Label(r2, text=",", bg=BG_CARD, fg=TEXT_MUTED).pack(side="left")
        ttk.Entry(r2, textvariable=self.var_jump_lon, width=12).pack(side="left", padx=(4, 6))
        self.var_jump_coord = tk.StringVar(value="gcj02")
        ttk.Combobox(
            r2, textvariable=self.var_jump_coord, values=("gcj02", "wgs84", "bd09"),
            state="readonly", width=7,
        ).pack(side="left", padx=(0, 6))
        tk.Button(
            r2, text="跳转", command=self.on_jump_coord,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=10, pady=2, cursor="hand2",
        ).pack(side="left")

        # 地图缩放与图层控制行
        r3 = tk.Frame(bar_card, bg=BG_CARD)
        r3.pack(fill="x", padx=10, pady=(2, 8))
        self.var_map_layer = tk.StringVar(value=MAP_LAYER_CHOICES[0][0])
        cmb_layer = ttk.Combobox(
            r3, textvariable=self.var_map_layer,
            values=[c[0] for c in MAP_LAYER_CHOICES], state="readonly", width=18,
        )
        cmb_layer.pack(side="left", padx=(0, 8))
        cmb_layer.bind("<<ComboboxSelected>>", self._on_map_layer_changed)

        for txt, cmd in (("回起点", self.center_map_start), ("居中路线", self.center_map_route)):
            tk.Button(
                r3, text=txt, command=cmd,
                bg="#F8FAFC", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=8, pady=2, cursor="hand2",
            ).pack(side="left", padx=(0, 4))

        self.var_zoom_badge = tk.StringVar(value="Z17")
        tk.Button(
            r3, text="放大 +", command=lambda: self._adjust_zoom(1),
            bg="#F8FAFC", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=8, pady=2, cursor="hand2",
        ).pack(side="right")
        tk.Button(
            r3, text="缩小 -", command=lambda: self._adjust_zoom(-1),
            bg="#F8FAFC", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=8, pady=2, cursor="hand2",
        ).pack(side="right", padx=(0, 4))
        tk.Label(
            r3, textvariable=self.var_zoom_badge, bg=BG_CARD, fg=TEXT_SECONDARY,
            font=(FONT_MONO, 9, "bold"),
        ).pack(side="right", padx=8)

        # 地图画布卡片
        map_card = self._make_card(left_pane, fill="both", expand=True)
        self.map_canvas = tk.Canvas(map_card, bg="#E9EEF5", highlightthickness=0, cursor="crosshair")
        self.map_canvas.pack(fill="both", expand=True, padx=4, pady=(4, 0))
        self.map_canvas.bind("<Configure>", lambda _e: self._mark_map_dirty())
        self.map_canvas.bind("<ButtonPress-1>", self._on_map_left_press)
        self.map_canvas.bind("<B1-Motion>", self._on_map_left_drag)
        self.map_canvas.bind("<ButtonRelease-1>", self._on_map_left_release)
        self.map_canvas.bind("<Button-3>", self._on_map_right_click)
        self.map_canvas.bind("<ButtonPress-2>", self._on_map_pan_start)
        self.map_canvas.bind("<B2-Motion>", self._on_map_pan_move)
        self.map_canvas.bind("<ButtonRelease-2>", self._on_map_pan_end)
        self.map_canvas.bind("<MouseWheel>", self._on_map_wheel)

        tk.Label(
            map_card,
            text="左键画点 / 拖节点微调 · 右键删点 · Shift+左键或中键拖动地图 · 滚轮缩放",
            bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8), anchor="w",
        ).pack(fill="x", padx=10, pady=5)

        # 右侧：统计 + 模式速度 + 按钮 + 路线日志
        right_pane = tk.Frame(container, bg=BG_APP)
        right_pane.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        stats_card = self._make_card(right_pane, fill="x", pady=(0, 6))
        st_top = tk.Frame(stats_card, bg=BG_CARD)
        st_top.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(st_top, text="单圈长度", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 9)).pack(side="left")
        self.var_route_len = tk.StringVar(value="0 m")
        tk.Label(
            st_top, textvariable=self.var_route_len, bg=BG_CARD, fg=TEXT_PRIMARY,
            font=(FONT_UI, 16, "bold"),
        ).pack(side="right")

        self.var_route_meta = tk.StringVar(value="尚未画点 · 请在左侧地图点击添加节点或加载 track.json")
        tk.Label(
            stats_card, textvariable=self.var_route_meta, bg=BG_CARD, fg=TEXT_SECONDARY,
            font=(FONT_UI, 8), justify="left", anchor="w", wraplength=320,
        ).pack(fill="x", padx=12, pady=(0, 8))

        # 模式与速度
        cfg_card = self._make_card(right_pane, fill="x", pady=(0, 6))
        m_row = tk.Frame(cfg_card, bg=BG_CARD)
        m_row.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(m_row, text="模式", bg=BG_CARD, fg=TEXT_SECONDARY, width=5, anchor="w").pack(side="left")
        self.var_route_mode = tk.StringVar(value=self._mode_label_for(self.route_doc.mode, self.route_doc.loop))
        cmb_mode = ttk.Combobox(
            m_row, textvariable=self.var_route_mode,
            values=[c[0] for c in ROUTE_MODE_CHOICES], state="readonly",
        )
        cmb_mode.pack(side="left", fill="x", expand=True)
        cmb_mode.bind("<<ComboboxSelected>>", self._on_route_mode_changed)

        km_row = tk.Frame(cfg_card, bg=BG_CARD)
        km_row.pack(fill="x", padx=12, pady=(2, 4))
        tk.Label(km_row, text="目标里程 (km)", bg=BG_CARD, fg=TEXT_SECONDARY).pack(side="left")
        self.var_route_km = tk.StringVar(value="%.2f" % self.settings.km)
        ent_rkm = ttk.Entry(km_row, textvariable=self.var_route_km, width=8)
        ent_rkm.pack(side="left", padx=6)
        ent_rkm.bind("<FocusOut>", lambda _e: self._refresh_route_stats())
        ent_rkm.bind("<Return>", lambda _e: self._refresh_route_stats())
        tk.Label(km_row, text="(填0=无限循环)", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).pack(side="left")

        rs_row = tk.Frame(cfg_card, bg=BG_CARD)
        rs_row.pack(fill="x", padx=12, pady=(2, 2))
        tk.Label(rs_row, text="巡航速度：", bg=BG_CARD, fg=TEXT_SECONDARY).pack(side="left")
        tk.Label(rs_row, textvariable=self.var_speed_text, bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold")).pack(side="left")

        rsl = tk.Frame(cfg_card, bg=BG_CARD)
        rsl.pack(fill="x", padx=12, pady=(0, 4))
        self.scale_route_speed = ttk.Scale(
            rsl, from_=MIN_SPEED_MS, to=MAX_SPEED_MS,
            variable=self.var_speed_val, command=self._on_speed_changed,
        )
        self.scale_route_speed.pack(fill="x", expand=True)

        r_flags = tk.Frame(cfg_card, bg=BG_CARD)
        r_flags.pack(fill="x", padx=12, pady=(0, 8))
        ttk.Checkbutton(
            r_flags, text="随机变速",
            variable=self.var_random_speed, command=self._on_motion_flags_changed,
        ).pack(side="left", padx=(0, 10))
        ttk.Checkbutton(
            r_flags, text="路线晃动 ±",
            variable=self.var_natural_sway, command=self._on_motion_flags_changed,
        ).pack(side="left")
        self.var_route_sway = tk.StringVar(value="%.1f" % self.settings.route_sway_m)
        ent_sway = ttk.Entry(r_flags, textvariable=self.var_route_sway, width=4)
        ent_sway.pack(side="left", padx=(2, 2))
        ent_sway.bind("<FocusOut>", lambda _e: self._on_route_sway_changed())
        ent_sway.bind("<Return>", lambda _e: self._on_route_sway_changed())
        tk.Label(r_flags, text="m", bg=BG_CARD, fg=TEXT_SECONDARY).pack(side="left")

        # 操作按钮 2×4
        btn_card = self._make_card(right_pane, fill="x", pady=(0, 6))
        bg_grid = tk.Frame(btn_card, bg=BG_CARD)
        bg_grid.pack(fill="x", padx=10, pady=8)
        bg_grid.columnconfigure(0, weight=1)
        bg_grid.columnconfigure(1, weight=1)

        route_buttons = [
            ("▶ 沿路线跑", self.start_route_cruise, ACCENT_GREEN, "#FFFFFF", True),
            ("■ 停止", self.emergency_stop, "#FEE2E2", ACCENT_RED_DARK, True),
            ("💾 保存路线", self.save_route_dialog, "#F8FAFC", TEXT_PRIMARY, False),
            ("📂 加载路线", self.load_route_dialog, "#F8FAFC", TEXT_PRIMARY, False),
            ("↩ 撤销一点", self.undo_route_point, "#F8FAFC", TEXT_PRIMARY, False),
            ("🗑 清空路线", self.clear_route_points, "#F8FAFC", TEXT_PRIMARY, False),
            ("📍 移至起点", self.teleport_to_route_start, "#F8FAFC", TEXT_PRIMARY, False),
            ("🔍 路线体检", self.run_route_inspect, "#F8FAFC", TEXT_PRIMARY, False),
        ]
        for idx, (text, cmd, bg, fg, bold) in enumerate(route_buttons):
            r, c = divmod(idx, 2)
            tk.Button(
                bg_grid, text=text, command=cmd, bg=bg, fg=fg,
                relief="flat" if bold else "solid", bd=0 if bold else 1,
                pady=6, font=(FONT_UI, 9, "bold" if bold else "normal"), cursor="hand2",
            ).grid(row=r, column=c, sticky="ew", padx=3, pady=3)

        # 路线日志
        log_card = self._make_card(right_pane, title="路线日志", fill="both", expand=True)
        log_wrap = tk.Frame(log_card, bg=BG_CARD)
        log_wrap.pack(fill="both", expand=True, padx=10, pady=(0, 8))
        self.txt_route_log = tk.Text(
            log_wrap, width=34, height=7, bg="#F8FAFC", fg=TEXT_PRIMARY, relief="flat",
            font=(FONT_MONO, 8), wrap="word", state="disabled",
        )
        sb = ttk.Scrollbar(log_wrap, orient="vertical", command=self.txt_route_log.yview)
        self.txt_route_log.configure(yscrollcommand=sb.set)
        self.txt_route_log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    # ========== Tab 3: 工具 ==========

    def _build_tools_tab(self) -> None:
        # 1) 配置表单卡片
        cfg_card = self._make_card(self.tab_tools, title="控制台与 config.json 统一配置", fill="x", padx=8, pady=(8, 8))
        form = tk.Frame(cfg_card, bg=BG_CARD)
        form.pack(fill="x", padx=14, pady=(4, 8))
        for c in range(4):
            form.columnconfigure(c, weight=1)

        self.cfg_vars: dict[str, tk.StringVar] = {
            "vm_index": tk.StringVar(),
            "start_lat": tk.StringVar(),
            "start_lon": tk.StringVar(),
            "mumu_coord": tk.StringVar(),
            "pace": tk.StringVar(),
            "km": tk.StringVar(),
            "cps": tk.StringVar(),
            "face_action": tk.StringVar(),
            "offset_north": tk.StringVar(),
            "offset_east": tk.StringVar(),
            "tick_interval_s": tk.StringVar(),
            "jitter_ratio": tk.StringVar(),
            "mumu_dir": tk.StringVar(),
            "track_file": tk.StringVar(),
        }
        self._populate_config_form()

        fields = [
            ("MuMu 实例编号", "vm_index", None),
            ("起点纬度 (WGS-84)", "start_lat", None),
            ("起点经度 (WGS-84)", "start_lon", None),
            ("模拟器坐标系", "mumu_coord", ("bd09", "gcj02", "wgs84")),
            ("目标配速 (分/公里)", "pace", None),
            ("目标里程 (km)", "km", None),
            ("打卡点数 (cps)", "cps", None),
            ("人脸验证策略", "face_action", ("pause", "slow")),
            ("向北微调 (米)", "offset_north", None),
            ("向东微调 (米)", "offset_east", None),
            ("定位下发间隔 (秒)", "tick_interval_s", None),
            ("随机变速波动 (0~0.35)", "jitter_ratio", None),
        ]
        for idx, (label, key, choices) in enumerate(fields):
            r, c = divmod(idx, 4)
            cell = tk.Frame(form, bg=BG_CARD)
            cell.grid(row=r, column=c, sticky="ew", padx=6, pady=4)
            tk.Label(cell, text=label, bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 8)).pack(anchor="w")
            if choices:
                ttk.Combobox(cell, textvariable=self.cfg_vars[key], values=choices, state="readonly").pack(fill="x", pady=(2, 0))
            else:
                ttk.Entry(cell, textvariable=self.cfg_vars[key]).pack(fill="x", pady=(2, 0))

        # 路径配置行
        path_row = tk.Frame(cfg_card, bg=BG_CARD)
        path_row.pack(fill="x", padx=20, pady=(2, 8))
        path_row.columnconfigure(1, weight=1)
        path_row.columnconfigure(4, weight=1)

        tk.Label(path_row, text="MuMu 目录(可空)", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 8)).grid(row=0, column=0, sticky="w", padx=(0, 6))
        ttk.Entry(path_row, textvariable=self.cfg_vars["mumu_dir"]).grid(row=0, column=1, sticky="ew")
        tk.Button(
            path_row, text="浏览", command=self._browse_mumu_dir,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=8, pady=1, cursor="hand2",
        ).grid(row=0, column=2, padx=(4, 16))

        tk.Label(path_row, text="默认轨迹文件", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 8)).grid(row=0, column=3, sticky="w", padx=(0, 6))
        ttk.Entry(path_row, textvariable=self.cfg_vars["track_file"]).grid(row=0, column=4, sticky="ew")
        tk.Button(
            path_row, text="浏览", command=self._browse_track_file,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=8, pady=1, cursor="hand2",
        ).grid(row=0, column=5, padx=(4, 0))

        btn_row = tk.Frame(cfg_card, bg=BG_CARD)
        btn_row.pack(fill="x", padx=20, pady=(0, 12))
        tk.Button(
            btn_row, text="💾 保存配置并热应用", command=self.save_config_form,
            bg=ACCENT_GREEN, fg="#FFFFFF", activebackground=ACCENT_GREEN_DARK, activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=14, pady=6, font=(FONT_UI, 9, "bold"), cursor="hand2",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            btn_row, text="🔄 重新读取", command=self.reload_config_form,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=10, pady=5, cursor="hand2",
        ).pack(side="left", padx=(0, 8))
        tk.Button(
            btn_row, text="📍 填入当前坐标", command=self.fill_current_pos_into_form,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=10, pady=5, cursor="hand2",
        ).pack(side="left")

        # 2) 诊断工具与日志卡片
        diag_card = self._make_card(self.tab_tools, fill="both", expand=True, padx=8, pady=(0, 8))
        tool_bar = tk.Frame(diag_card, bg=BG_CARD)
        tool_bar.pack(fill="x", padx=14, pady=(10, 6))
        tk.Label(tool_bar, text="工具与诊断日志", bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 10, "bold")).pack(side="left", padx=(0, 12))

        for txt, cmd in (
            ("🛡️ 环境风控自检", self.run_preflight_async),
            ("📐 路线体检", self.run_route_inspect),
            ("🧪 离线仿真预演", self.run_offline_sim_async),
            ("📡 刷新GPS", self.kick_gps_async),
        ):
            tk.Button(
                tool_bar, text=txt, command=cmd,
                bg="#F1F5F9", fg=TEXT_PRIMARY, activebackground="#E2E8F0",
                relief="solid", bd=1, padx=10, pady=3, font=(FONT_UI, 9), cursor="hand2",
            ).pack(side="left", padx=(0, 6))

        tk.Button(
            tool_bar, text="清空日志", command=self.clear_logs,
            bg="#F8FAFC", fg=TEXT_SECONDARY, relief="solid", bd=1, padx=10, pady=3, font=(FONT_UI, 9), cursor="hand2",
        ).pack(side="right")

        log_wrap = tk.Frame(diag_card, bg=BG_CARD)
        log_wrap.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.txt_tool_log = tk.Text(
            log_wrap, width=60, height=10, bg="#0F172A", fg="#E2E8F0", insertbackground="#FFFFFF",
            relief="flat", font=(FONT_MONO, 9), wrap="word", state="disabled",
        )
        sb = ttk.Scrollbar(log_wrap, orient="vertical", command=self.txt_tool_log.yview)
        self.txt_tool_log.configure(yscrollcommand=sb.set)
        self.txt_tool_log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    # -------------------- 键盘与急停 --------------------

    def _configure_non_text_focus(self, widget) -> None:
        """禁止按钮/滑块抢占键盘焦点，避免按空格急停时误触已聚焦按钮。"""
        if isinstance(widget, (tk.Button, ttk.Button, ttk.Checkbutton, ttk.Scale)):
            try:
                widget.configure(takefocus=0)
            except Exception:
                pass
        for child in widget.winfo_children():
            self._configure_non_text_focus(child)

    def _bind_global_keys(self) -> None:
        self.root.bind_all("<KeyPress>", self._on_key_press)
        self.root.bind_all("<KeyRelease>", self._on_key_release)
        self.root.bind("<FocusOut>", self._on_focus_out)
        self.notebook.bind("<<NotebookTabChanged>>", lambda _e: self.root.focus_set())

    def _on_key_press(self, event) -> None:
        if _is_text_input_widget(event.widget):
            return
        ks = (event.keysym or "").lower()
        if ks == "space":
            self.emergency_stop()
            return
        if ks == "escape":
            self._map_drag_pt_idx = None
            self._map_pan_anchor = None
            self.emergency_stop()
            return
        if ks in ("w", "a", "s", "d", "up", "down", "left", "right"):
            if ks in self._pressed_keys:
                return
            self._pressed_keys.add(ks)
            self._apply_keyboard_vector()

    def _on_key_release(self, event) -> None:
        ks = (event.keysym or "").lower()
        if ks in self._pressed_keys:
            self._pressed_keys.discard(ks)
            if not _is_text_input_widget(event.widget):
                self._apply_keyboard_vector()

    def _on_focus_out(self, event) -> None:
        if event.widget is self.root and self._pressed_keys:
            self._pressed_keys.clear()
            if not self.var_joy_hold.get() and self._active_dir_key is None:
                self.engine.set_joystick(None, 0.0)
                self._joy_vec = (0.0, 0.0)
                self._draw_joystick()

    def _apply_keyboard_vector(self) -> None:
        bearing = keys_to_bearing(self._pressed_keys)
        if bearing is not None:
            self._cancel_auto_checkpoint()
            self._clear_dir_highlight()
            self.engine.set_joystick(bearing, 1.0)
            rad = math.radians(bearing)
            self._joy_vec = (math.sin(rad), math.cos(rad))
            self._draw_joystick()
        else:
            if not self.var_joy_hold.get():
                self.engine.set_joystick(None, 0.0)
                self._joy_vec = (0.0, 0.0)
                self._draw_joystick()

    # -------------------- 摇杆页卫星地图 + 右下角 360° 悬浮摇杆 --------------------

    def _mark_joy_map_dirty(self) -> None:
        self._joy_map_dirty = True

    def _on_joy_layer_changed(self, _event=None) -> None:
        sel = self.var_joy_layer.get()
        for label, layer, coord in JOY_LAYER_CHOICES:
            if label == sel:
                self._joy_map_layer = layer
                self._joy_map_coord = coord
                break
        self._mark_joy_map_dirty()
        self._draw_joystick()

    def _on_joy_follow_toggled(self) -> None:
        if self.var_joy_follow.get():
            snap = self.engine.snapshot()
            self._joy_map_center = (snap.lat, snap.lon)
            self._mark_joy_map_dirty()
            self._draw_joystick()

    def _adjust_joy_zoom(self, delta: int) -> None:
        self._joy_map_zoom = max(13, min(19, self._joy_map_zoom + delta))
        self._mark_joy_map_dirty()
        self._draw_joystick()

    def center_joy_on_current(self) -> None:
        snap = self.engine.snapshot()
        self._joy_map_center = (snap.lat, snap.lon)
        self.var_joy_follow.set(True)
        self._mark_joy_map_dirty()
        self._draw_joystick()

    def clear_trail_marks(self) -> None:
        self.engine.clear_trail()
        self._mark_joy_map_dirty()
        self._mark_map_dirty()
        self._draw_joystick()
        self._post_log("已清空地图上标记的历史跑过轨迹。", route=True)

    def _draw_scale_bar(self, canvas: tk.Canvas, w: int, h: int, center_wgs: tuple[float, float],
                        zoom: int, *, show_zoom: bool = False) -> None:
        m_per_px = 156543.03392 * math.cos(math.radians(center_wgs[0])) / (2.0 ** zoom)
        bar_m = 50
        for cand in (10, 20, 50, 100, 200, 500, 1000):
            if cand / max(m_per_px, 1e-6) >= 56:
                bar_m = cand
                break
        bar_px = min(w * 0.35, bar_m / max(m_per_px, 1e-6))
        label = ("%d m · Z%d" % (bar_m, zoom)) if show_zoom else ("%d m" % bar_m)
        box_w = max(bar_px + 14.0, len(label) * 6.5 + 14.0)
        canvas.create_rectangle(10, h - 30, 10 + box_w, h - 8, fill="#FFFFFF", outline="#CBD5E1")
        canvas.create_line(16, h - 13, 16 + bar_px, h - 13, fill=TEXT_PRIMARY, width=2)
        canvas.create_text(10 + box_w / 2.0, h - 22, text=label, fill=TEXT_PRIMARY, font=(FONT_UI, 7, "bold"))

    def _draw_joystick(self) -> None:
        c = self.joy_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 60 or h < 60:
            w = max(w, 420)
            h = max(h, 320)

        c.delete("all")
        self._joy_tile_tk_refs = []

        snap = self.engine.snapshot()
        if getattr(self, "var_joy_follow", None) is not None and self.var_joy_follow.get() and self._joy_pan_anchor is None:
            self._joy_map_center = (snap.lat, snap.lon)

        # 1) 绘制卫星/街道底图瓦片或离线网格
        clat, clon = MapProjection.wgs_to_display(self._joy_map_center[0], self._joy_map_center[1], self._joy_map_coord)
        cx_px, cy_px = MapProjection.latlon_to_world_px(clat, clon, self._joy_map_zoom)
        left_px = cx_px - w / 2.0
        top_px = cy_px - h / 2.0

        tiles_drawn = 0
        if self._joy_map_layer in TILE_SOURCES:
            max_tile = (1 << self._joy_map_zoom) - 1
            tx0 = max(0, int(math.floor(left_px / 256.0)))
            tx1 = min(max_tile, int(math.floor((left_px + w) / 256.0)))
            ty0 = max(0, int(math.floor(top_px / 256.0)))
            ty1 = min(max_tile, int(math.floor((top_px + h) / 256.0)))
            on_ready = lambda: self._ui_queue.put(("map_dirty", None))
            for tx in range(tx0, tx1 + 1):
                for ty in range(ty0, ty1 + 1):
                    img = self.tile_cache.get_tile(self._joy_map_layer, self._joy_map_zoom, tx, ty, on_ready=on_ready)
                    if img is not None:
                        tk_img = ImageTk.PhotoImage(img)
                        self._joy_tile_tk_refs.append(tk_img)
                        c.create_image(tx * 256.0 - left_px, ty * 256.0 - top_px, image=tk_img, anchor="nw")
                        tiles_drawn += 1

        is_dark_bg = (self._joy_map_layer == "amap_sat")
        if tiles_drawn == 0:
            bg_col = "#1E293B" if is_dark_bg else "#E9EEF5"
            grid_col = "#334155" if is_dark_bg else "#D5DEE8"
            c.create_rectangle(0, 0, w, h, fill=bg_col, outline="")
            step = 44
            x = -(left_px % step)
            while x < w:
                c.create_line(x, 0, x, h, fill=grid_col, width=1)
                x += step
            y = -(top_px % step)
            while y < h:
                c.create_line(0, y, w, y, fill=grid_col, width=1)
                y += step
            if self._joy_map_layer != "offline":
                c.create_text(
                    w - 10, 14, text="卫星图加载中 / 离线网格", anchor="e",
                    fill="#94A3B8" if is_dark_bg else TEXT_MUTED, font=(FONT_UI, 8),
                )

        # 2) 规划路线参考（亮青虚线，不遮盖跑过轨迹）
        if len(self.route_doc.points_wgs) >= 2:
            path_pts = self.route_doc.preview_path()
            rcoords = []
            stride = max(1, len(path_pts) // 360)
            for lat, lon in path_pts[::stride]:
                px, py = MapProjection.wgs_to_canvas(
                    lat, lon, self._joy_map_center, self._joy_map_zoom, w, h, self._joy_map_coord,
                )
                rcoords.extend((px, py))
            if len(rcoords) >= 4:
                c.create_line(*rcoords, fill="#38BDF8", width=2, dash=(6, 4))

        # 3) 实时标记已跑过的真实路线（双层高对比度荧光翠绿轨迹，卫星图上清晰可见）
        trail = list(self.engine.trail)
        if len(trail) >= 2:
            tcoords = []
            stride = max(1, len(trail) // 700)
            pts = trail[::stride]
            if pts[-1] != trail[-1]:
                pts.append(trail[-1])
            for lat, lon in pts:
                px, py = MapProjection.wgs_to_canvas(
                    lat, lon, self._joy_map_center, self._joy_map_zoom, w, h, self._joy_map_coord,
                )
                tcoords.extend((px, py))
            if len(tcoords) >= 4:
                c.create_line(*tcoords, fill="#064E3B", width=6, capstyle="round", joinstyle="round")
                c.create_line(*tcoords, fill="#22C55E", width=3, capstyle="round", joinstyle="round")
            sx, sy = tcoords[0], tcoords[1]
            c.create_oval(sx - 8, sy - 8, sx + 8, sy + 8, fill=ACCENT_RED, outline="#FFFFFF", width=2)
            c.create_text(sx, sy, text="始", fill="#FFFFFF", font=(FONT_UI, 7, "bold"))

        # 4) 当前位置与航向箭头
        ux, uy = MapProjection.wgs_to_canvas(
            snap.lat, snap.lon, self._joy_map_center, self._joy_map_zoom, w, h, self._joy_map_coord,
        )
        rad_b = math.radians(snap.bearing)
        ax = ux + math.sin(rad_b) * 22.0
        ay = uy - math.cos(rad_b) * 22.0
        c.create_oval(ux - 13, uy - 13, ux + 13, uy + 13, outline="#22C55E", width=2)
        c.create_line(ux, uy, ax, ay, fill="#FFFFFF", width=5, arrow="last", arrowshape=(9, 11, 5))
        c.create_line(ux, uy, ax, ay, fill="#10B981", width=3, arrow="last", arrowshape=(8, 10, 4))
        c.create_oval(ux - 7, uy - 7, ux + 7, uy + 7, fill="#22C55E", outline="#FFFFFF", width=2)

        # 5) 左上角状态小胶囊 + 左下角比例尺
        if snap.mode == "hold":
            reason_cn = {
                "face": "人脸验证",
                "paused": "App手动暂停",
                "checking": "正在校验画面",
                "connection": "等待连接",
            }.get(snap.hold_reason or "", "等待有效画面")
            txt = "已自动暂停（%s）" % reason_cn
            badge_bg, badge_fg = "#78350F", "#FEF3C7"
        elif self._is_auto_cp_active():
            txt = "自动寻点中 · %.0f° (%s)" % (snap.bearing, _bearing_compass(snap.bearing))
            badge_bg, badge_fg = "#1E3A8A", "#DBEAFE"
        elif snap.mode == "joystick":
            txt = "手控 · %.0f° (%s) · %.2f m/s" % (snap.bearing, _bearing_compass(snap.bearing), snap.speed_ms)
            badge_bg, badge_fg = "#064E3B", "#D1FAE5"
        elif snap.mode == "route":
            txt = "路线 · %.0f° (%s) · %.2f m/s" % (snap.bearing, _bearing_compass(snap.bearing), snap.speed_ms)
            badge_bg, badge_fg = "#064E3B", "#D1FAE5"
        else:
            txt = "待机 · 右下角拖摇杆或按 WASD"
            badge_bg, badge_fg = "#0F172A", "#E2E8F0"
        self.var_joy_heading.set(txt)

        tag_id = c.create_text(18, 18, text=txt, anchor="nw", fill=badge_fg, font=(FONT_UI, 8, "bold"))
        tb = c.bbox(tag_id)
        if tb:
            bg_id = c.create_rectangle(
                tb[0] - 8, tb[1] - 4, tb[2] + 8, tb[3] + 4,
                fill=badge_bg, outline="#475569", width=1,
            )
            c.tag_lower(bg_id, tag_id)

        self._draw_scale_bar(c, w, h, self._joy_map_center, self._joy_map_zoom, show_zoom=True)

        # 6) 右下角悬浮 360° 虚拟摇杆（叠加在卫星图右下角，触控直观不挡主视野）
        r = min(66.0, max(48.0, min(w, h) * 0.21))
        margin = 16.0
        cx = w - r - margin
        cy = h - r - margin
        self._joy_center = (cx, cy)
        self._joy_radius = r

        c.create_oval(
            cx - r, cy - r, cx + r, cy + r,
            fill="#0F172A", stipple="gray50", outline="#F8FAFC", width=2,
        )
        c.create_oval(
            cx - r * 0.56, cy - r * 0.56, cx + r * 0.56, cy + r * 0.56,
            outline="#CBD5E1", width=1, dash=(3, 3),
        )
        c.create_line(cx, cy - r + 10, cx, cy + r - 10, fill="#94A3B8", width=1)
        c.create_line(cx - r + 10, cy, cx + r - 10, cy, fill="#94A3B8", width=1)

        # 方向字母（白字高对比，与外圈留出呼吸间距）
        c.create_text(cx, cy - r + 14, text="北", fill="#FFFFFF", font=(FONT_UI, 8, "bold"))
        c.create_text(cx, cy + r - 14, text="南", fill="#E2E8F0", font=(FONT_UI, 8))
        c.create_text(cx - r + 14, cy, text="西", fill="#E2E8F0", font=(FONT_UI, 8))
        c.create_text(cx + r - 14, cy, text="东", fill="#E2E8F0", font=(FONT_UI, 8))

        vx, vy = self._joy_vec
        if snap.mode == "idle" and not self._joy_dragging and not self._pressed_keys:
            vx, vy = 0.0, 0.0
        elif (snap.mode == "route" or self._is_auto_cp_active()) and not self._joy_dragging and not self._pressed_keys:
            rad = math.radians(snap.bearing)
            vx, vy = math.sin(rad) * 0.72, math.cos(rad) * 0.72

        knob_r = 16.0
        tx = cx + vx * (r - knob_r - 2.0)
        ty = cy - vy * (r - knob_r - 2.0)

        if math.hypot(vx, vy) >= 0.08:
            line_col = ACCENT_AMBER if snap.mode == "hold" else (ACCENT_BLUE if self._is_auto_cp_active() else "#22C55E")
            c.create_line(cx, cy, tx, ty, fill=line_col, width=4, capstyle="round")

        thumb_fill = ACCENT_AMBER if snap.mode == "hold" else (ACCENT_BLUE if self._is_auto_cp_active() else ACCENT_GREEN)
        c.create_oval(tx - knob_r, ty - knob_r, tx + knob_r, ty + knob_r, fill=thumb_fill, outline="#FFFFFF", width=2)
        c.create_oval(tx - 4, ty - 4, tx + 4, ty + 4, fill="#FFFFFF", outline="")

        self._joy_map_dirty = False

    def _update_joystick_from_xy(self, x: float, y: float) -> None:
        cx, cy = self._joy_center
        max_d = max(12.0, self._joy_radius - 18.0)
        dx = (x - cx) / max_d
        dy_up = (cy - y) / max_d
        mag = math.hypot(dx, dy_up)
        if mag > 1.0:
            dx /= mag
            dy_up /= mag
        self._joy_vec = (dx, dy_up)
        bearing, strength = vector_to_bearing_strength(dx, dy_up, deadzone=0.12)
        self._cancel_auto_checkpoint()
        self._clear_dir_highlight()
        if bearing is None:
            self.engine.set_joystick(None, 0.0)
        else:
            self.engine.set_joystick(bearing, max(0.35, strength))
        self._draw_joystick()

    def _on_joy_press(self, event) -> None:
        self.root.focus_set()
        cx, cy = self._joy_center
        if math.hypot(event.x - cx, event.y - cy) <= self._joy_radius + 14.0:
            self._joy_dragging = True
            self._joy_pan_anchor = None
            self._update_joystick_from_xy(event.x, event.y)
        else:
            # 点击摇杆圆盘外的卫星图区域：拖动查看周边校园与跑过路线
            self._joy_dragging = False
            self.var_joy_follow.set(False)
            clat, clon = MapProjection.wgs_to_display(self._joy_map_center[0], self._joy_map_center[1], self._joy_map_coord)
            wx, wy = MapProjection.latlon_to_world_px(clat, clon, self._joy_map_zoom)
            self._joy_pan_anchor = (float(event.x), float(event.y), wx, wy)

    def _on_joy_drag(self, event) -> None:
        if self._joy_dragging:
            self._update_joystick_from_xy(event.x, event.y)
        elif self._joy_pan_anchor is not None:
            sx0, sy0, wx0, wy0 = self._joy_pan_anchor
            dlat, dlon = MapProjection.world_px_to_latlon(wx0 - (event.x - sx0), wy0 - (event.y - sy0), self._joy_map_zoom)
            self._joy_map_center = MapProjection.display_to_wgs(dlat, dlon, self._joy_map_coord)
            self._mark_joy_map_dirty()
            self._draw_joystick()

    def _on_joy_release(self, _event) -> None:
        if self._joy_pan_anchor is not None:
            self._joy_pan_anchor = None
        if self._joy_dragging:
            self._joy_dragging = False
            if not self.var_joy_hold.get():
                self._joy_vec = (0.0, 0.0)
                self.engine.set_joystick(None, 0.0)
                self._draw_joystick()

    def _on_joy_wheel(self, event) -> None:
        if not event.delta:
            return
        delta = 1 if event.delta > 0 else -1
        new_zoom = max(13, min(19, self._joy_map_zoom + delta))
        if new_zoom == self._joy_map_zoom:
            return
        w = max(1, self.joy_canvas.winfo_width())
        h = max(1, self.joy_canvas.winfo_height())
        anchor_wgs = MapProjection.canvas_to_wgs(
            event.x, event.y, self._joy_map_center, self._joy_map_zoom, w, h, self._joy_map_coord,
        )
        self._joy_map_zoom = new_zoom
        if not self.var_joy_follow.get():
            adlat, adlon = MapProjection.wgs_to_display(anchor_wgs[0], anchor_wgs[1], self._joy_map_coord)
            apx, apy = MapProjection.latlon_to_world_px(adlat, adlon, self._joy_map_zoom)
            ncx = apx - (event.x - w / 2.0)
            ncy = apy - (event.y - h / 2.0)
            ndlat, ndlon = MapProjection.world_px_to_latlon(ncx, ncy, self._joy_map_zoom)
            self._joy_map_center = MapProjection.display_to_wgs(ndlat, ndlon, self._joy_map_coord)
        self._mark_joy_map_dirty()
        self._draw_joystick()

    def _on_quick_dir(self, dkey: str) -> None:
        bearing = DIRECTION_BEARINGS[dkey]
        self._cancel_auto_checkpoint()
        self._active_dir_key = dkey
        for k, btn in self._dir_buttons.items():
            if k == dkey:
                btn.configure(bg=ACCENT_GREEN, fg="#FFFFFF")
            else:
                btn.configure(bg="#F8FAFC", fg=TEXT_PRIMARY)
        rad = math.radians(bearing)
        self._joy_vec = (math.sin(rad), math.cos(rad))
        self.engine.set_joystick(bearing, 1.0)
        self._draw_joystick()

    def _clear_dir_highlight(self) -> None:
        if self._active_dir_key is not None:
            self._active_dir_key = None
            for btn in self._dir_buttons.values():
                btn.configure(bg="#F8FAFC", fg=TEXT_PRIMARY)

    # -------------------- 速度（平缓渐变 + 可自定义档位）与急停 --------------------

    def _format_speed_text(self, v: float) -> str:
        return "%.2f m/s  ·  %s" % (v, speed_to_pace_str(v))

    def _refresh_preset_buttons(self) -> None:
        presets = self.settings.speed_presets or list(DEFAULT_SPEED_PRESETS)
        cur_v = self.engine.target_speed_ms
        for idx, btn in enumerate(self._preset_buttons):
            if idx >= len(presets):
                continue
            label, pace_min = presets[idx]
            spd = pace_min_to_speed(pace_min)
            btn.configure(text="%s %s" % (label, format_pace_min_str(pace_min)))
            if abs(cur_v - spd) <= 0.04:
                btn.configure(bg="#DBEAFE", fg=ACCENT_BLUE, font=(FONT_UI, 8, "bold"))
            else:
                btn.configure(bg="#F1F5F9", fg=TEXT_SECONDARY, font=(FONT_UI, 8))

    def _on_preset_clicked(self, idx: int) -> None:
        presets = self.settings.speed_presets or list(DEFAULT_SPEED_PRESETS)
        if 0 <= idx < len(presets):
            label, pace_min = presets[idx]
            self._set_speed_value(pace_min_to_speed(pace_min))
            self._post_log("已切换配速档位「%s %s」（运行中将缓慢平滑过渡）" % (label, format_pace_min_str(pace_min)))

    def _nudge_speed(self, delta_ms: float) -> None:
        self._set_speed_value(self.engine.target_speed_ms + delta_ms)

    def _on_speed_changed(self, value) -> None:
        if self._syncing_speed:
            return
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        self.engine.set_speed(v)
        self.var_speed_text.set(self._format_speed_text(self.engine.target_speed_ms))
        self._refresh_preset_buttons()

    def _set_speed_value(self, v: float) -> None:
        self._syncing_speed = True
        try:
            self.engine.set_speed(v)
            self.var_speed_val.set(round(self.engine.target_speed_ms, 2))
            self.var_speed_text.set(self._format_speed_text(self.engine.target_speed_ms))
            self._refresh_preset_buttons()
        finally:
            self._syncing_speed = False

    def open_speed_presets_dialog(self) -> None:
        """动态编辑四个配速预设档位与加减速平缓度，实时生效并保存到 console_settings.json。"""
        win = tk.Toplevel(self.root)
        win.title("自定义配速档位与变速平缓度")
        win.configure(bg=BG_CARD)
        win.resizable(False, False)
        win.transient(self.root)
        win.grab_set()

        tk.Label(
            win, text="自定义 4 个常用配速（支持 6'15\"、6:15 或 6.25 分/公里）：",
            bg=BG_CARD, fg=TEXT_PRIMARY, font=(FONT_UI, 9, "bold"),
        ).pack(anchor="w", padx=16, pady=(14, 8))

        grid = tk.Frame(win, bg=BG_CARD)
        grid.pack(fill="x", padx=16, pady=(0, 8))
        tk.Label(grid, text="档位名称", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).grid(row=0, column=0, sticky="w", padx=(0, 8))
        tk.Label(grid, text="目标配速 (/km)", bg=BG_CARD, fg=TEXT_MUTED, font=(FONT_UI, 8)).grid(row=0, column=1, sticky="w")

        presets = self.settings.speed_presets or list(DEFAULT_SPEED_PRESETS)
        rows = []
        for idx in range(4):
            lbl_val, pm_val = presets[idx] if idx < len(presets) else DEFAULT_SPEED_PRESETS[idx]
            vl = tk.StringVar(value=str(lbl_val))
            vp = tk.StringVar(value=format_pace_min_str(pm_val))
            ttk.Entry(grid, textvariable=vl, width=10).grid(row=idx + 1, column=0, padx=(0, 8), pady=4)
            ttk.Entry(grid, textvariable=vp, width=14).grid(row=idx + 1, column=1, pady=4)
            rows.append((vl, vp))

        ramp_row = tk.Frame(win, bg=BG_CARD)
        ramp_row.pack(fill="x", padx=16, pady=(4, 10))
        tk.Label(ramp_row, text="调速平缓加速度 (m/s²，越小越慢)：", bg=BG_CARD, fg=TEXT_SECONDARY, font=(FONT_UI, 8)).pack(side="left")
        v_ramp = tk.StringVar(value="%.2f" % self.settings.speed_ramp_rate)
        ttk.Entry(ramp_row, textvariable=v_ramp, width=7).pack(side="left", padx=(4, 0))

        def _apply():
            new_presets = []
            try:
                for idx, (vl, vp) in enumerate(rows):
                    lbl = vl.get().strip()[:8] or DEFAULT_SPEED_PRESETS[idx][0]
                    pm = parse_pace_input(vp.get())
                    new_presets.append((lbl, pm))
                ramp = float(v_ramp.get().strip())
                if not math.isfinite(ramp) or not (0.0 <= ramp <= 2.0):
                    raise ValueError("调速加速度需在 0.0～2.0 之间（0 表示立即生效，建议 0.10～0.25）")
            except Exception as exc:
                messagebox.showwarning("输入无效", str(exc), parent=win)
                return
            self.settings.speed_presets = new_presets
            self.settings.speed_ramp_rate = ramp
            self.engine.speed_ramp_rate = ramp
            self.settings.save(self.config_path, self.extra_config_path)
            self._refresh_preset_buttons()
            self._post_log("✔ 已更新配速档位与变速平缓度 (%.2f m/s²)。" % ramp)
            win.destroy()

        def _reset_default():
            for idx, (vl, vp) in enumerate(rows):
                vl.set(DEFAULT_SPEED_PRESETS[idx][0])
                vp.set(format_pace_min_str(DEFAULT_SPEED_PRESETS[idx][1]))
            v_ramp.set("0.16")

        btns = tk.Frame(win, bg=BG_CARD)
        btns.pack(fill="x", padx=16, pady=(2, 14))
        tk.Button(
            btns, text="恢复默认", command=_reset_default,
            bg="#F1F5F9", fg=TEXT_SECONDARY, relief="solid", bd=1, padx=8, pady=4, cursor="hand2",
        ).pack(side="left")
        tk.Button(
            btns, text="取消", command=win.destroy,
            bg="#F1F5F9", fg=TEXT_PRIMARY, relief="solid", bd=1, padx=10, pady=4, cursor="hand2",
        ).pack(side="right")
        tk.Button(
            btns, text="保存生效", command=_apply,
            bg=ACCENT_GREEN, fg="#FFFFFF", relief="flat", bd=0, padx=12, pady=5,
            font=(FONT_UI, 9, "bold"), cursor="hand2",
        ).pack(side="right", padx=(0, 6))

    def _on_motion_flags_changed(self) -> None:
        self.engine.random_speed = bool(self.var_random_speed.get())
        self.engine.natural_sway = bool(self.var_natural_sway.get())

    def _on_route_sway_changed(self, *, silent: bool = False) -> bool:
        try:
            val = float(self.var_route_sway.get().strip())
            if not math.isfinite(val) or val < 0.0 or val > 8.0:
                raise ValueError("路线晃动摆幅须在 0.0 ~ 8.0 米之间")
        except ValueError:
            self.var_route_sway.set("%.1f" % self.settings.route_sway_m)
            if not silent:
                messagebox.showwarning("提示", "路线左右晃动摆幅请输入 0 ~ 8 之间的数字（单位：米，0 为严格贴线）。")
            return False
        changed = abs(val - self.settings.route_sway_m) > 1e-4
        self.settings.route_sway_m = round(val, 2)
        self.engine.route_sway_m = self.settings.route_sway_m
        self.var_route_sway.set("%.1f" % self.settings.route_sway_m)
        if changed:
            self.settings.save(self.config_path, self.extra_config_path)
            if not silent:
                self._post_log("路线左右晃动摆幅已更新为 ±%.1f m" % self.settings.route_sway_m, route=True)
        return True

    def emergency_stop(self) -> None:
        self._cancel_auto_checkpoint()
        self._pressed_keys.clear()
        self._clear_dir_highlight()
        self._joy_vec = (0.0, 0.0)
        self.engine.stop_motion()
        self._draw_joystick()

    def reset_to_start(self) -> None:
        self._cancel_auto_checkpoint()
        self._clear_dir_highlight()
        self._joy_vec = (0.0, 0.0)
        self.engine.reset_to_start()
        self._map_center = (self.engine.lat, self.engine.lon)
        self._joy_map_center = (self.engine.lat, self.engine.lon)
        self._mark_map_dirty()
        self._mark_joy_map_dirty()
        self._draw_joystick()

    def set_current_as_start(self) -> None:
        snap = self.engine.snapshot()
        self.engine.set_start(snap.lat, snap.lon)
        self.settings.start_lat = snap.lat
        self.settings.start_lon = snap.lon
        self.cfg_vars["start_lat"].set("%.6f" % snap.lat)
        self.cfg_vars["start_lon"].set("%.6f" % snap.lon)
        self._post_log("已将当前位置设为新起点：(%.6f, %.6f)" % (snap.lat, snap.lon), route=True)
        self._mark_map_dirty()

    # -------------------- 地图绘制与交互 --------------------

    def _mark_map_dirty(self) -> None:
        self._map_dirty = True

    def _mode_label_for(self, mode: str, loop: str) -> str:
        for label, m, lp in ROUTE_MODE_CHOICES:
            if m == mode and (m == "stadium" or lp == loop):
                return label
        return ROUTE_MODE_CHOICES[0][0]

    def _on_map_layer_changed(self, _event=None) -> None:
        sel = self.var_map_layer.get()
        for label, layer, coord in MAP_LAYER_CHOICES:
            if label == sel:
                self._map_layer = layer
                self._map_coord = coord
                break
        self._mark_map_dirty()

    def _adjust_zoom(self, delta: int) -> None:
        self._map_zoom = max(12, min(19, self._map_zoom + delta))
        self.var_zoom_badge.set("Z%d" % self._map_zoom)
        self._mark_map_dirty()

    def center_map_start(self) -> None:
        self._map_center = (self.engine.start_lat, self.engine.start_lon)
        self._mark_map_dirty()

    def center_map_route(self) -> None:
        if self.route_doc.points_wgs:
            lats = [p[0] for p in self.route_doc.points_wgs]
            lons = [p[1] for p in self.route_doc.points_wgs]
            self._map_center = ((min(lats) + max(lats)) / 2.0, (min(lons) + max(lons)) / 2.0)
        else:
            snap = self.engine.snapshot()
            self._map_center = (snap.lat, snap.lon)
        self._mark_map_dirty()

    def _find_nearest_route_point(self, sx: float, sy: float, max_px: float = 12.0) -> int | None:
        w = max(1, self.map_canvas.winfo_width())
        h = max(1, self.map_canvas.winfo_height())
        best_i = None
        best_d = max_px
        for idx, (lat, lon) in enumerate(self.route_doc.points_wgs):
            px, py = MapProjection.wgs_to_canvas(lat, lon, self._map_center, self._map_zoom, w, h, self._map_coord)
            d = math.hypot(px - sx, py - sy)
            if d <= best_d:
                best_d = d
                best_i = idx
        return best_i

    def _on_map_left_press(self, event) -> None:
        self.root.focus_set()
        # Shift + 左键拖动地图
        if event.state & 0x0001:
            self._on_map_pan_start(event)
            return
        idx = self._find_nearest_route_point(event.x, event.y, max_px=12.0)
        if idx is not None:
            self._map_drag_pt_idx = idx
            return
        w = max(1, self.map_canvas.winfo_width())
        h = max(1, self.map_canvas.winfo_height())
        lat, lon = MapProjection.canvas_to_wgs(event.x, event.y, self._map_center, self._map_zoom, w, h, self._map_coord)
        self.route_doc.add_point(lat, lon)
        self._refresh_route_stats()
        self._mark_map_dirty()

    def _on_map_left_drag(self, event) -> None:
        if self._map_pan_anchor is not None:
            self._on_map_pan_move(event)
            return
        if self._map_drag_pt_idx is not None:
            w = max(1, self.map_canvas.winfo_width())
            h = max(1, self.map_canvas.winfo_height())
            lat, lon = MapProjection.canvas_to_wgs(event.x, event.y, self._map_center, self._map_zoom, w, h, self._map_coord)
            self.route_doc.move_point(self._map_drag_pt_idx, lat, lon)
            self._refresh_route_stats()
            self._mark_map_dirty()

    def _on_map_left_release(self, _event) -> None:
        self._map_drag_pt_idx = None
        self._map_pan_anchor = None

    def _on_map_right_click(self, event) -> None:
        idx = self._find_nearest_route_point(event.x, event.y, max_px=14.0)
        if idx is not None:
            self.route_doc.points_wgs.pop(idx)
        else:
            self.route_doc.pop_point()
        self._refresh_route_stats()
        self._mark_map_dirty()

    def _on_map_pan_start(self, event) -> None:
        clat, clon = MapProjection.wgs_to_display(self._map_center[0], self._map_center[1], self._map_coord)
        cx, cy = MapProjection.latlon_to_world_px(clat, clon, self._map_zoom)
        self._map_pan_anchor = (float(event.x), float(event.y), cx, cy)

    def _on_map_pan_move(self, event) -> None:
        if self._map_pan_anchor is None:
            return
        sx0, sy0, cx0, cy0 = self._map_pan_anchor
        dlat, dlon = MapProjection.world_px_to_latlon(cx0 - (event.x - sx0), cy0 - (event.y - sy0), self._map_zoom)
        self._map_center = MapProjection.display_to_wgs(dlat, dlon, self._map_coord)
        self._mark_map_dirty()

    def _on_map_pan_end(self, _event) -> None:
        self._map_pan_anchor = None

    def _on_map_wheel(self, event) -> None:
        if not event.delta:
            return
        delta = 1 if event.delta > 0 else -1
        new_zoom = max(12, min(19, self._map_zoom + delta))
        if new_zoom == self._map_zoom:
            return
        w = max(1, self.map_canvas.winfo_width())
        h = max(1, self.map_canvas.winfo_height())
        # 以鼠标位置为锚点缩放
        anchor_wgs = MapProjection.canvas_to_wgs(event.x, event.y, self._map_center, self._map_zoom, w, h, self._map_coord)
        self._map_zoom = new_zoom
        self.var_zoom_badge.set("Z%d" % self._map_zoom)
        adlat, adlon = MapProjection.wgs_to_display(anchor_wgs[0], anchor_wgs[1], self._map_coord)
        apx, apy = MapProjection.latlon_to_world_px(adlat, adlon, self._map_zoom)
        ncx = apx - (event.x - w / 2.0)
        ncy = apy - (event.y - h / 2.0)
        ndlat, ndlon = MapProjection.world_px_to_latlon(ncx, ncy, self._map_zoom)
        self._map_center = MapProjection.display_to_wgs(ndlat, ndlon, self._map_coord)
        self._mark_map_dirty()

    def _redraw_map(self) -> None:
        c = self.map_canvas
        w = c.winfo_width()
        h = c.winfo_height()
        if w < 40 or h < 40:
            return
        c.delete("all")
        self._tile_tk_refs = []

        clat, clon = MapProjection.wgs_to_display(self._map_center[0], self._map_center[1], self._map_coord)
        cx, cy = MapProjection.latlon_to_world_px(clat, clon, self._map_zoom)
        left_px = cx - w / 2.0
        top_px = cy - h / 2.0

        # 1) 绘制在线瓦片或离线柔和网格
        tiles_drawn = 0
        if self._map_layer in TILE_SOURCES:
            max_tile = (1 << self._map_zoom) - 1
            tx0 = max(0, int(math.floor(left_px / 256.0)))
            tx1 = min(max_tile, int(math.floor((left_px + w) / 256.0)))
            ty0 = max(0, int(math.floor(top_px / 256.0)))
            ty1 = min(max_tile, int(math.floor((top_px + h) / 256.0)))
            on_ready = lambda: self._ui_queue.put(("map_dirty", None))
            for tx in range(tx0, tx1 + 1):
                for ty in range(ty0, ty1 + 1):
                    img = self.tile_cache.get_tile(self._map_layer, self._map_zoom, tx, ty, on_ready=on_ready)
                    if img is not None:
                        tk_img = ImageTk.PhotoImage(img)
                        self._tile_tk_refs.append(tk_img)
                        c.create_image(tx * 256.0 - left_px, ty * 256.0 - top_px, image=tk_img, anchor="nw")
                        tiles_drawn += 1

        if tiles_drawn == 0:
            # 干净的离线网格兜底
            step = 48
            ox = -(left_px % step)
            oy = -(top_px % step)
            x = ox
            while x < w:
                c.create_line(x, 0, x, h, fill="#DCE3EC", width=1)
                x += step
            y = oy
            while y < h:
                c.create_line(0, y, w, y, fill="#DCE3EC", width=1)
                y += step
            if self._map_layer != "offline":
                c.create_text(
                    w - 10, 14, text="底图加载中 / 离线网格模式", anchor="e",
                    fill=TEXT_MUTED, font=(FONT_UI, 8),
                )

        # 2) 已走过的真实轨迹（双层高对比度荧光翠绿实线，卫星图上清晰可见）
        trail = list(self.engine.trail)
        if len(trail) >= 2:
            coords = []
            stride = max(1, len(trail) // 600)
            pts = trail[::stride]
            if pts[-1] != trail[-1]:
                pts.append(trail[-1])
            for lat, lon in pts:
                px, py = MapProjection.wgs_to_canvas(lat, lon, self._map_center, self._map_zoom, w, h, self._map_coord)
                coords.extend((px, py))
            if len(coords) >= 4:
                c.create_line(*coords, fill="#064E3B", width=6, capstyle="round", joinstyle="round")
                c.create_line(*coords, fill="#22C55E", width=3, capstyle="round", joinstyle="round")

        # 3) 规划路线曲线预览（使用缓存路径，避免每帧重复构图）
        if len(self.route_doc.points_wgs) >= 2:
            path_pts = self.route_doc.preview_path()
            coords = []
            stride = max(1, len(path_pts) // 450)
            for lat, lon in path_pts[::stride]:
                px, py = MapProjection.wgs_to_canvas(lat, lon, self._map_center, self._map_zoom, w, h, self._map_coord)
                coords.extend((px, py))
            if len(coords) >= 4:
                c.create_line(*coords, fill=ACCENT_BLUE, width=3)

        for idx, (lat, lon) in enumerate(self.route_doc.points_wgs):
            px, py = MapProjection.wgs_to_canvas(lat, lon, self._map_center, self._map_zoom, w, h, self._map_coord)
            if idx == 0:
                c.create_oval(px - 7, py - 7, px + 7, py + 7, fill=ACCENT_RED, outline="#FFFFFF", width=2)
                c.create_text(px, py - 14, text="起点", fill=ACCENT_RED_DARK, font=(FONT_UI, 8, "bold"))
            else:
                c.create_oval(px - 5, py - 5, px + 5, py + 5, fill="#FFFFFF", outline=ACCENT_BLUE, width=2)
                c.create_text(px + 10, py - 8, text=str(idx + 1), fill=TEXT_PRIMARY, font=(FONT_UI, 8, "bold"))

        # 4) 当前定位与航向箭头
        snap = self.engine.snapshot()
        ux, uy = MapProjection.wgs_to_canvas(snap.lat, snap.lon, self._map_center, self._map_zoom, w, h, self._map_coord)
        rad = math.radians(snap.bearing)
        ax = ux + math.sin(rad) * 18.0
        ay = uy - math.cos(rad) * 18.0
        c.create_line(ux, uy, ax, ay, fill=ACCENT_GREEN_DARK, width=3, arrow="last", arrowshape=(8, 10, 4))
        c.create_oval(ux - 7, uy - 7, ux + 7, uy + 7, fill=ACCENT_GREEN, outline="#FFFFFF", width=2)
        c.create_text(ux, uy + 15, text="你", fill=ACCENT_GREEN_DARK, font=(FONT_UI, 8, "bold"))

        # 5) 左下角比例尺
        m_per_px = 156543.03392 * math.cos(math.radians(self._map_center[0])) / (2.0 ** self._map_zoom)
        bar_m = 50
        for cand in (10, 20, 50, 100, 200, 500, 1000):
            if cand / max(m_per_px, 1e-6) >= 60:
                bar_m = cand
                break
        bar_px = bar_m / max(m_per_px, 1e-6)
        c.create_rectangle(10, h - 30, 22 + bar_px, h - 10, fill="#FFFFFF", outline="#CBD5E1")
        c.create_line(16, h - 15, 16 + bar_px, h - 15, fill=TEXT_PRIMARY, width=2)
        c.create_text(16 + bar_px / 2.0, h - 23, text="%d m" % bar_m, fill=TEXT_PRIMARY, font=(FONT_UI, 7, "bold"))

        self._last_drawn_pos = (snap.lat, snap.lon, snap.bearing)
        self._map_dirty = False

    # -------------------- 路线操作 --------------------

    def _on_route_mode_changed(self, _event=None) -> None:
        sel = self.var_route_mode.get()
        for label, mode, loop in ROUTE_MODE_CHOICES:
            if label == sel:
                self.route_doc.mode = mode
                self.route_doc.loop = loop
                break
        self._refresh_route_stats()
        self._mark_map_dirty()

    def _refresh_route_stats(self) -> None:
        n = len(self.route_doc.points_wgs)
        lap_m = self.route_doc.lap_length_m()
        self.var_route_len.set("%.0f m" % lap_m if lap_m > 0 else "0 m")
        if n == 0:
            self.var_route_meta.set("尚未画点 · 请在左侧地图点击添加节点或加载 track.json")
            return
        lat0, lon0 = self.route_doc.points_wgs[0]
        try:
            target_km = max(0.0, float(self.var_route_km.get()))
        except ValueError:
            target_km = self.settings.km
        laps_txt = ("约 %.1f 圈" % ((target_km * 1000.0) / max(lap_m, 1.0))) if (target_km > 0 and lap_m > 0) else "无限循环"
        src = Path(self.route_doc.source_path).name if self.route_doc.source_path else "未保存草稿"
        self.var_route_meta.set(
            "起点: %.6f, %.6f  |  节点: %d 个\n文件: %s  |  目标 %.2f km (%s)"
            % (lat0, lon0, n, src, target_km, laps_txt)
        )

    def start_route_cruise(self) -> None:
        self._on_route_sway_changed(silent=True)
        try:
            target_km = float(self.var_route_km.get())
            if not math.isfinite(target_km) or target_km < 0:
                raise ValueError("非负有限数值")
        except ValueError:
            messagebox.showwarning("提示", "目标里程请输入非负数字（填 0 表示无限循环）。")
            return
        try:
            route = self.route_doc.build_route(target_km=max(target_km, 0.5))
        except Exception as exc:
            messagebox.showwarning("路线无法启动", str(exc))
            return
        self._cancel_auto_checkpoint()
        self._clear_dir_highlight()
        self.engine.start_route(route, target_km=target_km if target_km > 0 else None, snap_to_start=True)
        self._mark_map_dirty()
        self._draw_joystick()

    def undo_route_point(self) -> None:
        self.route_doc.pop_point()
        self._refresh_route_stats()
        self._mark_map_dirty()

    def clear_route_points(self) -> None:
        self.route_doc.clear()
        self._refresh_route_stats()
        self._mark_map_dirty()

    def teleport_to_route_start(self) -> None:
        if not self.route_doc.points_wgs:
            messagebox.showinfo("提示", "请先在地图上点选或加载一条路线。")
            return
        lat0, lon0 = self.route_doc.points_wgs[0]
        self._cancel_auto_checkpoint()
        self.engine.stop_motion(quiet=True)
        self.engine.set_start(lat0, lon0)
        self.engine.set_position(lat0, lon0, push_to_client=True, reset_trail=True)
        self._map_center = (lat0, lon0)
        self._joy_map_center = (lat0, lon0)
        self._post_log("已移动定位至路线起点：(%.6f, %.6f)" % (lat0, lon0), route=True)
        self._mark_map_dirty()
        self._mark_joy_map_dirty()

    def save_route_dialog(self) -> None:
        if len(self.route_doc.points_wgs) < 2:
            messagebox.showwarning("提示", "请至少在地图上添加 2 个节点后再保存。")
            return
        path = filedialog.asksaveasfilename(
            title="保存路线为 track.json",
            initialdir=str(self.config_path.parent),
            initialfile="track.json",
            defaultextension=".json",
            filetypes=[("JSON 路线文件", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            saved = self.route_doc.save_track_json(path, coord_system="gcj02", fixed_start=True)
            self.cfg_vars["track_file"].set(str(saved))
            self._refresh_route_stats()
            self._post_log("已保存路线：%s（GCJ-02，%d 个节点）" % (saved, len(self.route_doc.points_wgs)), route=True)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))

    def load_route_dialog(self) -> None:
        path = filedialog.askopenfilename(
            title="选择路线 JSON 文件",
            initialdir=str(self.config_path.parent),
            filetypes=[("JSON 路线文件", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            self.route_doc = RouteDocument.load_track_json(path)
            self.var_route_mode.set(self._mode_label_for(self.route_doc.mode, self.route_doc.loop))
            self.cfg_vars["track_file"].set(str(Path(path).resolve()))
            self.center_map_route()
            self._refresh_route_stats()
            self._post_log("已加载路线：%s（模式=%s, %d 节点, 单圈 %.1fm）" % (
                Path(path).name, self.route_doc.mode, len(self.route_doc.points_wgs), self.route_doc.lap_length_m(),
            ), route=True)
        except Exception as exc:
            messagebox.showerror("加载失败", str(exc))

    def on_search_place(self) -> None:
        q = self.var_search_q.get().strip()
        if not q:
            return
        self.btn_search.configure(state="disabled")
        self._post_log("正在搜索地点：%s …" % q, route=True)

        def _worker():
            try:
                res = search_place(q)
                self._ui_queue.put(("search_done", (q, res, None)))
            except Exception as exc:
                self._ui_queue.put(("search_done", (q, [], str(exc))))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_search_selected(self, _event=None) -> None:
        idx = self.cmb_search.current()
        if 0 <= idx < len(self._search_results):
            item = self._search_results[idx]
            self._map_center = (item["lat"], item["lon"])
            self._map_zoom = max(self._map_zoom, 16)
            self.var_zoom_badge.set("Z%d" % self._map_zoom)
            self._mark_map_dirty()
            self._post_log("地图已跳转至：%s (%.6f, %.6f)" % (item["name"][:40], item["lat"], item["lon"]), route=True)

    def on_jump_coord(self) -> None:
        try:
            lat, lon = parse_lat_lon_pair(
                self.var_jump_lat.get(), self.var_jump_lon.get(), self.var_jump_coord.get(),
            )
        except ValueError as exc:
            messagebox.showwarning("坐标无效", str(exc))
            return
        self._map_center = (lat, lon)
        self._map_zoom = max(self._map_zoom, 17)
        self.var_zoom_badge.set("Z%d" % self._map_zoom)
        self._mark_map_dirty()
        self._post_log("已跳转至 WGS-84 (%.6f, %.6f)" % (lat, lon), route=True)

    # -------------------- 配置表单与诊断工具 --------------------

    def _populate_config_form(self) -> None:
        s = self.settings
        self.cfg_vars["vm_index"].set(str(s.vm_index))
        self.cfg_vars["start_lat"].set("%.6f" % s.start_lat)
        self.cfg_vars["start_lon"].set("%.6f" % s.start_lon)
        self.cfg_vars["mumu_coord"].set(s.mumu_coord)
        self.cfg_vars["pace"].set("%.2f" % s.pace)
        self.cfg_vars["km"].set("%.2f" % s.km)
        self.cfg_vars["cps"].set(str(s.cps))
        self.cfg_vars["face_action"].set(s.face_action)
        self.cfg_vars["offset_north"].set("%.1f" % s.offset_north)
        self.cfg_vars["offset_east"].set("%.1f" % s.offset_east)
        self.cfg_vars["tick_interval_s"].set("%.2f" % s.tick_interval_s)
        self.cfg_vars["jitter_ratio"].set("%.2f" % s.jitter_ratio)
        self.cfg_vars["mumu_dir"].set(s.mumu_dir)
        self.cfg_vars["track_file"].set(s.track_file)

    def _browse_mumu_dir(self) -> None:
        d = filedialog.askdirectory(title="选择 MuMu 模拟器安装根目录")
        if d:
            self.cfg_vars["mumu_dir"].set(d)

    def _browse_track_file(self) -> None:
        f = filedialog.askopenfilename(
            title="选择默认轨迹 JSON 文件",
            initialdir=str(self.config_path.parent),
            filetypes=[("JSON 路线文件", "*.json"), ("所有文件", "*.*")],
        )
        if f:
            self.cfg_vars["track_file"].set(f)

    def fill_current_pos_into_form(self) -> None:
        snap = self.engine.snapshot()
        self.cfg_vars["start_lat"].set("%.6f" % snap.lat)
        self.cfg_vars["start_lon"].set("%.6f" % snap.lon)

    def reload_config_form(self) -> None:
        self.settings = ConsoleSettings.load(self.config_path, self.extra_config_path)
        self._populate_config_form()
        self._sync_vm_combo_selection()
        self._update_window_title()
        if hasattr(self, "var_route_sway"):
            self.var_route_sway.set("%.1f" % self.settings.route_sway_m)
        self._post_log("已从磁盘重新加载配置：%s" % self.config_path)

    def save_config_form(self) -> None:
        try:
            vm_index = int(self.cfg_vars["vm_index"].get().strip())
            start_lat = float(self.cfg_vars["start_lat"].get().strip())
            start_lon = float(self.cfg_vars["start_lon"].get().strip())
            pace = float(self.cfg_vars["pace"].get().strip())
            km = float(self.cfg_vars["km"].get().strip())
            cps = int(self.cfg_vars["cps"].get().strip())
            off_n = float(self.cfg_vars["offset_north"].get().strip())
            off_e = float(self.cfg_vars["offset_east"].get().strip())
            tick_s = float(self.cfg_vars["tick_interval_s"].get().strip())
            jitter = float(self.cfg_vars["jitter_ratio"].get().strip())
            if not all(math.isfinite(v) for v in (start_lat, start_lon, pace, km, off_n, off_e, tick_s, jitter)):
                raise ValueError("所有数值项必须为有限数字（不能为 NaN 或 Inf）")
            if not (-90 <= start_lat <= 90 and -180 <= start_lon <= 180):
                raise ValueError("起点经纬度超出合法范围")
            if pace <= 0 or km <= 0 or vm_index < 0 or cps < 0:
                raise ValueError("配速、里程必须为正数，实例编号与打卡点数不能为负")
        except Exception as exc:
            messagebox.showwarning("配置参数有误", str(exc))
            return

        prev_vm_index = self.settings.vm_index
        self.settings.vm_index = vm_index
        self.settings.start_lat = start_lat
        self.settings.start_lon = start_lon
        self.settings.mumu_coord = self.cfg_vars["mumu_coord"].get() or "bd09"
        self.settings.pace = pace
        self.settings.km = km
        self.settings.cps = cps
        self.settings.face_action = self.cfg_vars["face_action"].get() or "pause"
        self.settings.offset_north = off_n
        self.settings.offset_east = off_e
        self.settings.tick_interval_s = max(0.10, min(1.0, tick_s))
        self.settings.jitter_ratio = max(0.0, min(0.35, jitter))
        self.settings.mumu_dir = self.cfg_vars["mumu_dir"].get().strip()
        self.settings.track_file = self.cfg_vars["track_file"].get().strip()
        self.settings.save(self.config_path, self.extra_config_path)

        # 热应用到引擎与客户端
        self.engine.set_start(start_lat, start_lon)
        self.engine.tick_interval_s = self.settings.tick_interval_s
        self.engine.jitter_ratio = self.settings.jitter_ratio
        self.engine.face_action = self.settings.face_action
        self._set_speed_value(pace_min_to_speed(pace))
        self.var_route_km.set("%.2f" % km)
        if self.client is not None:
            self.client.mumu_coord = self.settings.mumu_coord
            self.client.set_offset_meters(off_n, off_e, ref_lat=start_lat)
        self._sync_vm_combo_selection()
        self._update_window_title()
        self._post_log("✔ 配置已保存并热应用到引擎与模拟器：%s" % self.config_path, route=True)
        if vm_index != prev_vm_index and not self.offline:
            self.reconnect_async(force=True)

    def run_route_inspect(self) -> None:
        try:
            target_km = max(0.5, float(self.var_route_km.get()))
        except ValueError:
            target_km = self.settings.km
        try:
            res = self.route_doc.inspect(target_km=target_km, speed_ms=self.engine.target_speed_ms)
            self._post_log("---------- 路线几何体检 ----------\n" + res["summary"], route=True)
        except Exception as exc:
            self._post_log("路线体检失败：%s" % exc, route=True)

    def run_preflight_async(self) -> None:
        if self.client is None:
            self._post_log("尚未连接 MuMu 模拟器，请先点击右上角「重新连接」。")
            return
        self._post_log("开始执行启动前环境与风控自检 (--check) …")

        def _worker():
            try:
                campus_run.run_preflight_check(
                    self.client, vm_index=self.settings.vm_index,
                    log=lambda s: self._post_log(s),
                )
            except Exception as exc:
                self._post_log("环境自检异常：%s" % exc)

        threading.Thread(target=_worker, daemon=True).start()

    def run_offline_sim_async(self) -> None:
        self._post_log("正在后台运行 11 场景离线仿真预演 (campus_run_sim.py) …")

        def _worker():
            buf = io.StringIO()
            try:
                import campus_run_sim
                with contextlib.redirect_stdout(buf):
                    campus_run_sim.main()
                out = buf.getvalue().strip()
                self._post_log("---------- 离线仿真预演结果 ----------\n" + out)
            except Exception as exc:
                self._post_log("离线仿真运行异常：%s" % exc)

        threading.Thread(target=_worker, daemon=True).start()

    def kick_gps_async(self) -> None:
        if self.client is None:
            self._post_log("尚未连接 MuMu 模拟器。")
            return
        self._post_log("正在重开关模拟定位总开关以强制刷新 GNSS …")

        def _worker():
            try:
                self.client.kick_location()
                snap = self.engine.snapshot()
                self.client.set_wgs84(snap.lat, snap.lon)
                self._post_log("✔ GNSS 已强制刷新并重新下发当前坐标。")
            except Exception as exc:
                self._post_log("刷新 GPS 失败：%s" % exc)

        threading.Thread(target=_worker, daemon=True).start()

    # -------------------- MuMu 多实例切换 / 连接 / 窗口防抖 / OCR 后台监测 --------------------

    @staticmethod
    def _format_vm_label(vm: dict) -> str:
        idx = int(vm["index"])
        name = str(vm.get("name") or ("MuMu #%d" % idx)).strip()[:10]
        tag = "运行中" if vm.get("running") else "未启动"
        return "#%d %s [%s]" % (idx, name, tag)

    def _sync_vm_combo_selection(self) -> None:
        cur_idx = int(self.settings.vm_index)
        labels: list[str] = []
        mapping: dict[str, int] = {}
        selected_label = None
        for vm in self._vm_choices:
            lbl = self._format_vm_label(vm)
            labels.append(lbl)
            mapping[lbl] = int(vm["index"])
            if int(vm["index"]) == cur_idx:
                selected_label = lbl
        if selected_label is None:
            selected_label = "#%d (当前配置)" % cur_idx
            labels.insert(0, selected_label)
            mapping[selected_label] = cur_idx
        self._vm_label_to_index = mapping
        self.cmb_vm.configure(values=labels)
        self.var_vm_pick.set(selected_label)

    def _apply_vm_list(self, vms: list[dict], *, announce: bool = False) -> None:
        self._vm_choices = list(vms or [])
        self._sync_vm_combo_selection()
        if announce:
            if self._vm_choices:
                summary = "、".join(self._format_vm_label(v) for v in self._vm_choices)
                self._post_log("已刷新 MuMu 实例列表：%s" % summary, route=True)
            else:
                self._post_log("未检测到 MuMu 多开实例（请确认已安装 MuMu 并在工具页配置目录）。", route=True)

    def refresh_vm_list_async(self, *, announce: bool = True) -> None:
        if self._closing:
            return
        self.btn_refresh_vms.configure(state="disabled")
        mumu_dir = (self.settings.mumu_dir or "").strip()

        def _worker():
            try:
                if mumu_dir:
                    os.environ["MUMU_HOME"] = mumu_dir
                vms = list_mumu_vms()
            except Exception:
                vms = []
            self._ui_queue.put(("vm_list", (vms, announce)))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_vm_selected(self, _event=None) -> None:
        lbl = self.var_vm_pick.get()
        idx = self._vm_label_to_index.get(lbl)
        try:
            self.root.focus_set()
        except Exception:
            pass
        if idx is None:
            return
        self.switch_vm(idx)

    def switch_vm(self, vm_index: int) -> None:
        vm_index = int(vm_index)
        if vm_index < 0:
            return
        prev_client = self.client
        was_parked = self._window_parked
        self._window_parked = False
        self.btn_park.configure(text="隐藏窗口")
        if was_parked and prev_client is not None:
            threading.Thread(target=prev_client.unpark_window, daemon=True).start()

        self.settings.vm_index = vm_index
        if hasattr(self, "cfg_vars") and "vm_index" in self.cfg_vars:
            self.cfg_vars["vm_index"].set(str(vm_index))
        self.settings.save(self.config_path, self.extra_config_path)
        self._sync_vm_combo_selection()
        self._update_window_title()
        self._post_log("已切换目标虚拟机为 MuMu 实例 #%d" % vm_index, route=True)
        if not self.offline:
            self.reconnect_async(force=True)

    def _pick_sibling_vm_index(self) -> int:
        cur = int(self.settings.vm_index)
        others = [v for v in self._vm_choices if int(v["index"]) != cur]
        running = [v for v in others if v.get("running")]
        if running:
            return int(running[0]["index"])
        if others:
            return int(others[0]["index"])
        return 1 if cur == 0 else 0

    def open_sibling_console(self, target_vm_index: int | None = None) -> Path | None:
        """新开一个独立控制台进程连接另一台 MuMu 实例，互不干扰。"""
        idx = self._pick_sibling_vm_index() if target_vm_index is None else max(0, int(target_vm_index))
        target_cfg = self.config_path.parent / ("config_vm%d.json" % idx)
        if not target_cfg.exists():
            clone = ConsoleSettings.load(self.config_path, self.extra_config_path)
            clone.vm_index = idx
            clone_extra = self.config_path.parent / ("console_settings_%s.json" % target_cfg.stem)
            clone.save(target_cfg, clone_extra)
        script = Path(__file__).resolve()
        cmd = [sys.executable, "-u", str(script), "--config", str(target_cfg), "--vm-index", str(idx)]
        if self.offline:
            cmd.append("--offline")
        try:
            subprocess.Popen(
                cmd,
                cwd=str(script.parent),
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
            self._post_log("已新开独立控制台窗口连接 MuMu 实例 #%d（配置：%s）" % (idx, target_cfg.name), route=True)
            return target_cfg
        except Exception as exc:
            self._post_log("启动多开控制台失败：%s" % exc, route=True)
            return None

    def reconnect_async(self, *, force: bool = False) -> None:
        if self._closing or (self._connecting and not force):
            return
        self._connecting = True
        self._connection_generation += 1
        generation = self._connection_generation
        self._cancel_auto_checkpoint()
        self.engine.stop_motion(quiet=True)
        self._stop_ocr_watcher()
        self.engine.attach_client(None)
        self.engine.set_hold_reason("connection")
        self._invalidate_ocr("正在连接")
        with self._conn_lock:
            self._connected = False
            self.client = None
            self.reader = None
        self.btn_reconnect.configure(state="disabled")
        self.offline = False
        vm_idx = int(self.settings.vm_index)
        self._sync_vm_combo_selection()
        self._set_conn_badge("● 正在连接 MuMu #%d…" % vm_idx, "#FBBF24")
        self._post_log("正在连接 MuMu 实例 #%d …" % vm_idx)

        def _worker():
            try:
                if self.settings.mumu_dir:
                    os.environ["MUMU_HOME"] = self.settings.mumu_dir
                os.environ["MUMU_VM_INDEX"] = str(vm_idx)
                disc = discover_mumu(vm_index=vm_idx)
                manager = disc.get("manager")
                adb_bin = disc.get("adb")
                vms = list_mumu_vms(manager) if manager else []
                self._ui_queue.put(("vm_list", (vms, False)))
                adb_host = "127.0.0.1"
                adb_port = 16384 + vm_idx * 32
                if manager and os.path.exists(manager):
                    try:
                        chk = subprocess.run(
                            [manager, "info", "-v", str(vm_idx)],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                        info = campus_run._parse_vm_info(chk.stdout, vm_idx)
                    except Exception:
                        info = {}
                    if info.get("launch_err_msg"):
                        raise RuntimeError("MuMu 启动失败：%s；请先修复模拟器启动问题" % info["launch_err_msg"])
                    adb_host = info.get("adb_host_ip") or adb_host
                    adb_port = info.get("adb_port") or adb_port
                serial = "%s:%s" % (adb_host, adb_port)
                if adb_bin and os.path.exists(adb_bin):
                    subprocess.run(
                        [adb_bin, "connect", serial], capture_output=True, timeout=8,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                client = MuMuLocationClient(
                    vm_index=vm_idx, manager_path=manager, gateway_port=disc.get("gateway_port"),
                    adb_path=adb_bin, mumu_coord=self.settings.mumu_coord,
                )
                if self.settings.offset_north != 0.0 or self.settings.offset_east != 0.0:
                    client.set_offset_meters(
                        self.settings.offset_north, self.settings.offset_east,
                        ref_lat=self.settings.start_lat,
                    )
                fix = None
                adb_ok = False
                if adb_bin and os.path.exists(adb_bin):
                    try:
                        boot = client.adb_shell("getprop", "sys.boot_completed").strip()
                        adb_ok = boot == "1"
                    except Exception:
                        adb_ok = False
                if adb_ok:
                    try:
                        fix = client.gps_status().get("location")
                    except Exception:
                        fix = None
                if not adb_ok:
                    running_others = [v for v in vms if v.get("running") and int(v["index"]) != vm_idx]
                    hint = ""
                    if running_others:
                        names = "、".join("#%d(%s)" % (v["index"], v["name"]) for v in running_others)
                        hint = "；检测到运行中的实例：%s，可在顶栏下拉框一键切换" % names
                    raise RuntimeError(
                        "未检测到已启动的 MuMu 实例 #%d（%s），请先启动模拟器后再点击「重新连接」%s"
                        % (vm_idx, serial, hint)
                    )
                serial = getattr(client, "_adb_serial", serial)
                reader = ScreenReader(adb_path=adb_bin, serial=serial)
                self._ui_queue.put(("connected", (generation, client, reader, serial, fix)))
            except Exception as exc:
                self._ui_queue.put(("conn_failed", (generation, str(exc))))

        threading.Thread(target=_worker, daemon=True).start()

    def _finish_connect(self, client: MuMuLocationClient, reader: ScreenReader | None,
                        serial: str, fix) -> None:
        self._stop_ocr_watcher()
        with self._conn_lock:
            self.client = client
            self.reader = reader
            self._adb_serial = serial
            self._connected = True
        self.engine.attach_client(client)
        if fix is not None:
            self.engine.set_position(fix[0], fix[1], push_to_client=False, reset_trail=False)
            self._map_center = (fix[0], fix[1])
            self._joy_map_center = (fix[0], fix[1])
            self._mark_map_dirty()
            self._mark_joy_map_dirty()
        self._update_window_title()
        try:
            parked = bool(client.is_window_parked())
        except Exception:
            parked = False
        self._window_parked = parked
        self.btn_park.configure(text="还原窗口" if parked else "隐藏窗口")
        self._set_conn_badge("● ADB/MuMu 已连接 (#%d)" % self.settings.vm_index, "#34D399")
        self._post_log("✔ 已连接 MuMu #%d (%s)%s" % (
            self.settings.vm_index, serial,
            (" · 当前定位 (%.6f, %.6f)" % fix) if fix else "",
        ), route=True)
        if reader is not None:
            self.engine.set_hold_reason("checking")
            self._start_ocr_watcher()

    def toggle_park_window(self) -> None:
        if self.client is None:
            self._post_log("未连接 MuMu 模拟器，无法隐藏/还原窗口。")
            return
        client = self.client
        want_park = not self._window_parked

        def _worker():
            # 若窗口实际已卡在屏幕外（例如最小化期间被 shake 弹起停在 -21333），优先还原回桌面
            actual_want_park = want_park
            if actual_want_park and client.is_window_parked():
                actual_want_park = False
            ok = client.park_window() if actual_want_park else client.unpark_window()
            self._ui_queue.put(("park_done", (actual_want_park, ok)))

        threading.Thread(target=_worker, daemon=True).start()

    def _start_ocr_watcher(self) -> None:
        self._ocr_stop = threading.Event()
        self._ocr_thread = threading.Thread(target=self._ocr_loop, args=(self._ocr_stop,), daemon=True)
        self._ocr_thread.start()

    def _stop_ocr_watcher(self) -> None:
        self._ocr_stop.set()
        # 截屏可能等待 ADB 20 秒。旧线程独占停止事件，返回后丢弃结果，
        # 不阻塞 Tk，也不让重连后的新事件复活旧线程。
        self._ocr_thread = None

    def _invalidate_ocr(self, message: str, *, clear_display: bool = True) -> None:
        with self._ocr_lock:
            self._ocr_state = None
            if clear_display:
                self._ocr_display_state = None
            self._ocr_stamp = 0.0
            self._ocr_received_at = 0.0
            self._ocr_last_cp_name = ""
            self._ocr_prev_cp_dist = None
            self._ocr_cp_trend = ""
            self._ocr_clock_str = message

    def _ocr_loop(self, stop_event: threading.Event) -> None:
        last_act_check = 0.0
        stalled_elapsed = None
        stalled_since = 0.0
        missing_since = None
        missing_streak = 0
        while not stop_event.is_set():
            with self._conn_lock:
                reader = self.reader
                client = self.client
            if reader is None or client is None:
                stop_event.wait(1.0)
                continue
            now = time.monotonic()
            capture_started = now
            st = None
            read_error = None
            try:
                st = read_screen_state(reader)
            except Exception as exc:
                st = None
                read_error = str(exc)

            if stop_event.is_set():
                return
            now = time.monotonic()
            if read_error is not None:
                self._cancel_auto_checkpoint()
                self.engine.stop_motion(quiet=True)
                self.engine.set_hold_reason("connection")
                self._invalidate_ocr("读屏失败，请检查模拟器连接")
                self._ui_queue.put(("ocr_error", (self._connection_generation, read_error)))
                return

            hold: str | None = None
            in_map_run = False
            left_map_run = False
            if getattr(reader, "face_verify", False):
                hold = "face"
                st = None
            elif getattr(reader, "run_paused", False) or (st is not None and st.paused):
                hold = "paused"
            elif st is None and now - last_act_check >= 1.5:
                last_act_check = now
                try:
                    lines = [
                        ln for ln in client.adb_shell("dumpsys", "activity", "activities").splitlines()
                        if "topResumedActivity" in ln or "mResumedActivity" in ln
                    ]
                    top = "\n".join(lines)
                except Exception:
                    top = ""
                if campus_run.is_possible_face_activity(top):
                    hold = "face"
                elif top and campus_run.is_app_activity(top, "MapRunActivity"):
                    in_map_run = True
                    last_img = getattr(reader, "last_img", None)
                    if last_img is not None and reader.detect_face_verify(last_img):
                        hold = "face"
                elif top:
                    hold = "screen"
                    left_map_run = True
                    if campus_run.is_app_activity(top, "MainActivity"):
                        reader.reset_session()
                        stalled_elapsed = None
            elif st is not None:
                if stalled_elapsed != st.elapsed_s:
                    stalled_elapsed = st.elapsed_s
                    stalled_since = now
                elif now - stalled_since >= 3.0:
                    last_img = getattr(reader, "last_img", None)
                    if last_img is not None:
                        if reader.detect_face_verify(last_img):
                            hold = "face"
                            st = None
                        elif reader.detect_paused(last_img):
                            hold = "paused"
                            st.control = "继续/结束"

            if stop_event.is_set():
                return
            if st is None:
                missing_streak += 1
                if missing_since is None:
                    missing_since = now
                if hold == "face":
                    self._invalidate_ocr("检测到人脸验证，等待通过", clear_display=False)
                elif left_map_run:
                    self._invalidate_ocr("未在跑步页面，等待恢复", clear_display=True)
                elif in_map_run and (now - missing_since < OCR_MAX_AGE_S and missing_streak < 3):
                    # 跑步页内偶发单帧 OCR 漏识：不中断 MuMu 摇一摇，也不清空顶部均速（防抽搐）
                    with self._ocr_lock:
                        self._ocr_clock_str = "读屏缓冲中…"
                else:
                    if hold is None and (now - missing_since >= OCR_MAX_AGE_S or missing_streak >= 3):
                        hold = self.engine.snapshot().hold_reason or "screen"
                    if hold is not None:
                        self._invalidate_ocr("未识别到跑步数据，等待恢复", clear_display=True)
                    else:
                        with self._ocr_lock:
                            self._ocr_clock_str = "读屏缓冲中…"
            else:
                missing_since = None
                missing_streak = 0

            if hold is not None or st is not None:
                self.engine.set_hold_reason(hold)

            if st is not None:
                with self._ocr_lock:
                    if st.cp_name != self._ocr_last_cp_name:
                        self._ocr_last_cp_name = st.cp_name
                        self._ocr_prev_cp_dist = st.cp_dist_m
                        self._ocr_cp_trend = ""
                    elif st.cp_dist_m is not None and self._ocr_prev_cp_dist is not None:
                        diff = st.cp_dist_m - self._ocr_prev_cp_dist
                        if abs(diff) >= 1.5:
                            self._ocr_cp_trend = ("↓ 靠近 (%+.1fm)" % diff) if diff < 0 else ("↑ 远离 (%+.1fm)" % diff)
                            self._ocr_prev_cp_dist = st.cp_dist_m
                    self._ocr_state = st
                    self._ocr_display_state = st
                    self._ocr_stamp = capture_started
                    self._ocr_received_at = time.monotonic()
                    self._ocr_clock_str = datetime.now().strftime("%H:%M:%S 在线刷新")

            stop_event.wait(0.65)

    # -------------------- 一键自动寻点（触碰摇杆秒级接管） --------------------

    def _is_auto_cp_active(self) -> bool:
        return self._auto_cp_thread is not None and self._auto_cp_thread.is_alive()

    def _current_ocr_state(self) -> RunState | None:
        with self._ocr_lock:
            if self._ocr_stamp <= 0 or time.monotonic() - self._ocr_received_at > OCR_MAX_AGE_S:
                return None
            return self._ocr_state

    def _cancel_auto_checkpoint(self) -> None:
        if self._auto_cp_cancel is not None:
            self._auto_cp_cancel.set()

    def _probe_target_changed(self, st, name, punched) -> bool:
        if st is None:
            raise RuntimeError("未取得新的打卡点读数，已停止自动寻点")
        if st.punched > punched or (st.cp_name and st.cp_name != name):
            self._post_log("打卡点已更新，结束当前目标的自动寻点。", route=True)
            return True
        if st.cp_dist_m is None:
            raise RuntimeError("未取得新的打卡点距离，已停止自动寻点")
        return False

    def toggle_auto_checkpoint(self) -> None:
        if self._is_auto_cp_active():
            self._cancel_auto_checkpoint()
            self.engine.stop_motion(quiet=True)
            self._post_log("已停止自动寻点。", route=True)
            return
        st = self._current_ocr_state()
        if not self._connected or st is None or st.cp_dist_m is None:
            messagebox.showinfo(
                "未发现待打卡目标",
                "当前屏幕尚未识别到『距你 X 米』的打卡点。\n请先连接模拟器并开始跑步，待 App 分配打卡点后再点击，或直接用摇杆手动操控。",
            )
            return
        cancel = threading.Event()
        self._auto_cp_cancel = cancel
        self._auto_cp_thread = threading.Thread(target=self._auto_cp_worker, args=(cancel,), daemon=True)
        self._auto_cp_thread.start()
        self.btn_auto_cp.configure(text="⏹ 停止自动寻点", bg=ACCENT_AMBER)

    def _wait_fresh_ocr(self, after_stamp: float, cancel: threading.Event,
                        prev_dist: float | None = None, timeout: float = 5.0) -> RunState | None:
        deadline = time.monotonic() + timeout
        found = None
        while not cancel.is_set() and time.monotonic() < deadline:
            if self.engine.snapshot().hold_reason is not None:
                deadline += 0.25
                time.sleep(0.25)
                continue
            with self._ocr_lock:
                if (self._ocr_stamp > after_stamp and self._ocr_state is not None
                        and time.monotonic() - self._ocr_received_at <= OCR_MAX_AGE_S):
                    found = self._ocr_state
                    break
            time.sleep(0.15)
        if (found is not None and prev_dist is not None and found.cp_dist_m is not None
                and abs(found.cp_dist_m - prev_dist) < 1e-3 and not cancel.is_set()):
            retry_after = time.monotonic() + campus_run.PROBE_EXTRA_WAIT_S
            retry_deadline = time.monotonic() + 3.0
            while not cancel.is_set() and time.monotonic() < retry_deadline:
                if self.engine.snapshot().hold_reason is not None:
                    retry_deadline += 0.25
                    time.sleep(0.25)
                    continue
                with self._ocr_lock:
                    if self._ocr_stamp > retry_after and self._ocr_state is not None:
                        if self._ocr_state.cp_dist_m is not None:
                            return self._ocr_state
                        break
                time.sleep(0.15)
        return None if cancel.is_set() else found

    def _drive_meters_for_auto(self, heading_deg: float, meters: float, cancel: threading.Event,
                               stop_after: bool = True) -> float:
        if cancel.is_set():
            return 0.0
        lat0, lon0 = self.engine.snapshot().lat, self.engine.snapshot().lon
        self.engine.set_joystick(heading_deg, 1.0, cancel_event=cancel)
        moved = 0.0
        deadline = time.monotonic() + max(4.0, meters / max(self.engine.target_speed_ms, 1.0) * 2.5 + 3.0)
        while not cancel.is_set() and moved < meters and time.monotonic() < deadline:
            snap = self.engine.snapshot()
            if snap.hold_reason is not None:
                deadline += 0.25
                time.sleep(0.25)
                continue
            if self._current_ocr_state() is None:
                raise RuntimeError("跑步读屏已失效，停止自动寻点后请确认 App 当前画面")
            moved = haversine(lat0, lon0, snap.lat, snap.lon)
            time.sleep(0.15)
        if stop_after and not cancel.is_set():
            self.engine.stop_motion(quiet=True, cancel_event=cancel)
            snap = self.engine.snapshot()
            moved = haversine(lat0, lon0, snap.lat, snap.lon)
        return moved

    def _auto_cp_worker(self, cancel: threading.Event) -> None:
        try:
            st0 = self._current_ocr_state()
            if st0 is None or st0.cp_dist_m is None:
                return
            cp_name = st0.cp_name
            punched0 = st0.punched
            self._post_log("🧭 启动自动寻点：「%s」(当前 %.1fm)，触碰摇杆或按 WASD 可随时接管" % (cp_name, st0.cp_dist_m), route=True)

            for _ in range(18):
                if cancel.is_set():
                    break
                while not cancel.is_set() and self.engine.snapshot().hold_reason is not None:
                    time.sleep(0.3)
                if cancel.is_set():
                    break

                cur = self._current_ocr_state()
                if cur is None:
                    self._post_log("跑步读屏暂不可用，已停止自动寻点。", route=True)
                    return
                if cur.punched > punched0 or (cur.cp_name and cur.cp_name != cp_name):
                    self._post_log("✔ 打卡点「%s」已完成！" % cp_name, route=True)
                    self.engine.stop_motion(quiet=True, cancel_event=cancel)
                    return
                if cur.cp_dist_m is None:
                    break
                if cur.cp_dist_m <= campus_run.CP_ARRIVE_M:
                    self._post_log("已进入「%s」20 米内（%.1fm），原地等待自动打卡…" % (cp_name, cur.cp_dist_m), route=True)
                    self.engine.stop_motion(quiet=True, cancel_event=cancel)
                    dwell_end = time.monotonic() + campus_run.CP_DWELL_S
                    while not cancel.is_set() and time.monotonic() < dwell_end:
                        chk = self._current_ocr_state()
                        if chk and (chk.punched > punched0 or (chk.cp_name and chk.cp_name != cp_name)):
                            self._post_log("✔ 打卡点「%s」已打卡成功！" % cp_name, route=True)
                            return
                        time.sleep(0.4)
                    continue

                # 正交两步探测（含二次 180°/270° 修正梯度；每步探测后定住等待读数稳定）
                d0 = cur.cp_dist_m
                step_n = self._drive_meters_for_auto(0.0, campus_run.PROBE_M, cancel, stop_after=True)
                if cancel.is_set():
                    break
                s1 = self._wait_fresh_ocr(time.monotonic() + campus_run.PROBE_SETTLE_S, cancel, prev_dist=d0)
                if self._probe_target_changed(s1, cp_name, punched0):
                    return
                d1 = s1.cp_dist_m if s1 and s1.cp_dist_m is not None else None

                step_e = self._drive_meters_for_auto(90.0, campus_run.PROBE_M, cancel, stop_after=True)
                if cancel.is_set():
                    break
                s2 = self._wait_fresh_ocr(time.monotonic() + campus_run.PROBE_SETTLE_S, cancel, prev_dist=d1 if d1 is not None else d0)
                if self._probe_target_changed(s2, cp_name, punched0):
                    return
                d2 = s2.cp_dist_m if s2 and s2.cp_dist_m is not None else None

                g_n = ((d1 - d0) / step_n) if (d1 is not None and step_n >= 1.0) else 0.0
                g_e = ((d2 - d1) / step_e) if (d1 is not None and d2 is not None and step_e >= 1.0) else 0.0

                if math.hypot(g_n, g_e) < 0.08 and not cancel.is_set():
                    d_base = d2 if d2 is not None else d0
                    step_s = self._drive_meters_for_auto(180.0, campus_run.PROBE_M, cancel, stop_after=True)
                    if cancel.is_set():
                        break
                    s3 = self._wait_fresh_ocr(time.monotonic() + campus_run.PROBE_SETTLE_S, cancel, prev_dist=d_base)
                    if self._probe_target_changed(s3, cp_name, punched0):
                        return
                    d3 = s3.cp_dist_m if s3 and s3.cp_dist_m is not None else None

                    step_w = self._drive_meters_for_auto(270.0, campus_run.PROBE_M, cancel, stop_after=True)
                    if cancel.is_set():
                        break
                    s4 = self._wait_fresh_ocr(time.monotonic() + campus_run.PROBE_SETTLE_S, cancel, prev_dist=d3 if d3 is not None else d_base)
                    if self._probe_target_changed(s4, cp_name, punched0):
                        return
                    d4 = s4.cp_dist_m if s4 and s4.cp_dist_m is not None else None

                    if d3 is not None and d4 is not None and step_s >= 1.0 and step_w >= 1.0:
                        g_n = -(d3 - d_base) / step_s
                        g_e = -(d4 - d3) / step_w

                if cancel.is_set():
                    break
                if math.hypot(g_n, g_e) < 0.05:
                    bearing = (self.engine.snapshot().bearing + 137.0) % 360.0
                else:
                    bearing = math.degrees(math.atan2(-g_e, -g_n)) % 360.0
                self._post_log("自动寻点探测方位：%.1f° (%s)" % (bearing, _bearing_compass(bearing)), route=True)

                # 分片高频跟进（每 15m 校验距离趋势，跑偏立刻重测）
                ref_st = self._current_ocr_state()
                if ref_st is None:
                    raise RuntimeError("跑步读屏已失效，停止当前目标导航")
                rem = min(campus_run.STEP_MAX_M, max(15.0, (ref_st.cp_dist_m if ref_st and ref_st.cp_dist_m else 40.0) - 10.0))
                best_d = ref_st.cp_dist_m if ref_st and ref_st.cp_dist_m is not None else d0
                walked = 0.0
                while not cancel.is_set() and walked < rem:
                    seg = min(campus_run.APPROACH_SLICE_M, rem - walked)
                    walked += self._drive_meters_for_auto(bearing, seg, cancel, stop_after=False)
                    if cancel.is_set():
                        break
                    now_st = self._current_ocr_state()
                    if now_st is not None:
                        if now_st.punched > punched0 or (now_st.cp_name and now_st.cp_name != cp_name):
                            self._post_log("✔ 打卡点「%s」已完成！" % cp_name, route=True)
                            self.engine.stop_motion(quiet=True, cancel_event=cancel)
                            return
                        if now_st.cp_dist_m is not None:
                            if now_st.cp_dist_m <= campus_run.CP_ARRIVE_M:
                                break
                            if now_st.cp_dist_m < best_d:
                                best_d = now_st.cp_dist_m
                            elif now_st.cp_dist_m > best_d + 12.0:
                                self._post_log("检测到距离增大 (%.1fm -> %.1fm)，提前重测方位" % (best_d, now_st.cp_dist_m), route=True)
                                break
        except Exception as exc:
            if not cancel.is_set():
                self._post_log("自动寻点停止：%s" % exc, route=True)
        finally:
            if not cancel.is_set():
                self.engine.stop_motion(quiet=True, cancel_event=cancel)
            self._ui_queue.put(("auto_cp_done", cancel))

    # -------------------- 日志与 UI 主循环 --------------------

    def _post_log(self, msg: str, route: bool = False) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        line = "[%s] %s" % (ts, msg)
        self._ui_queue.put(("log", (line, route)))

    def _append_text(self, widget: tk.Text, text: str) -> None:
        widget.configure(state="normal")
        widget.insert("end", text + "\n")
        if int(widget.index("end-1c").split(".")[0]) > 800:
            widget.delete("1.0", "200.0")
        widget.see("end")
        widget.configure(state="disabled")

    def clear_logs(self) -> None:
        for w in (self.txt_tool_log, self.txt_route_log):
            w.configure(state="normal")
            w.delete("1.0", "end")
            w.configure(state="disabled")

    def _set_conn_badge(self, text: str, color: str) -> None:
        self.var_conn.set(text)
        self.lbl_conn.configure(fg=color)

    def _drain_ui_queue(self) -> None:
        while True:
            try:
                kind, payload = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "log":
                line, route = payload
                self._append_text(self.txt_tool_log, line)
                if route:
                    self._append_text(self.txt_route_log, line)
            elif kind == "map_dirty":
                self._mark_map_dirty()
                self._mark_joy_map_dirty()
            elif kind == "connected":
                generation, *connection = payload
                if generation == self._connection_generation and not self._closing:
                    self._connecting = False
                    self.btn_reconnect.configure(state="normal")
                    self._finish_connect(*connection)
            elif kind == "conn_failed":
                generation, error = payload
                if generation == self._connection_generation:
                    self._connecting = False
                    self.btn_reconnect.configure(state="normal")
                    self._set_conn_badge("● 连接失败（可重试）", "#F87171")
                    self._post_log("连接 MuMu 失败：%s" % error, route=True)
            elif kind == "ocr_error":
                generation, error = payload
                if generation == self._connection_generation:
                    self._connected = False
                    self._set_conn_badge("● 读屏失败（请重新连接）", "#F87171")
                    self._post_log("读屏失败，已停止移动与摇一摇：%s" % error, route=True)
            elif kind == "park_done":
                want_park, ok = payload
                if ok:
                    self._window_parked = want_park
                    self.btn_park.configure(text="还原窗口" if want_park else "隐藏窗口")
                    self._post_log("MuMu 窗口已%s。" % ("移出屏幕后台化（防抖不抢焦点）" if want_park else "还原到桌面"))
                else:
                    self._post_log("隐藏/还原 MuMu 窗口未生效（请确认模拟器已运行）。")
            elif kind == "search_done":
                q, results, err = payload
                self.btn_search.configure(state="normal")
                if err:
                    self._post_log("地点搜索失败：%s（请检查网络，或直接用下方坐标跳转）" % err, route=True)
                elif not results:
                    self._post_log("未搜到与「%s」匹配的地点。" % q, route=True)
                else:
                    self._search_results = results
                    labels = [r["name"][:42] for r in results]
                    self.cmb_search.configure(values=labels)
                    self.cmb_search.current(0)
                    self._on_search_selected()
            elif kind == "auto_cp_done":
                if payload is self._auto_cp_cancel:
                    self.btn_auto_cp.configure(text="🧭 自动寻当前打卡点", bg=ACCENT_BLUE)
                    self._draw_joystick()
            elif kind == "vm_list":
                vms, announce = payload
                self.btn_refresh_vms.configure(state="normal")
                self._apply_vm_list(vms, announce=announce)

    def _ui_tick(self) -> None:
        if self._closing:
            return
        self._drain_ui_queue()
        with self._ocr_lock:
            stamp = self._ocr_received_at
        if self._connected and stamp > 0 and time.monotonic() - stamp > OCR_MAX_AGE_S:
            self.engine.set_hold_reason("screen")
            self._invalidate_ocr("读屏已过期，等待有效画面")
        snap = self.engine.snapshot()

        # 顶栏步频与护航徽章
        if snap.feeder_active:
            self.var_feeder.set("步频: 注入中 (%d步)" % snap.steps)
            self.lbl_feeder.configure(fg="#34D399")
        else:
            self.var_feeder.set("步频: 静止 (%d步)" % snap.steps)
            self.lbl_feeder.configure(fg="#CBD5E1")

        if snap.hold_reason == "face":
            self.var_guard.set("⚠ 人脸验证·已停摇")
            self.lbl_guard.configure(bg="#991B1B", fg="#FEF2F2")
        elif snap.hold_reason == "paused":
            self.var_guard.set("⏸ 手动暂停·已停摇")
            self.lbl_guard.configure(bg="#92400E", fg="#FEF3C7")
        elif snap.hold_reason is not None:
            self.var_guard.set("⏸ 等待有效读屏·已停摇")
            self.lbl_guard.configure(bg="#92400E", fg="#FEF3C7")
        else:
            self.var_guard.set("护航: 正常")
            self.lbl_guard.configure(bg=BG_HEADER_SUB, fg="#34D399")

        # 摇杆页仪表盘（在线模式严格显示 App OCR 真实均速，绝不回退成下方目标配速导致抽搐）
        with self._ocr_lock:
            st = self._ocr_state
            disp_st = st if st is not None else getattr(self, "_ocr_display_state", None)
            ocr_ts = self._ocr_clock_str
            trend = self._ocr_cp_trend

        if disp_st is not None:
            self.var_dash_dist.set("%.2f km" % (disp_st.distance_m / 1000.0))
            self.var_dash_time.set(_format_duration(disp_st.elapsed_s))
            avg = disp_st.avg_pace_s
            if avg is not None and math.isfinite(avg):
                mins = int(avg // 60)
                secs = int(avg % 60)
                self.var_dash_pace.set("%d'%02d\"" % (mins, secs))
                if avg > 470 or avg < 185:
                    self.lbl_dash_pace.configure(fg=ACCENT_RED)
                elif avg > 440 or avg < 210:
                    self.lbl_dash_pace.configure(fg=ACCENT_AMBER)
                else:
                    self.lbl_dash_pace.configure(fg=ACCENT_GREEN_DARK)
            else:
                self.var_dash_pace.set("--")
                self.lbl_dash_pace.configure(fg=TEXT_PRIMARY)
            self.var_dash_cp.set("%d / %d" % (disp_st.punched, self.settings.cps))
            if disp_st.cp_dist_m is not None:
                self.var_cp_info.set("打卡点：%s  ·  距你 %.1f 米" % (disp_st.cp_name or "当前目标", disp_st.cp_dist_m))
                self.var_cp_trend.set(trend)
                self.lbl_cp_trend.configure(fg=ACCENT_GREEN_DARK if "靠近" in trend else ACCENT_AMBER)
            elif disp_st.pending_m is not None:
                self.var_cp_info.set("打卡点：待分配（再跑 %.0f 米后分配）" % disp_st.pending_m)
                self.var_cp_trend.set("")
            else:
                self.var_cp_info.set("打卡点：%s" % (disp_st.point_text or "已完成 / 等待中"))
                self.var_cp_trend.set("")
        elif self.offline:
            self.var_dash_dist.set("%.2f km" % (snap.moved_m / 1000.0))
            self.var_dash_time.set("--:--")
            self.var_dash_pace.set(speed_to_pace_str(snap.speed_ms).replace("/km", "") if snap.speed_ms > 0.1 else "--")
            self.lbl_dash_pace.configure(fg=TEXT_PRIMARY)
            self.var_dash_cp.set("0 / %d" % self.settings.cps)
            self.var_cp_info.set("打卡点：离线演示模式")
            self.var_cp_trend.set("")
        else:
            self.var_dash_dist.set("0.00 km")
            self.var_dash_time.set("--:--")
            self.var_dash_pace.set("--")
            self.lbl_dash_pace.configure(fg=TEXT_PRIMARY)
            self.var_dash_cp.set("0 / %d" % self.settings.cps)
            self.var_cp_info.set("打卡点：等待读取 App 跑步画面")
            self.var_cp_trend.set("")

        # 运行中缓慢加减速过渡提示（直观显示当前平滑速度正在接近目标配速）
        if snap.mode in ("joystick", "route") and abs(snap.ramped_speed_ms - snap.target_speed_ms) >= 0.03:
            self.var_speed_ramp.set("缓调中 · 当前 %s" % speed_to_pace_str(snap.ramped_speed_ms))
        else:
            self.var_speed_ramp.set("")

        # 状态栏
        mode_cn = {
            "idle": "待机",
            "joystick": "摇杆 %.0f° (%s)" % (snap.bearing, _bearing_compass(snap.bearing)),
            "route": "路线巡航 %.0f°" % snap.bearing,
            "hold": "护航暂停(%s)" % (snap.hold_reason or ""),
        }.get(snap.mode, snap.mode)
        self.var_status_left.set(
            "模式: %s | 速度: %.2f m/s | 位置: %.6f, %.6f | 累计: %.0f m"
            % (mode_cn, snap.speed_ms, snap.lat, snap.lon, snap.moved_m)
        )
        self.var_status_right.set(ocr_ts if not self.offline else "离线演示模式")

        # 局部按需刷新画布（低 CPU 占用；位置/轨迹/瓦片/护航态变化均实时重绘）
        cur_pos = (round(snap.lat, 6), round(snap.lon, 6), round(snap.bearing, 1))
        joy_state = (snap.mode, snap.hold_reason, self._is_auto_cp_active(), len(self.engine.trail), cur_pos)
        if self._joy_map_dirty or snap.mode != "idle" or self._joy_dragging or joy_state != self._last_joy_state:
            self._draw_joystick()
            self._last_joy_state = joy_state
        if self._map_dirty or cur_pos != self._last_drawn_pos:
            self._redraw_map()

        self.root.after(90, self._ui_tick)

    # -------------------- 退出清理 --------------------

    def on_close(self) -> None:
        self._closing = True
        self._connection_generation += 1
        self._cancel_auto_checkpoint()
        self._stop_ocr_watcher()
        self.engine.shutdown()
        if self._window_parked and self.client is not None:
            try:
                self.client.unpark_window()
            except Exception:
                pass
        try:
            self.root.destroy()
        except Exception:
            pass


def build_cli_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="步道乐跑桌面控制台（摇杆 / 路线 / 工具）")
    ap.add_argument("--config", default="config.json", help="配置文件路径（默认 config.json，与 campus_run.py 共享）")
    ap.add_argument("--vm-index", type=int, default=None, help="覆盖目标 MuMu 多开实例编号（便于双开独立窗口）")
    ap.add_argument("--offline", action="store_true", help="离线启动（不自动连接 MuMu/ADB，便于画路线与预览）")
    ap.add_argument("--smoke-test", action="store_true", help="自动化冒烟测试：初始化完整界面后立即安全退出")
    return ap


def main(argv=None) -> int:
    args = build_cli_parser().parse_args(argv)
    _enable_high_dpi()
    root = tk.Tk()
    app = LepaoConsoleApp(
        root, config_path=args.config, offline=(args.offline or args.smoke_test),
        vm_index=args.vm_index,
    )
    if args.smoke_test:
        root.update_idletasks()
        root.update()
        app.on_close()
        print("CONSOLE_SMOKE_OK", flush=True)
        return 0
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
