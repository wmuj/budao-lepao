<div align="center">

# 🏃‍♂️ 步道乐跑校园定向跑全自动闭环智能体
### `budao-lepao` · Autonomous Closed-Loop Campus Running Agent

[![Python](https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-3776AB?style=for-the-badge&logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green?style=for-the-badge)](LICENSE)
[![OCR](https://img.shields.io/badge/Vision%20Engine-RapidOCR%20(ONNX)-FF6F00?style=for-the-badge&logo=onnx&logoColor=white)](https://github.com/RapidAI/RapidOCR)
[![Emulator](https://img.shields.io/badge/Emulator-MuMu%20Player%2012-00B4D8?style=for-the-badge)](https://mumu.163.com/)
[![Community](https://img.shields.io/badge/Community-LINUX%20DO-24292e?style=for-the-badge&logo=linux&logoColor=white)](https://linux.do)
[![GitHub stars](https://img.shields.io/github/stars/wmuj/budao-lepao?style=for-the-badge&color=gold)](https://github.com/wmuj/budao-lepao/stargazers)

<br/>

**⚡️ 告别黑产抓包逆向 · 基于计算机视觉闭环与空间数值梯度的物理级全自主校园跑步机器人 ⚡️**

[💡 项目初衷](#-项目初衷) •
[🖥️ 桌面控制台预览](#-桌面控制台实景预览v22-pro) •
[📱 实机运行效果](#-移动端实机运行效果) •
[✨ v2.2 特性](#-v22-核心特性) •
[🧠 核心算法原理](#-核心算法与技术创新) •
[🏗️ 系统架构](#-系统工程架构) •
[🚀 快速上手](#-快速上手) •
[❓ 常见问题](#-常见问题-faq) •
[⚖️ 免责声明](#-免责声明-disclaimer) •
[⭐ Star 趋势](#-star-history)

</div>

---

## 💡 项目初衷

> **"早晨 6:30 的闹钟响了，但我只想在晚上酣畅淋漓地夜跑。"**

许多高校对大学生实施了强制性的**清晨晨跑打卡制度**（通常限定在清晨 06:30 ~ 07:30 时段），一旦缺卡将直接影响学期体育成绩甚至奖学金评定。然而，当代大学生的作息规律、课业安排各不相同，大量同学**更倾向于在下午或晚间课余时间自主锻炼**，却常常受困于严苛死板的清晨打卡规则。

本项目专门**为了解决“早起实在起不来、但课余愿意自主跑步”的同学们的晨跑痛点**而研发。  
我们**不采用任何修改内存、Hook、逆向封包或破解加密算法的高危黑产手段**，而是基于 Android 虚拟化底座、计算机视觉 OCR 状态识别与自适应空间数值梯度算法，在宿主机侧构建了一套完全仿真人类真实操作与运动规律的合规闭环系统。

---

## 🖥️ 桌面控制台实景预览（v2.2 Pro）

> 双击根目录 **`start_console.bat`** 即可启动（零新增依赖），支持**卫星实景实时轨迹、右下角悬浮 360° 摇杆、平缓变速与自定义配速档位、人脸/暂停 0 延迟自动停摇**以及可视化画线体检：

<div align="center">
  <table style="margin: 0 auto; border-collapse: collapse; text-align: center;">
    <thead>
      <tr style="background-color: #f6f8fa;">
        <th align="center" width="50%"><b>🛰️ 摇杆页：高德卫星图实时轨迹 + 悬浮摇杆 + 平缓变速</b></th>
        <th align="center" width="50%"><b>🗺️ 路线页：卫星图可视化打点 + 6点操场/马路曲线体检</b></th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td align="center"><img src="assets/console_joystick.png" width="460" alt="桌面控制台摇杆与卫星图实时轨迹"/></td>
        <td align="center"><img src="assets/console_route.png" width="460" alt="桌面控制台卫星图路线规划与体检"/></td>
      </tr>
      <tr>
        <td align="center"><sub>高德卫星+路网实时底图 · 荧光绿已跑轨迹高亮 · 抗抖动 OCR 仪表盘<br/>运行中缓慢加减速过渡 · 四档配速右键/点击自定义 · 人脸/暂停秒停摇</sub></td>
        <td align="center"><sub>左键画点/拖节点微调 · 支持 6 点操场主轴归一化与马路闭合/折返<br/>一键导出 <code>track.json</code> 与命令行 <code>campus_run.py</code> 完全互通</sub></td>
      </tr>
    </tbody>
  </table>
</div>

<sub>注：上方预览使用公开示范地标渲染，不含任何个人位置与账号数据。</sub>

---

## 📱 移动端实机运行效果

<div align="center">
  <table style="margin: 0 auto; border-collapse: collapse; text-align: center;">
    <thead>
      <tr style="background-color: #f6f8fa;">
        <th align="center" width="33%"><b>📍 跑步中实时监控与智能打卡</b></th>
        <th align="center" width="33%"><b>⏱️ 闭环配速控制与指标结算</b></th>
        <th align="center" width="33%"><b>🗺️ 最终达标轨迹与状态</b></th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td align="center"><img src="assets/running_progress.png" width="280" alt="跑步中状态"/></td>
        <td align="center"><img src="assets/run_result_metrics.png" width="280" alt="配速结算指标"/></td>
        <td align="center"><img src="assets/run_track_map.png" width="280" alt="完成轨迹"/></td>
      </tr>
      <tr>
        <td align="center"><sub>实时 RapidOCR 异步获取打卡点距离<br/>自适应正交负梯度自动逼近</sub></td>
        <td align="center"><sub>严格锁死 <code>5'59" ~ 6'00"/km</code> 黄金配速<br/>步频动态注入，完全消除异常波动</sub></td>
        <td align="center"><sub>打卡点数达标 (2/2) + 里程达标 (2.05km)<br/>自动长按滑动结算，成绩即时入库</sub></td>
      </tr>
    </tbody>
  </table>
</div>

---

## ✨ v2.2 核心特性

- **多分辨率 OCR**：按实际截图比例裁剪，兼容 `720×1280`、`1080×1920`、`1080×2340` 等竖屏；同行文字框自动拼接。
- **1～5 个打卡点与防误结束**：优先读取顶部打卡数，过滤里程/用时尖峰；连续两次有效读数达标后才自动收尾。
- **操场与马路双模式**：6 点操场按几何主轴归一化，避免点序导致歪斜；支持小区马路折线、闭合/折返、固定起点与米级微调。
- **启动自检**：运行前检查分辨率、竖屏、Android/App 版本、ROOT、定位设置，并实测「摇一摇 → 加速度计脉冲」，提前拦截传感器持续静止的静默失效。
- **人脸验证与手动暂停自动停摇**：检测到「本次跑步需要进行人脸验证」弹窗、人脸活体子页或手动暂停（底部出现「继续 / 结束」）时，自动暂停 MuMu 摇一摇并原地暂停位移（可通过 `--face-action slow` 切为低速微移），验证完成或点击「继续」后自动恢复。
- **三标签桌面控制台 (`console.py`)**：内置「摇杆 / 路线 / 工具」一体化 GUI（零新增依赖），支持**高德卫星图+路网实时背景与已跑轨迹高亮标记**、右下角悬浮 360° 摇杆、WASD/方向键 8 向组合、空格急停、**运行中缓慢平滑变速与可自定义四档配速**、抗抖动实时 OCR 仪表盘与打卡点逼近趋势、一键自动寻点（触碰摇杆秒级接管）、卫星/街道/OSM/离线网格可视化画路线、**沿路线 `±2.0 m` 平滑横向随机晃动**、**顶栏 MuMu 多实例切换与 `+双开` 独立窗口**、高 DPI 兼容窗口防抖隐藏/自动拉回、环境自检与离线仿真预演。
- **配置向导**：`--init-config` 生成本校 `config.json`，命令行参数可覆盖配置，支持双击 `.bat` 启动。
- **自动化回归**：129 项单元测试覆盖视觉、路线、MuMu、控制台与控制逻辑，另有 11 个离线仿真场景；2026-12-05 已完成本机短程联调，详见[复测记录](docs/复测记录_2026-12-05.md)。

---

## 🥊 方案对比：为什么这是终极解决方案？

| 维度 | 传统抓包 / 逆向协议挂 (已淘汰) | 传统 UI 脚本 / 模拟器死循环 (极不稳定) | 🌟 本项目 (`budao-lepao`) |
| :--- | :--- | :--- | :--- |
| **底层机理** | 逆向 API、伪造加密签名 (SM4/AES/HMAC) | 裸 `adb shell input` + `uiautomator dump` | **视觉 OCR 离线闭环 + 空间数值梯度寻优** |
| **风控安全性** | ❌ **极度危险**。服务端接口随时迭代风控 | ⚠️ **高危**。无动态步频，轨迹生硬易被判作弊 | 🛡️ **极高**。物理传感器摇一摇脉冲 + 真机级自然航向 |
| **打卡点适应性**| ⚠️ 依赖打卡点数据库；未录入则彻底失效 | ❌ **无法应对随机点**，只能跑固定路线 | 🎯 **全自适应**。无需提前预录坐标，梯度实时逼近 |
| **系统稳定性** | ❌ 证书绑定与网络环境变化即瘫痪 | ❌ 跑步页计时器刷新引发 dump `rc=137` 崩溃 | ⚡️ **独立异步高可用**。独立异步线程 OCR，零崩溃 |
| **配速达标率** | ⚠️ 固定算法，打卡停留易导致均速超标 | ❌ 无动态调速能力，极易超出合格区间 | 🎯 **100% 达标**。闭环控速锁死 6'00"，超时自动补齐 |

---

## 🧠 核心算法与技术创新

### 1. 2D 正交数值梯度动态寻路算法 (Orthogonal Gradient Descent)
步道乐跑的核心机制是**“每跑满一定距离后由服务端动态分配下一个随机打卡点”**，App 界面仅显示目标点名称及模糊的“距你 $d$ 米”，不暴露经纬度。

本项目通过在二维地理平面进行微步正交探测（Orthogonal Probing）：
$$\frac{\partial d}{\partial x} \approx \frac{d(x + \Delta x, y) - d(x, y)}{\Delta x}, \quad \frac{\partial d}{\partial y} \approx \frac{d(x, y + \Delta y) - d(x, y)}{\Delta y}$$

构造空间距离梯度向量：
$$\nabla d(x, y) = \begin{pmatrix} \frac{\partial d}{\partial x} \\ \frac{\partial d}{\partial y} \end{pmatrix}$$

运动控制引擎直接沿**负梯度方向**推进：
$$\vec{v} = - v_{\text{run}} \cdot \frac{\nabla d}{\|\nabla d\|_2}$$

当距离衰减至目标点阈值（$\le 20\text{m}$）时，系统自动切入原地微动巡航状态，等待 App 触发打卡成功提示后，无缝切入下一个随机打卡点。

### 2. RapidOCR 离线视觉异步状态机
* **痛点突破**：跑步中界面的计时器每秒刷新，Android 原生 `uiautomator dump` 会因等待 Accessibility 空闲而超时被系统 SIGKILL（`rc=137`）。
* **解决方案**：采用 `adb exec-out screencap -p` 读取屏幕，交由本地 **ONNXRuntime + RapidOCR** 解析里程、用时和打卡点。检测图按长边限制为 736 像素，限制推理线程数，避免宽裁剪区被默认设置过度放大。本机正常/暂停截图回放约 1～3 秒，人脸弹窗样本约 0.2 秒；在线延迟还受 ADB 和模拟器负载影响，不承诺固定毫秒级刷新。控制台将截屏开始时间与识别完成时间分别记录，读屏失效时停止运动并清除旧目标。

### 3. 动态时间补偿与配速闭环控制器
为保证最终平均配速严格落在高校要求的合格区间（$3'00" \sim 8'00"/\text{km}$，黄金均速 $6'00"/\text{km}$）：
* **停留补偿机制**：每次在打卡点停留等待打卡会损失约 10~15 秒时间；
* **闭环动态调速**：
  $$v_{\text{target}}(t) = \text{clamp}\left(\frac{D_{\text{total}} - D(t)}{T_{\text{target}} - T(t)}, \, 2.30\text{ m/s}, \, 4.40\text{ m/s}\right)$$
  打卡完成后系统自动平滑加速追回损失时间，里程达标时配速完美收敛于 $6'00"/\text{km}$。

### 4. 真实物理加速度计脉冲注入
* App 内部通过传感器事件监听（SensorEventListener）检测加速度峰谷判定步数与防作弊运动状态；
* 系统通过 MuMu 内核网关定时发送 `shake`，产生**安全节流频率下的加速度计峰谷脉冲**（$9.8 \to 40 \to 30 \to 9.8\text{ m/s}^2$）；`StepFeeder` 按模拟器处理能力限流，避免请求排队，并为客户端提供运动状态信号。

---

## 🏗️ 系统工程架构

```text
┌────────────────────────────────────────────────────────────────────────┐
│                        CampusRunner 主决策中枢                          │
└───────┬────────────────────────────────────────────────────────┬───────┘
        │ 状态轮询 (0.5s)                                        │ 坐标/传感器控制 (1.0s)
        ▼                                                        ▼
┌───────────────────────────────┐        ┌───────────────────────────────┐
│     StateWatcher 观测线程      │        │     MuMuLocationClient 底座   │
├───────────────────────────────┤        ├───────────────────────────────┤
│ • exec-out screencap 截图     │        │ • WGS-84 / GCJ-02 / BD-09 矩阵 │
│ • RapidOCR (ONNX) 局部文字识别 │        │ • HTTP 网关虚拟定位下发        │
│ • RunState 状态标准化解析     │        │ • StepFeeder 真实步频模拟      │
└───────────────────────────────┘        └───────────────────────────────┘
        │                                                        │
        └───────────────────────┬────────────────────────────────┘
                                ▼
        ┌────────────────────────────────────────────────┐
        │      网易 MuMu 模拟器 (Android 12 / 手机竖屏)  │
        │      步道乐跑 官方客户端 (无注入 / 无篡改)      │
        └────────────────────────────────────────────────┘
```

---

## 📂 仓库目录规范

```
budao-lepao/
├── README.md                 # 本项目完整技术文档与免责声明
├── LICENSE                   # MIT 开源许可证
├── requirements.txt          # Python 依赖清单
├── .gitignore                # 严密防泄露配置 (隔离全部个人凭据与大文件)
├── campus_run.py             # 核心生产主控：正交梯度寻优 + 配速闭环 + 异常容错
├── console.py                # 可视化三标签桌面控制台（摇杆 / 路线 / 工具）
├── screen_state.py           # 机器视觉模块：RapidOCR 离线局部截屏解析器
├── campus_state.py           # 状态模型：RunState 实体类与数据解析
├── campus_run_sim.py         # 仿真平台：内置虚拟时钟的极速离线仿真器
├── config.example.json       # 不含个人坐标的配置模板；config.json 仅保留本地
├── tests/                    # unittest 回归：视觉、收尾、配置、路线、MuMu、控制台与离线仿真
├── start_campus_run.bat      # Windows 一键全自动跑入口
├── start_console.bat         # Windows 一键启动桌面控制台入口
├── start_console_dual.bat    # Windows 一键双开桌面控制台入口（同时连接 MuMu #0 与 #1）
├── run_afternoon_once.bat    # 定时调度/自动化任务执行脚本
├── start_assistant.py        # 辅助调试启动工具
├── assets/                   # 项目说明配图 (完全脱敏)
│   ├── console_joystick.png  # v2.2 桌面控制台：卫星图实时轨迹与摇杆页
│   ├── console_route.png     # v2.2 桌面控制台：卫星图可视化画线与体检页
│   ├── running_progress.png  # 寻路中截屏
│   ├── run_result_metrics.png# 配速结算图
│   └── run_track_map.png     # 轨迹成果图
├── lepao/                    # 底层虚拟化通信与传感器驱动引擎
│   ├── __init__.py
│   ├── geo.py                # 大地测量学坐标转换 (WGS-84/GCJ-02/BD-09) 与测距
│   ├── mumu.py               # MuMu 进程/多路径发现、ADB 兜底、坐标转换与网关定位
│   ├── sensors.py            # 加速度计脉冲发生器与步频自适应调节
│   ├── routes.py             # 6 点操场归一化、马路折线/折返与轨迹配置
│   ├── console_core.py       # 桌面控制台纯逻辑内核（运动引擎/地图投影/路线文档/瓦片缓存）
│   ├── track.py              # 运动轨迹建模与序列化
│   └── autolink.py           # 路径连通性检测
└── tools/                    # 历史单点测试与调试工具集
    ├── punch_gate.py         # 目标点定点测试
    ├── punch_cp2.py          # 打卡点直通测试
    ├── run_trigger_cp2.py    # 触发距离步进测试
    ├── run_to_checkpoint.py  # 寻路回归测试
    ├── run_300m_test.py      # 短程闭环测试
    └── run_freerun_2km.py    # 操场自由跑测试
```

---

## 🚀 快速上手

准备好 Windows 10/11、Python 3.10～3.12，以及已启动并登录 App 的 MuMu 后，按以下 3 步操作。首次安装请先核对下方的[环境要求与防闪退配置](#环境要求与防闪退配置)。

### 1. 获取项目并安装依赖

在终端执行；已有仓库时，进入项目目录后只需安装依赖：

```bash
git clone https://github.com/wmuj/budao-lepao.git
cd budao-lepao
pip install -r requirements.txt
```

### 2. 生成本校配置

运行交互向导，填写实例、配速、公里数、打卡数及本校起点/轨迹：

```bash
python campus_run.py --init-config
```

向导只生成本地 `config.json`，不会覆盖已有文件；`config.json` 已加入 `.gitignore`。

### 3. 自检后运行

先运行 `--check`，通过后再执行运行命令：

```bash
python campus_run.py --config config.json --check
python campus_run.py --config config.json --auto-start --auto-finish
```

也可在自检通过后双击项目根目录的 `start_campus_run.bat`：它会读取 `config.json` 并启用自动起跑/收尾，沿用本校的公里数与打卡数设置。

### 4. 可视化桌面控制台（摇杆 / 路线 / 工具）

除命令行全自动模式外，项目提供零新增依赖的三标签桌面控制台，双击根目录 **`start_console.bat`**（双开请双击 **`start_console_dual.bat`**）或运行：

```bash
python console.py                                       # 自动连接 MuMu 并开启实时 OCR 仪表盘与人脸/暂停护航
python console.py --offline                             # 离线模式（未开模拟器时也可提前画路线、体检与导出 track.json）
python console.py --config config_vm1.json --vm-index 1 # 多开独立窗口连接指定实例（配置与 console_settings_*.json 自动隔离）
```

- **摇杆页**：左侧实时渲染**高德卫星图+路网**（可切街道/离线）并高亮标记**已跑过的真实路线**，右下角悬浮 360° 摇杆（拖空白处可查看周边地图、滚轮缩放、右键回当前位置，右上角可切换跟随与清迹）；顶部抗抖动实时 OCR 仪表盘显示 App 距离/用时/均速/已打卡数与逼近趋势（`↓ 靠近 / ↑ 远离`）；支持 WASD/方向键 8 向控制、空格急停、**运行中缓慢平滑加减速过渡**（默认 `0.16 m/s²`，切档时右上实时显示过渡进度）、`-/+` 单步微调与**可自定义保存的四档配速预设**（右键任意档位或点「自定义」即可编辑名称、配速及调速平缓度，持久化于本地 `console_settings.json`），以及「🧭 自动寻当前打卡点」（触碰摇杆秒级接管）。
- **路线页**：支持高德卫星图+路网 / 高德街道 / OSM / 离线网格切换、地点搜索与 GCJ-02/WGS-84/BD-09 坐标跳转；左键画点/拖节点微调、右键删点、滚轮定点缩放，实时渲染折线闭合/单路往返/6 点操场曲线并可一键导出/加载 `track.json` 或沿线巡航；内置 **`路线晃动 ± [2.0] m`**（支持 `0～8.0 m` 实时调节与持久化）2D 平滑横向随机偏移，多圈轨迹自然错开且转弯不跳点。
- **工具页与顶栏**：直接读写并热应用 `config.json`（与 `campus_run.py` 完全互通），内置环境风控自检、路线几何体检、11 场景离线仿真预演与 GNSS 强制刷新；顶栏支持**一键下拉切换本机 MuMu 多实例、`⟳` 刷新与 `+双开` 独立窗口**，以及高 DPI 兼容的「隐藏/还原窗口」开关（自动识别并拉回卡在屏幕外的模拟器窗口）。

重新连接会停止旧动作，取得当前画面后等待重新操作。人脸弹窗与手动暂停保持**首帧 0 延迟立刻停摇**；跑步页内偶发单帧 OCR 漏识会短暂缓冲，不中断 MuMu 摇一摇，也不回退覆盖顶部 App 真实均速（消除配速显示抽搐）。截图失败或连续断流超时（`12s`）时，控制台停止移动与摇动并清除失效目标；发生定位发送失败时不累计未成功发送的里程。结束一趟并返回 App 首页后会自动重置旧的 OCR 计数；即使快速重开新一趟未能捕获中间首页画面，连续 3 帧计时单调递增也会自动确认切换新会话，避免护航锁死停摇。

### 环境要求与防闪退配置

1. **操作系统**：Windows 10 / 11 64位
2. **Python 环境**：Python 3.10 ~ 3.12
3. **Android 模拟器与 App 版本（防闪退关键！）**：安装 [网易 MuMu 模拟器 12](https://mumu.163.com/)
   * **必须满足双条件①（系统版本）**：新版 MuMu 官网包默认创建的可能是 **Android 15** 实例，请务必在 **「MuMu 多开器」** 中明确新建并选用 **Android 12** 实例，并在设置中**关闭 ROOT 权限**
   * **必须满足双条件②（App 版本）**：请安装官方历史版本 **步道乐跑 `v4.3.0` 或 `v4.3.1`（`versionCode 231`）**（若部分环境下 `v4.3.1` 打卡提示「版本过低」，改用官方 **`v4.3.0`** 实测正常可用）！
     * ❌ **不要安装最新官方 `v4.3.3`**：4.3.3 新增了 `libkadp.so` 加固壳与 `KwProtectSDK` 模拟器检测自杀逻辑，**即使在 Android 12 + DirectX + 关闭 ROOT 下也会直接闪退**；
     * ❌ **不要使用 `v4.2.6` 及更早版本**：服务端现已提示强制更新，无法进入首页；
     * > 本仓库遵循开源规范，**不分发任何官方或第三方修改版 APK**，请自行前往**正规应用商店的「历史版本」渠道**搜索下载并核对官方签名后获取 `v4.3.0` / `v4.3.1`。
   * 模拟器使用手机竖屏，支持按实际截图尺寸缩放，包括 `720×1280`、`1080×1920`、`1080×2340`；`--check` 会检测横屏、运行时旋转及异常比例。
   * 模拟器系统设置中开启定位服务（高精度模式），**不要开启任何第三方模拟定位（Mock Location）应用**

### 配置规则与兼容用法

也可将 `config.example.json` 复制为 `config.json` 后编辑；模板中的起点和轨迹为 `null`，需要填写自己的 WGS-84 起点或轨迹路径。没有配置文件时，原 CLI 默认值与环境变量行为保留。

配置优先级为：**显式 CLI 参数 > 配置文件 > 原有默认值/环境变量回退**。默认读取当前工作目录的 `config.json`，也可以用 `--config` 指定其他文件。配置中的 `track_file`、`mumu_dir` 相对路径以配置文件所在目录为基准；CLI 中的相对路径以当前工作目录为基准。`fixed_start: null` 表示采用轨迹文件/模式默认值，`false` 明确要求随机起点；用 `--no-fixed-start` 可覆盖配置中的 `true`。

个人坐标请保留本地；使用其他配置文件名时，也应自行加入 `.gitignore`。

原 CLI 命令仍可直接使用：

```bash
python campus_run.py --pace 6.0 --km 2.05 --cps 2 --auto-start --auto-finish
```

<details>
<summary><b>查看完整 CLI 参数（20 项）与 JSON 字段对照</b></summary>

| 参数 | 类型 | 默认值 | 参数含义与作用 |
| :--- | :---: | :---: | :--- |
| `--config` | `path` | 当前目录 `config.json`（若存在） | 加载 JSON 配置；显式 CLI 参数优先 |
| `--init-config` | `flag` | 关闭 | 交互创建配置后退出；可搭配 `--config` 指定新文件路径，不连接模拟器 |
| `--pace` | `float` | `6.0` | 目标平均配速（单位：分/公里）。`6.0` 即 `6'00"/km`，系统将动态控速锁定该值 |
| `--km` | `float` | `2.05` | 目标总跑步里程（单位：公里）。建议略大于高校要求的 2.00 km 防止浮点误差 |
| `--cps` | `int` | `2` | 需打卡的点数；视觉模块支持 1～5 行，纯轨迹跑设为 `0` |
| `--auto-start` / `--no-auto-start` | `flag` | CLI 关闭，双击入口开启 | 自动起跑，关键按钮优先使用 OCR 文本框中心，未命中才回退比例坐标 |
| `--auto-finish` / `--no-auto-finish` | `flag` | CLI 关闭，双击入口开启 | 两次不同的有效读数连续满足打卡数、里程后才允许自动收尾 |
| `--vm-index` | `int` | `0` | 指定 MuMu 多开实例编号（也可通过环境变量 `MUMU_VM_INDEX` 配置）；运行锁按实例隔离（`campus_run_vm<idx>.lock`），支持多实例并行 |
| `--mumu-dir` | `path` | 自动发现 | 手动指定 MuMu 模拟器安装根目录（等价于环境变量 `MUMU_HOME`；自定义安装路径无法自动扫描时使用） |
| `--start-lat` / `--start-lon` | `float` | 示例坐标 | 起始点 WGS-84 纬/经度（也可通过 `LEPAO_START_LAT` / `LEPAO_START_LON` 环境变量指定） |
| `--track-file` | `path` | 无 | 自定义轨迹 JSON 文件路径（支持 6 点标准操场 `stadium` 或沿马路任意点数折线 `polyline`） |
| `--track-coord` | `str` | `gcj02` | `--track-file` 坐标文件的坐标系（`gcj02` / `wgs84` / `bd09`，若 JSON 内指定 `coord_system` 则优先采用） |
| `--track-mode` | `str` | 自动 | `stadium`=标准 6 点操场椭圆；`polyline`=严格按点序沿马路/小区道路跑（不拟合椭圆、默认固定从第 1 点起跑） |
| `--track-loop` | `str` | `closed` | `polyline` 循环方式：`closed`=首尾闭合环形；`back_and_forth`=沿单条马路往返折返 |
| `--fixed-start` / `--no-fixed-start` | `flag` | 操场关闭/马路开启 | 固定起点或显式改为随机起点；可覆盖配置文件 |
| `--offset-north` / `--offset-east` | `float` | `0.0` | 定位米级微调（正数为向北/向东，负数为向南/向西；也可在 `track.json` 中写 `offset_north_m` / `offset_east_m`） |
| `--mumu-coord` | `str` | `bd09` | MuMu 模拟器底层虚拟定位坐标系（默认 `bd09`；个别旧版模拟器若整体偏数百米可切换 `gcj02` / `wgs84`） |
| `--face-action` | `str` | `pause` | 人脸验证期间运动策略：`pause`=停摇一摇并暂停位移（默认）；`slow`=停摇一摇并极低速微移 |
| `--check` | `flag` | 关闭 | 检查分辨率/竖屏、Android/App 版本、ROOT、Mock 定位、传感器与摇一摇加速度计脉冲、设备指纹，不启动跑步 |
| `--skip-check` | `flag` | 关闭 | 跳过启动前自检直接运行 |

> **命令行 / `config.json` / `track.json` 键名对照**（优先级：命令行 > `config.json` > `track.json`）：
> - `config.json` 键名等于命令行去掉 `--` 并把 `-` 改为 `_`（例如 `--track-mode` → `"track_mode"`、`--track-loop` → `"track_loop"`、`--track-coord` → `"track_coord"`、`--offset-north` → `"offset_north"`）；
> - `track.json` 只描述轨迹本身，省略了 `track_` 前缀（`"mode"`、`"loop"`、`"coord_system"`、`"offset_north_m"`/`"offset_east_m"`），同时也已兼容写成 `track_mode` / `track_loop`。

</details>

<details>
<summary><b>查看 track.json 双场景示例：马路折线 / 6 点操场</b></summary>

* **场景 A：沿小区/校园马路跑（`mode: "polyline"`，推荐沿马路取点时使用！）**  
  严格按你在高德/腾讯地图拾取的 GCJ-02 点序紧贴马路跑，不强行拟合椭圆，且默认固定从第 1 点起跑（单条直马路用 `"loop": "back_and_forth"` 往返折返，绕小区一圈用 `"loop": "closed"` 闭合）：
  ```json
  {
    "mode": "polyline",
    "loop": "back_and_forth",
    "coord_system": "gcj02",
    "fixed_start": true,
    "offset_north_m": 0,
    "offset_east_m": 0,
    "points": [
      [31.638375, 118.901398],
      [31.637982, 118.901410],
      [31.637124, 118.901425]
    ]
  }
  ```
* **场景 B：标准 6 点田径场椭圆跑（`mode: "stadium"`，6 点默认模式）**  
  无需严格记忆 6 个点的顺/逆时针起点，系统会自动根据操场长轴几何特征归一化排布，杜绝“正南北操场跑成西北—东南向椭圆”：
  ```json
  {
    "mode": "stadium",
    "coord_system": "gcj02",
    "points": [
      [31.638375, 118.901398],
      [31.637982, 118.901982],
      [31.637124, 118.901982],
      [31.636731, 118.901398],
      [31.637124, 118.900813],
      [31.637982, 118.900813]
    ]
  }
  ```
* **纯沿轨迹自由跑（不跑方格探测）**：`python campus_run.py --track-file track.json --cps 0 --km 2.05 --auto-start --auto-finish`（或使用 `python run_freerun_2km.py --track-file track.json`）
* **定向打卡 + 轨迹巡航**：`python campus_run.py --track-file track.json --cps 2 --km 2.05 --auto-start --auto-finish`

</details>

### 自动化回归与离线仿真（无须模拟器）

测试运行器只使用 Python 标准库 `unittest`，项目运行依赖仍按 `requirements.txt` 安装，不增加 pip 依赖：
```bash
python -m unittest discover -s tests -v
python campus_run_sim.py
```

覆盖 6 点操场的全部 720 种排列、多角度旋转、经纬度填反、马路闭合/折返和固定起点；视觉测试覆盖比例裁剪、同行拆框、多重括号、1～5 行、顶部计数、绿勾补充与 OCR 尖峰，并使用仓库已有公开截图在三种尺寸下运行真实 RapidOCR；控制测试验证重复旧帧、漏读及未达标帧不会促成提前保存。MuMu 测试使用临时目录与模拟 ADB 输出，不连接真实设备。

离线仿真保留原三组定向跑，增加单点/三点/五点、纯操场、马路闭合与折返、南北校区坐标，共 11 个场景。测试通过说明这些回归场景通过，不代替新学校 App 布局和实际设备验收。

---

## 🛠️ 全自动无人值守（定时任务集成）

配合操作系统的“任务计划程序”（Windows Task Scheduler）或第三方定时工具，可以在每天清晨指定时段（如 06:35）静默唤醒执行：
1. 自动调用 `MuMuManager.exe` 唤醒并拉起模拟器系统；
2. 自动建立 ADB 本地通道并激活 GPS 定位模式；
3. 自动进入步道乐跑、自动起跑、双打卡点寻路打卡、配速闭环调控、自动结算退出；
4. 运行结果可重定向至日志文件（`morning_run_latest.log`），全流程零弹窗干扰。

---

## ❓ 常见问题 (FAQ)

### Q1：为什么我切了 MuMu Android 12 + DirectX + 关闭 ROOT，安装官方步道乐跑还是闪退？

这是目前最常见的踩坑点——**光切到 Android 12 还不够，还必须避开 `v4.3.3` 官方新包！**

| 步道乐跑官方版本 | MuMu Android 12（关 ROOT） | MuMu Android 15 | 原因说明 |
| :--- | :---: | :---: | :--- |
| **`v4.2.6` 及更早** | ❌ 强制更新 | ❌ 强制更新 | 服务端已停用旧版，打开即弹窗要求升级 |
| **`v4.3.0` / `v4.3.1`（`versionCode 231`）** | ✅ **实测稳定可用** | ⚠️ 易触发风控异常 | **当前推荐版本**（如部分环境下 `4.3.1` 打卡提示版本过低，优先选用 `v4.3.0`） |
| **`v4.3.3`（`versionCode 233`，最新）** | ❌ **启动即闪退** | ❌ **启动即闪退** | 新增 `libkadp.so` 壳 + `KwProtectSDK` 模拟器检测自杀（`UniverseSecNo2 -> SIGKILL`）；Android 15 还叠加 ART ABI 崩溃（`SIGSEGV`） |

**推荐解决步骤（官方原版，无需脱壳改包）：**
1. 在 **MuMu 多开器** 中新建/使用 **Android 12** 实例，并在设置中**关闭 ROOT 权限**（若显卡渲染异常再尝试切 DirectX）；
2. 卸载模拟器内已安装的 `4.3.3` 版本，自行通过正规历史版本渠道获取并安装官方签名的 **`v4.3.0` 或 `v4.3.1`**（本仓库不分发 APK）；
3. 先运行启动前自检确认版本、传感器和设备特征均通过：
   ```bash
   python campus_run.py --check --vm-index 0
   ```
   （如果新建的 Android 12 实例编号为 `1`，请将 `--vm-index` 改为 `1`）。

> **关于第三方脱壳/重打包 `4.3.3` APK**：社区中存在剥离 `libkadp.so` / `KwProtectSDK` 的重打包方案，但该类改包使用非官方 debug 签名，QQ/微信登录受限且可能引入额外风控风险。本项目坚持**官方原版、零注入/零篡改**原则，不分发也不推荐使用修改版 APK，优先使用 **MuMu Android 12 + 官方 `v4.3.0` / `v4.3.1`** 即可稳定运行。

### Q2：为什么跑了几分钟弹出“系统检测到您当前跑步行为异常，已结束跑步”？

结合实测与客户端检测机制，触发该提示主要有以下 3 个原因：
1. **仅推送虚拟定位，未同步注入加速度计步频脉冲**：MuMu 静止时加速度计恒为 `9.81 m/s²`，客户端 `TYPE_ACCELEROMETER` 计步为 0 且运动状态 MAD 判定为静止，会直接触发 `cheatMonitoringPlan` 异常判定。请通过 `campus_run.py` 或 `console.py` 完整闭环运行，确保后台 `StepFeeder` 摇一摇脉冲正常工作；运行 `python campus_run.py --check` 现已内置「摇一摇 → 加速度计脉冲」实测，若遇到网关返回成功但传感器持续静止在 `9.80 m/s²` 的静默失效会提前报错拦下（在多开器重启对应实例即可恢复）；
2. **使用了 `addTestProvider` / 系统 Mock Location**：通过测试定位接口下发的坐标会携带 `mock`（`isFromMockProvider=true`）标志，即使速度字段正常也会在 2~3 分钟内被判定异常。请关闭所有第三方模拟定位，仅使用 MuMu 原生网关定位；
3. **Android 15 环境 / ROOT / 设备指纹异常**：建议统一使用 **MuMu Android 12 + 官方 `v4.3.0` / `v4.3.1` + 关闭 ROOT**，并在 MuMu 设备设置中选择常见真机型号（如 Samsung SM-S9080 等）与随机 IMEI。运行 `python campus_run.py --check` 即可在起跑前一键排查上述全部项。

### Q3：设定 6 点操场轨迹后，为什么曾出现「正南北椭圆歪成西北—东南向」或「开跑先跑方格和斜线」？

这两个问题已在最新版本彻底修复：
1. **椭圆朝向歪斜**：旧版 `StadiumBand` 依赖数组下标固定为「北顶点 → 东北 → 东南 → 南顶点 → 西南 → 西北」，只要起手点错了一位或逆时针输入，中轴就会歪斜 38°～45°。新版已内置 `normalize_stadium_anchors()` 几何主轴自动归一化，**无论 6 个点按何种顺序/顺逆时针输入，都会自动还原真实的操场朝向**（若经纬度填反也会直接报错提示）。
2. **开跑先跑方格和斜线**：
   * 若需要**全程贴合 6 点操场椭圆**（不找校园随机打卡点），请使用 `--track-file track.json --cps 0` 或 `run_freerun_2km.py --track-file track.json`（定向打卡模式 `--cps 2` 因需探测随机点方位，找点前会做 20m 正交探测）；
   * 新版已移除 `campus_run.py` 中硬编码的校区经纬度围栏（适配所有高校），并在开跑前新增 GPS 归位等待，消除从 MuMu 旧缓存坐标飞线回跑道的首段大斜线。

### Q4：三个打卡点漏掉第一个、实际打卡两次却只认一次，或里程突然跳高？

针对 Issue #6，底部识别范围已改为截图高度的 `66%～91%`，覆盖多行并避开底部操作按钮；OCR 按 y 中心聚类、按 x 拼接，支持 `3栋学生公寓（靠近5栋）（距你126.58米）` 及 `距您/距离`、`米/m`。优先选择尚未完成且含距离的目标，再读取“再跑 xx 米后分配打卡点”。

打卡数优先取顶部“已打卡”标签对应的 `0～9` 整数；全文检测漏掉单个数字时，会按标签定位数字区域、**等比留白居中缩放**后再次识别，并对单帧骤增跳变（如把斜体 `2` 误识为 `7`）做连续帧过滤。顶部不可读时才采用底部已完成文字/绿勾行数，同一行不会重复计数。

里程与用时都经过单调时钟校验。里程单帧增量上限为 `max(60m, 5.5m/s × dt + 30m)`，超出时保留上一有效值但将本帧判为无效；`0.40 → 0.80 → 0.42` 不会污染缓存。两次实际读取连续满足打卡数和目标里程后才允许收尾，漏读和不达标读数会重置确认。若 App 离开前台，诊断会明确提示可能闪退到桌面/游戏中心，并提示检查 ROOT 和 App/Android 版本。

<details>
<summary><b>Q5：沿小区马路取点离马路有距离 / 每次起跑点不一样怎么办？</b></summary>

- **先确认轨迹模式与起点**：在 `track.json` 中设置 `"mode": "polyline"`，按实际行进顺序取点，并在转弯处补点；单条马路设 `"loop": "back_and_forth"` 往返，绕小区一圈则用 `"loop": "closed"`。设置 `"fixed_start": true` 可固定从第 1 个取点位置起跑；只沿轨迹跑时搭配 `--cps 0`。
- **整条轨迹只偏几米**：用 `track.json` 的 `offset_north_m` / `offset_east_m` 微调，正值向北/向东，负值向南/向西。也可使用 CLI 的 `--offset-north` / `--offset-east`；配置文件 `config.json` 中对应键为 `offset_north` / `offset_east`，与轨迹文件中的偏移会叠加。
- **整条轨迹偏数百米**：先核对取点来源与 `coord_system`（高德/腾讯通常为 `gcj02`），再确认 MuMu 底层定位坐标系。`--mumu-coord` 默认 `bd09`，个别旧版可按实际情况切换为 `gcj02` 或 `wgs84`；坐标系匹配后再做米级微调。

</details>

<details>
<summary><b>Q6：提示“未找到 adb”或自定义 MuMu 路径识别不到怎么办？</b></summary>

先启动目标 MuMu 实例，再运行 `--check`。安装目录发现已支持**运行进程反查**，ADB 查找兼容新版 `nx_main/`、经典 `shell/` 及实例目录，最后回退到系统 `PATH` 中的 `adb`。

仍未识别时，显式指定安装根目录（替换为实际路径）：

```bash
python campus_run.py --mumu-dir "D:\MuMuPlayer-12.0" --check
```

多开实例再加 `--vm-index 1` 等实际编号。也可将目录写入 `config.json` 的 `mumu_dir`，或设置环境变量 `MUMU_HOME`；若单独使用已有 ADB，可将其目录加入系统 `PATH`，或用 `ADB_PATH` 指向具体的 `adb.exe`。

</details>

---

## 🤝 鸣谢与社区认可

本项目由 **[LINUX DO 社区](https://linux.do/)** 提供交流与开源推广支持，认可并践行「真诚、友善、团结、专业」的开源极客精神！

---

## ⚖️ 免责声明 (Disclaimer)

1. **教育与科研目的**：本项目代码及技术文档仅供个人学习 Python 自动化控制、图像处理与计算机视觉（OCR）、空间几何算法及 Android 移动端自动化测试研究之用。
2. **严禁违规与作弊**：严禁将本项目用于任何学校体育考试作弊、商业代跑或任何侵犯步道乐跑平台服务协议的非正当用途。因不当使用该项目产生的任何纠纷、账号异常或校纪违规处罚，均由使用者本人全权承担，开发者概不负责。
3. **健康倡议**：体育运动的本质是强健体魄与培养坚韧意志。建议同学们在清晨或课余时间走出宿舍、多参与真实健康的户外体育锻炼。
4. **版权与调整**：本项目中涉及的所有第三方商标、Logo 与应用名称（如步道乐跑、MuMu 模拟器等）版权均归各自所有者所有。如相关方认为存在不当内容，请提交 Issue 或联系开发者进行调整。

---

<div align="center">
  <b>如果本项目对你的自动化与算法学习有所启发，欢迎点一个 ⭐ Star 支持一下！</b>
</div>

---

## ⭐ Star History

<div align="center">
  <a href="https://www.star-history.com/#wmuj/budao-lepao&Date">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=wmuj/budao-lepao&type=Date&theme=dark" />
      <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=wmuj/budao-lepao&type=Date" />
      <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=wmuj/budao-lepao&type=Date" />
    </picture>
  </a>
</div>
