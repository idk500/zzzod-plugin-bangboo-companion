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
DOZE_SEC = 5.5           # 待机打盹：闭→半睁一个来回
DOZE_ROUNDS = 1.5        # 打盹几轮后睡沉（1.5 轮正好停在「闭到底」那一刻）
SLEEP_FADE = 2.6         # 最后一点力气用完，眼睑慢慢沉到底用多久
SLEEP_LID = 0.94         # 睡着的眼睑下压（不闭死，留一条细缝才看得出还活着）
SNOW_BURST = 1.30        # 异常雪花：每隔这么久来一次强雪花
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


# 整只眼的配色板：待机保留原版蓝，其余状态整体换色。
# 红混蓝会变粉紫，每个状态直接给一套调好的颜色，色相明确、暗部不
# 发灰。没有列出的状态（运行中）走 STATE_IDLE 那一套。
_PALETTE = {
    STATE_IDLE: {                     # 原版蓝：待机打盹 / 运行干活都用它
        'rim': C_DISC_RIM, 'disc_hi': (52, 68, 214), 'disc_mid': (47, 58, 198),
        'disc_lo': (43, 52, 180), 'corner': C_CORNER, 'sclera': C_SCLERA,
        'peri': C_PERI, 'iris': C_IRIS, 'pupil': C_PUPIL, 'ring': C_RING_TINT,
        'glow': (96, 124, 236),
    },
    STATE_WARN: {                     # 琥珀：注意、要你确认
        'rim': (255, 246, 222), 'disc_hi': (226, 160, 44), 'disc_mid': (196, 132, 32),
        'disc_lo': (154, 100, 22), 'corner': (98, 62, 16), 'sclera': (248, 240, 226),
        'peri': (238, 202, 138), 'iris': (200, 134, 30), 'pupil': (92, 58, 14),
        'ring': (222, 168, 70), 'glow': (255, 176, 32),
    },
    STATE_ALARM: {                    # 血红：出事了
        'rim': (255, 232, 232), 'disc_hi': (208, 52, 62), 'disc_mid': (176, 36, 48),
        'disc_lo': (132, 26, 36), 'corner': (76, 14, 22), 'sclera': (250, 230, 232),
        'peri': (232, 152, 158), 'iris': (204, 54, 64), 'pupil': (88, 18, 26),
        'ring': (226, 120, 126), 'glow': (255, 78, 78),
    },
}


def _palette(state: str) -> dict:
    return _PALETTE.get(state, _PALETTE[STATE_IDLE])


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
    pal = _palette(state)
    k = 0.72 if dim else 1.0
    # 辉光用色板里的 glow（比盘面亮一档），磁盘本体整套换色
    soft = _blend(pal['glow'], (150, 160, 180), 0.26)
    hi = pal['disc_hi']
    mid = pal['disc_mid']
    lo = pal['disc_lo']
    rim = pal['rim']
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
    g = _blend(_palette(state)['glow'], (200, 240, 255), 0.45)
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


def _corners_figure(size: int, rot_deg: float = 0.0,
                    color: tuple = C_CORNER) -> Image.Image:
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
    out.paste(Image.new('RGBA', (T, T), tuple(color) + (255,)), (0, 0), m)
    return out


@lru_cache(maxsize=64)
def _eye_sheet(size: int, phase_key: int, state: str = STATE_IDLE) -> Image.Image:
    """眼部：瞳仁 / 虹膜 / 白细环 / 淡紫环 / 眼白 / 柔光 + 45° 高光。

    四层各按自己的相位缩放（原版 CSS 里 45 / 90 / 180ms 错相），
    所以呼吸相位必须进缓存键，否则就成了整体一起缩放。
    """
    T = max(8, int(size))
    pal = _palette(state)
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
    c_pupil, c_iris, c_ring = pal['pupil'], pal['iris'], pal['ring']
    c_sclera, c_peri = pal['sclera'], pal['peri']
    raw = [
        (0.000, c_pupil, 255),
        (r_u, c_pupil, 255),
        (r_u + e, c_iris, 255),
        (r_r - thin, c_iris, 255),
        (r_r, c_ring, 255),           # 瞳仁外那道极细描线（别做纯白，会变成一圈亮环）
        (r_r + thin, c_iris, 255),
        (r_i, c_iris, 255),
        (r_i + thin, c_sclera, 255),  # 白细环：只有半像素宽
        (r_w, c_sclera, 255),
        (r_w + e, c_peri, 255),       # 淡紫蓝环
        (r_p, c_peri, 255),
        (r_p + e, c_sclera, 255),     # 眼白
        (r_s, c_sclera, 255),
        (r_s + e, c_sclera, 62),      # 眼白外的柔光
        (r_s + (r_h - r_s) * 0.34, c_sclera, 32),
        (r_s + (r_h - r_s) * 0.66, c_sclera, 11),
        (r_h, c_sclera, 0),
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


@lru_cache(maxsize=96)
def _lid_mask(size: int, lid_key: int, brow_key: int, kind: int = 0) -> Image.Image:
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
    if lid <= 0.001 and brow_key == 0 and kind == 0:
        return Image.new('L', (T, T), 255)
    u = T / 160.0
    if kind == 2:
        # 愤怒 / 痛苦：上下眼睑一起挤，眼白压成一条上扬的缝。
        # 原版没有下眼睑，这里为了表情单独加一条——只压上面的话眼睛还是圆的，
        # 读不出「生气」。
        yt0 = 34.0 + 58.0 * lid
        yt_gain = 18.0 + 14.0 * lid
        yb0 = 92.0 - 4.0 * (1.0 - lid)
        yb_gain = 12.0
        top, bot = [], []
        for i in range(41):
            x = 20.0 + 120.0 * i / 40.0
            t = min(1.0, abs(x - 80.0) / 46.0)
            yt = yt0 + yt_gain * t * t
            yb = max(yb0 + yb_gain * t * t, yt + 3.0)
            top.append((x * u, yt * u))
            bot.append((x * u, yb * u))
        m = Image.new('L', (T, T), 0)
        ImageDraw.Draw(m).polygon(top + bot[::-1], fill=255)
        return m.filter(ImageFilter.GaussianBlur(max(0.3, T * 0.0018)))
    if brow_key:
        # 担心 / 皱眉：中间保持、两侧下垂（sag 为正 = 两侧压得更多）。
        # 原版 comforting 用的是 Q80 30 的上拱弧，但那条弧按眼白宽度折算后
        # 只在中间抬起、两侧几乎不动，实机比例下根本看不出表情，所以反过来做。
        y0, sag = (46.0 + brow_key * 0.5) + 132.0 * lid, 18.0
    else:
        y0, sag = 14.0 + 132.0 * lid, 6.0       # 中线下凸 6 单位（原版 5）
    # 抛物线按**眼白半径**铺开（不是整个 160 画框）：否则 sag 只在画框两端才吃满，
    # 落在眼白里的那一段几乎看不出弧度，表情就白做了。
    pts = []
    for i in range(41):
        x = 20.0 + 120.0 * i / 40.0
        t = min(1.0, abs(x - 80.0) / 46.0)
        y = y0 + sag * (1.0 - t * t)
        pts.append((x * u, y * u))
    m = Image.new('L', (T, T), 0)
    ImageDraw.Draw(m).polygon(pts + [(140 * u, T), (20 * u, T)], fill=255)
    return m.filter(ImageFilter.GaussianBlur(max(0.3, T * 0.0018)))


@lru_cache(maxsize=32)
def _lid_seam(size: int, lid_key: int, state: str = STATE_IDLE) -> Image.Image:
    """闭眼缝：上下眼睑合上时那道浅浅的接缝线。

    眼睑压到 0.78 以后眼白就被裁光了，画面只剩蓝盘和四瓣暗角——看不出
    「眼睛闭着」，倒像盘面空了一块。所以补一条沿眼中心的浅弧（就是动漫
    里画闭眼的那一笔），随下压量淡入、变长、略微下沉。
    """
    T = max(8, int(size))
    u = T / 160.0
    lid = max(0.0, min(1.0, lid_key / 1000.0))
    # 眼白在 lid≈0.845 就被完全裁掉了（y0 = 14+132·lid 超过眼白下沿 126）。
    # 缝必须等到那之后才淡入，否则会出现「残余月牙 + 中间一道缝」两条弧并存。
    k = (lid - 0.845) / 0.10
    if k <= 0.002:
        return Image.new('RGBA', (T, T), (0, 0, 0, 0))
    k = min(1.0, k)
    pal = _palette(state)
    half = 39.0 * (0.50 + 0.50 * k)     # 越闭越长：眼睑从中间往两边合拢
    y = 78.0 + 7.0 * k                  # 闭到底时缝略微下沉
    sag = 4.2 * k
    wmax = 1.85 * k                     # 中间最粗、两端收尖（梭形，才像眼睑不像划线）
    col = _blend(pal['corner'], pal['sclera'], 0.60)
    top, bot = [], []
    n = 36
    for i in range(n + 1):
        x = -half + 2.0 * half * i / n
        yc = y + sag * (x / half) ** 2
        w = wmax * math.sqrt(max(0.0, 1.0 - (x / half) ** 2))
        top.append(((80.0 + x) * u, (yc - w) * u))
        bot.append(((80.0 + x) * u, (yc + w) * u))
    img = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    ImageDraw.Draw(img).polygon(top + bot[::-1], fill=tuple(col) + (255,))
    return img.filter(ImageFilter.GaussianBlur(max(0.35, T * 0.0016)))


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
    col = _blend(_palette(state)['glow'], (244, 253, 255), 0.55)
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


@lru_cache(maxsize=8)
def _snow_tiles(size: int) -> tuple:
    """四张预生成的雪花噪点（白噪点做 alpha），按帧轮换就成了闪烁。

    噪点按 T/3 生成再 NEAREST 放大：块状更像素化，更像「信号丢失」，
    也比逐像素生成快得多。
    """
    T = max(8, int(size))
    h = max(18, T // 2)
    tiles = []
    for k in range(4):
        noise = Image.effect_noise((h, h), 120).resize((T, T), Image.NEAREST)
        # 128 是直流分量：掐掉一半以下、剩下的拉开对比，雪花才是稀疏亮点
        alpha = noise.point(lambda v: 0 if v < 132 else min(255, int((v - 132) * 7)))
        tile = Image.new('RGBA', (T, T), (255, 255, 255, 255))
        tile.putalpha(alpha)
        tiles.append(tile)
        del k
    return tuple(tiles)


def _snow_layer(size: int, tick: int, strength: float) -> Image.Image | None:
    """雪花：强度越大越白、越糊；tick 每帧变一次，噪点就跳一格。"""
    if strength <= 0.01:
        return None
    T = max(8, int(size))
    tile = _snow_tiles(T)[int(tick) % 4]
    if strength >= 0.995:
        return tile
    out = tile.copy()
    out.putalpha(tile.getchannel('A').point(lambda v: int(v * strength)))
    return out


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
                pulse: float = 1.0, lid: float = 0.0, brow: int = 0,
                exp: int = 0, shake: tuple = (0.0, 0.0),
                snow: float = 0.0, tick: int = 0) -> None:
    """把 Fairy 压到面板上：涟漪 → 横光 → 蓝盘 → 暗角 → 眼 → 扫描线 → 花屏。

    phase   呼吸相位 0~1（决定四层眼白的缩放）
    rot_deg 睫毛环角度（0~360）
    pulse   涟漪相位 0~1（默认 1 = 已过可见窗口，不画）
    lid     眼睑下压 0~1（0 全开；running 常态 0.2 左右；眨眼瞬间 1）
    brow    压眉偏移，单位 0.5 个 viewBox 像素，0 表示不压
    exp     表情：0 = 平，1 = 担心（压眉），2 = 愤怒（上下睑挤成缝）
    shake   整体抖动偏移，单位是形象区边长的比例（alarm 用来发抖）
    snow    雪花强度 0~1（alarm 用来模拟信号丢失），tick 决定噪点换哪一张
    """
    x0, y0, size = box
    T = max(8, int(round(size)))
    ox, oy = int(round(x0)), int(round(y0))

    lid = max(lid, 1.0 - max(0.0, min(1.0, eye_open)))
    pal = _palette(state)

    rings = _pulse_layer(T, state, pulse)
    if rings is not None:
        img.alpha_composite(rings, (ox, oy))
    img.alpha_composite(_streak_layer(T, state), (ox, oy))

    # 主体画在自己的画布上：花屏要连圆盘带暗角一起错位，只切眼会像贴纸
    fig = Image.new('RGBA', (T, T), (0, 0, 0, 0))
    fig.alpha_composite(_body_layer(T, state, state == STATE_ALARM and not blink_on))

    # 暗角（四瓣眼睑），旋转靠改相位，不重采样
    fig.alpha_composite(_corners_figure(T, rot_deg, pal['corner']))

    # 眼：瞳仁 / 虹膜 / 白细环 / 淡紫环 / 眼白 + 高光
    sheet = _eye_sheet(T, int(round(phase * 24)), state).copy()
    dx = int(round(pupil[0] * 0.020 * T))
    dy = int(round(pupil[1] * 0.020 * T))
    if lid > 0.01 or brow or exp:
        m = _lid_mask(T, int(round(lid * 1000)), int(brow), int(exp))
        sheet.putalpha(ImageChops.multiply(sheet.getchannel('A'), m))
    if dx or dy:
        moved = Image.new('RGBA', (T, T), (0, 0, 0, 0))
        moved.alpha_composite(sheet, (dx, dy))
        sheet = moved
    fig.alpha_composite(sheet)

    # 闭眼缝：眼白被裁光后靠这道浅弧读出「眼睛是闭着的」
    if lid > 0.62:
        fig.alpha_composite(_lid_seam(T, int(round(lid * 1000)), state))

    # 扫描线压在最上层
    fig.alpha_composite(_scan_layer(T))

    if glitch > 0.01:
        fig = _glitch_layer(fig, glitch)

    flakes = _snow_layer(T, tick, snow)
    if flakes is not None:
        # 乘上图自身的 alpha：雪花只在圆盘/辉光上闪，方框角落不会脏
        flakes.putalpha(ImageChops.multiply(flakes.getchannel('A'),
                                            fig.getchannel('A')))
        fig.alpha_composite(flakes)

    sx = int(round(shake[0] * T))
    sy = int(round(shake[1] * T))
    img.alpha_composite(fig, (ox + sx, oy + sy) if (sx or sy) else (ox, oy))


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
        self._idle_since = 0.0
        self._sleep_at = None           # 睡沉那一刻的 (呼吸相位, 睫毛环角度)
        self._blink_at = 0.0
        self._blink_t = -1.0
        self._blink_left = 0
        self._glitch_at = 0.0
        self._glitch_t = -1.0

    def _reset(self, now, state):
        k = self._GLITCH_K.get(state, 1.0)
        self._idle_since = now          # 每次进/换状态都重新开始计「打盹了多久」
        self._sleep_at = None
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

        # ---- 待机：先打盹，再睡沉 ----
        # 睡沉后所有动作冻结（相位停在睡着那一刻），窗口层据此把帧率降到
        # 1.2 秒一次且不再重绘——待机时几乎不占 CPU，这就是「节能」。
        doze_t = now - self._idle_since
        dz = doze_t - DOZE_SEC * DOZE_ROUNDS
        if state == STATE_IDLE and dz >= SLEEP_FADE:
            # 相位也一起冻结在睡着那一刻：只冻结 lid 是不够的——breath 和 rot
            # 仍在随时间走，窗口层的 key 就会每帧都判成「变了」而重绘，
            # 节能等于白做。
            if self._sleep_at is None:
                self._sleep_at = (breath, rot)
            ph, rt = self._sleep_at
            return {
                'phase': ph, 'rot_deg': rt, 'pulse': 1.0,
                'lid': SLEEP_LID, 'brow': 0, 'exp': 0,
                'shake': (0.0, 0.0), 'snow': 0.0, 'glitch': 0.0,
                'eye_open': 1.0 - SLEEP_LID, 'pupil': (0.0, 0.0),
                'busy': False, 'sleep': True,
            }

        # ---- 眨眼：0→1→0，闭得比睁得快 ----
        # 打盹结束后的「沉下去」阶段不再眨眼：那时眼睛已经眯到 0.88 以上，
        # 眨一下会瞬间闭合又弹回，看着像抽搐。
        if dz <= 0.0 and self._blink_t < 0 and now >= self._blink_at:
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

        # ---- 状态表情 ----
        brow = 0
        exp = 0
        shake = (0.0, 0.0)
        snow = 0.0
        tear = 0.0
        b = _eye_progress(breath)
        if state == STATE_IDLE:
            # 打盹：闭眼 → 半睁，慢慢来回；停在下限的时间更久（眯着打瞌睡）
            if dz > 0.0:
                # 打盹结束正好停在「闭到底」那一刻，之后只用 fade 单调沉到底。
                # 这里必须冻结打盹相位：若继续跟着 z 走，lid 会 0.88→0.83→0.94
                # 地来回抖，看着像「闭了又睁」。
                k = min(1.0, dz / SLEEP_FADE)
                lid = max(lid, 0.88 * (1.0 - k) + SLEEP_LID * k)
            else:
                z = (0.5 - 0.5 * math.cos(2.0 * math.pi * (doze_t % DOZE_SEC) / DOZE_SEC)) ** 1.6
                lid = max(lid, 0.50 + 0.38 * z)
        elif state == STATE_WARN:
            exp = 1                                 # 担心：眉头来回皱（-2~+16）
            brow = int(round(-2 + 18 * b))
        elif state == STATE_ALARM:
            exp = 2                                 # 愤怒：上下眼睑挤成一条缝
            lid = max(lid, 0.34 + 0.08 * b)
            amp = 0.0040 + 0.0030 * (1.0 - b)
            shake = (amp * math.sin(now * 21.4),
                     amp * math.sin(now * 33.1 + 1.1))
            # 雪花：底噪 + 每 1.3 秒一次强雪花（信号丢失）
            ph = (now % SNOW_BURST) / SNOW_BURST
            burst = 0.0
            if ph < 0.13:
                burst = 0.58 * (1.0 - abs(ph / 0.13 - 0.5) * 2.0)
            snow = min(0.80, 0.05 + 0.04 * abs(math.sin(now * 17.0)) + burst)
            if burst > 0.25:
                tear = burst * 0.75                  # 强雪花时整块画面撕一下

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
        if tear > 0.01:
            glitch = max(glitch, tear)

        return {
            'phase': breath,
            'rot_deg': rot,
            'pulse': pulse,
            'lid': lid,
            'brow': brow,
            'exp': exp,
            'shake': shake,
            'snow': snow,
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
                 lid: float = 0.0, brow: int = 0, exp: int = 0,
                 shake: tuple = (0.0, 0.0), snow: float = 0.0,
                 tick: int = 0) -> Image.Image:
    """渲染整块面板，返回面板尺寸的 RGBA 图。

    phase   0~1 呼吸相位，驱动四层眼白错相缩放；静态截图传 0 即可。
    rot_deg 睫毛环（四片暗角）的角度。
    pulse   0~1 涟漪相位，1 表示已过可见窗口（不画）。
    lid     眼睑下压 0~1，眨眼与「专注半闭」都靠它。
    eye_open 与 lid 互补的旧写法，仍支持（lid = 1 - eye_open）。
    brow    压眉偏移，单位 0.5 个 viewBox 像素，0 表示不压。
    glitch  0~1 花屏强度，0 表示不花。
    exp     表情：0 平 / 1 担心 / 2 愤怒（上下睑挤成缝）。
    shake   整体抖动偏移（形象区边长的比例），alarm 用来发抖。
    snow    雪花强度 0~1，模拟信号丢失；tick 是噪点轮换计数。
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
                    pulse=pulse, lid=lid, brow=brow, exp=exp, shake=shake,
                    snow=snow, tick=tick)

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
