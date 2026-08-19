"""生成 Chrome 扩展的图标 PNG。

    uv run python scripts/make_extension_icons.py

**为什么手写 PNG 编码**：项目里没有 Pillow，而为了四张纯色几何图标去加一个图像
依赖不值当。PNG 的最小合法形式很简单 —— 签名 + IHDR + IDAT（zlib 压过的扫描行，
每行前面一个 filter 字节 0）+ IEND，六十行就能写完。

图标本身是「蓝底 + 白房子」。**4 倍超采样再降采样**是必须的：16px 那张不做抗锯齿
的话，屋顶斜边会碎成一格一格的台阶，在工具栏上看起来像坏图。
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

OUT_DIR = Path(__file__).parent.parent / "apps" / "extension" / "icons"
SIZES = (16, 32, 48, 128)
SS = 4  # 超采样倍数

BG = (37, 99, 235)  # #2563eb
FG = (255, 255, 255)

Pixel = tuple[int, int, int, int]


def _shade(x: float, y: float, size: float) -> Pixel:
    """单点着色。坐标已归一化到 [0, size)。"""
    unit = size / 16.0  # 以 16 格为设计栅格，各尺寸下比例一致

    # ── 圆角底：四角之外留透明
    radius = 3.2 * unit
    cx = min(max(x, radius), size - radius)
    cy = min(max(y, radius), size - radius)
    if (x - cx) ** 2 + (y - cy) ** 2 > radius**2:
        return (0, 0, 0, 0)

    # ── 白房子：屋顶三角 + 屋身矩形
    apex_y, eave_y, base_y = 3.4 * unit, 8.0 * unit, 12.6 * unit
    half = 5.0 * unit
    mid = size / 2

    if apex_y <= y <= eave_y:
        # 三角形在这一行的半宽随高度线性增长
        span = half * (y - apex_y) / (eave_y - apex_y)
        if abs(x - mid) <= span:
            return (*FG, 255)
    if eave_y <= y <= base_y and abs(x - mid) <= 3.5 * unit:
        # 门洞：从底边向上开一个缺口，让房子在 16px 下仍能认出来
        if y >= base_y - 3.0 * unit and abs(x - mid) <= 1.2 * unit:
            return (*BG, 255)
        return (*FG, 255)

    return (*BG, 255)


def _render(size: int) -> bytes:
    """超采样渲染 → 每像素 RGBA。"""
    rows: list[bytes] = []
    for y in range(size):
        row = bytearray()
        for x in range(size):
            r = g = b = a = 0
            for sy in range(SS):
                for sx in range(SS):
                    px = _shade((x * SS + sx + 0.5) / SS, (y * SS + sy + 0.5) / SS, float(size))
                    # 按 alpha 加权累计颜色 —— 直接平均会让透明区的黑色渗进边缘。
                    r += px[0] * px[3]
                    g += px[1] * px[3]
                    b += px[2] * px[3]
                    a += px[3]
            n = SS * SS
            row += bytes((r // a, g // a, b // a, a // n)) if a else bytes(4)
        rows.append(bytes(row))
    return b"".join(b"\x00" + row for row in rows)


def _chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def write_png(path: Path, size: int) -> None:
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8bit RGBA
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(_render(size), 9))
        + _chunk(b"IEND", b"")
    )


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for size in SIZES:
        path = OUT_DIR / f"icon{size}.png"
        write_png(path, size)
        print(f"{path.relative_to(Path.cwd())}  {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()
