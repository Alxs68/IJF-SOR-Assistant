#!/usr/bin/env python3
"""Genera los iconos PNG oficiales de la PWA de IJF SOR Assistant en static/pwa/.

Script 100 % reproducible que usa unicamente la biblioteca estandar de Python
(zlib, struct, math), sin depender de Pillow ni librerias externas.

Salidas:
  - static/pwa/icon-192.png (192x192 px)
  - static/pwa/icon-512.png (512x512 px, maskable safe-zone)
  - static/pwa/apple-touch-icon.png (180x180 px)
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Iterable, Tuple

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT / "static" / "pwa"

ICON_SPECS: Tuple[Tuple[str, int], ...] = (
    ("icon-192.png", 192),
    ("icon-512.png", 512),
    ("apple-touch-icon.png", 180),
)

# Paleta oficial IJF SOR PWA
BG_CENTER = (19, 49, 92)    # #13315C (sutil brillo central)
BG_NAVY = (11, 31, 58)      # #0B1F3A (azul marino profundo IJF)
BG_EDGE = (8, 22, 42)       # #08162A (borde exterior sutil)
GOLD = (218, 179, 76)       # #DAB34C (dorado institucional)
GOLD_BRIGHT = (236, 202, 108)  # #ECCA6C (dorado claro para "SOR")
WHITE = (248, 250, 252)     # #F8FAFC (blanco limpio)
TATAMI_BLUE = (24, 62, 114)  # #183E72 (interior del tatami)
IJF_RED = (216, 46, 56)     # #D82E38 (sutil acento tatami IJF)


def _clamp(val: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = _clamp((x - edge0) / (edge1 - edge0))
    return t * t * (3.0 - 2.0 * t)


def _lerp_rgb(c0: Tuple[float, float, float], c1: Tuple[float, float, float], t: float) -> Tuple[float, float, float]:
    t = _clamp(t)
    return (
        c0[0] + (c1[0] - c0[0]) * t,
        c0[1] + (c1[1] - c0[1]) * t,
        c0[2] + (c1[2] - c0[2]) * t,
    )


def _blend(base: Tuple[float, float, float], fg: Tuple[float, float, float], alpha: float) -> Tuple[float, float, float]:
    a = _clamp(alpha)
    if a <= 0.0:
        return base
    if a >= 1.0:
        return fg
    return (
        base[0] * (1.0 - a) + fg[0] * a,
        base[1] * (1.0 - a) + fg[1] * a,
        base[2] * (1.0 - a) + fg[2] * a,
    )


def _sd_rounded_box(px: float, py: float, bx: float, by: float, r: float) -> float:
    qx = abs(px) - bx + r
    qy = abs(py) - by + r
    out = math.hypot(max(qx, 0.0), max(qy, 0.0))
    inside = min(max(qx, qy), 0.0)
    return out + inside - r


def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = _clamp((pax * bax + pay * bay) / denom) if denom > 1e-12 else 0.0
    return math.hypot(pax - bax * h, pay - bay * h)


def _sd_ellipse_stroke(px: float, py: float, cx: float, cy: float, rx: float, ry: float) -> float:
    """Distancia aproximada al contorno de una elipse (precision alta para arcos tipograficos)."""
    dx = (px - cx) / rx
    dy = (py - cy) / ry
    r = math.hypot(dx, dy)
    if r < 1e-9:
        return min(rx, ry)
    # Correccion por gradiente para grosor uniforme
    gx = dx / rx
    gy = dy / ry
    gnorm = math.hypot(gx, gy)
    return abs(r - 1.0) * r / gnorm


def _sd_arc(
    px: float,
    py: float,
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    a0: float,
    a1: float,
) -> float:
    """Distancia aproximada a un arco eliptico en [a0, a1] radianes (a0 <= a1)."""
    ang = math.atan2((py - cy) / ry, (px - cx) / rx)
    # Normalizar angulo al rango mas cercano al intervalo [a0, a1]
    two_pi = 2.0 * math.pi
    mid = 0.5 * (a0 + a1)
    while ang < mid - math.pi:
        ang += two_pi
    while ang > mid + math.pi:
        ang -= two_pi
    if a0 <= ang <= a1:
        return _sd_ellipse_stroke(px, py, cx, cy, rx, ry)
    # Distancia a los extremos del arco
    d0 = math.hypot(px - (cx + rx * math.cos(a0)), py - (cy + ry * math.sin(a0)))
    d1 = math.hypot(px - (cx + rx * math.cos(a1)), py - (cy + ry * math.sin(a1)))
    return min(d0, d1)


def _sd_letter_I(x: float, y: float) -> float:
    """Letra 'I' en coordenadas locales [-0.5, 0.5] x [-0.5, 0.5]."""
    d = _sd_segment(x, y, 0.0, -0.46, 0.0, 0.46)
    d = min(d, _sd_segment(x, y, -0.24, -0.46, 0.24, -0.46))
    d = min(d, _sd_segment(x, y, -0.24, 0.46, 0.24, 0.46))
    return d


def _sd_letter_J(x: float, y: float) -> float:
    """Letra 'J' en coordenadas locales [-0.5, 0.5] x [-0.5, 0.5]."""
    d = _sd_segment(x, y, 0.22, -0.46, 0.22, 0.16)
    d = min(d, _sd_segment(x, y, -0.08, -0.46, 0.34, -0.46))
    d = min(d, _sd_arc(x, y, -0.05, 0.16, 0.27, 0.30, 0.0, math.pi * 0.92))
    return d


def _sd_letter_F(x: float, y: float) -> float:
    """Letra 'F' en coordenadas locales [-0.5, 0.5] x [-0.5, 0.5]."""
    d = _sd_segment(x, y, -0.32, -0.46, -0.32, 0.46)
    d = min(d, _sd_segment(x, y, -0.32, -0.46, 0.34, -0.46))
    d = min(d, _sd_segment(x, y, -0.32, -0.01, 0.24, -0.01))
    return d


def _sd_letter_S(x: float, y: float) -> float:
    """Letra 'S' en coordenadas locales [-0.5, 0.5] x [-0.5, 0.5]."""
    # Dos arcos suaves conectados en la cintura central
    top_arc = _sd_arc(x, y, 0.0, -0.23, 0.31, 0.23, math.pi * 0.5, math.pi * 1.90)
    bot_arc = _sd_arc(x, y, 0.0, 0.23, 0.31, 0.23, -math.pi * 0.5, math.pi * 0.90)
    mid_link = _sd_segment(x, y, -0.06, -0.01, 0.06, 0.01)
    return min(top_arc, bot_arc, mid_link)


def _sd_letter_O(x: float, y: float) -> float:
    """Letra 'O' en coordenadas locales [-0.5, 0.5] x [-0.5, 0.5]."""
    return _sd_ellipse_stroke(x, y, 0.0, 0.0, 0.34, 0.46)


def _sd_letter_R(x: float, y: float) -> float:
    """Letra 'R' en coordenadas locales [-0.5, 0.5] x [-0.5, 0.5]."""
    d = _sd_segment(x, y, -0.32, -0.46, -0.32, 0.46)
    d = min(d, _sd_segment(x, y, -0.32, -0.46, 0.06, -0.46))
    d = min(d, _sd_segment(x, y, -0.32, 0.02, 0.06, 0.02))
    d = min(d, _sd_arc(x, y, 0.06, -0.22, 0.26, 0.24, -math.pi * 0.5, math.pi * 0.5))
    d = min(d, _sd_segment(x, y, 0.04, 0.02, 0.34, 0.46))
    return d


def _render_icon_rgb(size: int) -> bytes:
    """Renderiza el icono en formato RGB raw (size x size x 3) con SDF antialias."""
    aa = 1.6 / size  # Suavizado analitico de ~0.8 px a cada lado del borde
    rows = bytearray()

    for py_i in range(size):
        # Coordenada normalizada y en [-1, 1] (arriba = -1, abajo = +1)
        y = ((py_i + 0.5) / size) * 2.0 - 1.0
        rows.append(0)  # Filter byte = 0 (None) por fila PNG

        for px_i in range(size):
            x = ((px_i + 0.5) / size) * 2.0 - 1.0

            # 1. Fondo azul marino profundo IJF (#0B1F3A) con gradiente radial sutil
            rad = math.hypot(x, y + 0.06)
            if rad < 0.72:
                col = _lerp_rgb(BG_CENTER, BG_NAVY, _smoothstep(0.0, 0.72, rad))
            else:
                col = _lerp_rgb(BG_NAVY, BG_EDGE, _smoothstep(0.72, 1.35, rad))

            # 2. Marco exterior sutil dorado y filete interior blanco (dentro de safe zone)
            d_outer = _sd_rounded_box(x, y, 0.86, 0.86, 0.16)
            outer_stroke = 1.0 - _smoothstep(0.011 - aa, 0.011 + aa, abs(d_outer))
            col = _blend(col, GOLD, outer_stroke * 0.85)

            d_inner = _sd_rounded_box(x, y, 0.80, 0.80, 0.12)
            inner_stroke = 1.0 - _smoothstep(0.0055 - aa, 0.0055 + aa, abs(d_inner))
            col = _blend(col, WHITE, inner_stroke * 0.22)

            # 3. Emblema geometrico de tatami + cinturon (obi) en zona superior (y ~ -0.37)
            ex, ey = x, y + 0.37
            # Cuadrado exterior del area de tatami (rotado 45 grados -> rombo limpio)
            # Para rotacion 45 deg: u = (ex + ey)/sqrt(2), v = (ey - ex)/sqrt(2)
            inv_sqrt2 = 0.7071067811865476
            u = (ex + ey) * inv_sqrt2
            v = (ey - ex) * inv_sqrt2

            # Relleno interior del tatami
            d_tatami = _sd_rounded_box(u, v, 0.240, 0.240, 0.035)
            tatami_fill = 1.0 - _smoothstep(-aa, aa, d_tatami)
            col = _blend(col, TATAMI_BLUE, tatami_fill * 0.95)

            # Banda roja/dorada sutil del perimetro del tatami
            tatami_border = 1.0 - _smoothstep(0.017 - aa, 0.017 + aa, abs(d_tatami))
            col = _blend(col, GOLD, tatami_border * 0.95)

            # Cuadrado interior de combate (acento rojo IJF sutil)
            d_combat = _sd_rounded_box(u, v, 0.178, 0.178, 0.020)
            combat_border = 1.0 - _smoothstep(0.0085 - aa, 0.0085 + aa, abs(d_combat))
            col = _blend(col, IJF_RED, combat_border * 0.85)

            # Cinturon (obi) horizontal estilizado + nudo central + puntas diagonales
            d_belt_bar = _sd_rounded_box(ex, ey, 0.29, 0.034, 0.015)
            belt_bar_a = 1.0 - _smoothstep(-aa, aa, d_belt_bar)
            col = _blend(col, WHITE, belt_bar_a * 0.96)

            # Puntas del cinturon saliendo del nudo hacia abajo
            d_tail_l = _sd_segment(ex, ey, -0.02, 0.02, -0.14, 0.165) - 0.024
            d_tail_r = _sd_segment(ex, ey, 0.02, 0.02, 0.14, 0.165) - 0.024
            tails_a = 1.0 - _smoothstep(-aa, aa, min(d_tail_l, d_tail_r))
            col = _blend(col, WHITE, tails_a * 0.94)

            # Nudo central del cinturon (cuadrado redondeado con perfil dorado)
            d_knot = _sd_rounded_box(ex, ey, 0.064, 0.052, 0.018)
            knot_fill = 1.0 - _smoothstep(-aa, aa, d_knot)
            knot_edge = 1.0 - _smoothstep(0.0095 - aa, 0.0095 + aa, abs(d_knot))
            col = _blend(col, BG_NAVY, knot_fill * 0.92)
            col = _blend(col, GOLD_BRIGHT, knot_edge * 0.98)
            # Punto/detalle central en el nudo
            d_knot_core = _sd_rounded_box(ex, ey, 0.026, 0.019, 0.008)
            knot_core_a = 1.0 - _smoothstep(-aa, aa, d_knot_core)
            col = _blend(col, WHITE, knot_core_a * 0.92)

            # 4. Separador horizontal sutil entre emblema y siglas
            d_div = _sd_segment(x, y, -0.44, 0.045, 0.44, 0.045) - 0.0055
            div_a = 1.0 - _smoothstep(-aa, aa, d_div)
            col = _blend(col, GOLD, div_a * 0.60)

            # 5. Tipografia "IJF" (blanco, limpia y centrada, y ~ +0.255)
            ijf_scale = 0.275
            ijf_y = (y - 0.255) / ijf_scale
            if -0.75 <= ijf_y <= 0.75:
                d_ijf = min(
                    _sd_letter_I((x - (-0.285)) / ijf_scale, ijf_y),
                    _sd_letter_J((x - 0.00) / ijf_scale, ijf_y),
                    _sd_letter_F((x - 0.295) / ijf_scale, ijf_y),
                ) * ijf_scale
                stroke_ijf = 0.028
                ijf_a = 1.0 - _smoothstep(stroke_ijf - aa, stroke_ijf + aa, d_ijf)
                col = _blend(col, WHITE, ijf_a)

            # 6. Tipografia "SOR" (dorado brillante, limpia y centrada, y ~ +0.55)
            sor_scale = 0.205
            sor_y = (y - 0.55) / sor_scale
            if -0.75 <= sor_y <= 0.75:
                d_sor = min(
                    _sd_letter_S((x - (-0.265)) / sor_scale, sor_y),
                    _sd_letter_O((x - 0.00) / sor_scale, sor_y),
                    _sd_letter_R((x - 0.265) / sor_scale, sor_y),
                ) * sor_scale
                stroke_sor = 0.021
                sor_a = 1.0 - _smoothstep(stroke_sor - aa, stroke_sor + aa, d_sor)
                col = _blend(col, GOLD_BRIGHT, sor_a)

            rows.append(int(round(_clamp(col[0], 0.0, 255.0))))
            rows.append(int(round(_clamp(col[1], 0.0, 255.0))))
            rows.append(int(round(_clamp(col[2], 0.0, 255.0))))

    return bytes(rows)


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def encode_png_rgb(width: int, height: int, raw_scanlines: bytes) -> bytes:
    """Codifica scanlines RGB (con byte de filtro 0 por fila) en un PNG valido."""
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat_data = zlib.compress(raw_scanlines, level=9)
    return (
        signature
        + _png_chunk(b"IHDR", ihdr_data)
        + _png_chunk(b"IDAT", idat_data)
        + _png_chunk(b"IEND", b"")
    )


def generate_icons(out_dir: Path | str = DEFAULT_OUT_DIR, specs: Iterable[Tuple[str, int]] = ICON_SPECS) -> list[Path]:
    """Genera todos los iconos PNG solicitados en out_dir y devuelve sus rutas."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = []
    for filename, size in specs:
        raw = _render_icon_rgb(size)
        png_bytes = encode_png_rgb(size, size, raw)
        out_path = target_dir / filename
        out_path.write_bytes(png_bytes)
        generated.append(out_path)
    return generated


def main() -> int:
    paths = generate_icons()
    for p in paths:
        print(f"Generated {p.relative_to(ROOT)} ({p.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
