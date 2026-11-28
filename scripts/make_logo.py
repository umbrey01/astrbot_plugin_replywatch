"""生成插件图标 logo.png。

设计：深色圆角底 + 亮绿盾牌 + 三条不同高度的柱状条（象征观测与指标）。
不放文字，保证在 48px 的小尺寸下仍然可辨识。
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

SIZE = 512
BG = (31, 41, 55)          # 深灰蓝
ACCENT = (74, 222, 128)    # 亮绿
DARK = (15, 23, 42)        # 近似黑，用于盾牌内的柱条

OUT = Path(__file__).resolve().parent.parent / "logo.png"


def rounded_bg(img: Image.Image) -> None:
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([(0, 0), (SIZE - 1, SIZE - 1)], radius=104, fill=BG)


def shield(draw: ImageDraw.ImageDraw) -> None:
    """五边形盾牌，顶点略作圆滑。"""
    cx = SIZE // 2
    top = 108
    shoulder = 172
    waist = 330
    tip = 418
    half = 132

    points = [
        (cx - half, top),
        (cx + half, top),
        (cx + half, waist - 40),
        (cx, tip),
        (cx - half, waist - 40),
    ]
    draw.polygon(points, fill=ACCENT)

    # 顶部圆角补丁，避免尖角显得生硬
    draw.rounded_rectangle(
        [(cx - half, top), (cx + half, shoulder)],
        radius=34,
        fill=ACCENT,
    )


def bars(draw: ImageDraw.ImageDraw) -> None:
    """盾牌内部三根柱状条，高度递增。"""
    base_y = 344
    widths = 34
    gap = 26
    heights = [58, 92, 126]
    total = len(heights) * widths + (len(heights) - 1) * gap
    start_x = (SIZE - total) // 2

    x = start_x
    for h in heights:
        draw.rounded_rectangle(
            [(x, base_y - h), (x + widths, base_y)],
            radius=8,
            fill=DARK,
        )
        x += widths + gap


def main() -> None:
    img = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))
    rounded_bg(img)

    draw = ImageDraw.Draw(img)
    shield(draw)
    bars(draw)

    img.save(OUT, "PNG")
    print(f"已生成 {OUT}  ({OUT.stat().st_size / 1024:.1f} KB)")

    # 顺带输出一张小尺寸预览，便于确认缩放后可辨识
    small = img.resize((64, 64), Image.LANCZOS)
    preview = OUT.with_name("logo_preview_64.png")
    small.save(preview, "PNG")
    print(f"已生成预览 {preview}")


if __name__ == "__main__":
    main()
