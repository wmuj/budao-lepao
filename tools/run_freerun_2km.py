# -*- coding: utf-8 -*-
"""步道乐跑 · 自由跑 2 公里（tools 镜像入口，转发至根目录 run_freerun_2km）。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from run_freerun_2km import main  # noqa: E402

if __name__ == "__main__":
    main()
