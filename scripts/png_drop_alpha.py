"""Flatten a PNG onto black and rewrite it as opaque RGB (colour type 2).

The App Store rejects app icons that carry an alpha channel at all — even a
fully-opaque one — and this machine has neither Pillow nor ImageMagick, so the
round trip is done here with nothing but zlib and struct.

    python3 scripts/png_drop_alpha.py in.png out.png
"""

import struct
import sys
import zlib

SIG = b"\x89PNG\r\n\x1a\n"


def read_chunks(blob):
    if blob[:8] != SIG:
        raise ValueError("not a PNG")
    pos = 8
    while pos < len(blob):
        (length,) = struct.unpack(">I", blob[pos : pos + 4])
        yield blob[pos + 4 : pos + 8], blob[pos + 8 : pos + 8 + length]
        pos += 12 + length


def chunk(ctype, data):
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def unfilter(raw, width, height, bpp):
    """Reverse the per-scanline filters, returning flat channel bytes."""
    stride = width * bpp
    out = bytearray()
    prev = bytearray(stride)
    pos = 0
    for _ in range(height):
        ftype = raw[pos]
        pos += 1
        line = bytearray(raw[pos : pos + stride])
        pos += stride
        for i in range(stride):
            a = line[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            if ftype == 1:
                line[i] = (line[i] + a) & 0xFF
            elif ftype == 2:
                line[i] = (line[i] + b) & 0xFF
            elif ftype == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif ftype == 4:
                line[i] = (line[i] + paeth(a, b, c)) & 0xFF
            elif ftype != 0:
                raise ValueError(f"bad filter type {ftype}")
        out += line
        prev = line
    return out


def main(src, dst):
    blob = open(src, "rb").read()
    ihdr, idat = None, b""
    for ctype, data in read_chunks(blob):
        if ctype == b"IHDR":
            ihdr = data
        elif ctype == b"IDAT":
            idat += data

    width, height, depth, colour, _comp, _filt, interlace = struct.unpack(">IIBBBBB", ihdr)
    if depth != 8 or interlace != 0:
        raise ValueError(f"unsupported PNG: depth={depth} interlace={interlace}")
    if colour not in (2, 6):
        raise ValueError(f"unsupported colour type {colour} (want RGB or RGBA)")
    channels = 4 if colour == 6 else 3

    pixels = unfilter(zlib.decompress(idat), width, height, channels)

    rgb = bytearray(width * height * 3)
    for i in range(width * height):
        s, d = i * channels, i * 3
        a = pixels[s + 3] if colour == 6 else 255
        rgb[d] = pixels[s] * a // 255
        rgb[d + 1] = pixels[s + 1] * a // 255
        rgb[d + 2] = pixels[s + 2] * a // 255

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)  # filter: None — the art is flat, zlib copes fine
        raw += rgb[y * stride : (y + 1) * stride]

    out = SIG
    out += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    out += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    out += chunk(b"IEND", b"")
    open(dst, "wb").write(out)
    print(f"  {dst}  {width}x{height} RGB, no alpha, {len(out):,} bytes")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
