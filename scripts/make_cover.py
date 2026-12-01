# -*- coding: utf-8 -*-
"""生成运行指示器封面：600x376（市场卡片 300x188 的 2x）。

版式照抄同批插件（disc_cleanup / inventory_scan / nightly 那一套）：
左侧两行英文大写标题（白 + 主题色）+ 一行中文副标题 + 描边胶囊标签，右侧主视觉。

卡片自己会在左下角压暗并写上插件名（one_dragon_qt/widgets/plugin_card.py），
所以副标题与胶囊不要压到最后 40px 以内。

主视觉直接用插件本体的 Fairy 渲染，封面与实机看到的是同一只。
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / 'bangboo_companion' / 'assets' / 'ui' / 'cover.png'
sys.path.insert(0, str(REPO))

W, H = 600, 376
SS = 3                          # 超采样倍数

ACCENT = (86, 158, 255)         # Fairy 蓝（鸢尾蓝提亮，深底上够亮）
GRAY = (168, 185, 190)
WHITE = (240, 246, 247)

FAIRY_CX, FAIRY_CY = 452, 172   # 主视觉中心
FAIRY_DISC = 224                # 盘面直径
FAIRY_LID = 0.12                # 眼睑轻压：醒着、专注，不是发呆

ARIAL = r"C:\Windows\Fonts\arialbd.ttf"
MSYH = r"C:\Windows\Fonts\msyhbd.ttc"


def _font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except Exception:
        return ImageFont.load_default()


def _radial(w: int, h: int, cx: float, cy: float, radius: float,
            power: float = 2.0) -> np.ndarray:
    """以 (cx, cy) 为中心的径向衰减遮罩，返回 0~1 的 float 数组。"""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / max(1.0, radius)
    return np.clip(1.0 - d, 0.0, 1.0) ** power


def _background(w: int, h: int, cx: float, cy: float) -> Image.Image:
    """深蓝底 + Fairy 身后的主题光 + 两道淡环 + 扫描线 + 暗角。"""
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    top = np.array((10, 13, 20), dtype=np.float32)
    mid = np.array((15, 20, 33), dtype=np.float32)
    low = np.array((7, 9, 15), dtype=np.float32)
    ramp = np.clip(yy / 0.60, 0.0, 1.0)
    base = top * (1 - ramp) + mid * ramp
    ramp2 = np.clip((yy - 0.60) / 0.40, 0.0, 1.0)
    base = base * (1 - ramp2) + low * ramp2
    base = np.repeat(base[:, None, :], w, axis=1).astype(np.float32)

    # 主光：Fairy 身后一团蓝
    a = (_radial(w, h, cx, cy, 400 * w / W, 2.2) * 0.46)[..., None]
    base = base * (1 - a) + np.array(ACCENT, dtype=np.float32) * a
    # 副光：左下角一点冷色，别让左半张死黑
    a2 = (_radial(w, h, -40 * w / W, h * 1.05, 520 * w / W, 1.8) * 0.5)[..., None]
    base = base * (1 - a2) + np.array((48, 62, 140), dtype=np.float32) * a2

    img = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8), 'RGB').convert('RGBA')
    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))   # 半透明装饰必须画在独立层再合成
    d = ImageDraw.Draw(layer)
    # 主视觉外两道淡环，和面板上的光环同一种语言
    for rad, alpha, wid in ((146, 92, 1.8), (172, 34, 1.3)):
        r = rad * w / W
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ACCENT + (alpha,),
                  width=max(1, round(wid * w / W)))
    # 扫描线：Fairy 的屏幕质感，2x 下才看得出来
    step = max(2, round(4 * w / W))
    for y in range(0, h, step):
        d.line([(0, y), (w, y)], fill=(255, 255, 255, 6))

    img = Image.alpha_composite(img, layer)

    vig = 1.0 - 0.5 * _radial(w, h, w * 0.56, h * 0.44, w * 0.92, 1.5)
    arr = np.asarray(img.convert('RGB'), dtype=np.float32) * vig[..., None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), 'RGB').convert('RGBA')


def _fairy(size: int, lid: float) -> Image.Image:
    """用插件本体的绘制函数生成 Fairy 形象（透明底）。"""
    from bangboo_companion.panel_render import _draw_fairy

    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    _draw_fairy(img, ImageDraw.Draw(img), (0, 0, size), 'idle', True, 1.0, lid=lid)
    return img


def _hero(w: int, h: int, cx: float, cy: float, disc: float) -> Image.Image:
    """右侧主视觉：Fairy + 外发光，画在整幅透明层上。"""
    size = int(round(disc / 0.72))          # 盘面只占形象区的 0.72
    fig = _fairy(size, FAIRY_LID)
    layer = Image.new('RGBA', (w, h), (0, 0, 0, 0))

    a = fig.getchannel('A').filter(ImageFilter.GaussianBlur(int(26 * w / W)))
    glow = Image.new('RGBA', fig.size, ACCENT + (255,))
    glow.putalpha(a.point(lambda v: int(v * 0.55)))
    layer.alpha_composite(glow, (int(cx - size / 2), int(cy - size / 2)))
    layer.alpha_composite(fig, (int(round(cx - size / 2)), int(round(cy - size / 2))))
    return layer


def build() -> None:
    w, h = W * SS, H * SS
    u = w / W
    scx, scy = FAIRY_CX * u, FAIRY_CY * u

    img = _background(w, h, scx, scy)
    img.alpha_composite(_hero(w, h, scx, scy, FAIRY_DISC * u))
    img = img.convert('RGB').resize((W, H), Image.LANCZOS)

    d = ImageDraw.Draw(img)
    f_title = _font(ARIAL, 44)
    f_sub = _font(MSYH, 22)
    f_badge = _font(MSYH, 17)

    x0 = 42
    d.text((x0, 62), "BANGBOO", font=f_title, fill=WHITE)
    d.text((x0, 110), "COMPANION", font=f_title, fill=ACCENT)
    d.text((x0 + 1, 168), "一条龙跑起来就亮灯", font=f_sub, fill=GRAY)

    def badge(x: int, y: int, text: str) -> int:
        pad_x, pad_y = 11, 6
        tw = d.textlength(text, font=f_badge)
        box = [x, y, x + tw + pad_x * 2, y + 17 + pad_y * 2]
        d.rounded_rectangle(box, radius=9, outline=ACCENT, width=2)
        d.text((x + pad_x, y + pad_y - 1), text, font=f_badge, fill=ACCENT)
        return int(box[2])

    bx = badge(x0, 210, "三色状态")
    badge(bx + 14, 210, "红灯应答")

    img.save(OUT, optimize=True)
    print('cover saved:', OUT, img.size, OUT.stat().st_size, 'bytes')


if __name__ == '__main__':
    build()
