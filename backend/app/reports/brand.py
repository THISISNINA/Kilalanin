"""Shared Kilalanin brand mark for report PDFs — a faithful reportlab redraw of the
header SVG (frontend/dashboard_page/dashboard.html's `.brand-mark`), so the PDF logo
matches the application header exactly instead of the old placeholder "KN" text box."""

from __future__ import annotations

from reportlab.graphics.shapes import Drawing, Polygon, Rect
from reportlab.lib import colors

BRAND_BLUE = "#0056B3"

# dashboard.html: <svg class="brand-mark" viewBox="0 0 40 32" ...>
_VB_W, _VB_H = 40, 32


def _shape_points(points_svg: list[tuple[float, float]], scale: float) -> list[float]:
    """SVG points (y-down, origin top-left) -> reportlab shape-space (y-up), scaled + flattened."""
    out: list[float] = []
    for x, y in points_svg:
        out.extend([x * scale, (_VB_H - y) * scale])
    return out


def brand_logo(width: float, fill: str = BRAND_BLUE) -> Drawing:
    """A Drawing of the Kilalanin mark (rounded rect + K-arrow + N), `width` points wide,
    preserving the source SVG's 40:32 aspect ratio."""
    height = width * _VB_H / _VB_W
    scale = width / _VB_W
    d = Drawing(width, height)
    d.add(Rect(0, 0, width, height, rx=3 * scale, ry=3 * scale,
               fillColor=colors.HexColor(fill), strokeColor=None))
    # polygon points="16,6 4,16 16,26" — the "K" arrow
    d.add(Polygon(_shape_points([(16, 6), (4, 16), (16, 26)], scale),
                  fillColor=colors.white, strokeColor=None))
    # path M20 7 L20 25 L23 25 L23 13 L31 25 L34 25 L34 7 L31 7 L31 19 L23 7 Z — the "N"
    d.add(Polygon(_shape_points(
        [(20, 7), (20, 25), (23, 25), (23, 13), (31, 25), (34, 25),
         (34, 7), (31, 7), (31, 19), (23, 7)], scale),
        fillColor=colors.white, strokeColor=None))
    return d
