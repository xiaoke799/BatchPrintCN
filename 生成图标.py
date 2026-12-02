# -*- coding: utf-8 -*-
"""生成 app/icon.ico（程序图标）。

为什么用脚本画而不是塞一张网图：
  1. 16×16 是最挑人的尺寸——标题栏、任务栏小图标都用它，
     手画的位图缩到 16px 基本糊成一团，脚本可以在 4 倍画布上画完再降采样，
     每个尺寸单独渲染，小尺寸还能单独调（比如细线直接省掉）；
  2. 换个配色/改个形状只要改几行，不用找设计源文件；
  3. 图标是程序的一部分，跟着代码一起进版本库，来路清楚。

画法：在 4 倍画布上用「超采样 + LANCZOS 降采样」拿到干净的边缘，
然后每个尺寸单独生成，一起写进 .ico。

用法：
    python 生成图标.py                 # 生成到 app/icon.ico（用默认方案）
    python 生成图标.py --预览           # 把所有候选拼成一张对比图，方便挑
    python 生成图标.py --方案 C         # 指定方案
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parent
ICON_PATH = BASE / "app" / "icon.ico"
PREVIEW_PATH = BASE / "data" / "output" / "图标候选.png"

# .ico 里要放的尺寸：16 给标题栏，32 给任务栏，48/64 给资源管理器，
# 128/256 给大图标视图和「关于」对话框
ICO_SIZES = [16, 24, 32, 48, 64, 128, 256]

# 配色跟着界面主题的强调色走（见 app/config.py 的 THEMES["浅色"]["accent"]）
BLUE_TOP = (79, 142, 247)
BLUE_BOTTOM = (29, 78, 216)
BLUE_FLAT = (37, 99, 235)
WHITE = (255, 255, 255)

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",   # 微软雅黑 Bold
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\simsun.ttc",
]


def load_font(size: int) -> ImageFont.FreeTypeFont:
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


# ------------------------------------------------------------------ 基础零件
def _supersample() -> int:
    return 4


def make_tile(size: int) -> Image.Image:
    """蓝色圆角方块底（带一点竖向渐变，纯平色在浅色桌面上会显得发灰）。"""
    ss = _supersample()
    n = size * ss
    grad = Image.new("RGBA", (n, n))
    d = ImageDraw.Draw(grad)
    for y in range(n):
        t = y / max(n - 1, 1)
        c = tuple(int(BLUE_TOP[i] + (BLUE_BOTTOM[i] - BLUE_TOP[i]) * t) for i in range(3))
        d.line([(0, y), (n, y)], fill=c + (255,))
    mask = Image.new("L", (n, n), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, n - 1, n - 1],
                                           radius=int(n * 0.225), fill=255)
    out = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    out.paste(grad, (0, 0), mask)
    return out


def layer(n: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    """要画半透明的东西得单独画一层再 alpha_composite，ImageDraw 直接画是覆盖不是混合。"""
    im = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    return im, ImageDraw.Draw(im)


def sheet(d: ImageDraw.ImageDraw, box, radius: int, fill):
    d.rounded_rectangle(box, radius=radius, fill=fill)


def text_lines(d: ImageDraw.ImageDraw, x0, x1, ys, width, color):
    for y in ys:
        d.rounded_rectangle([x0, y, x1, y + width], radius=width // 2, fill=color)


# ------------------------------------------------------------------ 方案 A：打印机 + 叠纸
def design_a(size: int) -> Image.Image:
    """最通用的一版：一台打印机，上面吐出一张纸，后面还压着两张——「批量」的意思。

    机身用浅冷灰（不是纯白）、纸用纯白：两者都是白的话在蓝色底上会糊成一块，
    分不出「哪张是纸、哪块是机器」。
    """
    ss = _supersample()
    img = make_tile(size)
    n = size * ss
    u = n / 512.0                      # 以 512 为设计基准
    body_grey = (232, 238, 247)

    def px(*vals):
        return [v * u for v in vals]

    # 后面压着的两张纸（半透明白，暗示「还有很多张」）。
    # 错位量特意给到 30（512 基准），太小了在 16/24px 下就糊成一张纸，看不出是「一叠」。
    lay, d = layer(n)
    sheet(d, px(208, 62, 380, 236), int(18 * u), (255, 255, 255, 110))
    sheet(d, px(178, 86, 350, 260), int(18 * u), (255, 255, 255, 158))
    img.alpha_composite(lay)

    # 正面那张纸
    lay, d = layer(n)
    sheet(d, px(148, 110, 320, 284), int(18 * u), WHITE + (255,))
    img.alpha_composite(lay)

    # 纸上的字（用底色蓝，比灰线精神）
    lay, d = layer(n)
    text_lines(d, *px(176, 292), [148 * u, 182 * u, 216 * u], int(16 * u), BLUE_FLAT + (235,))
    text_lines(d, *px(176, 250), [250 * u], int(16 * u), BLUE_FLAT + (150,))
    img.alpha_composite(lay)

    # 打印机机身（浅冷灰）
    lay, d = layer(n)
    sheet(d, px(74, 252, 438, 404), int(36 * u), body_grey + (255,))
    img.alpha_composite(lay)

    # 进纸口的槽：机身顶边一道细蓝线，纸就是从这儿进去的
    lay, d = layer(n)
    sheet(d, px(104, 250, 408, 266), int(8 * u), BLUE_BOTTOM + (255,))
    img.alpha_composite(lay)

    # 吐出来的那张纸：白色、比机身亮，而且**往下探出机身**，一眼看出是「正在出纸」
    lay, d = layer(n)
    sheet(d, px(166, 316, 346, 424), int(14 * u), WHITE + (255,))
    text_lines(d, *px(192, 320), [342 * u, 370 * u], int(15 * u), BLUE_FLAT + (185,))
    img.alpha_composite(lay)

    # 电源指示灯
    lay, d = layer(n)
    d.ellipse(px(102, 290, 128, 316), fill=BLUE_FLAT + (255,))
    img.alpha_composite(lay)

    return img.resize((size, size), Image.LANCZOS)


# ------------------------------------------------------------------ 方案 B：叠纸 + 印
def design_b(size: int) -> Image.Image:
    """延续现在这版的意思（纸 + 印字），但把「印」放进纸里、把叠纸做清楚。"""
    ss = _supersample()
    img = make_tile(size)
    n = size * ss
    u = n / 512.0

    def px(*vals):
        return [v * u for v in vals]

    lay, d = layer(n)
    sheet(d, px(168, 92, 392, 340), int(20 * u), (255, 255, 255, 100))
    sheet(d, px(140, 118, 364, 366), int(20 * u), (255, 255, 255, 150))
    img.alpha_composite(lay)

    lay, d = layer(n)
    sheet(d, px(112, 144, 336, 392), int(20 * u), WHITE + (255,))
    img.alpha_composite(lay)

    # 「印」字：底色蓝，居中偏上
    lay, d = layer(n)
    font = load_font(int(170 * u))
    box = d.textbbox((0, 0), "印", font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    d.text(((n - tw) / 2 - box[0], (n - th) / 2 - box[1] - 18 * u), "印",
           font=font, fill=BLUE_FLAT + (255,))
    img.alpha_composite(lay)

    # 下面两道线，像打印出来的正文
    lay, d = layer(n)
    text_lines(d, *px(150, 298), [348 * u], int(15 * u), BLUE_FLAT + (150,))
    text_lines(d, *px(150, 250), [374 * u], int(15 * u), BLUE_FLAT + (110,))
    img.alpha_composite(lay)

    return img.resize((size, size), Image.LANCZOS)


# ------------------------------------------------------------------ 方案 C：极简叠纸
def design_c(size: int) -> Image.Image:
    """三张错位的纸，最前面一张有字。元素最少，16px 下最不容易糊。"""
    ss = _supersample()
    img = make_tile(size)
    n = size * ss
    u = n / 512.0

    def px(*vals):
        return [v * u for v in vals]

    for i, (x0, y0, alpha) in enumerate([(190, 96, 90), (160, 122, 140)]):
        lay, d = layer(n)
        sheet(d, px(x0, y0, x0 + 224, y0 + 268), int(20 * u), (255, 255, 255, alpha))
        img.alpha_composite(lay)

    lay, d = layer(n)
    sheet(d, px(130, 148, 354, 416), int(20 * u), WHITE + (255,))
    img.alpha_composite(lay)

    lay, d = layer(n)
    text_lines(d, *px(172, 312), [200 * u, 240 * u, 280 * u], int(19 * u), BLUE_FLAT + (240,))
    text_lines(d, *px(172, 268), [320 * u], int(19 * u), BLUE_FLAT + (150,))
    img.alpha_composite(lay)

    return img.resize((size, size), Image.LANCZOS)


# ------------------------------------------------------------------ 方案 D：剪影打印机
def design_d(size: int) -> Image.Image:
    """最「重」的一版：打印机做成实心剪影，对比度最高，16px 最清楚。"""
    ss = _supersample()
    img = make_tile(size)
    n = size * ss
    u = n / 512.0

    def px(*vals):
        return [v * u for v in vals]

    # 吐出来的纸
    lay, d = layer(n)
    sheet(d, px(158, 96, 354, 268), int(16 * u), WHITE + (255,))
    img.alpha_composite(lay)

    # 机身（实心白，整体压下去）
    lay, d = layer(n)
    sheet(d, px(64, 236, 448, 424), int(40 * u), WHITE + (255,))
    img.alpha_composite(lay)

    # 机身里的「槽」用底色画，形成负形
    lay, d = layer(n)
    sheet(d, px(150, 236, 362, 268), int(12 * u), BLUE_BOTTOM + (255,))
    # 出纸口的纸
    sheet(d, px(176, 296, 336, 392), int(12 * u), BLUE_FLAT + (255,))
    text_lines(d, *px(200, 312), [322 * u, 350 * u], int(13 * u), WHITE + (235,))
    img.alpha_composite(lay)

    lay, d = layer(n)
    d.ellipse(px(96, 380, 122, 406), fill=BLUE_FLAT + (255,))
    img.alpha_composite(lay)

    return img.resize((size, size), Image.LANCZOS)


DESIGNS = {"A": ("打印机 + 叠纸", design_a),
           "B": ("叠纸 + 印字", design_b),
           "C": ("极简叠纸", design_c),
           "D": ("剪影打印机", design_d)}


# ------------------------------------------------------------------ 输出
def render_ico(design: str, path: Path) -> None:
    """写 .ico。

    用 256 的主图 + sizes 列表交给 Pillow 缩放（它内部用 LANCZOS），
    而不是各尺寸单独 append —— ICO 存盘不认 append_images，
    那样会拿列表里的第一张（16px）去放大到 256，糊成一片。
    """
    fn = DESIGNS[design][1]
    master = fn(max(ICO_SIZES))
    master.save(path, format="ICO", sizes=[(s, s) for s in ICO_SIZES])
    got = sorted(Image.open(path).info.get("sizes", []))
    print(f"已生成 {path}")
    print(f"  方案 {design}  {DESIGNS[design][0]}")
    print(f"  内含尺寸 {[s[0] for s in got]}  （{path.stat().st_size} 字节）")


def render_preview(path: Path) -> None:
    """对比图：每行一个方案，先放大看细节，再并排看 16/24/32/48 的实际效果。"""
    big = 160
    smalls = [16, 24, 32, 48, 64]
    pad = 16
    row_h = max(big, max(smalls)) + pad
    width = big + pad * 3 + sum(smalls) + pad * len(smalls) + 40
    height = row_h * len(DESIGNS) + pad * (len(DESIGNS) + 1)

    sheet_img = Image.new("RGBA", (width, height), (244, 246, 250, 255))
    d = ImageDraw.Draw(sheet_img)
    font = load_font(18)
    small_font = load_font(13)

    y = pad
    for key, (label, fn) in DESIGNS.items():
        d.text((pad, y + 4), f"{key}  {label}", font=font, fill=(31, 41, 55, 255))
        x = pad
        # 160 的大图
        d.rounded_rectangle([x, y + 30, x + big, y + 30 + big], radius=12,
                            fill=(255, 255, 255, 255), outline=(226, 232, 240, 255))
        sheet_img.alpha_composite(fn(big), (x, y + 30))
        x += big + pad * 2
        # 各实际尺寸
        for s in smalls:
            sheet_img.alpha_composite(fn(s), (x, y + 30 + (big - s) // 2))
            d.text((x, y + 30 + big + 4), f"{s}px", font=small_font, fill=(107, 114, 128, 255))
            x += s + pad
        y += row_h + pad

    sheet_img.convert("RGB").save(path)
    print(f"对比图已生成 {path}  {sheet_img.size}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--方案", default="A", choices=list(DESIGNS))
    ap.add_argument("--预览", action="store_true", help="只出对比图，不覆盖 icon.ico")
    args = ap.parse_args()

    if args.预览:
        render_preview(PREVIEW_PATH)
        return
    render_preview(PREVIEW_PATH)
    render_ico(args.方案, ICON_PATH)


if __name__ == "__main__":
    main()
