import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

import screen_state as ss


def raw_box(text, x=0, y=0, w=100, h=25, score=0.99):
    return ([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], text, score)


def dashboard(distance="0.40", elapsed="00:02:44", punched=2):
    return ss.ocr_boxes([
        raw_box(distance, 120, 120, 160, 70),
        raw_box(elapsed, 450, 300, 200, 45),
        raw_box(str(punched), 880, 300, 35, 45),
        raw_box("已打卡", 840, 375, 115, 35),
    ])


class ScreenStateTests(unittest.TestCase):
    def setUp(self):
        self.reader = ss.ScreenReader(adb_path="offline-adb")
        self.img = Image.new("RGB", (1080, 1920), "white")

    def test_relative_crops_all_portrait_resolutions(self):
        for size in ((720, 1280), (1080, 1920), (1080, 2340), (1440, 3200), (540, 960)):
            with self.subTest(size=size):
                img = Image.new("RGB", size)
                crops = []

                def engine(crop):
                    crops.append(crop.size)
                    return [], None

                with patch.object(ss, "_ocr", return_value=engine):
                    self.reader.stats(img)
                    self.reader.point_info(img)
                for region, actual in zip((ss.CROP_STATS, ss.CROP_POINT), crops):
                    x1, y1, x2, y2 = ss.relative_box(size, region)
                    self.assertEqual(actual, (x2 - x1, y2 - y1))
                self.assertAlmostEqual(ss.relative_box(size, ss.CROP_POINT)[1] / size[1], 0.66, delta=0.001)
                self.assertLessEqual(ss.relative_box(size, ss.CROP_POINT)[3], round(size[1] * 0.91))

    def test_cluster_shuffled_fragments_left_to_right(self):
        boxes = ss.ocr_boxes([
            raw_box("(距你126.58米)", 430, 102, 250),
            raw_box("待分配(再跑250米后分配打卡点)", 110, 180, 600),
            raw_box("3栋学生公寓", 100, 100, 200),
            raw_box("(靠近5栋)", 300, 104, 130),
        ])
        rows = ss.cluster_rows(boxes)
        self.assertEqual(len(rows), 2)
        self.assertEqual(ss.parse_point(rows[0].text), ("3栋学生公寓（靠近5栋）", 126.58, None))

    def test_adjacent_rows_do_not_merge(self):
        boxes = ss.ocr_boxes([raw_box("甲", 100, 100), raw_box("乙", 100, 130)])
        self.assertEqual([r.text for r in ss.cluster_rows(boxes)], ["甲", "乙"])

    def test_three_checkpoint_rows_prefer_unpunched_over_pending(self):
        boxes = ss.ocr_boxes([
            raw_box("待分配(再跑90米后分配打卡点)", 140, 1300, 600),
            raw_box("7号楼北侧路口", 140, 1400, 300),
            raw_box("已打卡", 850, 1402),
            raw_box("3栋学生公寓(靠近5栋)", 140, 1500, 420),
            raw_box("(距你126.58米)", 560, 1503, 250),
            raw_box("未打卡", 850, 1500),
        ])
        with patch.object(self.reader, "_ocr_boxes", return_value=boxes):
            self.assertEqual(self.reader.point_info(self.img),
                             ("3栋学生公寓（靠近5栋）", 126.58, None, 1))

    def test_one_to_five_completed_rows_are_counted_once(self):
        for count in range(1, 6):
            with self.subTest(count=count):
                boxes = []
                for i in range(count):
                    boxes.extend(ss.ocr_boxes([raw_box("地点%d已打卡" % i, 140, 1310 + i * 85, 500)]))
                with patch.object(self.reader, "_ocr_boxes", return_value=boxes):
                    self.assertEqual(self.reader.point_info(self.img)[3], count)

    def test_green_checks_when_no_completed_text(self):
        draw = ImageDraw.Draw(self.img)
        for y in (1400, 1490):
            draw.ellipse((80, y, 108, y + 28), fill=(20, 180, 100))
        # 地图中的绿线与底部绿色按钮都不能计数。
        draw.rectangle((70, 900, 80, 1250), fill=(20, 180, 100))
        draw.rectangle((70, 1780, 800, 1850), fill=(20, 180, 100))
        boxes = ss.ocr_boxes([
            raw_box("7号楼北侧路口", 140, 1400, 400),
            raw_box("田径场北", 140, 1490, 400),
            raw_box("待分配(再跑108米后分配打卡点)", 140, 1580, 700),
        ])
        with patch.object(self.reader, "_ocr_boxes", return_value=boxes):
            self.assertEqual(self.reader.point_info(self.img), ("", None, 108.0, 2))

    def test_green_check_and_completed_text_not_double_counted(self):
        ImageDraw.Draw(self.img).ellipse((80, 1400, 108, 1428), fill=(20, 180, 100))
        with patch.object(self.reader, "_ocr_boxes", return_value=ss.ocr_boxes([
                raw_box("图书馆已打卡", 140, 1400, 400)])):
            self.assertEqual(self.reader.point_info(self.img)[3], 1)

    def test_point_grammar_variants(self):
        for word in ("距你", "距您", "距离", "距离你", "距离您"):
            for unit in ("米", "m", "M"):
                for parens in (("（", "）"), ("(", ")"), ("（", ")")):
                    with self.subTest(word=word, unit=unit, parens=parens):
                        self.assertEqual(ss.parse_point(
                            f"3栋学生公寓（靠近5栋）{parens[0]}{word} 126.58 {unit}{parens[1]}"),
                            ("3栋学生公寓（靠近5栋）", 126.58, None))
        self.assertEqual(ss.parse_point("田径场 西北角（距你26.43米)"), ("田径场 西北角", 26.43, None))
        self.assertEqual(ss.parse_point("待分配（再跑 116 m 后分配打卡点）"), ("", None, 116.0))
        self.assertEqual(ss.parse_point("图书馆（距你１２６．５８米）"), ("图书馆", 126.58, None))
        for text in ("", "距你1..2米", "距你-2米", "未打卡", "图书馆"):
            self.assertEqual(ss.parse_point(text), ("", None, None))

    def test_top_count_zero_through_nine(self):
        for count in range(10):
            with self.subTest(count=count):
                self.assertEqual(ss.parse_punched(dashboard(punched=count), self.img.size), count)
                for text in ("已打卡：%d" % count, "%d已打卡" % count):
                    self.assertEqual(ss.parse_punched(ss.ocr_boxes([raw_box(text)]), self.img.size), count)

    def test_top_count_uses_label_and_confidence(self):
        boxes = ss.ocr_boxes([raw_box("3", 100, 300), raw_box("已打卡", 840, 375, 115),
                              raw_box("9", 880, 300, 35, score=0.55)])
        self.assertIsNone(ss.parse_punched(boxes, self.img.size))

    def test_top_single_digit_gets_second_pass_when_panel_detector_misses_it(self):
        boxes = dashboard()
        digit = boxes.pop(2)
        with patch.object(self.reader, "_ocr_boxes", side_effect=[boxes, [digit]]) as ocr:
            self.reader.stats(self.img)
        self.assertEqual(self.reader.stats_punched, 2)
        self.assertEqual(ocr.call_count, 2)
        self.assertLess(ocr.call_args.args[1][2] - ocr.call_args.args[1][0], self.img.width / 3)

    def test_distance_spike_does_not_poison_history(self):
        values, valid = [], []
        with patch.object(self.reader, "_ocr_boxes", side_effect=[
                dashboard("0.40", "00:02:44"), dashboard("0.80", "00:02:50"),
                dashboard("0.42", "00:02:53")]), patch.object(ss.time, "monotonic", side_effect=[0, 6, 9]):
            for _ in range(3):
                values.append(self.reader.stats(self.img)[0])
                valid.append(self.reader.stats_valid)
        self.assertEqual(values, [400, 400, 420])
        self.assertEqual(valid, [True, False, True])
        self.assertEqual(self.reader._last_dist_m, 420)

    def test_elapsed_spike_cannot_relax_distance_limit(self):
        with patch.object(self.reader, "_ocr_boxes", side_effect=[
                dashboard("0.40", "00:02:44"), dashboard("0.80", "00:22:50"),
                dashboard("0.42", "00:02:54")]), patch.object(ss.time, "monotonic", side_effect=[0, 5, 10]):
            self.reader.stats(self.img)
            self.assertEqual(self.reader.stats(self.img), (400, 164))
            self.assertFalse(self.reader.stats_valid)
            self.assertEqual(self.reader.stats(self.img), (420, 174))
            self.assertTrue(self.reader.stats_valid)

    def test_physical_limit_grows_with_real_elapsed_time(self):
        with patch.object(self.reader, "_ocr_boxes", side_effect=[
                dashboard("0.40", "00:02:44"), dashboard("0.80", "00:04:04")]), \
                patch.object(ss.time, "monotonic", side_effect=[0, 80]):
            self.reader.stats(self.img)
            self.assertEqual(self.reader.stats(self.img), (800, 244))
            self.assertTrue(self.reader.stats_valid)

    def test_missing_metrics_are_not_fresh_readings(self):
        with patch.object(self.reader, "shot", return_value=self.img), \
                patch.object(self.reader, "_ocr_boxes", side_effect=[dashboard(), [], []]):
            self.assertIsNotNone(ss.read_screen_state(self.reader))
            self.assertIsNone(ss.read_screen_state(self.reader))
            self.assertEqual(self.reader._last_dist_m, 400)

    def test_punched_dashboard_authority_and_bottom_fallback(self):
        bottom = ss.ocr_boxes([raw_box("已打卡", 850, 1400)])
        for top, expected in ((2, 2), (0, 0), (None, 1)):
            with self.subTest(top=top):
                stats = dashboard(punched=top) if top is not None else dashboard()[:2]
                with patch.object(self.reader, "shot", return_value=self.img), \
                        patch.object(self.reader, "_ocr_boxes", side_effect=[stats, bottom]):
                    self.assertEqual(ss.read_screen_state(self.reader).punched, expected)

    def test_button_center_restores_crop_origin(self):
        result = [raw_box("继续跑步说明", 0, 0, 100),
                  raw_box("继续", 10, 30, 40, 20)]
        with patch.object(ss, "_ocr", return_value=lambda img: (result, None)):
            self.assertEqual(self.reader.find_text_center(
                self.img, "继续", (100, 1700, 500, 1890)), (130, 1740))

    def test_normalized_digit_crop_restores_coordinates(self):
        with patch.object(ss, "_ocr", return_value=lambda img: ([raw_box("2", 20, 40, 40, 40)], None)):
            boxes = self.reader._ocr_boxes(self.img, (800, 300, 1000, 460), normalize_size=(100, 80))
        self.assertEqual(boxes[0].box, (840, 380, 920, 460))

    def test_ocr_checkmark_counts_completed_row(self):
        with patch.object(self.reader, "_ocr_boxes", return_value=ss.ocr_boxes([
                raw_box("✔图书馆", 140, 1400, 400), raw_box("体育馆（距您30m）", 140, 1500, 500)])):
            self.assertEqual(self.reader.point_info(self.img), ("体育馆", 30.0, None, 1))

    def test_unreliable_ocr_is_ignored(self):
        boxes = ss.ocr_boxes([raw_box("0.80", score=0.1), raw_box("nan", score=float("nan")),
                              raw_box("已打卡", x=float("inf")), raw_box("0.40")])
        self.assertEqual([b.text for b in boxes], ["0.40"])

    def test_real_ocr_public_screenshot_at_three_resolutions(self):
        # 使用仓库已有公开配图，不保存截图、不连接 ADB，也不下载模型。
        path = Path(__file__).resolve().parents[1] / "assets" / "running_progress.png"
        with Image.open(path) as source:
            original = source.convert("RGB")
        for size in ((720, 1280), (1080, 1920), (1080, 2340)):
            with self.subTest(size=size):
                reader = ss.ScreenReader(adb_path="offline-adb")
                img = original.resize(size)
                self.assertEqual(reader.stats(img), (720.0, 259))
                self.assertTrue(reader.stats_valid)
                self.assertEqual(reader.stats_punched, 0)
                name, distance, pending, punched = reader.point_info(img)
                self.assertIn("宿舍楼", name)
                self.assertEqual((distance, pending, punched), (136.2, None, 0))


if __name__ == "__main__":
    unittest.main()
