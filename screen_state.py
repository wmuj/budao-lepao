# -*- coding: utf-8 -*-
"""跑步页截图 OCR：按屏幕比例裁剪、合并同行文字并校验仪表盘读数。"""
from __future__ import annotations

from dataclasses import dataclass
import io
import math
import re
import subprocess
import threading
import time
import unicodedata

from PIL import Image

from lepao.mumu import discover_mumu
from campus_state import RunState

# 比例区域包含右侧「已打卡」及最多五行目标，底部避开「长按暂停」。
CROP_STATS = (0.04, 0.055, 0.96, 0.30)
CROP_POINT = (0.04, 0.66, 0.98, 0.91)
CROP_DIALOG = (0.06, 0.30, 0.94, 0.72)
CROP_CONTROLS = (0.04, 0.88, 0.96, 0.99)
_OCR = None
_OCR_LOCK = threading.Lock()
_NUMBER = r"\d+(?:\.\d+)?"
_PENDING = re.compile(r"再跑\s*(" + _NUMBER + r")\s*(?:米|m)", re.I)
_FACE_BADGE = re.compile(r"还需人脸验证\d*次?")
_FACE_KEYWORDS = (
    "需要进行人脸验证",
    "验证成功后可继续",
    "去验证",
    "人脸验证",
    "人脸识别",
    "活体检测",
    "刷脸",
    "请将面部",
    "请正对屏幕",
    "请眨眼",
    "请张嘴",
    "请摇头",
)


def relative_box(size, ratios):
    """把比例区域转换为当前截屏上的像素区域。"""
    w, h = size
    left, top, right, bottom = ratios
    return (max(0, round(w * left)), max(0, round(h * top)),
            min(w, round(w * right)), min(h, round(h * bottom)))


def scale_point(size, x, y):
    """旧版 1080×1920 点击位置的统一兼容入口。"""
    w, h = size
    return (min(w - 1, max(0, round(x * w / 1080))),
            min(h - 1, max(0, round(y * h / 1920))))


def scale_box(size, box):
    return relative_box(size, (box[0] / 1080, box[1] / 1920,
                               box[2] / 1080, box[3] / 1920))


def parse_wm_size(text):
    """wm size 同时返回 Physical/Override 时，以实际生效的 Override 为准。"""
    matches = re.findall(r"(?:Physical|Override) size:\s*(\d+)\s*x\s*(\d+)", text, re.I)
    if not matches:
        matches = re.findall(r"^\s*(\d+)\s*x\s*(\d+)\s*$", text, re.M)
    if matches:
        w, h = map(int, matches[-1])
        if w > 0 and h > 0:
            return w, h
    raise ValueError("无法解析 wm size 的屏幕分辨率")


def _text(text):
    return unicodedata.normalize("NFKC", str(text)).strip()


def is_face_verify_text(text: str) -> bool:
    """识别人脸验证弹窗/活体页文案，显式排除跑步页常驻的「还需人脸验证X次」徽标。"""
    cleaned = re.sub(r"\s+", "", _text(text or ""))
    if not cleaned:
        return False
    cleaned = _FACE_BADGE.sub("", cleaned)
    return any(keyword in cleaned for keyword in _FACE_KEYWORDS)


def is_pause_controls_text(text: str) -> bool:
    """识别底部操作栏是否处于手动暂停态（左绿「继续」+ 右红「结束」）。"""
    cleaned = re.sub(r"\s+", "", _text(text or ""))
    if not cleaned or "长按暂停" in cleaned or "开始乐跑" in cleaned:
        return False
    return ("继续" in cleaned and "结束" in cleaned) or cleaned == "继续" or "结束" in cleaned


def _mean_luma(img: Image.Image, ratios) -> float:
    region = img.crop(relative_box(img.size, ratios)).convert("L")
    sample = region.resize((max(1, min(64, region.width)), max(1, min(32, region.height))))
    pixels = list(sample.getdata())
    return sum(pixels) / len(pixels) if pixels else 255.0


def _bright_ratio(img: Image.Image, ratios, threshold: int = 180) -> float:
    region = img.crop(relative_box(img.size, ratios)).convert("L")
    sample = region.resize((max(1, min(64, region.width)), max(1, min(48, region.height))))
    pixels = list(sample.getdata())
    return (sum(1 for v in pixels if v >= threshold) / len(pixels)) if pixels else 0.0


def _has_dimmed_dialog(img: Image.Image) -> bool:
    """快速初筛半透明黑蒙层 + 亮色居中弹窗（正常跑步页顶部卡片亮度约 240，弹窗遮罩下约 95）。"""
    top_luma = _mean_luma(img, (0.10, 0.06, 0.90, 0.12))
    if top_luma >= 175.0:
        return False
    return _bright_ratio(img, (0.16, 0.36, 0.84, 0.66), threshold=175) >= 0.15


def _has_pause_red_button(img: Image.Image) -> bool:
    """快速初筛暂停态右下角红色「结束」按钮，正常跑步帧无需额外 OCR。"""
    region = img.crop(relative_box(img.size, (0.52, 0.88, 0.96, 0.98))).convert("RGB")
    sample = region.resize((max(1, min(48, region.width)), max(1, min(24, region.height))))
    pixels = list(sample.getdata())
    if not pixels:
        return False
    red = sum(1 for r, g, b in pixels if r >= 170 and r - g >= 50 and r - b >= 40)
    return (red / len(pixels)) >= 0.08


def _has_visual_content(img: Image.Image) -> bool:
    """排除单色空白占位图（用于保持纯白单元测试图零额外 OCR 调用）。"""
    gray = img.convert("L")
    lo, hi = gray.getextrema()
    return (hi - lo) >= 16


@dataclass(frozen=True)
class OCRBox:
    text: str
    box: tuple[float, float, float, float]
    score: float = 1.0

    @property
    def center(self):
        x1, y1, x2, y2 = self.box
        return (x1 + x2) / 2, (y1 + y2) / 2

    @property
    def height(self):
        return self.box[3] - self.box[1]


def ocr_boxes(results, origin=(0, 0)):
    """保留 RapidOCR (bbox, text, score) 的几何信息，坐标还原到完整截图。"""
    boxes = []
    for bbox, text, score in results or []:
        try:
            score = float(score)
            xs, ys = [float(p[0]) for p in bbox], [float(p[1]) for p in bbox]
            if (not xs or not all(math.isfinite(v) for v in xs + ys + [score])
                    or score < 0.5 or not str(text).strip()):
                continue
            rect = (min(xs) + origin[0], min(ys) + origin[1],
                    max(xs) + origin[0], max(ys) + origin[1])
            if rect[2] > rect[0] and rect[3] > rect[1]:
                boxes.append(OCRBox(_text(text), rect, score))
        except (TypeError, ValueError, IndexError):
            continue
    return boxes


def cluster_rows(boxes):
    """以 y 中心和文字高度聚类；行内按 x 排序，避免 OCR 返回顺序影响目标解析。"""
    rows = []
    for box in sorted(boxes, key=lambda b: (b.center[1], b.center[0])):
        candidates = []
        for row in rows:
            cy = sum(b.center[1] for b in row) / len(row)
            height = min(b.height for b in row)
            delta = abs(box.center[1] - cy)
            if delta <= 0.55 * min(height, box.height):
                candidates.append((delta, row))
        if candidates:
            min(candidates, key=lambda c: c[0])[1].append(box)
        else:
            rows.append([box])
    merged = []
    for row in rows:
        row.sort(key=lambda b: b.box[0])
        merged.append(OCRBox("".join(b.text for b in row),
                             (min(b.box[0] for b in row), min(b.box[1] for b in row),
                              max(b.box[2] for b in row), max(b.box[3] for b in row)),
                             min(b.score for b in row)))
    return sorted(merged, key=lambda b: b.center[1])


def parse_punched(boxes, size):
    """只接受「已打卡」标签内的整数或与该标签同列的 0～9，避免把点名数字当数量。"""
    for box in boxes:
        s = re.sub(r"\s+", "", box.text)
        m = re.fullmatch(r"(?:已打卡[:：]?([0-9])(?:个)?|([0-9])(?:个)?已打卡)", s)
        if m and box.score >= 0.65:
            return int(m[1] or m[2])
    for label in boxes:
        if re.sub(r"\s+", "", label.text) not in ("已打卡", "已打卡(个)"):
            continue
        candidates = []
        for box in boxes:
            if not re.fullmatch(r"[0-9]", box.text) or box.score < 0.65:
                continue
            dx = abs(box.center[0] - label.center[0])
            dy = label.center[1] - box.center[1]
            if (dx <= max((label.box[2] - label.box[0]) * 0.65, size[0] * 0.035)
                    and 0 < dy <= size[1] * 0.12):
                candidates.append((dy + dx, int(box.text)))
        if candidates:
            return min(candidates)[1]
    return None


def _ocr():
    global _OCR
    if _OCR is None:
        from rapidocr_onnxruntime import RapidOCR
        # 截屏已经足够清晰；默认按短边放大到 736 会把宽裁剪区扩成大图，
        # 再叠加三个 ONNX 会话的默认线程池，实机单帧可耗时数秒。
        _OCR = RapidOCR(
            intra_op_num_threads=2,
            inter_op_num_threads=1,
            det_limit_type="max",
            det_limit_side_len=736,
        )
    return _OCR


class ScreenReader:
    def __init__(self, adb_path: str | None = None, serial: str | None = None):
        disc = discover_mumu() if not adb_path else {}
        self.adb = adb_path or disc.get("adb")
        self.serial = serial or "127.0.0.1:16384"
        self.reset_session()
        self.screen_size = None
        self.last_img = None
        self.face_verify = False
        self.face_verify_text = ""
        self.run_paused = False
        if not self.adb:
            raise RuntimeError("未找到 adb")

    def reset_session(self):
        """仅在确认回到首页后清除上一趟的单调读数；暂停/人脸页保留历史。"""
        self._last_dist_m = 0.0
        self._last_elapsed_s = 0
        self._last_valid_at = None
        self.stats_valid = False
        self.stats_punched = None
        self._last_punched = None
        self._pending_punched = None
        self._pending_punched_streak = 0
        self._reset_candidate = None
        self._reset_streak = 0

    def shot(self) -> Image.Image:
        out = subprocess.run([self.adb, "-s", self.serial, "exec-out", "screencap", "-p"],
                             capture_output=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not out.stdout:
            # 自动尝试重连 ADB
            subprocess.run([self.adb, "connect", self.serial],
                           capture_output=True, timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            out = subprocess.run([self.adb, "-s", self.serial, "exec-out", "screencap", "-p"],
                                 capture_output=True, timeout=20,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if not out.stdout:
            raise RuntimeError("截图失败")
        img = Image.open(io.BytesIO(out.stdout)).convert("RGB")
        self.screen_size = img.size
        return img

    def _ocr_boxes(self, img: Image.Image, box=None, *, normalize_size=None, pad_aspect: bool = False):
        box = box or (0, 0, *img.size)
        crop = img.crop(box)
        orig_w, orig_h = crop.size
        ox = oy = 0.0
        if normalize_size:
            nw, nh = normalize_size
            if pad_aspect and orig_w > 0 and orig_h > 0:
                margin = max(6, min(nw, nh) // 10)
                avail_w = max(1, nw - 2 * margin)
                avail_h = max(1, nh - 2 * margin)
                scale = min(avail_w / orig_w, avail_h / orig_h)
                rw = max(1, round(orig_w * scale))
                rh = max(1, round(orig_h * scale))
                resized = crop.resize((rw, rh), Image.BICUBIC)
                canvas = Image.new("RGB", (nw, nh), (255, 255, 255))
                ox = (nw - rw) / 2.0
                oy = (nh - rh) / 2.0
                canvas.paste(resized, (round(ox), round(oy)))
                crop = canvas
                sx = orig_w / rw
                sy = orig_h / rh
            else:
                crop = crop.resize(normalize_size)
                sx = orig_w / crop.width
                sy = orig_h / crop.height
        else:
            sx = (box[2] - box[0]) / max(1, crop.width)
            sy = (box[3] - box[1]) / max(1, crop.height)
        with _OCR_LOCK:
            res, _ = _ocr()(crop)
        out = []
        for b in ocr_boxes(res):
            x1 = box[0] + max(0.0, b.box[0] - ox) * sx
            y1 = box[1] + max(0.0, b.box[1] - oy) * sy
            x2 = box[0] + max(0.0, b.box[2] - ox) * sx
            y2 = box[1] + max(0.0, b.box[3] - oy) * sy
            if x2 > x1 and y2 > y1:
                out.append(OCRBox(b.text, (x1, y1, x2, y2), b.score))
        return out

    def _ocr_crop(self, img: Image.Image, box) -> list[str]:
        """保留旧调用方式：传入像素区域，返回文本列表。"""
        return [b.text for b in self._ocr_boxes(img, box)]

    def find_text_center(self, img, texts, box=None):
        """按钮优先精确匹配，拆框时再用同行合并结果；返回完整截图坐标。"""
        labels = (texts,) if isinstance(texts, str) else tuple(texts)
        boxes = self._ocr_boxes(img, box)
        candidates = boxes + cluster_rows(boxes)
        for exact in (True, False):
            for label in labels:
                label = re.sub(r"\s+", "", _text(label))
                hits = [b for b in candidates if
                        (re.sub(r"\s+", "", b.text) == label if exact else
                         label in re.sub(r"\s+", "", b.text))]
                if hits:
                    best = min(hits, key=lambda b: (len(b.text), -b.score))
                    return tuple(round(v) for v in best.center)
        return None

    def stats(self, img=None):
        """仍返回 (米数, 秒数)；本帧有效性和顶部打卡数单独保存在属性中。"""
        img = img if img is not None else self.shot()
        now = time.monotonic()
        boxes = self._ocr_boxes(img, relative_box(img.size, CROP_STATS))
        self.stats_punched = parse_punched(boxes, img.size)
        if self.stats_punched is None:
            # 全面板检测有时漏掉窄的单个数字（尤其 0/1）；按标签位置再读一次数字小窗。
            for label in boxes:
                if re.sub(r"\s+", "", label.text) not in ("已打卡", "已打卡(个)"):
                    continue
                half_width = max((label.box[2] - label.box[0]) * 0.75, img.width * 0.07)
                top = max(0, round(label.box[1] - max(label.height * 3.15, img.height * 0.065)))
                box = (max(0, round(label.center[0] - half_width)), top,
                       min(img.width, round(label.center[0] + half_width)), round(label.box[1]))
                digits = self._ocr_boxes(img, box, normalize_size=(160, 128), pad_aspect=True)
                self.stats_punched = parse_punched(boxes + digits, img.size)
                break
        distance_m = elapsed_s = None
        for box in boxes:
            s = re.sub(r"\s+", "", box.text)
            m = re.fullmatch(r"(\d+\.\d{2})(?:公里|km)?", s, re.I)
            if distance_m is None and m:
                distance_m = float(m[1]) * 1000.0
            m = re.fullmatch(r"(\d{1,2}):([0-5]\d):([0-5]\d)", s)
            if elapsed_s is None and m:
                elapsed_s = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        self.stats_valid = distance_m is not None and elapsed_s is not None
        if self.stats_valid and self._last_valid_at is not None:
            # 必须用单调时钟，OCR 用时本身也可能有尖峰，不能用它放宽里程阈值。
            dt = max(0.0, now - self._last_valid_at)
            self.stats_valid = (
                -10.01 <= distance_m - self._last_dist_m <= max(60.0, 5.5 * dt + 30.0)
                and -1 <= elapsed_s - self._last_elapsed_s <= max(10.0, dt + 5.0)
            )
            if not self.stats_valid and distance_m < self._last_dist_m - 50.0 and elapsed_s < self._last_elapsed_s - 15:
                # 若上一趟结束并迅速开了新一趟（未能捕获中间的首页画面），
                # 连续 3 帧计时单调递增的新局读数会自动确认切换新会话，避免永久锁死停摇。
                if self._reset_candidate is not None:
                    prev_d, prev_e = self._reset_candidate
                    if -10.01 <= distance_m - prev_d <= 60.0 and 0 < elapsed_s - prev_e <= 15:
                        self._reset_streak += 1
                    else:
                        self._reset_streak = 1
                else:
                    self._reset_streak = 1
                self._reset_candidate = (distance_m, elapsed_s)
                if self._reset_streak >= 3:
                    self._last_dist_m = distance_m
                    self._last_elapsed_s = elapsed_s
                    self._last_valid_at = now
                    self._last_punched = None
                    self._pending_punched = None
                    self._pending_punched_streak = 0
                    self._reset_candidate = None
                    self._reset_streak = 0
                    self.stats_valid = True
            else:
                self._reset_candidate = None
                self._reset_streak = 0
        if self.stats_valid:
            self._last_dist_m = max(self._last_dist_m, distance_m)
            self._last_elapsed_s = max(self._last_elapsed_s, elapsed_s)
            self._last_valid_at = now
            self._reset_candidate = None
            self._reset_streak = 0
        return self._last_dist_m, self._last_elapsed_s

    @staticmethod
    def _green_check(img, row):
        """只在文字行左侧窄区域寻找紧凑绿勾，排除文字本身、地图和底部按钮。"""
        w, h = img.size
        left = round(w * 0.04)
        right = min(round(row.box[0]), round(w * 0.16))
        cy = row.center[1]
        half = max(row.height * 0.85, w * 0.018)
        top, bottom = max(round(h * 0.66), round(cy - half)), min(round(h * 0.91), round(cy + half))
        if right <= left or bottom <= top:
            return False
        region = img.crop((left, top, right, bottom)).convert("RGB")
        # 统一采样尺寸后做连通域检查，开销与截图分辨率无关。
        factor = min(1.0, 540 / w)
        region = region.resize((max(1, round(region.width * factor)),
                                max(1, round(region.height * factor))))
        rw, rh = region.size
        green = {(x, y) for y in range(rh) for x in range(rw)
                 if (lambda r, g, b: g > 75 and g - r > 30 and g - b > 12)(*region.getpixel((x, y)))}
        while green:
            seed = green.pop()
            stack, component = [seed], [seed]
            while stack:
                x, y = stack.pop()
                for neighbor in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if neighbor in green:
                        green.remove(neighbor)
                        stack.append(neighbor)
                        component.append(neighbor)
            xs, ys = zip(*component)
            cw, ch = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
            icon_scale = w * factor
            if (len(component) >= 8 and 0.008 * icon_scale <= min(cw, ch)
                    and max(cw, ch) <= 0.055 * icon_scale and 0.5 <= cw / ch <= 2.0):
                return True
        return False

    def point_info(self, img=None):
        img = img if img is not None else self.shot()
        rows = cluster_rows(self._ocr_boxes(img, relative_box(img.size, CROP_POINT)))
        punched, target, pending_target = 0, None, None
        for row in rows:
            text = row.text
            name, cp_dist, pending = parse_point(text)
            complete = ("已打卡" in text or bool(re.match(r"^[✓✔√☑]", text))) and "未打卡" not in text
            if (not complete and cp_dist is None and pending is None
                    and not any(word in text for word in ("定向打卡", "打卡点", "未打卡", "数据来源"))):
                complete = self._green_check(img, row)
            if complete:
                punched += 1
            elif cp_dist is not None and name and target is None:
                target = (name, cp_dist, None)
            elif pending is not None and pending_target is None:
                pending_target = ("", None, pending)
        return (*(target or pending_target or ("", None, None)), min(punched, 5))

    def point(self, img=None):
        name, cp_dist, pending, _ = self.point_info(img)
        return name, cp_dist, pending

    def _stabilize_punched(self, top_punched: int | None, bottom_punched: int) -> int:
        """过滤单帧把顶部斜体数字误识成高位跳变（如 2 误识为 7）的异常读数。"""
        raw = top_punched if top_punched is not None else bottom_punched
        if self._last_punched is None:
            if top_punched is not None and top_punched > 5 and 0 < bottom_punched <= 5:
                raw = bottom_punched
            self._last_punched = raw
            self._pending_punched = None
            self._pending_punched_streak = 0
            return raw

        # 单帧骤增 >= 2（例如 2 -> 7）极可能是斜体单数字误识，需连续两帧一致确认
        if raw - self._last_punched >= 2:
            if self._pending_punched == raw:
                self._pending_punched_streak += 1
            else:
                self._pending_punched = raw
                self._pending_punched_streak = 1
            if self._pending_punched_streak < 2:
                return self._last_punched
        self._last_punched = raw
        self._pending_punched = None
        self._pending_punched_streak = 0
        return raw

    def detect_face_verify(self, img=None) -> str | None:
        """检查中部弹窗区是否出现人脸验证提示或活体文案。"""
        img = img if img is not None else self.shot()
        text = " ".join(self._ocr_crop(img, relative_box(img.size, CROP_DIALOG)))
        return text if is_face_verify_text(text) else None

    def detect_paused(self, img=None) -> bool:
        """检查底部操作区是否处于手动暂停态（继续 / 结束）。"""
        img = img if img is not None else self.shot()
        text = " ".join(self._ocr_crop(img, relative_box(img.size, CROP_CONTROLS)))
        return is_pause_controls_text(text)


def parse_point(text: str):
    """保留点名中的括号，仅去掉最后的距离部分；兼容全半角与拆框空格。"""
    text = _text(text or "")
    m = re.search(r"(?:距离[你您]?|距[你您])\s*(" + _NUMBER + r")\s*(?:米|m)(?![a-z])", text, re.I)
    if m:
        name = re.sub(r"[(]\s*$", "", text[:m.start()].rstrip()).strip()
        name = re.sub(r"^[✓✔√☑]\s*", "", name)
        name = name.replace("(", "（").replace(")", "）")
        return name, float(m[1]), None
    m = _PENDING.search(text)
    if m:
        return "", None, float(m[1])
    return "", None, None


def read_once(reader: ScreenReader):
    img = reader.shot()
    dist, elapsed = reader.stats(img)
    name, cp_dist, pending = reader.point(img)
    return dist, elapsed, name, cp_dist, pending


def read_screen_state(reader: ScreenReader):
    """缓存仅供显示；缺读/异常帧不作为有效状态进入导航和收尾判断。"""
    reader.face_verify = False
    reader.face_verify_text = ""
    reader.run_paused = False
    reader.last_img = None
    img = reader.shot()
    reader.last_img = img
    checked_dialog = False

    # 1. 带暗蒙层的居中弹窗（如「本次跑步需要进行人脸验证」）优先识别并暂停导航
    if _has_dimmed_dialog(img):
        checked_dialog = True
        face_txt = reader.detect_face_verify(img)
        if face_txt:
            reader.face_verify = True
            reader.face_verify_text = face_txt
            return None

    dist, elapsed = reader.stats(img)
    if not reader.stats_valid or (dist == 0.0 and elapsed == 0):
        # 2. 顶部仪表盘不可见（如点击「去验证」进入人脸活体/相机页）时兜底扫中部文案
        if not checked_dialog and _has_visual_content(img):
            face_txt = reader.detect_face_verify(img)
            if face_txt:
                reader.face_verify = True
                reader.face_verify_text = face_txt
        return None
    name, cp_dist, pending, bottom_punched = reader.point_info(img)
    punched = reader._stabilize_punched(reader.stats_punched, bottom_punched)
    control = ""
    if _has_pause_red_button(img) and reader.detect_paused(img):
        reader.run_paused = True
        control = "继续/结束"
    return RunState(dist, elapsed, punched, "", name, cp_dist, pending, control)


if __name__ == "__main__":
    import sys
    r = ScreenReader()
    for path in sys.argv[1:] or []:
        img = Image.open(path).convert("RGB")
        t = time.time()
        dist, elapsed = r.stats(img)
        name, cp_dist, pending = r.point(img)
        print("%s  %.1fs  里程=%s 用时=%s 点=%r 距=%s 待分配=%s"
              % (path, time.time() - t, dist, elapsed, name, cp_dist, pending))
