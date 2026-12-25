# Accuracy by image type

193 images were traced through the MCP server (`convert_image_to_svg`, default `hybrid`
mode with no model running, so deterministic presets) and each SVG was rendered back with
cairosvg and compared with its source at the source's size (long side capped at 1024 px):
SSIM of luminance on a white background, mean CIE76 colour difference (ΔE, under ~2.3 is
hard to see), file size and conversion time.

The images: open-licensed flags (flag-icons, MIT), emoji (Twemoji, CC-BY 4.0), outline and
filled UI icons (Tabler, MIT), single-colour brand marks (Simple Icons data), scikit-image's
sample photos and scans, generated text, gradients, pixel art, odd sizes, soft transparency
and degraded copies (JPEG, noise, blur, scans), plus real app screenshots, logos, game art
and illustrations. They are not in this repository.

| Image type | n | SSIM before | SSIM after | ΔE before → after | median kB before → after | median ms before → after |
|---|---|---|---|---|---|---|
| soft transparency (shadows, glows) | 5 | 0.65 | 0.65 | 19.4 → 19.4 | 4 → 6 | 67 → 72 |
| pixel art and sprite sheets | 12 | 0.71 | 0.72 | 12.4 → 8.4 | 11 → 14 | 88 → 120 |
| photos | 12 | 0.71 | 0.86 | 5.9 → 3.5 | 188 → 554 | 914 → 2578 |
| text and app screenshots | 18 | 0.81 | 0.90 | 4.6 → 2.5 | 17 → 100 | 220 → 949 |
| illustrations | 16 | 0.84 | 0.90 | 8.5 → 5.3 | 116 → 327 | 699 → 2041 |
| line art and outline icons | 18 | 0.88 | 0.93 | 2.0 → 1.7 | 1 → 1 | 31 → 27 |
| gradients | 4 | 0.94 | 0.96 | 43.1 → 2.0 | 0 → 8 | 95 → 294 |
| emoji | 26 | 0.94 | 0.94 | 1.7 → 1.6 | 7 → 7 | 69 → 72 |
| flat icons | 14 | 0.95 | 0.95 | 1.4 → 1.4 | 1 → 1 | 35 → 34 |
| logos | 28 | 0.96 | 0.96 | 1.9 → 1.7 | 7 → 10 | 110 → 169 |
| degraded copies | 7 | 0.96 | 0.97 | 2.0 → 1.7 | 76 → 136 | 336 → 719 |
| flags | 24 | 0.98 | 0.98 | 0.8 → 0.8 | 11 → 11 | 118 → 128 |
| odd sizes (3 px to 4000 px, 20:1) | 9 | 0.99 | 0.99 | 0.4 → 0.4 | 3 → 3 | 45 → 70 |
| **all** | 193 | 0.92 | 0.94 | 2.3 → 2.0 | 7 → 12 | 100 → 127 |

"Before" is main at f19d280; "after" adds the photo preset change, pixel-art tracing,
gradient retry and alpha-aware potrace from the `accuracy-fixes` branch. Nothing failed or
timed out. The slowest image (a 1000 px deep-sky photo) took 30 s after the change, 7 s
before.

## Single-colour artwork and the quality score (second round)

Single-colour logos and icons on a transparent background now trace with potrace from
their alpha channel, in their own colour, instead of vtracer. On the same 193 images:
flat icons 0.948 → 0.982 SSIM, logos 0.955 → 0.971, opaque-area overlap for logos
0.959 → 0.996, 17 images better and none worse (64 px brand marks 0.66 → 0.97).
Median over all images 0.942 → 0.947.

The built-in pixel score used mean pixel difference at 256 px, which rated 12 images 0.85+
whose SSIM was under 0.8 (lost text, mushy faces). It is now the lower of luminance SSIM
and colour difference at up to 512 px: correlation with an independent SSIM at full size
went from 0.43 to 0.95, with no image scored under 0.8 whose SSIM was 0.9 or more. Hybrid
mode with a frontier key will escalate a few more images (18 of 193 under 0.80, was 14).

## Soft transparency (third round)

Images where at least 10% of the visible pixels are partly transparent (drop shadows,
glows, see-through fills, soft-edged sprites) are traced once per band of alpha values
(16-71, 72-127, 128-183, 184-239, 240-255), each band drawn at its mean opacity.
Soft-transparency images 0.653 → 0.924 SSIM (colour error 19.4 → 1.4, opaque-area overlap
0.63 → 0.99); game sprite sheets 0.716 → 0.866. 11 images better; one sprite sheet 0.831 →
0.818 on white but better on black and in alpha. Median over all images 0.947 → 0.948;
images under 0.8 SSIM 26 → 19.

## Tiny icons, native-size pixel art and dithering (fourth round)

- **Tiny multi-colour artwork** (up to 96 px) is enlarged before tracing, with each soft edge
  settled on one of the artwork's own colours, so thin strokes survive and shapes stay sharp.
  24 Twemoji drawn at each size, SSIM at that size and, scaled up to 256 px, against the
  original drawing:

  | Size | SSIM before → after | against the original at 256 px | median kB |
  |---|---|---|---|
  | 24 px | 0.744 → 0.971 | 0.767 → 0.852 | 1 → 11 |
  | 36 px | 0.798 → 0.970 | 0.823 → 0.922 | 1 → 10 |
  | 48 px | 0.827 → 0.968 | 0.831 → 0.933 | 2 → 10 |
  | 64 px | 0.840 → 0.970 | 0.842 → 0.948 | 3 → 11 |
  | 96 px | 0.869 → 0.965 | 0.863 → 0.953 | 4 → 9 |

  Thumbnails of photos and smooth gradients are left as they were.
- **Pixel art at its native size** (up to 64 px, hard edges, at most 32 colours) is recognised
  and traced exactly, one square per pixel.
- **Dithered pictures** are smoothed into tones first. A 256 px radial gradient dithered to
  black and white: 2219 specks → 179 shapes, 329 → 96 kB.

## What still loses detail

- **Small text** (under ~16 px) is kept as blobs, not letters. Tracing cannot do better;
  OCR to `<text>` would.
- **Soft transparency** comes back in five opacity steps, so a smooth shadow shows faint
  rings up close.
- **Sprite sheets** of tiny anti-aliased sprites over 96 px in total still blur.
- **Halftone prints** (large dots) are traced dot by dot.
