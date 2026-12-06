"""Vídeo de câmera de mentira (Y4M) mostrando um QR code, para o Chromium do teste "ler" o
código com a câmera, como o celular faz.

Uso: python e2e/qr_video.py <texto> <saida.y4m>
"""

import sys

import segno

text, out = sys.argv[1], sys.argv[2]
SCALE, BORDER = 6, 6
matrix = [list(row) for row in segno.make(text, error="l").matrix]
size = (len(matrix) + 2 * BORDER) * SCALE
size += size % 2
width, height = size + 160, size + 80  # fundo branco em volta, como numa foto
luma = bytearray([235]) * (width * height)
ox, oy = (width - size) // 2, (height - size) // 2
for r, row in enumerate(matrix):
    for c, dark in enumerate(row):
        if dark:
            for dy in range(SCALE):
                start = (oy + (r + BORDER) * SCALE + dy) * width + ox + (c + BORDER) * SCALE
                luma[start : start + SCALE] = bytes([16]) * SCALE
chroma = bytes([128]) * ((width // 2) * (height // 2))
with open(out, "wb") as f:
    f.write(f"YUV4MPEG2 W{width} H{height} F10:1 Ip A1:1 C420jpeg\n".encode())
    for _ in range(10):
        f.write(b"FRAME\n" + bytes(luma) + chroma + chroma)
