"""Reproducible branding asset generator for EchoMap.

Uses Pillow when available, otherwise falls back to a pure-stdlib PNG encoder
(`zlib` + `struct`) with 2x supersampling anti-aliasing and analytical SDF
rendering so it runs with zero external dependencies.

Palette:
  - Background slate: #0F172A
  - Topology grid:    #1E293B
  - Radar waves:      #00D4FF / #0EA5E9
  - Presence glow:    #38BDF8 / #22D3EE
"""

from __future__ import annotations

import math
from pathlib import Path
import struct
import zlib

try:
    from PIL import Image  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - stdlib fallback used when Pillow is absent
    Image = None  # type: ignore[assignment]

Color = tuple[int, int, int, int]

BG_SLATE = (15, 23, 42, 255)        # #0F172A
GRID_SLATE = (30, 41, 59, 255)      # #1E293B
WALL_SLATE = (71, 85, 105, 255)     # #475569
WALL_BRIGHT = (148, 163, 184, 255)  # #94A3B8
CYAN_RADAR = (0, 212, 255, 255)     # #00D4FF
SKY_RADAR = (14, 165, 233, 255)     # #0EA5E9
GLOW_SKY = (56, 189, 248, 255)      # #38BDF8
CORE_CYAN = (34, 211, 238, 255)     # #22D3EE
TEXT_WHITE = (241, 245, 249, 255)   # #F1F5F9


def _clamp01(v: float) -> float:
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


class Canvas:
    """Fast RGBA framebuffer with analytical SDF primitives & 2x downsampling."""

    def __init__(self, width: int, height: int, bg: Color = BG_SLATE) -> None:
        self.width = int(width)
        self.height = int(height)
        row = bytes(bg) * self.width
        self.buf = bytearray(row * self.height)

    def _blend_px(self, x: int, y: int, r: int, g: int, b: int, a: float) -> None:
        if a <= 0.0 or x < 0 or y < 0 or x >= self.width or y >= self.height:
            return
        idx = (y * self.width + x) * 4
        if a >= 0.999:
            self.buf[idx] = r
            self.buf[idx + 1] = g
            self.buf[idx + 2] = b
            self.buf[idx + 3] = 255
            return
        inv = 1.0 - a
        self.buf[idx] = int(self.buf[idx] * inv + r * a + 0.5)
        self.buf[idx + 1] = int(self.buf[idx + 1] * inv + g * a + 0.5)
        self.buf[idx + 2] = int(self.buf[idx + 2] * inv + b * a + 0.5)
        self.buf[idx + 3] = 255

    def fill_rect(self, x0: int, y0: int, x1: int, y1: int, color: Color) -> None:
        r, g, b, alpha = color
        a = alpha / 255.0
        sx = max(0, x0)
        sy = max(0, y0)
        ex = min(self.width, x1)
        ey = min(self.height, y1)
        for y in range(sy, ey):
            for x in range(sx, ex):
                self._blend_px(x, y, r, g, b, a)

    def draw_grid(self, step: int, color: Color = GRID_SLATE, thickness: int = 1) -> None:
        r, g, b, alpha = color
        a = alpha / 255.0
        for gx in range(step, self.width, step):
            for dx in range(thickness):
                x = gx + dx
                if 0 <= x < self.width:
                    for y in range(self.height):
                        self._blend_px(x, y, r, g, b, a)
        for gy in range(step, self.height, step):
            for dy in range(thickness):
                y = gy + dy
                if 0 <= y < self.height:
                    for x in range(self.width):
                        self._blend_px(x, y, r, g, b, a)

    def draw_segment(
        self,
        p0: tuple[float, float],
        p1: tuple[float, float],
        thickness: float,
        color: Color,
    ) -> None:
        x0, y0 = p0
        x1, y1 = p1
        half_w = thickness * 0.5
        pad = half_w + 1.5
        sx = max(0, int(math.floor(min(x0, x1) - pad)))
        ex = min(self.width, int(math.ceil(max(x0, x1) + pad)) + 1)
        sy = max(0, int(math.floor(min(y0, y1) - pad)))
        ey = min(self.height, int(math.ceil(max(y0, y1) + pad)) + 1)

        vx = x1 - x0
        vy = y1 - y0
        len_sq = vx * vx + vy * vy
        r, g, b, alpha = color
        base_a = alpha / 255.0

        for y in range(sy, ey):
            py = y + 0.5
            for x in range(sx, ex):
                px = x + 0.5
                if len_sq <= 1e-9:
                    dist = math.hypot(px - x0, py - y0)
                else:
                    t = _clamp01(((px - x0) * vx + (py - y0) * vy) / len_sq)
                    dist = math.hypot(px - (x0 + t * vx), py - (y0 + t * vy))
                cov = _clamp01(half_w + 0.7 - dist)
                if cov > 0.0:
                    self._blend_px(x, y, r, g, b, base_a * cov)

    def draw_circle(
        self,
        center: tuple[float, float],
        radius: float,
        color: Color,
    ) -> None:
        cx, cy = center
        pad = radius + 1.5
        sx = max(0, int(math.floor(cx - pad)))
        ex = min(self.width, int(math.ceil(cx + pad)) + 1)
        sy = max(0, int(math.floor(cy - pad)))
        ey = min(self.height, int(math.ceil(cy + pad)) + 1)
        r, g, b, alpha = color
        base_a = alpha / 255.0

        for y in range(sy, ey):
            dy = (y + 0.5) - cy
            for x in range(sx, ex):
                dist = math.hypot((x + 0.5) - cx, dy)
                cov = _clamp01(radius + 0.7 - dist)
                if cov > 0.0:
                    self._blend_px(x, y, r, g, b, base_a * cov)

    def draw_ring(
        self,
        center: tuple[float, float],
        radius: float,
        thickness: float,
        color: Color,
        *,
        angle_range: tuple[float, float] | None = None,
    ) -> None:
        cx, cy = center
        half_w = thickness * 0.5
        pad = radius + half_w + 1.5
        sx = max(0, int(math.floor(cx - pad)))
        ex = min(self.width, int(math.ceil(cx + pad)) + 1)
        sy = max(0, int(math.floor(cy - pad)))
        ey = min(self.height, int(math.ceil(cy + pad)) + 1)
        r, g, b, alpha = color
        base_a = alpha / 255.0

        for y in range(sy, ey):
            dy = (y + 0.5) - cy
            for x in range(sx, ex):
                dx = (x + 0.5) - cx
                dist = abs(math.hypot(dx, dy) - radius)
                cov = _clamp01(half_w + 0.7 - dist)
                if cov <= 0.0:
                    continue
                if angle_range is not None:
                    ang = math.atan2(dy, dx)
                    a0, a1 = angle_range
                    # Normalize angle difference cleanly around circle.
                    ang_norm = (ang - a0) % (2.0 * math.pi)
                    span = (a1 - a0) % (2.0 * math.pi)
                    if span > 0.0 and ang_norm > span:
                        continue
                self._blend_px(x, y, r, g, b, base_a * cov)

    def draw_radial_glow(
        self,
        center: tuple[float, float],
        radius: float,
        color: Color,
        peak_alpha: float = 0.65,
    ) -> None:
        cx, cy = center
        sx = max(0, int(math.floor(cx - radius)))
        ex = min(self.width, int(math.ceil(cx + radius)) + 1)
        sy = max(0, int(math.floor(cy - radius)))
        ey = min(self.height, int(math.ceil(cy + radius)) + 1)
        r, g, b, _ = color

        for y in range(sy, ey):
            dy = (y + 0.5) - cy
            for x in range(sx, ex):
                d = math.hypot((x + 0.5) - cx, dy)
                if d < radius:
                    t = 1.0 - (d / radius)
                    a = peak_alpha * (t * t)
                    self._blend_px(x, y, r, g, b, a)

    def downsample_2x(self) -> Canvas:
        """Downsample a 2x supersampled canvas cleanly using 2x2 box filtering."""
        out_w = self.width // 2
        out_h = self.height // 2
        out = Canvas(out_w, out_h)
        src = self.buf
        dst = out.buf
        stride = self.width * 4
        for y in range(out_h):
            sy = y * 2
            row0 = sy * stride
            row1 = (sy + 1) * stride
            for x in range(out_w):
                sx = x * 8
                i00 = row0 + sx
                i10 = i00 + 4
                i01 = row1 + sx
                i11 = i01 + 4
                di = (y * out_w + x) * 4
                dst[di] = (src[i00] + src[i10] + src[i01] + src[i11]) >> 2
                dst[di + 1] = (src[i00 + 1] + src[i10 + 1] + src[i01 + 1] + src[i11 + 1]) >> 2
                dst[di + 2] = (src[i00 + 2] + src[i10 + 2] + src[i01 + 2] + src[i11 + 2]) >> 2
                dst[di + 3] = 255
        return out

    def save_png(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if Image is not None:
            img = Image.frombytes("RGBA", (self.width, self.height), bytes(self.buf))
            img.save(path, format="PNG")
            return
        _write_png_stdlib(path, self.width, self.height, self.buf)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _write_png_stdlib(path: Path, width: int, height: int, rgba: bytearray) -> None:
    """Encode an RGBA buffer as a standard PNG file using only zlib + struct."""
    row_bytes = width * 4
    raw = bytearray((row_bytes + 1) * height)
    for y in range(height):
        dst_off = y * (row_bytes + 1)
        raw[dst_off] = 0  # Filter type None
        src_off = y * row_bytes
        raw[dst_off + 1 : dst_off + 1 + row_bytes] = rgba[src_off : src_off + row_bytes]

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    png_bytes = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )
    path.write_bytes(png_bytes)


# Vector stroke glyph definitions on normalized [0..1] x [0..1] boxes.
_GLYPHS: dict[str, list[list[tuple[float, float]]]] = {
    "E": [
        [(0.85, 0.08), (0.15, 0.08), (0.15, 0.92), (0.85, 0.92)],
        [(0.15, 0.49), (0.72, 0.49)],
    ],
    "c": [
        [(0.86, 0.42), (0.68, 0.31), (0.35, 0.31), (0.16, 0.46), (0.16, 0.77), (0.35, 0.92), (0.68, 0.92), (0.86, 0.81)],
    ],
    "h": [
        [(0.16, 0.06), (0.16, 0.92)],
        [(0.16, 0.48), (0.36, 0.32), (0.68, 0.32), (0.84, 0.46), (0.84, 0.92)],
    ],
    "o": [
        [(0.50, 0.31), (0.24, 0.37), (0.15, 0.62), (0.24, 0.86), (0.50, 0.92), (0.76, 0.86), (0.85, 0.62), (0.76, 0.37), (0.50, 0.31)],
    ],
    "M": [
        [(0.12, 0.92), (0.12, 0.08), (0.50, 0.58), (0.88, 0.08), (0.88, 0.92)],
    ],
    "a": [
        [(0.22, 0.39), (0.48, 0.31), (0.76, 0.37), (0.84, 0.52), (0.84, 0.92)],
        [(0.84, 0.58), (0.42, 0.58), (0.18, 0.68), (0.18, 0.84), (0.40, 0.92), (0.72, 0.88), (0.84, 0.78)],
    ],
    "p": [
        [(0.16, 0.32), (0.16, 1.16)],
        [(0.16, 0.44), (0.38, 0.31), (0.68, 0.31), (0.85, 0.48), (0.85, 0.75), (0.68, 0.92), (0.38, 0.92), (0.16, 0.79)],
    ],
}


def draw_wordmark(
    canvas: Canvas,
    text: str,
    *,
    x: float,
    y: float,
    height: float,
    stroke: float,
    accent_color: Color = CYAN_RADAR,
    base_color: Color = TEXT_WHITE,
) -> None:
    """Render crisp geometric vector typography for 'EchoMap'."""
    cursor_x = x
    advance = height * 0.58
    narrow_advance = height * 0.54
    wide_advance = height * 0.72

    for idx, ch in enumerate(text):
        strokes = _GLYPHS.get(ch)
        if ch == "M":
            w = height * 0.66
            step = wide_advance
        elif ch in {"E", "h", "o", "p"}:
            w = height * 0.48
            step = advance
        else:
            w = height * 0.45
            step = narrow_advance

        color = accent_color if idx >= 4 else base_color  # Highlight "Map" in cyan.
        if strokes:
            for poly in strokes:
                for i in range(len(poly) - 1):
                    p0 = (cursor_x + poly[i][0] * w, y + poly[i][1] * height)
                    p1 = (cursor_x + poly[i + 1][0] * w, y + poly[i + 1][1] * height)
                    canvas.draw_segment(p0, p1, stroke, color)
        cursor_x += step


def draw_floorplan_radar_emblem(
    canvas: Canvas,
    *,
    cx: float,
    cy: float,
    size: float,
) -> None:
    """Draw the signature EchoMap 2D floorplan + cyan radar rings + presence node."""
    half = size * 0.5
    left = cx - half
    top = cy - half
    right = cx + half
    bottom = cy + half
    stroke_wall = max(2.2, size * 0.045)
    stroke_wave = max(1.8, size * 0.032)

    # Outer floorplan perimeter with doorway cutout on bottom-right.
    wall_segments = [
        ((left, top), (right, top)),
        ((right, top), (right, bottom)),
        ((right, bottom), (cx + size * 0.14, bottom)),
        ((cx - size * 0.12, bottom), (left, bottom)),
        ((left, bottom), (left, top)),
        # Inner partition wall with doorway gap.
        ((cx - size * 0.04, top), (cx - size * 0.04, cy + size * 0.04)),
        ((cx - size * 0.04, cy + size * 0.28), (cx - size * 0.04, bottom)),
    ]
    for p0, p1 in wall_segments:
        canvas.draw_segment(p0, p1, stroke_wall, WALL_BRIGHT)

    # Corner ESP32 / Zigbee anchor nodes.
    anchors = [
        (left, top),
        (right, top),
        (left, bottom),
        (right, bottom),
    ]
    for ax, ay in anchors:
        canvas.draw_circle((ax, ay), size * 0.048, SKY_RADAR)

    # Presence target positioned inside the left room, emitting radar waves.
    px = cx - size * 0.22
    py = cy - size * 0.04
    canvas.draw_radial_glow((px, py), size * 0.42, GLOW_SKY, peak_alpha=0.45)

    for ratio, alpha in ((0.22, 235), (0.37, 175), (0.52, 115)):
        canvas.draw_ring(
            (px, py),
            size * ratio,
            stroke_wave,
            (CYAN_RADAR[0], CYAN_RADAR[1], CYAN_RADAR[2], alpha),
            angle_range=(-0.85, 1.35),
        )

    # Luminous presence core.
    canvas.draw_circle((px, py), size * 0.095, GLOW_SKY)
    canvas.draw_circle((px, py), size * 0.055, CORE_CYAN)


def render_icon(out_path: Path, size: int = 256) -> None:
    """Render 256x256 square icon (emblem only, no micro-text)."""
    scale = 2
    w = size * scale
    c = Canvas(w, w, BG_SLATE)
    c.draw_grid(step=32 * scale, color=GRID_SLATE, thickness=1 * scale)
    c.draw_radial_glow((w * 0.5, w * 0.5), w * 0.45, SKY_RADAR, peak_alpha=0.14)
    draw_floorplan_radar_emblem(c, cx=w * 0.5, cy=w * 0.5, size=w * 0.62)
    c.downsample_2x().save_png(out_path)


def render_addon_logo(out_path: Path, width: int = 250, height: int = 100) -> None:
    """Render 250x100 Add-on logo (emblem left + EchoMap right)."""
    scale = 2
    w, h = width * scale, height * scale
    c = Canvas(w, h, BG_SLATE)
    c.draw_grid(step=20 * scale, color=GRID_SLATE, thickness=1 * scale)
    c.draw_radial_glow((h * 0.55, h * 0.5), h * 0.65, SKY_RADAR, peak_alpha=0.18)
    draw_floorplan_radar_emblem(c, cx=h * 0.56, cy=h * 0.5, size=h * 0.60)
    draw_wordmark(
        c,
        "EchoMap",
        x=h * 1.05,
        y=h * 0.30,
        height=h * 0.40,
        stroke=3.4 * scale,
    )
    c.downsample_2x().save_png(out_path)


def render_brand_logo(out_path: Path, size: int = 256) -> None:
    """Render 256x256 HA integration brand/logo.png (emblem + EchoMap wordmark)."""
    scale = 2
    w = size * scale
    c = Canvas(w, w, BG_SLATE)
    c.draw_grid(step=32 * scale, color=GRID_SLATE, thickness=1 * scale)
    c.draw_radial_glow((w * 0.5, w * 0.39), w * 0.38, SKY_RADAR, peak_alpha=0.18)
    draw_floorplan_radar_emblem(c, cx=w * 0.5, cy=w * 0.38, size=w * 0.46)
    draw_wordmark(
        c,
        "EchoMap",
        x=w * 0.14,
        y=w * 0.72,
        height=w * 0.16,
        stroke=3.2 * scale,
    )
    c.downsample_2x().save_png(out_path)


def render_banner(out_path: Path, width: int = 1200, height: int = 360) -> None:
    """Render 1200x360 GitHub banner with 2D floorplan, radar waves, trajectory & title."""
    scale = 2
    w, h = width * scale, height * scale
    c = Canvas(w, h, BG_SLATE)
    c.draw_grid(step=36 * scale, color=GRID_SLATE, thickness=1 * scale)

    # Stylized 2-room floorplan on the left-to-center region.
    fp_left = w * 0.06
    fp_top = h * 0.15
    fp_right = w * 0.47
    fp_bottom = h * 0.85
    mid_x = w * 0.27
    mid_y = h * 0.50

    c.draw_radial_glow((mid_x - w * 0.04, mid_y), h * 0.55, SKY_RADAR, peak_alpha=0.18)

    walls = [
        ((fp_left, fp_top), (fp_right, fp_top)),
        ((fp_right, fp_top), (fp_right, fp_bottom)),
        ((fp_right, fp_bottom), (fp_left, fp_bottom)),
        ((fp_left, fp_bottom), (fp_left, fp_top)),
        # Partition wall with doorway.
        ((mid_x, fp_top), (mid_x, mid_y - h * 0.08)),
        ((mid_x, mid_y + h * 0.13), (mid_x, fp_bottom)),
    ]
    for p0, p1 in walls:
        c.draw_segment(p0, p1, 4.5 * scale, WALL_BRIGHT)

    # Subtle mesh links between anchor nodes.
    nodes = [
        (fp_left, fp_top),
        (mid_x, fp_top),
        (fp_right, fp_top),
        (fp_left, fp_bottom),
        (fp_right, fp_bottom),
    ]
    for i in range(len(nodes) - 1):
        c.draw_segment(nodes[i], nodes[i + 1], 1.5 * scale, WALL_SLATE)
    for nx, ny in nodes:
        c.draw_circle((nx, ny), 6.0 * scale, SKY_RADAR)

    # Smooth occupant trajectory passing through the doorway into room 2.
    trail_pts = [
        (fp_left + w * 0.06, fp_top + h * 0.22),
        (fp_left + w * 0.12, fp_top + h * 0.34),
        (mid_x - w * 0.03, mid_y + h * 0.03),
        (mid_x + w * 0.04, mid_y + h * 0.02),
        (fp_right - w * 0.08, mid_y - h * 0.05),
    ]
    for i in range(len(trail_pts) - 1):
        alpha = 90 + i * 42
        c.draw_segment(
            trail_pts[i],
            trail_pts[i + 1],
            3.2 * scale,
            (GLOW_SKY[0], GLOW_SKY[1], GLOW_SKY[2], alpha),
        )

    # Active presence target + radar rings at the end of the trajectory.
    tx, ty = trail_pts[-1]
    c.draw_radial_glow((tx, ty), h * 0.30, GLOW_SKY, peak_alpha=0.50)
    for radius_m, alpha in ((0.11, 235), (0.19, 175), (0.28, 110)):
        c.draw_ring(
            (tx, ty),
            h * radius_m,
            2.6 * scale,
            (CYAN_RADAR[0], CYAN_RADAR[1], CYAN_RADAR[2], alpha),
        )
    c.draw_circle((tx, ty), 10.5 * scale, GLOW_SKY)
    c.draw_circle((tx, ty), 6.0 * scale, CORE_CYAN)

    # Brand title on the right half.
    draw_wordmark(
        c,
        "EchoMap",
        x=w * 0.53,
        y=h * 0.31,
        height=h * 0.30,
        stroke=7.5 * scale,
    )
    # Minimal cyan accent underline bar below title.
    c.draw_segment(
        (w * 0.535, h * 0.69),
        (w * 0.89, h * 0.69),
        3.5 * scale,
        SKY_RADAR,
    )

    c.downsample_2x().save_png(out_path)


def generate_all(repo_root: Path | None = None) -> list[Path]:
    """Generate all EchoMap branding PNG assets and return their paths."""
    root = (repo_root or Path(__file__).resolve().parents[1]).resolve()
    outputs = [
        (root / "echomap_engine" / "icon.png", render_icon),
        (root / "echomap_engine" / "logo.png", render_addon_logo),
        (root / "custom_components" / "echomap" / "brand" / "icon.png", render_icon),
        (root / "custom_components" / "echomap" / "brand" / "logo.png", render_brand_logo),
        (root / "assets" / "echomap_banner.png", render_banner),
    ]
    generated: list[Path] = []
    for path, renderer in outputs:
        renderer(path)
        generated.append(path)
    return generated


def main() -> None:
    """CLI entrypoint."""
    paths = generate_all()
    for path in paths:
        print(f"Generated {path} ({path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
