"""运行指示器面板渲染：整块面板一次画成一张 RGBA 图。

为什么整块用 Pillow 画而不用 Tk 控件拼
=====================================
- 尺寸可缩放：按目标像素直接绘制（2~3 倍超采样后缩小），放大缩小都清晰，
  不会出现位图拉伸发糊或控件字号不跟随的问题。
- 视觉统一：圆角、渐变、发光、中文排版都在同一套坐标系里完成。

对外只暴露 :func:`panel_size` 与 :func:`render_panel`，窗口层只负责贴图与事件。
"""

from __future__ import annotations

import math
import os
import random
from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

# ---------- 基准尺寸（scale=1.0 时的像素） ----------
BASE_W = 192
BASE_H = 302
ICON_BASE = 168          # 形象区边长（正方形，水平居中）

MIN_SCALE = 0.6
MAX_SCALE = 2.0
SCALE_STEP = 0.1

STATE_IDLE = 'idle'
STATE_RUNNING = 'running'
STATE_WARN = 'warn'
STATE_ALARM = 'alarm'

STATE_COLORS = {
    STATE_IDLE: (104, 124, 156),
    STATE_RUNNING: (52, 211, 121),
    STATE_WARN: (255, 176, 32),
    STATE_ALARM: (255, 69, 69),
}

_BG = (19, 21, 25, 240)
_EDGE = {
    STATE_IDLE: (46, 52, 62, 255),
    STATE_RUNNING: (38, 88, 64, 255),
    STATE_WARN: (138, 104, 40, 255),
    STATE_ALARM: (196, 58, 58, 255),
}

_FONT_BOLD = [r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\simhei.ttf']
_FONT_REG = [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\simhei.ttf']
_FONT_LIGHT = [r'C:\Windows\Fonts\msyhl.ttc', r'C:\Windows\Fonts\msyh.ttc']


def clamp_scale(value) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 1.0
    return max(MIN_SCALE, min(MAX_SCALE, round(v, 2)))


def panel_size(scale: float) -> tuple[int, int]:
    """给定缩放比返回面板像素尺寸。"""
    s = clamp_scale(scale)
    return max(110, round(BASE_W * s)), max(170, round(BASE_H * s))


@lru_cache(maxsize=96)
def _font(size: int, weight: str = 'regular'):
    size = max(7, int(size))
    paths = {'bold': _FONT_BOLD, 'regular': _FONT_REG, 'light': _FONT_LIGHT}.get(weight, _FONT_REG)
    for p in paths:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def _rgba(color: tuple[int, int, int], alpha: int = 255) -> tuple[int, int, int, int]:
    return color[0], color[1], color[2], max(0, min(255, int(alpha)))


def _shade(color: tuple[int, int, int], k: float) -> tuple[int, int, int]:
    return int(color[0] * k), int(color[1] * k), int(color[2] * k)


def _paste_gradient(img: Image.Image, box, radius: int,
                    top: tuple[int, int, int], bottom: tuple[int, int, int]) -> None:
    """圆角 + 竖直渐变填充（Pillow 没有原生渐变圆角矩形）。"""
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    strip = Image.new('RGB', (1, h))
    px = strip.load()
    for j in range(h):
        t = j / max(1, h - 1)
        px[0, j] = tuple(int(round(top[i] + (bottom[i] - top[i]) * t)) for i in range(3))
    grad = strip.resize((w, h), Image.BILINEAR).convert('RGBA')
    mask = Image.new('L', (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, w - 1, h - 1], radius=max(1, min(radius, min(w, h) // 2)), fill=255,
    )
    img.paste(grad, (x0, y0), mask)


def _wrap(text: str, font, max_w: float, max_lines: int = 2) -> list[str]:
    if not text:
        return []
    lines: list[str] = []
    cur = ''
    for ch in text:
        if cur and font.getlength(cur + ch) > max_w:
            lines.append(cur)
            cur = ch
            if len(lines) >= max_lines:
                return lines
        else:
            cur += ch
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines


# ---------------- 形象：Fairy（绝区零的那只「眼」） ----------------
#
# 几何取自社区开源复刻 Fairy-DSH（Apache-2.0）里逐像素标定过的 SVG，并与我们
# 从实机录像逐帧量出的半径交叉验证过：把眼部那层 0.9 缩放算进去，白盘 0.635R、
# 淡紫环 0.437R、暗角环 0.632~0.761R 三处全部吻合。
#
# 半径以蓝盘外缘 R 归一化，由内到外：
#   0.000~0.212  瞳仁          (59,61,138)
#   0.212~0.311  虹膜蓝        (49,123,207)
#   0.311~0.320  白细环        (238,240,245)  ← 只是一窄条，不是大实心白盘
#   0.320~0.437  淡紫蓝环      (157,174,224)
#   0.437~0.635  眼白          (238,240,245)
#   0.635~0.741  眼白外的柔光
#   0.632~0.761  暗角（眼睑）  (43,51,136)    ← 一个圆 + 一个旋转的圆角方块叠出来，
#                                             把蓝盘咬出四片「睫毛」
#   0.761~1.000  蓝盘          (48,69,220)    + 外缘一道白细边
#   1.000~1.162  外辉光        状态色
#   45° 处一块近白高光把淡紫环咬出 C 形缺口——Fairy 的招牌表情
#
# 动效（原版不靠眨眼活着，靠这四样）：
#   · 呼吸：1.44s 一个往返，眼白 / 淡紫环 / 虹膜 / 瞳仁由外到内错相缩放
#   · 睫毛环：15s 转一圈（形状只有 90° 独立，方块四重对称，所以只缓存 0°）
#   · 涟漪：4s 一轮，环带从眼白外扩到 1.4R 后淡出
#   · 故障：横带错位 + 亮度抖动，切换状态时必发一次
# 状态色只进蓝盘、辉光、涟漪，眼本体始终蓝白——四态不会变成四个不同的东西。

OUTER_R = 0.360          # 蓝盘外缘
HALO_R = 1.162           # 外辉光外沿
SCLERA_R = 0.675         # 眼白
SCLERA_HALO_R = 0.706    # 眼白柔光外沿（收得比标定值紧一点，散开就成了灰圈）
PERI_R = 0.430           # 淡紫蓝环外沿
WHITE_R = 0.320          # 白细环外沿
IRIS_R = 0.311           # 虹膜蓝外沿
RING_R = 0.220           # 瞳仁外那道细白描线
PUPIL_R = 0.212          # 瞳仁
CORNER_R_BASE = 0.761    # 暗角里那个「圆」的半径（原版 51.75/68）
CORNER_HALF_SIDE = 0.6324  # 暗角那个「圆角方块」的半边长（原版 43/68）
HILITE_P = (0.238, 0.271)    # 高光圆心（相对 R 的偏移）
HILITE_R = 0.146
HILITE_HALO_R = 0.238
PULSE_R = 0.765          # 涟漪基准半径（原版 52/68）

BREATH_SEC = 1.44        # 呼吸一个往返（原版 .72s 交替）
ROT_SEC = 15.0           # 睫毛环转一圈
PULSE_SEC = 4.0          # 涟漪一轮

C_DISC_RIM = (242, 251, 255)
C_CORNER = (43, 51, 136)
C_SCLERA = (238, 240, 245)
C_PERI = (178, 192, 234)
C_IRIS = (49, 123, 207)
C_PUPIL = (59, 61, 138)
C_HILITE = (245, 248, 253)
C_RING_TINT = (86, 146, 214)     # 瞳仁外的细描线，用虹膜提亮一档而不是纯白
C_SCAN = (201, 248, 255)

# 高光柔光剖面（相对高光半径的比例）：贴着圆斑起亮，往外快速衰减
_HILITE_HALO = (
    (0.00, C_HILITE, 0),
    (0.53, C_HILITE, 0),
    (0.61, C_HILITE, 110),
    (0.72, C_HILITE, 48),
    (0.83, C_HILITE, 14),
    (0.92, C_HILITE, 3),
    (1.00, C_HILITE, 0),
)


def _blend(c1, c2, k: float) -> tuple:
    k = 0.0 if k < 0 else (1.0 if k > 1 else k)
    return tuple(int(round(a + (b - a) * k)) for a, b in zip(c1, c2))


def _glow_rgb(state: str) -> tuple[int, int, int]:
    """状态色提亮一档：按最大分量等比放大，保住色相（红色别变成粉紫）。"""
    S = STATE_COLORS.get(state, STATE_COLORS[STATE_IDLE])
    k_lift = min(1.45, 255.0 / max(1, max(S)))
    return tuple(min(255, int(round(v * k_lift))) for v in S)


def _stops_at(stops, t: float):
    """在一组 (t, (r,g,b), a) 停靠点之间线性插值。"""
    if t <= stops[0][0]:
        return stops[0][1], stops[0][2]
    for i in range(1, len(stops)):
        t1, c1, a1 = stops[i]
        if t <= t1:
            t0, c0, a0 = stops[i - 1]
            k = 0.0 if t1 <= t0 else (t - t0) / (t1 - t0)
            return _blend(c0, c1, k), int(round(a0 + (a1 - a0) * k))
    return stops[-1][1], stops[-1][2]


def _rt(f: float) -> float:
    """「占 R 的比例」→ 画布 t 坐标（t = 距圆心 / (T/2)）。"""
    return f * OUTER_R * 2.0


def _flat_stack(size: int, stops, n: int = 150) -> Image.Image:
    """按径向剖面逐层画同心圆，**不做超采样**。

    传进来的 size 已经是面板的超采样尺寸（render_panel 按 2~3 倍绘制后统一缩小），
    再套一层超采样纯属白烧 CPU——之前 24ms 一帧就是这么来的。
    """
    T = max(8, int(size))
    img = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = T / 2.0
    ordered = sorted(stops, key=lambda s: s[0])
    for i in range(n, 0, -1):
        k = i / n
        col, a = _stops_at(ordered, k)
        if a <= 0:
            continue
        r = c * k
        d.ellipse([c - r, c - r, c + r, c + r], fill=(col[0], col[1], col[2], a))
    return img


@lru_cache(maxsize=24)
def _body_layer(size: int, state: str, dim: bool) -> Image.Image:
    """蓝盘 + 外缘白细边 + 状态色外辉光。

    原版的蓝盘是斜向线性渐变，但 #4053f0→#3045dc→#3d50c8 三色差异极小，
    而眼睛又盖住了盘子中央——只看得到外圈，所以做成径向不损失什么。
    """
    T = max(8, int(size))
    g = _glow_rgb(state)
    k = 0.72 if dim else 1.0
    # 辉光用**原色**而不是提亮色：提亮后的红色会偏粉、蓝色会发白，
    # 四态就糊成一片；提亮色只留给蓝盘那一点点掺色。
    soft = _blend(STATE_COLORS.get(state, STATE_COLORS[STATE_IDLE]), (150, 160, 180), 0.26)
    hi = _blend((52, 68, 214), g, 0.05)
    mid = _blend((47, 58, 198), g, 0.05)
    lo = _blend((43, 52, 180), g, 0.07)
    rim = _blend(C_DISC_RIM, g, 0.12)
    raw = [
        (0.000, lo, 255),
        (0.700, lo, 255),
        (0.900, mid, 255),
        (0.982, hi, 255),
        (0.994, rim, 255),
        (1.010, rim, int(190 * k)),
        (1.030, soft, int(62 * k)),
        (1.058, soft, int(38 * k)),
        (1.088, soft, int(18 * k)),
        (1.118, soft, int(7 * k)),
        (1.150, soft, int(3 * k)),
        (1.162, soft, 0),
    ]
    body = _flat_stack(T, [(_rt(f), c, a) for f, c, a in raw],
                      n=min(300, max(150, int(T * 0.62))))
    # 硬边同心圆叠出来的渐变会有马赫带（一圈圈的色环），抹 1 像素就干净了
    return body.filter(ImageFilter.GaussianBlur(max(0.4, T * 0.0018)))


@lru_cache(maxsize=24)
def _streak_layer(size: int, state: str) -> Image.Image:
    """横向辉光：原版背后那层「被拉长拖出去的光」。

    真原版是 229 条横线铺到 ±3R，图标框装不下，这里压到 ±1.35R、
    亮度按 |dy|² 衰减，只在蓝盘外那一圈露出来，读作横向光晕。
    """
    T = max(8, int(size))
    g = _blend(_glow_rgb(state), (200, 240, 255), 0.45)
    c = T / 2.0
    R = OUTER_R * T
    layer = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    step = max(1.0, T * 0.0055)
    y = 0.0
    while y < T:
        dy = (y - c) / R
        if abs(dy) < 1.02:
            k = (1.0 - min(1.0, abs(dy))) ** 2.4
            ext = math.sqrt(max(0.0, 1.0 - dy * dy))
            half = R * (0.92 + 0.43 * ext)
            a = int(46 * k)
            if a > 0:
                d.line([(c - half, y), (c + half, y)], fill=g + (a,), width=1)
        y += step
    fade = _flat_stack(T, [(_rt(0.62), (255, 255, 255), 0),
                           (_rt(0.95), (255, 255, 255), 210),
                           (_rt(1.30), (255, 255, 255), 90),
                           (_rt(1.40), (255, 255, 255), 0)], n=90).getchannel('A')
    layer.putalpha(ImageChops.multiply(layer.getchannel('A'), fade))
    return layer


def _corners_figure(size: int, rot_deg: float = 0.0) -> Image.Image:
    """暗角（眼睑）：一个圆 ∪ 一个旋转圆角方块的并集，就是原版那两个形状。

    原版是 circle(r=51.75) ∪ rect(86x86, rx=2)。方块的四条直边基本被圆盖住，
    露出来的只有四个对角方向的凸起——所以凸起长在 45° 上，不是长在正上方。
    这里按并集写成极坐标 r(θ)=max(a, s/max(|cosθ|,|sinθ|))，与方块四边严格贴合，
    旋转只改相位、不重采样位图。掩膜走 2 倍超采样再缩回来，边界才不发锯齿。
    """
    T = max(8, int(size))
    SS = 1                      # 边界靠后面的高斯收边，不做超采样（超采样要 +12ms）
    T2 = T * SS
    R = OUTER_R * T2
    c = T2 / 2.0
    ph = math.radians(rot_deg)
    a = CORNER_R_BASE * R
    s = CORNER_HALF_SIDE * R
    pts = []
    n = 192
    for i in range(n):
        th = 2.0 * math.pi * i / n
        ca, sa = abs(math.cos(th - ph)), abs(math.sin(th - ph))
        r = max(a, s / max(1e-6, max(ca, sa)))
        pts.append((c + r * math.cos(th), c + r * math.sin(th)))
    m = Image.new('L', (T2, T2), 0)
    ImageDraw.Draw(m).polygon(pts, fill=255)
    rd = 0.99 * R
    disc = Image.new('L', (T2, T2), 0)
    ImageDraw.Draw(disc).ellipse([c - rd, c - rd, c + rd, c + rd], fill=255)
    m = ImageChops.multiply(m, disc)
    if SS > 1:
        m = m.resize((T, T), Image.LANCZOS)
    m = m.filter(ImageFilter.GaussianBlur(T * 0.005))
    out = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    out.paste(Image.new('RGBA', (T, T), C_CORNER + (255,)), (0, 0), m)
    return out


@lru_cache(maxsize=12)
def _eye_sheet(size: int, phase_key: int) -> Image.Image:
    """眼部：瞳仁 / 虹膜 / 白细环 / 淡紫环 / 眼白 / 柔光 + 45° 高光。

    四层各按自己的相位缩放（原版 CSS 里 45 / 90 / 180ms 错相），
    所以呼吸相位必须进缓存键，否则就成了整体一起缩放。
    """
    T = max(8, int(size))
    phase = (phase_key % 24) / 24.0
    p_s = _eye_progress(phase, 0.0)
    p_3 = _eye_progress(phase, 45.0)
    p_2 = _eye_progress(phase, 90.0)
    p_1 = _eye_progress(phase, 180.0)

    r_s = SCLERA_R * (0.985 - 0.075 * p_s)
    r_p = PERI_R * (1.0 - 0.10 * p_3)
    r_w = WHITE_R * (1.0 - 0.13 * p_2)
    r_i = IRIS_R * (1.0 - 0.13 * p_2)
    r_r = RING_R * (1.0 - 0.15 * p_1)
    r_u = PUPIL_R * (1.0 - 0.15 * p_1)
    r_h = r_s * (SCLERA_HALO_R / SCLERA_R)

    e = 0.0025
    thin = 0.0015
    raw = [
        (0.000, C_PUPIL, 255),
        (r_u, C_PUPIL, 255),
        (r_u + e, C_IRIS, 255),
        (r_r - thin, C_IRIS, 255),
        (r_r, C_RING_TINT, 255),     # 瞳仁外那道极细白描线（别做纯白，会变成一圈亮环）
        (r_r + thin, C_IRIS, 255),
        (r_i, C_IRIS, 255),
        (r_i + thin, C_SCLERA, 255), # 白细环：只有半像素宽
        (r_w, C_SCLERA, 255),
        (r_w + e, C_PERI, 255),      # 淡紫蓝环
        (r_p, C_PERI, 255),
        (r_p + e, C_SCLERA, 255),    # 眼白
        (r_s, C_SCLERA, 255),
        (r_s + e, C_SCLERA, 62),     # 眼白外的柔光
        (r_s + (r_h - r_s) * 0.34, C_SCLERA, 32),
        (r_s + (r_h - r_s) * 0.66, C_SCLERA, 11),
        (r_h, C_SCLERA, 0),
    ]
    sheet = _flat_stack(T, [(_rt(f), c, a) for f, c, a in raw], n=200)

    # 高光：柔光 + 实心圆斑，跟着虹膜那层一起缩放
    k2 = 1.0 - 0.13 * p_2
    hx = T / 2.0 + HILITE_P[0] * k2 * OUTER_R * T
    hy = T / 2.0 + HILITE_P[1] * k2 * OUTER_R * T
    hr = HILITE_R * k2 * OUTER_R * T
    hhr = HILITE_HALO_R * k2 * OUTER_R * T
    side = max(6, int(round(hhr * 2)))
    hl = Image.new('RGBA', (side, side), (0, 0, 0, 0))
    hd = ImageDraw.Draw(hl)
    hc = side / 2.0
    for i in range(28, 0, -1):
        k = i / 28.0
        _, a = _stops_at(_HILITE_HALO, k)
        if a <= 0:
            continue
        rr = hc * k
        hd.ellipse([hc - rr, hc - rr, hc + rr, hc + rr], fill=C_HILITE + (a,))
    hd.ellipse([hc - hr, hc - hr, hc + hr, hc + hr], fill=C_HILITE + (255,))
    hl = hl.filter(ImageFilter.GaussianBlur(max(0.5, hr * 0.10)))
    sheet.alpha_composite(hl, (int(round(hx - hc)), int(round(hy - hc))))
    return sheet


@lru_cache(maxsize=48)
def _lid_mask(size: int, lid_key: int, brow_key: int) -> Image.Image:
    """上眼睑裁切曲线：近乎平的一条线，中间微微下凸。

    brow_key = 0 时是「往下压」（眨眼 / 专注半闭）；非 0 时是「往上拱」（压眉）。
    原版用 clip-path 而不是盖一层色块，所以眼白、虹膜、高光会一起被裁掉，
    露出来的就是蓝盘上的暗角——这才是 Fairy 眯眼时的样子。

    弧度量取自原版 SVG：底边是 Q80 90 的二次曲线，从 (0,80) 到 (160,80)，
    中点只比两端低 5 个单位——**很平**。之前把这 5 单位读成了 30 单位，
    于是在 lid=0.5 时中间被深深咬掉一块、两侧留两只白耳朵；那是把「快闭上的
    那一帧留下的月牙」当成了眼睑本身的弧度。真实模型是：这条近乎平的边随
    lid 整体下移，睁开时整条边在眼白之上（不裁），闭合时整条边压到眼白之下。
    """
    T = max(8, int(size))
    lid = max(0.0, min(1.0, lid_key / 1000.0))
    if lid <= 0.001 and brow_key == 0:
        return Image.new('L', (T, T), 255)
    u = T / 160.0
    if brow_key == 0:
        y0, sag = 14.0 + 132.0 * lid, 6.0      # 中线下凸 6 单位（原版 5）
    else:
        y0, sag = 50.0 + brow_key * 0.5, -18.0  # 压眉：中间抬高、两侧压低（原版 Q80 30 的弧）
    pts = []
    for i in range(41):
        x = 20.0 + 120.0 * i / 40.0
        y = y0 + sag * (1.0 - ((x - 80.0) / 80.0) ** 2)
        pts.append((x * u, y * u))
    m = Image.new('L', (T, T), 0)
    ImageDraw.Draw(m).polygon(pts + [(140 * u, T), (20 * u, T)], fill=255)
    return m.filter(ImageFilter.GaussianBlur(max(0.3, T * 0.0018)))


@lru_cache(maxsize=6)
def _scan_layer(size: int) -> Image.Image:
    """CRT 扫描线：4 单位一格、1 单位一条，压在整只眼上做质感。"""
    T = max(8, int(size))
    u = T / 160.0
    layer = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    step = max(2.0, 4.0 * u)
    h = max(1.0, 1.0 * u)
    y = 10.0 * u
    while y < 156.0 * u:
        d.rectangle([12 * u, y, 148 * u, y + h - 1], fill=C_SCAN + (8,))
        y += step
    c = T / 2.0
    r = 0.99 * OUTER_R * T
    disc = Image.new('L', (T, T), 0)
    ImageDraw.Draw(disc).ellipse([c - r, c - r, c + r, c + r], fill=255)
    layer.putalpha(ImageChops.multiply(layer.getchannel('A'), disc))
    return layer


def _pulse_env(q: float) -> float:
    """涟漪透明度包络：0→.72→.52→.19→0（原版关键帧比值）。"""
    knots = ((0.0, 0.0), (0.05, 0.72), (0.12, 0.52), (0.20, 0.19), (0.27, 0.0), (1.0, 0.0))
    q = q % 1.0
    for i in range(1, len(knots)):
        t1, v1 = knots[i]
        if q <= t1:
            t0, v0 = knots[i - 1]
            k = 0.0 if t1 <= t0 else (q - t0) / (t1 - t0)
            return v0 + (v1 - v0) * k
    return 0.0


def _pulse_layer(size: int, state: str, q: float) -> Image.Image | None:
    """涟漪：五条同心描边从眼白外扩出去。

    它们同圆心，所以五条描边可以合成一条径向剖面，一次画完，
    不用叠五层半透明图层。
    """
    env = _pulse_env(q)
    if env <= 0.01:
        return None
    T = max(8, int(size))
    # 原版涟漪圆心半径 52/68 = 0.765R，起点整个在蓝盘里面，扩出去时已经淡没了。
    # 这里改从眼白外沿（0.74R）扩到 1.34R，正好落在图标框看得见的范围里。
    qc = min(1.0, (q % 1.0) / 0.27)
    f0 = 0.96 + 0.44 * qc
    s = f0 / PULSE_R
    col = _blend(_glow_rgb(state), (244, 253, 255), 0.55)
    pairs = ((13.0, .05), (10.4, .06), (7.8, .08), (5.2, .10), (2.9, .09))
    span = (6.5 / 68.0) * s
    stops = [(0.0, col, 0)]
    N = 30
    for i in range(N + 1):
        f = f0 - span + 2 * span * i / N
        keep = 1.0
        for w, a in pairs:
            if abs(f - f0) <= (w / 68.0) * s * 0.5:
                keep *= (1.0 - a)
        stops.append((_rt(f), col, int(round(255 * (1.0 - keep) * min(1.0, env * 1.30)))))
    stops.append((1.0, col, 0))
    return _flat_stack(T, stops, n=120)


def _glitch_layer(layer: Image.Image, progress: float) -> Image.Image:
    """花屏：把画面切成 2~4 条横带，各自横向错位。

    原版是「底图保留 + 几条错位的克隆」，所以这里在底图上叠错位条带，
    而不是整块替换——替换会在边上挖出缺口，看起来像掉了块图。
    """
    T = layer.size[0]
    rnd = random.Random(int(progress * 997) * 37 + 11)
    n = rnd.randint(2, 4)
    cuts = sorted(rnd.sample(range(int(T * 0.06), int(T * 0.94)), n - 1)) if n > 1 else []
    edges = [0] + cuts + [T]
    out = layer.copy()
    for i in range(len(edges) - 1):
        y0, y1 = edges[i], edges[i + 1]
        if y1 - y0 < 2:
            continue
        strip = layer.crop((0, y0, T, y1))
        dx = rnd.choice((-1, 1)) * int(T * rnd.uniform(0.016, 0.055))
        out.paste(strip, (int(dx), y0), strip)
    return out


def _draw_fairy(img: Image.Image, d: ImageDraw.ImageDraw, box, state: str,
                blink_on: bool, us: float, phase: float = 0.0,
                eye_open: float = 1.0, pupil: tuple = (0.0, 0.0),
                rot_deg: float = 0.0, glitch: float = 0.0,
                pulse: float = 1.0, lid: float = 0.0, brow: int = 0) -> None:
    """把 Fairy 压到面板上：涟漪 → 横光 → 蓝盘 → 暗角 → 眼 → 扫描线 → 花屏。

    phase   呼吸相位 0~1（决定四层眼白的缩放）
    rot_deg 睫毛环角度（0~360）
    pulse   涟漪相位 0~1（默认 1 = 已过可见窗口，不画）
    lid     眼睑下压 0~1（0 全开；running 常态 0.8~1.0；眨眼瞬间 1）
    brow    压眉偏移，单位 0.5 个 viewBox 像素，0 表示不压
    """
    x0, y0, size = box
    T = max(8, int(round(size)))
    ox, oy = int(round(x0)), int(round(y0))

    lid = max(lid, 1.0 - max(0.0, min(1.0, eye_open)))

    rings = _pulse_layer(T, state, pulse)
    if rings is not None:
        img.alpha_composite(rings, (ox, oy))
    img.alpha_composite(_streak_layer(T, state), (ox, oy))

    # 主体画在自己的画布上：花屏要连蓝盘带暗角一起错位，只切眼会像贴纸
    fig = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    fig.alpha_composite(_body_layer(T, state, state == STATE_ALARM and not blink_on))

    # 暗角（四瓣眼睑），旋转靠改相位，不重采样
    fig.alpha_composite(_corners_figure(T, rot_deg))

    # 眼：瞳仁 / 虹膜 / 白细环 / 淡紫环 / 眼白 + 高光
    sheet = _eye_sheet(T, int(round(phase * 24))).copy()
    dx = int(round(pupil[0] * 0.020 * T))
    dy = int(round(pupil[1] * 0.020 * T))
    if lid > 0.01 or brow:
        m = _lid_mask(T, int(round(lid * 1000)), int(brow))
        sheet.putalpha(ImageChops.multiply(sheet.getchannel('A'), m))
    if dx or dy:
        moved = Image.new('RGBA', (T, T), (0, 0, 0, 0))
        moved.alpha_composite(sheet, (dx, dy))
        sheet = moved
    fig.alpha_composite(sheet)

    # 扫描线压在最上层
    fig.alpha_composite(_scan_layer(T))

    if glitch > 0.01:
        fig = _glitch_layer(fig, glitch)
    img.alpha_composite(fig, (ox, oy))


# ---------------- 动作：呼吸 / 自转 / 涟漪 / 眨眼 / 花屏 ----------------

def _bezier_y(x: float, x1: float = 0.42, x2: float = 0.22) -> float:
    """cubic-bezier(x1, 0, x2, 1) 的 y(x)，二分求参（和浏览器缓动同一条曲线）。"""
    x = max(0.0, min(1.0, x))
    lo, hi = 0.0, 1.0
    for _ in range(14):
        t = (lo + hi) / 2.0
        xt = 3 * (1 - t) ** 2 * t * x1 + 3 * (1 - t) * t * t * x2 + t ** 3
        if xt < x:
            lo = t
        else:
            hi = t
    t = (lo + hi) / 2.0
    return 3 * (1 - t) * t * t + t ** 3


def _eye_progress(phase: float, lead_ms: float = 0.0) -> float:
    """某个眼层在呼吸相位上的进度 0~1（0 舒展 / 1 收到底）。

    lead_ms 是原版给内层加的时间前置量：越往里越早收缩，
    像一圈一圈往内塌，不是整块一起缩。
    """
    p = ((phase + lead_ms / (BREATH_SEC * 1000.0)) % 1.0 + 1.0) % 1.0
    tri = p * 2.0 if p <= 0.5 else 2.0 - p * 2.0
    return _bezier_y(tri)


class FairyPose:
    """原版 Fairy 的动作状态机（纯时间驱动，可复现、可离线烘焙）。

    连续动作：呼吸（1.44s）、睫毛环自转（15s）、涟漪（4s）。
    事件动作：眨眼（5~11s 一次，0.24s）、花屏（16~38s 一次）、偶发闪断。
    状态差异：running 半闭（原版 thinking）、warn 压眉（comforting）、
    alarm 睁满 + 花屏加密 + 辉光呼吸。
    """

    BLINK_GAP = (5.0, 11.0)
    BLINK_DUR = 0.24
    BLINK_STREAK_P = 0.18
    GLITCH_GAP = (16.0, 38.0)
    GLITCH_DUR = 0.24
    FLICKER_GAP = (6.0, 15.0)

    _GLITCH_K = {STATE_IDLE: 1.0, STATE_RUNNING: 1.4,
                 STATE_WARN: 0.8, STATE_ALARM: 0.35}
    # 涟漪周期随状态收紧：越急转得越快，这是「节奏」在传信息
    _PULSE_SEC = {STATE_IDLE: 4.0, STATE_RUNNING: 3.0,
                  STATE_WARN: 2.4, STATE_ALARM: 1.6}

    def __init__(self, seed: int | None = None):
        self._rnd = random.Random(seed)
        self._t0 = None
        self._state = None
        self._blink_at = 0.0
        self._blink_t = -1.0
        self._blink_left = 0
        self._glitch_at = 0.0
        self._glitch_t = -1.0

    def _reset(self, now, state):
        k = self._GLITCH_K.get(state, 1.0)
        self._blink_t = -1.0
        self._blink_left = 0
        self._glitch_t = -1.0
        self._blink_at = now + self._rnd.uniform(*self.BLINK_GAP)
        self._glitch_at = now + self._rnd.uniform(self.GLITCH_GAP[0] * k,
                                                 self.GLITCH_GAP[1] * k)

    def busy_hint(self, now: float) -> bool:
        """马上要眨眼 / 正在眨眼或花屏：窗口层据此临时提帧率。

        眨眼只有 0.24 秒，100ms 一帧根本拍不到过程，看起来就只是「卡一下」。
        """
        if self._blink_t >= 0 or self._glitch_t >= 0:
            return True
        if 0.0 <= self._blink_at - now < 0.35:
            return True
        return 0.0 <= self._glitch_at - now < 0.25

    def pose(self, now: float, state: str = STATE_IDLE) -> dict:
        if self._t0 is None:
            self._t0 = now
            self._state = state
            self._reset(now, state)
        elif state != self._state:
            self._state = state
            self._reset(now, state)

        t = now - self._t0
        breath = (t % BREATH_SEC) / BREATH_SEC
        rot = (t / ROT_SEC * 360.0) % 360.0
        period = self._PULSE_SEC.get(state, PULSE_SEC)
        pulse = (t % period) / period

        # ---- 眨眼：0→1→0，闭得比睁得快 ----
        if self._blink_t < 0 and now >= self._blink_at:
            self._blink_t = now
            self._blink_left = 1 + (1 if self._rnd.random() < self.BLINK_STREAK_P else 0)
        lid = 0.0
        if self._blink_t >= 0:
            p = (now - self._blink_t) / self.BLINK_DUR
            if p >= 1.0:
                self._blink_left -= 1
                if self._blink_left > 0:
                    self._blink_t = now
                    p = 0.0
                else:
                    self._blink_t = -1.0
                    self._blink_at = now + self._rnd.uniform(*self.BLINK_GAP)
            if self._blink_t >= 0:
                p = max(0.0, min(1.0, (now - self._blink_t) / self.BLINK_DUR))
                lid = math.sin(math.pi * p) ** 0.8

        # ---- 状态眼睑 ----
        brow = 0
        b = _eye_progress(breath)
        if state == STATE_RUNNING:
            lid = max(lid, 0.16 + 0.10 * b)        # thinking：半闭且轻轻脉动
        elif state == STATE_WARN:
            brow = int(round(-16 + 32 * b))         # comforting：压眉 ±8

        # ---- 花屏：0.24 秒 ----
        glitch = 0.0
        if self._glitch_t < 0 and now >= self._glitch_at:
            self._glitch_t = now
        if self._glitch_t >= 0:
            q = (now - self._glitch_t) / self.GLITCH_DUR
            if q >= 1.0:
                self._glitch_t = -1.0
                k = self._GLITCH_K.get(state, 1.0)
                self._glitch_at = now + self._rnd.uniform(self.GLITCH_GAP[0] * k,
                                                         self.GLITCH_GAP[1] * k)
            else:
                glitch = 0.35 + 0.65 * math.sin(math.pi * min(1.0, q * 1.05))

        return {
            'phase': breath,
            'rot_deg': rot,
            'pulse': pulse,
            'lid': lid,
            'brow': brow,
            'glitch': glitch,
            'eye_open': 1.0 - lid,
            'pupil': (0.0, 0.0),
            'busy': self.busy_hint(now),
        }

# ---------------- 形象：传统灯柱 ----------------

def _draw_classic(d: ImageDraw.ImageDraw, box, state: str, blink_on: bool, us: float) -> None:
    x0, y0, size = box
    cx = x0 + size / 2
    r = size * 0.138
    gap = size * 0.25
    cy = y0 + size * 0.5
    order = (STATE_ALARM, STATE_WARN, STATE_RUNNING)
    ys = [cy - gap, cy, cy + gap]

    # 灯柱外壳（整体在形象区内垂直居中）
    d.rounded_rectangle(
        [cx - r * 1.45, ys[0] - r * 1.4, cx + r * 1.45, ys[2] + r * 1.4],
        radius=round(r * 0.5), fill=(24, 27, 32, 255), outline=(58, 64, 74, 255),
        width=max(1, round(1.5 * us)),
    )

    for key, y in zip(order, ys):
        c = STATE_COLORS[key]
        on = (state == key)
        if on and key == STATE_ALARM and not blink_on:
            on = False
        if on:
            d.ellipse([cx - r * 1.55, y - r * 1.55, cx + r * 1.55, y + r * 1.55],
                      fill=_rgba(c, 46))
            d.ellipse([cx - r, y - r, cx + r, y + r], fill=_rgba(c))
            d.ellipse([cx - r * 0.62, y - r * 0.62, cx + r * 0.62, y + r * 0.62],
                      fill=(255, 255, 255, 46))
        else:
            d.ellipse([cx - r, y - r, cx + r, y + r], fill=_rgba(_shade(c, 0.22)))
        d.ellipse([cx - r, y - r, cx + r, y + r], outline=(64, 70, 82, 255),
                  width=max(1, round(1.2 * us)))

    # 刻度线
    for i in (0, 1):
        yy = (ys[i] + ys[i + 1]) / 2
        d.line([cx - r * 0.6, yy, cx + r * 0.6, yy], fill=(58, 64, 74, 255),
               width=max(1, round(1.8 * us)))


# ---------------- 整块面板 ----------------

def render_panel(*, scale: float = 1.0, style: str = 'fairy', state: str = STATE_IDLE,
                 title: str = '', app_name: str = '', elapsed: str = '',
                 detail: str = '', stats: str = '', blink_on: bool = True,
                 muted: bool = False, phase: float = 0.0, eye_open: float = 1.0,
                 pupil: tuple = (0.0, 0.0), rot_deg: float = 0.0,
                 glitch: float = 0.0, pulse: float = 1.0,
                 lid: float = 0.0, brow: int = 0) -> Image.Image:
    """渲染整块面板，返回面板尺寸的 RGBA 图。

    phase   0~1 呼吸相位，驱动四层眼白错相缩放；静态截图传 0 即可。
    rot_deg 睫毛环（四片暗角）的角度。
    pulse   0~1 涟漪相位，1 表示已过可见窗口（不画）。
    lid     眼睑下压 0~1，眨眼与「专注半闭」都靠它。
    eye_open 与 lid 互补的旧写法，仍支持（lid = 1 - eye_open）。
    brow    压眉偏移，单位 0.5 个 viewBox 像素，0 表示不压。
    glitch  0~1 花屏强度，0 表示不花。
    """
    s = clamp_scale(scale)
    W, H = panel_size(s)
    ss = 2 if W >= 150 else 3     # 2 倍超采样足够，3 倍纯浪费 CPU
    w, h = W * ss, H * ss
    u = s * ss                       # 1 个「基准像素」对应的绘制像素

    img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)

    edge = _EDGE.get(state, _EDGE[STATE_IDLE])
    if state == STATE_ALARM and not blink_on:
        edge = (120, 44, 44, 255)
    d.rounded_rectangle([0, 0, w - 1, h - 1], radius=round(15 * u),
                        fill=_BG, outline=edge, width=max(1, round(1.6 * u)))

    icon = round(ICON_BASE * u)
    box = (round((w - icon) / 2), round(4 * u), icon)
    if style == 'classic':
        _draw_classic(d, box, state, blink_on, u)
    else:
        _draw_fairy(img, d, box, state, blink_on, u, phase,
                    eye_open=eye_open, pupil=pupil, rot_deg=rot_deg, glitch=glitch,
                    pulse=pulse, lid=lid, brow=brow)

    cx = w / 2
    base = STATE_COLORS.get(state, STATE_COLORS[STATE_IDLE])
    lit = blink_on or state != STATE_ALARM

    # 状态标题
    if state == STATE_ALARM:
        title_col = _rgba(_shade((255, 96, 96), 1.0 if lit else 0.55))
    elif state == STATE_WARN:
        title_col = _rgba((255, 190, 76))
    elif state == STATE_RUNNING:
        title_col = _rgba((126, 232, 172))
    else:
        title_col = _rgba((236, 240, 246))
    d.text((cx, round(184 * u)), title or '', font=_font(round(17 * u), 'bold'),
           fill=title_col, anchor='ma')

    # 应用名
    d.text((cx, round(210 * u)), app_name or '',
           font=_font(round(11.5 * u), 'regular'), fill=_rgba((176, 184, 196)), anchor='ma')

    # 耗时
    if elapsed:
        d.text((cx, round(229 * u)), elapsed, font=_font(round(10 * u), 'light'),
               fill=_rgba((124, 132, 146)), anchor='ma')

    # 详情（最多两行）
    if detail:
        f_detail = _font(round(10 * u), 'regular')
        max_w = w - 18 * u
        for i, line in enumerate(_wrap(detail, f_detail, max_w, 2)):
            d.text((cx, round((247 + i * 14.5) * u)), line, font=f_detail,
                   fill=_rgba((156, 164, 176)), anchor='ma')

    # 底部统计
    if stats:
        txt = stats if not muted else stats + '  ·  静音'
        d.text((cx, round(284 * u)), txt, font=_font(round(9 * u), 'light'),
               fill=_rgba((110, 118, 130)), anchor='ma')

    # 极小尺寸时底色描边会显脏，统一按最终尺寸缩一次，顺带抗锯齿
    return img.resize((W, H), Image.LANCZOS)
