#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate branded icons and Inno Setup wizard artwork (pure stdlib).

Produces:
  assets/osm2clarion_source.png   256x256 RGBA PNG (optional imported master)
  assets/osm2clarion.png          128x128 RGBA PNG (header emblem & app icon)
  assets/osm2clarion.ico          multi-size PNG-in-ICO (16, 32, 48, 64, 256)
  installer/wizard_large.bmp   164x314 24-bit BMP (Inno Setup modern sidebar)
  installer/wizard_small.bmp   55x55 24-bit BMP (Inno Setup header emblem)

Usage:
  python installer/make_assets.py
  python installer/make_assets.py --import-png path/to/generated.png [--inset 0.0]
  python installer/make_assets.py --selftest
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
import struct
import sys
import zlib

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_SIZE = 256
ICO_SIZES: tuple[int, ...] = (16, 32, 48, 64, 256)
WIZARD_LARGE = (164, 314)
WIZARD_SMALL = (55, 55)


# ---------------------------------------------------------------------------
# Pure-stdlib PNG codec, ICO/BMP encoders, and image helpers
# ---------------------------------------------------------------------------

def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_png_rgba(w: int, h: int, rgba: bytes) -> bytes:
    """Encode a tightly packed RGBA buffer as an 8-bit RGBA PNG."""
    if len(rgba) != w * h * 4:
        raise ValueError(f"expected {w * h * 4} bytes, got {len(rgba)}")
    stride = w * 4
    raw = bytearray((stride + 1) * h)
    for y in range(h):
        dst = y * (stride + 1)
        raw[dst] = 0  # filter type None
        raw[dst + 1 : dst + 1 + stride] = rgba[y * stride : (y + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def decode_png_rgba(data: bytes) -> tuple[int, int, bytes]:
    """Decode an 8-bit non-interlaced RGB or RGBA PNG into ``(w, h, rgba_bytes)``."""
    if len(data) < 8 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG file (bad signature)")
    pos = 8
    w = h = bit_depth = color_type = comp = filt = interlace = -1
    idat_parts: list[bytes] = []
    seen_ihdr = False
    while pos + 8 <= len(data):
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4 : pos + 8]
        start = pos + 8
        end = start + length
        if end + 4 > len(data):
            raise ValueError(f"truncated PNG chunk {ctype!r}")
        payload = data[start:end]
        pos = end + 4
        if ctype == b"IHDR":
            if length != 13:
                raise ValueError(f"invalid IHDR length {length}")
            w, h, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", payload)
            seen_ihdr = True
        elif ctype == b"IDAT":
            idat_parts.append(payload)
        elif ctype == b"IEND":
            break
    if not seen_ihdr:
        raise ValueError("missing IHDR chunk")
    if w <= 0 or h <= 0:
        raise ValueError(f"invalid PNG dimensions {w}x{h}")
    if bit_depth != 8:
        raise ValueError(f"unsupported PNG bit depth {bit_depth} (expected 8)")
    if color_type not in (2, 6):
        raise ValueError(f"unsupported PNG color type {color_type} (expected 2 RGB or 6 RGBA)")
    if comp != 0 or filt != 0 or interlace != 0:
        raise ValueError(
            f"unsupported PNG flags (compression={comp}, filter={filt}, interlace={interlace})"
        )

    bpp = 3 if color_type == 2 else 4
    stride = w * bpp
    raw = zlib.decompress(b"".join(idat_parts))
    expected = (stride + 1) * h
    if len(raw) < expected:
        raise ValueError(f"decompressed PNG too short: got {len(raw)}, expected {expected}")

    out_raw = bytearray(stride * h)
    for y in range(h):
        src_off = y * (stride + 1)
        ftype = raw[src_off]
        row_off = y * stride
        prev_off = (y - 1) * stride
        if ftype == 0:  # None
            out_raw[row_off : row_off + stride] = raw[src_off + 1 : src_off + 1 + stride]
        elif ftype == 1:  # Sub
            for x in range(stride):
                a = out_raw[row_off + x - bpp] if x >= bpp else 0
                out_raw[row_off + x] = (raw[src_off + 1 + x] + a) & 0xFF
        elif ftype == 2:  # Up
            for x in range(stride):
                b = out_raw[prev_off + x] if y > 0 else 0
                out_raw[row_off + x] = (raw[src_off + 1 + x] + b) & 0xFF
        elif ftype == 3:  # Average
            for x in range(stride):
                a = out_raw[row_off + x - bpp] if x >= bpp else 0
                b = out_raw[prev_off + x] if y > 0 else 0
                out_raw[row_off + x] = (raw[src_off + 1 + x] + ((a + b) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for x in range(stride):
                a = out_raw[row_off + x - bpp] if x >= bpp else 0
                b = out_raw[prev_off + x] if y > 0 else 0
                c = out_raw[prev_off + x - bpp] if (y > 0 and x >= bpp) else 0
                out_raw[row_off + x] = (raw[src_off + 1 + x] + _paeth_predictor(a, b, c)) & 0xFF
        else:
            raise ValueError(f"unsupported PNG filter type {ftype} at row {y}")

    if bpp == 4:
        return w, h, bytes(out_raw)

    rgba = bytearray(w * h * 4)
    for i in range(w * h):
        si = i * 3
        di = i * 4
        rgba[di] = out_raw[si]
        rgba[di + 1] = out_raw[si + 1]
        rgba[di + 2] = out_raw[si + 2]
        rgba[di + 3] = 255
    return w, h, bytes(rgba)


def crop_square_rgba(w: int, h: int, rgba: bytes, *, inset_frac: float = 0.0) -> tuple[int, bytes]:
    """Center-crop an RGBA buffer to a square, optionally trimming ``inset_frac`` per side."""
    if len(rgba) != w * h * 4:
        raise ValueError(f"expected {w * h * 4} bytes, got {len(rgba)}")
    if not (0.0 <= inset_frac < 0.49):
        raise ValueError(f"inset_frac out of range: {inset_frac}")
    side = min(w, h)
    trim = int(round(side * inset_frac))
    out_side = max(1, side - 2 * trim)
    ox = (w - out_side) // 2
    oy = (h - out_side) // 2
    out = bytearray(out_side * out_side * 4)
    row_bytes = out_side * 4
    src_stride = w * 4
    for y in range(out_side):
        si = (oy + y) * src_stride + ox * 4
        di = y * row_bytes
        out[di : di + row_bytes] = rgba[si : si + row_bytes]
    return out_side, bytes(out)


def resize_rgba_box(src_w: int, src_h: int, src_rgba: bytes, dst_w: int, dst_h: int) -> bytes:
    """Resize RGBA pixels using premultiplied-alpha area-box downsampling or bilinear upscaling."""
    if len(src_rgba) != src_w * src_h * 4:
        raise ValueError(f"expected {src_w * src_h * 4} bytes, got {len(src_rgba)}")
    if src_w == dst_w and src_h == dst_h:
        return bytes(src_rgba)
    if dst_w <= 0 or dst_h <= 0:
        raise ValueError(f"invalid target size {dst_w}x{dst_h}")

    out = bytearray(dst_w * dst_h * 4)
    scale_x = src_w / dst_w
    scale_y = src_h / dst_h

    if scale_x >= 1.0 and scale_y >= 1.0:
        # Area-weighted box filter in premultiplied-alpha space.
        x_spans: list[list[tuple[int, float]]] = []
        for dx in range(dst_w):
            x0 = dx * scale_x
            x1 = (dx + 1) * scale_x
            ix0 = int(math.floor(x0))
            ix1 = min(src_w, int(math.ceil(x1)))
            span: list[tuple[int, float]] = []
            for sx in range(ix0, ix1):
                wx = min(x1, sx + 1.0) - max(x0, float(sx))
                if wx > 0.0:
                    span.append((sx, wx))
            x_spans.append(span)

        y_spans: list[list[tuple[int, float]]] = []
        for dy in range(dst_h):
            y0 = dy * scale_y
            y1 = (dy + 1) * scale_y
            iy0 = int(math.floor(y0))
            iy1 = min(src_h, int(math.ceil(y1)))
            span = []
            for sy in range(iy0, iy1):
                wy = min(y1, sy + 1.0) - max(y0, float(sy))
                if wy > 0.0:
                    span.append((sy, wy))
            y_spans.append(span)

        for dy, yspan in enumerate(y_spans):
            row_off = dy * dst_w * 4
            for dx, xspan in enumerate(x_spans):
                sr = sg = sb = sa = wsum = 0.0
                for sy, wy in yspan:
                    srow = sy * src_w * 4
                    for sx, wx in xspan:
                        wt = wx * wy
                        si = srow + sx * 4
                        a = src_rgba[si + 3] / 255.0
                        wa = wt * a
                        sr += src_rgba[si] * wa
                        sg += src_rgba[si + 1] * wa
                        sb += src_rgba[si + 2] * wa
                        sa += wa
                        wsum += wt
                di = row_off + dx * 4
                avg_a = sa / wsum if wsum > 0.0 else 0.0
                if sa > 1e-6:
                    out[di] = int(round(_clamp(sr / sa, 0.0, 255.0)))
                    out[di + 1] = int(round(_clamp(sg / sa, 0.0, 255.0)))
                    out[di + 2] = int(round(_clamp(sb / sa, 0.0, 255.0)))
                    out[di + 3] = int(round(_clamp(avg_a * 255.0, 0.0, 255.0)))
        return bytes(out)

    # Bilinear fallback in premultiplied-alpha space (for upscaling).
    for dy in range(dst_h):
        fy = (dy + 0.5) * scale_y - 0.5
        y0 = max(0, min(src_h - 1, int(math.floor(fy))))
        y1 = min(src_h - 1, y0 + 1)
        ty = _clamp(fy - y0)
        for dx in range(dst_w):
            fx = (dx + 0.5) * scale_x - 0.5
            x0 = max(0, min(src_w - 1, int(math.floor(fx))))
            x1 = min(src_w - 1, x0 + 1)
            tx = _clamp(fx - x0)
            weights = (
                (x0, y0, (1.0 - tx) * (1.0 - ty)),
                (x1, y0, tx * (1.0 - ty)),
                (x0, y1, (1.0 - tx) * ty),
                (x1, y1, tx * ty),
            )
            sr = sg = sb = sa = 0.0
            for sx, sy, wt in weights:
                si = (sy * src_w + sx) * 4
                a = src_rgba[si + 3] / 255.0
                wa = wt * a
                sr += src_rgba[si] * wa
                sg += src_rgba[si + 1] * wa
                sb += src_rgba[si + 2] * wa
                sa += wa
            di = (dy * dst_w + dx) * 4
            if sa > 1e-6:
                out[di] = int(round(_clamp(sr / sa, 0.0, 255.0)))
                out[di + 1] = int(round(_clamp(sg / sa, 0.0, 255.0)))
                out[di + 2] = int(round(_clamp(sb / sa, 0.0, 255.0)))
                out[di + 3] = int(round(_clamp(sa * 255.0, 0.0, 255.0)))
    return bytes(out)


def apply_rounded_square_mask(
    size: int,
    rgba: bytes,
    *,
    margin: float = 0.035,
    radius: float = 0.21,
) -> bytes:
    """Clip a square RGBA buffer to an anti-aliased rounded square with a subtle dark rim."""
    if len(rgba) != size * size * 4:
        raise ValueError(f"expected {size * size * 4} bytes, got {len(rgba)}")
    half = 0.5 - margin
    out = bytearray(size * size * 4)
    # 2x2 sub-pixel anti-aliasing on the outer mask edge.
    rim_width = 1.4 / max(1, size)
    for y in range(size):
        ny = (y + 0.5) / size
        for x in range(size):
            nx = (x + 0.5) / size
            d = _sdf_rounded_rect(nx, ny, 0.5, 0.5, half, half, radius)
            # Smooth ~1.2px edge transition.
            mask_a = _clamp(0.5 - d * size / 1.2)
            idx = (y * size + x) * 4
            orig_a = rgba[idx + 3] / 255.0
            final_a = orig_a * mask_a
            if final_a <= 1e-6:
                continue
            r = float(rgba[idx])
            g = float(rgba[idx + 1])
            b = float(rgba[idx + 2])
            # Subtle deep-slate outer edge ring so light map borders stay sharp on white UIs.
            if -rim_width * 2.2 < d < rim_width * 0.6:
                rim_t = _clamp(1.0 - abs(d + rim_width * 0.55) / (rim_width * 1.45)) * 0.38
                r = _lerp(r, 24.0, rim_t)
                g = _lerp(g, 42.0, rim_t)
                b = _lerp(b, 74.0, rim_t)
            out[idx] = int(round(_clamp(r, 0.0, 255.0)))
            out[idx + 1] = int(round(_clamp(g, 0.0, 255.0)))
            out[idx + 2] = int(round(_clamp(b, 0.0, 255.0)))
            out[idx + 3] = int(round(_clamp(final_a * 255.0, 0.0, 255.0)))
    return bytes(out)


def encode_ico_dib32(size: int, rgba: bytes) -> bytes:
    """Encode a square RGBA buffer as a 32-bit BGRA DIB ICO entry with 1-bpp AND mask."""
    if len(rgba) != size * size * 4:
        raise ValueError(f"expected {size * size * 4} bytes, got {len(rgba)}")
    mask_stride = ((size + 31) // 32) * 4
    mask_size = mask_stride * size
    xor_size = size * size * 4
    # BITMAPINFOHEADER: height is doubled (XOR + AND masks combined).
    header = struct.pack(
        "<IIIHHIIIIII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        xor_size + mask_size,
        0,
        0,
        0,
        0,
    )
    xor_buf = bytearray(xor_size)
    and_buf = bytearray(mask_size)
    for y in range(size):
        src_y = size - 1 - y  # bottom-up DIB
        xor_row = y * size * 4
        and_row = y * mask_stride
        for x in range(size):
            si = (src_y * size + x) * 4
            di = xor_row + x * 4
            a = rgba[si + 3]
            xor_buf[di] = rgba[si + 2]      # B
            xor_buf[di + 1] = rgba[si + 1]  # G
            xor_buf[di + 2] = rgba[si]      # R
            xor_buf[di + 3] = a             # A
            if a == 0:
                and_buf[and_row + (x >> 3)] |= 0x80 >> (x & 7)
    return header + bytes(xor_buf) + bytes(and_buf)


def encode_ico_pngs(entries: list[tuple[int, bytes]]) -> bytes:
    """Encode ``[(size, entry_bytes), ...]`` (DIB32 or PNG) as a multi-size Windows ICO."""
    count = len(entries)
    out = bytearray(struct.pack("<HHH", 0, 1, count))
    offset = 6 + 16 * count
    blobs = bytearray()
    for sz, blob in entries:
        dim_byte = 0 if sz >= 256 else sz
        out += struct.pack("<BBBBHHII", dim_byte, dim_byte, 0, 0, 1, 32, len(blob), offset)
        blobs += blob
        offset += len(blob)
    out += blobs
    return bytes(out)


def encode_bmp_rgb24(w: int, h: int, rgba: bytes) -> bytes:
    """Encode an RGBA buffer as a 24-bit uncompressed bottom-up BMP."""
    if len(rgba) != w * h * 4:
        raise ValueError(f"expected {w * h * 4} bytes, got {len(rgba)}")
    row_raw = w * 3
    row_pad = (-row_raw) % 4
    row_stride = row_raw + row_pad
    pix_size = row_stride * h
    file_size = 14 + 40 + pix_size
    header = struct.pack("<2sIHHI", b"BM", file_size, 0, 0, 54)
    dib = struct.pack("<IIIHHIIIIII", 40, w, h, 1, 24, 0, pix_size, 2835, 2835, 0, 0)
    pix = bytearray(pix_size)
    for y in range(h):
        src_y = h - 1 - y
        dst = y * row_stride
        for x in range(w):
            si = (src_y * w + x) * 4
            di = dst + x * 3
            pix[di] = rgba[si + 2]      # B
            pix[di + 1] = rgba[si + 1]  # G
            pix[di + 2] = rgba[si]      # R
    return header + dib + bytes(pix)


# ---------------------------------------------------------------------------
# Vector SDF primitives & procedural fallback emblem renderer
# ---------------------------------------------------------------------------

def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _blend_pixel(
    buf: list[float], idx: int, r: float, g: float, b: float, a: float
) -> None:
    if a <= 0.0:
        return
    da = buf[idx + 3]
    out_a = a + da * (1.0 - a)
    if out_a <= 1e-6:
        return
    buf[idx] = (r * a + buf[idx] * da * (1.0 - a)) / out_a
    buf[idx + 1] = (g * a + buf[idx + 1] * da * (1.0 - a)) / out_a
    buf[idx + 2] = (b * a + buf[idx + 2] * da * (1.0 - a)) / out_a
    buf[idx + 3] = out_a


def _sdf_rounded_rect(x: float, y: float, cx: float, cy: float, hw: float, hh: float, r: float) -> float:
    qx = abs(x - cx) - hw + r
    qy = abs(y - cy) - hh + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def _point_in_poly(x: float, y: float, pts: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(pts)
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def _dist_to_segment(x: float, y: float, x0: float, y0: float, x1: float, y1: float) -> float:
    dx, dy = x1 - x0, y1 - y0
    l2 = dx * dx + dy * dy
    if l2 == 0.0:
        return math.hypot(x - x0, y - y0)
    t = _clamp(((x - x0) * dx + (y - y0) * dy) / l2)
    return math.hypot(x - (x0 + t * dx), y - (y0 + t * dy))


def _sdf_poly(x: float, y: float, pts: list[tuple[float, float]]) -> float:
    best = 1e9
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        d = _dist_to_segment(x, y, x0, y0, x1, y1)
        if d < best:
            best = d
    return -best if _point_in_poly(x, y, pts) else best


def _sample_emblem(nx: float, ny: float) -> tuple[float, float, float, float]:
    """Fallback procedural emblem renderer ``[0..1] x [0..1]`` -> RGBA floats."""
    d_badge = _sdf_rounded_rect(nx, ny, 0.5, 0.5, 0.455, 0.455, 0.21)
    if d_badge > 0.02:
        return 0.0, 0.0, 0.0, 0.0

    t = _clamp(0.42 * nx + 0.58 * ny)
    bg_r = _lerp(14.0, 31.0, t)
    bg_g = _lerp(21.0, 80.0, t)
    bg_b = _lerp(118.0, 154.0, t)

    alpha = _clamp(0.5 - d_badge * 120.0)
    r, g, b = bg_r, bg_g, bg_b

    # Symmetrical green leaf silhouette tilted upward-right.
    lx = (nx - 0.50) * 0.7071 - (ny - 0.50) * 0.7071
    ly = (nx - 0.50) * 0.7071 + (ny - 0.50) * 0.7071
    u = (lx + 0.34) / 0.68
    if 0.0 < u < 1.0:
        half_w = 0.255 * (math.sin(math.pi * u) ** 0.85)
        d_leaf = abs(ly) - half_w
    else:
        tip_x = -0.34 if u <= 0.0 else 0.34
        d_leaf = math.hypot(lx - tip_x, ly)

    if d_leaf < 0.018:
        la = _clamp(0.5 - d_leaf * 110.0)
        lt = _clamp(u)
        r = _lerp(r, _lerp(85.0, 184.0, lt), la)
        g = _lerp(g, _lerp(143.0, 224.0, lt), la)
        b = _lerp(b, _lerp(184.0, 148.0, lt), la)

    arrow_pts = [
        (0.68, 0.31),
        (0.49, 0.70),
        (0.46, 0.53),
        (0.28, 0.49),
    ]
    d_arrow = _sdf_poly(nx, ny, arrow_pts)
    if d_arrow < 0.025:
        aa = _clamp(0.5 - d_arrow * 120.0)
        r = _lerp(r, 248.0, aa)
        g = _lerp(g, 250.0, aa)
        b = _lerp(b, 252.0, aa)

    return _clamp(r, 0.0, 255.0), _clamp(g, 0.0, 255.0), _clamp(b, 0.0, 255.0), alpha


def render_icon_rgba(size: int, *, samples: int = 2) -> bytes:
    """Render the procedural fallback emblem as an RGBA byte buffer of ``size x size``."""
    out = bytearray(size * size * 4)
    inv_s = 1.0 / samples
    inv_n2 = 1.0 / (samples * samples)
    for y in range(size):
        for x in range(size):
            sr = sg = sb = sa = 0.0
            for sy in range(samples):
                ny = (y + (sy + 0.5) * inv_s) / size
                for sx in range(samples):
                    nx = (x + (sx + 0.5) * inv_s) / size
                    pr, pg, pb, pa = _sample_emblem(nx, ny)
                    sr += pr * pa
                    sg += pg * pa
                    sb += pb * pa
                    sa += pa
            avg_a = sa * inv_n2
            idx = (y * size + x) * 4
            if avg_a > 1e-6:
                out[idx] = int(round(_clamp(sr / sa, 0.0, 255.0)))
                out[idx + 1] = int(round(_clamp(sg / sa, 0.0, 255.0)))
                out[idx + 2] = int(round(_clamp(sb / sa, 0.0, 255.0)))
                out[idx + 3] = int(round(_clamp(avg_a * 255.0, 0.0, 255.0)))
    return bytes(out)


def _load_master_rgba(root: Path) -> tuple[int, int, bytes] | None:
    src = root / "assets" / "osm2clarion_source.png"
    if not src.is_file():
        return None
    return decode_png_rgba(src.read_bytes())


def _render_from_master_or_fallback(master: tuple[int, int, bytes] | None, size: int) -> bytes:
    if master is not None:
        mw, mh, mrgba = master
        return resize_rgba_box(mw, mh, mrgba, size, size)
    return render_icon_rgba(size, samples=(2 if size >= 64 else 4))


def render_wizard_large_rgba(
    master: tuple[int, int, bytes] | None = None,
    w: int = WIZARD_LARGE[0],
    h: int = WIZARD_LARGE[1],
) -> bytes:
    """Render the 164x314 modern Inno Setup sidebar harmonized with OpenCARWINGS blues."""
    buf = [0.0] * (w * h * 4)
    for y in range(h):
        ny = y / h
        for x in range(w):
            nx = x / w
            t = _clamp(0.32 * nx + 0.68 * ny)
            # Deep navy (#0e1576) -> royal blue (#1f509a) -> steel blue (#2c6a99).
            if t < 0.55:
                u = t / 0.55
                r = _lerp(14.0, 31.0, u)
                g = _lerp(21.0, 80.0, u)
                b = _lerp(118.0, 154.0, u)
            else:
                u = (t - 0.55) / 0.45
                r = _lerp(31.0, 44.0, u)
                g = _lerp(80.0, 106.0, u)
                b = _lerp(154.0, 153.0, u)

            # Subtle cartographic grid lines.
            gx = abs(((x + 12) % 28) - 14)
            gy = abs(((y + 10) % 28) - 14)
            if gx == 0 or gy == 0:
                r = _lerp(r, 175.0, 0.08)
                g = _lerp(g, 212.0, 0.08)
                b = _lerp(b, 238.0, 0.08)

            # Subtle OSM-inspired green/amber sweeping route curves in lower third.
            road_y1 = h * (0.85 - 0.12 * math.sin(nx * math.pi * 0.92))
            dr1 = abs(y - road_y1)
            if dr1 < 4.5:
                ra = _clamp(1.0 - dr1 / 4.5) * 0.30
                r = _lerp(r, 245.0, ra)
                g = _lerp(g, 181.0, ra)
                b = _lerp(b, 83.0, ra)

            road_y2 = h * (0.91 - 0.09 * math.sin((nx + 0.15) * math.pi * 0.85))
            dr2 = abs(y - road_y2)
            if dr2 < 3.5:
                ra = _clamp(1.0 - dr2 / 3.5) * 0.24
                r = _lerp(r, 184.0, ra)
                g = _lerp(g, 224.0, ra)
                b = _lerp(b, 148.0, ra)

            # Subtle right-edge accent stripe separating banner from wizard page.
            if x >= w - 2:
                r = _lerp(r, 85.0, 0.55)
                g = _lerp(g, 143.0, 0.55)
                b = _lerp(b, 184.0, 0.55)

            idx = (y * w + x) * 4
            buf[idx] = r
            buf[idx + 1] = g
            buf[idx + 2] = b
            buf[idx + 3] = 1.0

    # Composite centered emblem into upper-middle area.
    em_size = 108
    em_rgba = _render_from_master_or_fallback(master, em_size)
    ox = (w - em_size) // 2
    oy = 76
    for y in range(em_size):
        dy = oy + y
        if not (0 <= dy < h):
            continue
        for x in range(em_size):
            dx = ox + x
            if not (0 <= dx < w):
                continue
            si = (y * em_size + x) * 4
            sa = em_rgba[si + 3] / 255.0
            if sa > 0.0:
                _blend_pixel(buf, (dy * w + dx) * 4, em_rgba[si], em_rgba[si + 1], em_rgba[si + 2], sa)

    out = bytearray(w * h * 4)
    for i in range(w * h):
        idx = i * 4
        out[idx] = int(round(_clamp(buf[idx], 0.0, 255.0)))
        out[idx + 1] = int(round(_clamp(buf[idx + 1], 0.0, 255.0)))
        out[idx + 2] = int(round(_clamp(buf[idx + 2], 0.0, 255.0)))
        out[idx + 3] = 255
    return bytes(out)


def render_wizard_small_rgba(
    master: tuple[int, int, bytes] | None = None,
    w: int = WIZARD_SMALL[0],
    h: int = WIZARD_SMALL[1],
) -> bytes:
    """Render the 55x55 Inno Setup header emblem on a white matte."""
    em = _render_from_master_or_fallback(master, w)
    out = bytearray(w * h * 4)
    for i in range(w * h):
        idx = i * 4
        a = em[idx + 3] / 255.0
        out[idx] = int(round(em[idx] * a + 255.0 * (1.0 - a)))
        out[idx + 1] = int(round(em[idx + 1] * a + 255.0 * (1.0 - a)))
        out[idx + 2] = int(round(em[idx + 2] * a + 255.0 * (1.0 - a)))
        out[idx + 3] = 255
    return bytes(out)


def import_source_png(
    src_path: Path,
    root: Path = REPO_ROOT,
    *,
    inset_frac: float = 0.0,
    margin: float = 0.035,
    radius: float = 0.21,
) -> Path:
    """Import an external PNG into ``assets/osm2clarion_source.png`` (256x256 rounded RGBA)."""
    w, h, rgba = decode_png_rgba(src_path.read_bytes())
    sq_size, sq_rgba = crop_square_rgba(w, h, rgba, inset_frac=inset_frac)
    resized = resize_rgba_box(sq_size, sq_size, sq_rgba, SOURCE_SIZE, SOURCE_SIZE)
    masked = apply_rounded_square_mask(SOURCE_SIZE, resized, margin=margin, radius=radius)
    out_path = root / "assets" / "osm2clarion_source.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(encode_png_rgba(SOURCE_SIZE, SOURCE_SIZE, masked))
    return out_path


def generate_all(root: Path = REPO_ROOT) -> list[Path]:
    assets_dir = root / "assets"
    inst_dir = root / "installer"
    assets_dir.mkdir(parents=True, exist_ok=True)
    inst_dir.mkdir(parents=True, exist_ok=True)

    master = _load_master_rgba(root)

    # 128x128 PNG (used by GUI header & app icon).
    png_128 = encode_png_rgba(128, 128, _render_from_master_or_fallback(master, 128))
    p_png = assets_dir / "osm2clarion.png"
    p_png.write_bytes(png_128)

    # Multi-size hybrid Windows ICO: 32-bit DIB for <256px (max Win32/Qt compat), PNG for 256px.
    ico_entries: list[tuple[int, bytes]] = []
    for sz in ICO_SIZES:
        buf = _render_from_master_or_fallback(master, sz)
        if sz >= 256:
            ico_entries.append((sz, encode_png_rgba(sz, sz, buf)))
        else:
            ico_entries.append((sz, encode_ico_dib32(sz, buf)))
    p_ico = assets_dir / "osm2clarion.ico"
    p_ico.write_bytes(encode_ico_pngs(ico_entries))

    # Inno Setup wizard BMPs.
    p_large = inst_dir / "wizard_large.bmp"
    p_large.write_bytes(
        encode_bmp_rgb24(WIZARD_LARGE[0], WIZARD_LARGE[1], render_wizard_large_rgba(master))
    )

    p_small = inst_dir / "wizard_small.bmp"
    p_small.write_bytes(
        encode_bmp_rgb24(WIZARD_SMALL[0], WIZARD_SMALL[1], render_wizard_small_rgba(master))
    )

    return [p_png, p_ico, p_large, p_small]


# ---------------------------------------------------------------------------
# Fast self-test (verifies codec, resizer, and committed assets)
# ---------------------------------------------------------------------------

def _encode_filtered_png_for_test(w: int, h: int, rgba: bytes, filter_type: int) -> bytes:
    """Test helper: encode RGBA with an explicit PNG row filter (0..4)."""
    bpp = 4
    stride = w * bpp
    raw = bytearray((stride + 1) * h)
    for y in range(h):
        src_off = y * stride
        prev_off = (y - 1) * stride
        dst_off = y * (stride + 1)
        raw[dst_off] = filter_type
        for x in range(stride):
            val = rgba[src_off + x]
            a = rgba[src_off + x - bpp] if x >= bpp else 0
            b = rgba[prev_off + x] if y > 0 else 0
            c = rgba[prev_off + x - bpp] if (y > 0 and x >= bpp) else 0
            if filter_type == 0:
                pred = 0
            elif filter_type == 1:
                pred = a
            elif filter_type == 2:
                pred = b
            elif filter_type == 3:
                pred = (a + b) >> 1
            else:
                pred = _paeth_predictor(a, b, c)
            raw[dst_off + 1 + x] = (val - pred) & 0xFF
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def run_selftest() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAIL {name}: {detail}")
        passed += 1

    # 1. Synthetic PNG / ICO / BMP encoder round-trip header checks.
    tiny = bytes([16, 120, 96, 255] * 16)
    png = encode_png_rgba(4, 4, tiny)
    check("png_magic", png[:8] == b"\x89PNG\r\n\x1a\n")
    pw, ph = struct.unpack(">II", png[16:24])
    check("png_dims", (pw, ph) == (4, 4), str((pw, ph)))

    # 2. PNG decoder round-trip across all 5 filter types (0..4) + RGB (color type 2).
    grad = bytearray(4 * 3 * 4)
    for y in range(3):
        for x in range(4):
            i = (y * 4 + x) * 4
            grad[i] = (x * 60 + y * 25) & 0xFF
            grad[i + 1] = (y * 80 + x * 17) & 0xFF
            grad[i + 2] = (200 - x * 30 - y * 20) & 0xFF
            grad[i + 3] = 255 if (x + y) % 2 == 0 else 180
    grad_b = bytes(grad)
    for ft in range(5):
        enc = _encode_filtered_png_for_test(4, 3, grad_b, ft)
        dw, dh, drgba = decode_png_rgba(enc)
        check(f"png_decode_filter_{ft}", (dw, dh, drgba) == (4, 3, grad_b), f"dims={(dw, dh)}")

    # RGB (color type 2) expansion to RGBA.
    rgb_raw = b"\x00\x11\x22\x33\x00\x44\x55\x66"
    rgb_png = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 2, 8, 2, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(rgb_raw))
        + _png_chunk(b"IEND", b"")
    )
    rw, rh, rrgba = decode_png_rgba(rgb_png)
    check(
        "png_decode_rgb_to_rgba",
        (rw, rh, rrgba) == (1, 2, b"\x11\x22\x33\xff\x44\x55\x66\xff"),
        repr(rrgba),
    )

    # 3. Box resizer + crop + rounded mask checks.
    blk = bytes([20, 80, 160, 255] * 16)
    ds = resize_rgba_box(4, 4, blk, 2, 2)
    check("resize_box_downsample", len(ds) == 16 and ds[:4] == b"\x14\x50\xa0\xff", repr(ds[:4]))
    us = resize_rgba_box(2, 2, ds, 4, 4)
    check("resize_bilinear_upscale", len(us) == 64 and us[:4] == b"\x14\x50\xa0\xff", repr(us[:4]))
    sq_sz, sq_b = crop_square_rgba(4, 2, bytes([1, 2, 3, 255] * 8))
    check("crop_square", sq_sz == 2 and len(sq_b) == 16, str((sq_sz, len(sq_b))))
    masked = apply_rounded_square_mask(32, bytes([255, 255, 255, 255] * (32 * 32)))
    check("rounded_mask_corner_transparent", masked[3] == 0 and masked[(32 * 16 + 16) * 4 + 3] == 255)

    ico = encode_ico_pngs([(16, png), (256, png)])
    check("ico_header", struct.unpack_from("<HHH", ico, 0) == (0, 1, 2))
    check("ico_256_zero_dim", ico[6 + 16] == 0 and ico[6 + 17] == 0)

    bmp = encode_bmp_rgb24(4, 4, tiny)
    check("bmp_magic", bmp[:2] == b"BM")
    bw, bh, _pl, bpp = struct.unpack_from("<iiHH", bmp, 18)
    check("bmp_dims_bpp", (bw, bh, bpp) == (4, 4, 24), str((bw, bh, bpp)))

    # 4. Verify committed branded assets exist with exact headers & sizes.
    p_src = REPO_ROOT / "assets" / "osm2clarion_source.png"
    p_png = REPO_ROOT / "assets" / "osm2clarion.png"
    p_ico = REPO_ROOT / "assets" / "osm2clarion.ico"
    p_large = REPO_ROOT / "installer" / "wizard_large.bmp"
    p_small = REPO_ROOT / "installer" / "wizard_small.bmp"
    for p in (p_src, p_png, p_ico, p_large, p_small):
        check(f"exists_{p.name}", p.is_file() and p.stat().st_size > 100, str(p))

    src_w, src_h, _ = decode_png_rgba(p_src.read_bytes())
    check("asset_source_256", (src_w, src_h) == (SOURCE_SIZE, SOURCE_SIZE), str((src_w, src_h)))

    png_b = p_png.read_bytes()
    check("asset_png_128", png_b[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", png_b[16:24]) == (128, 128))
    ico_b = p_ico.read_bytes()
    check("asset_ico_5sizes", struct.unpack_from("<HHH", ico_b, 0) == (0, 1, len(ICO_SIZES)))
    # Verify <256 entries are standard 32-bit DIB (BITMAPINFOHEADER size=40) and 256 entry is PNG.
    for idx, expected_sz in enumerate(ICO_SIZES):
        w_b, h_b, _cc, _rsv, _pl, _bpp, img_sz, img_off = struct.unpack_from(
            "<BBBBHHII", ico_b, 6 + 16 * idx
        )
        got_sz = 256 if (w_b == 0 and h_b == 0) else w_b
        blob = ico_b[img_off : img_off + img_sz]
        if expected_sz >= 256:
            check(
                f"asset_ico_entry_{expected_sz}_png",
                got_sz == 256 and blob[:8] == b"\x89PNG\r\n\x1a\n",
                f"sz={got_sz}",
            )
        else:
            dib_hdr, dib_w, dib_h, dib_pl, dib_bpp = struct.unpack_from("<IIIHH", blob, 0)
            check(
                f"asset_ico_entry_{expected_sz}_dib32",
                got_sz == expected_sz
                and dib_hdr == 40
                and dib_w == expected_sz
                and dib_h == expected_sz * 2
                and dib_pl == 1
                and dib_bpp == 32,
                f"sz={got_sz} hdr={dib_hdr} {dib_w}x{dib_h} bpp={dib_bpp}",
            )
    lg_b = p_large.read_bytes()
    check(
        "asset_wizard_large_bmp",
        lg_b[:2] == b"BM" and struct.unpack_from("<iiHH", lg_b, 18) == (WIZARD_LARGE[0], WIZARD_LARGE[1], 1, 24),
    )
    sm_b = p_small.read_bytes()
    check(
        "asset_wizard_small_bmp",
        sm_b[:2] == b"BM" and struct.unpack_from("<iiHH", sm_b, 18) == (WIZARD_SMALL[0], WIZARD_SMALL[1], 1, 24),
    )

    print(f"make_assets selftest: {passed}/{passed} PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate osm2clarion icons and Inno Setup wizard artwork")
    ap.add_argument("--selftest", action="store_true", help="Verify codec and generated assets")
    ap.add_argument("--import-png", type=Path, help="Import a source PNG into assets/osm2clarion_source.png")
    ap.add_argument(
        "--inset",
        type=float,
        default=0.0,
        help="Fraction to trim from each edge before rounding when using --import-png (default: 0.0)",
    )
    args = ap.parse_args(argv)
    if args.selftest:
        return run_selftest()
    if args.import_png is not None:
        src_out = import_source_png(args.import_png, inset_frac=args.inset)
        print(f"wrote {src_out.relative_to(REPO_ROOT)} ({src_out.stat().st_size} B)")
    paths = generate_all()
    for p in paths:
        print(f"wrote {p.relative_to(REPO_ROOT)} ({p.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
