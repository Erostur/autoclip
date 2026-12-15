"""Generate bundled EKRAN KESİTİ branding assets on first use.

The source art is recreated as a lightweight vector-like Pillow composition so the
app ships the channel identity without asking the user to upload files.
"""
from __future__ import annotations

from pathlib import Path

from backend.core import project_cancellation

from PIL import Image, ImageDraw, ImageFont

from backend.core.path_utils import get_data_directory
from backend.utils.ffmpeg_utils import get_ffmpeg_path


def _font(size: int, bold: bool = True):
    candidates = (
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/Library/Fonts/Arial Bold.ttf" if bold else "/Library/Fonts/Arial.ttf",
    )
    for item in candidates:
        try:
            return ImageFont.truetype(item, size=size)
        except OSError:
            pass
    return ImageFont.load_default()


def _draw_logo(size: int = 512) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = int(size * 0.035)
    draw.ellipse((margin, margin, size-margin, size-margin), fill=(242, 242, 239, 255), outline=(255, 35, 48, 255), width=max(5, size//70))
    # Screen frame and play symbol.
    x0, y0, x1, y1 = int(size*.22), int(size*.28), int(size*.78), int(size*.69)
    draw.rounded_rectangle((x0, y0, x1, y1), radius=int(size*.055), outline=(8, 8, 10, 255), width=max(12, size//24))
    draw.polygon([(int(size*.45), int(size*.37)), (int(size*.62), int(size*.485)), (int(size*.45), int(size*.60))], fill=(8, 8, 10, 255))
    draw.arc((int(size*.10), int(size*.08), int(size*.90), int(size*.90)), 205, 330, fill=(235, 20, 35, 255), width=max(7, size//55))
    draw.line([(int(size*.20), int(size*.70)), (int(size*.82), int(size*.34))], fill=(220, 18, 35, 255), width=max(9, size//38))
    draw.line([(int(size*.23), int(size*.74)), (int(size*.84), int(size*.38))], fill=(12, 12, 14, 255), width=max(4, size//90))
    return image


def _draw_outro(logo: Image.Image) -> Image.Image:
    w, h = 1080, 1920
    image = Image.new("RGB", (w, h))
    px = image.load()
    for y in range(h):
        t = y / max(1, h-1)
        base = (int(4+8*t), int(5+2*t), int(10+7*t))
        for x in range(w):
            glow = max(0.0, 1.0 - abs(x-w*.5)/(w*.8)) * max(0.0, 1.0-abs(y-h*.42)/(h*.55))
            px[x, y] = (min(255, int(base[0]+28*glow)), min(255, int(base[1]+2*glow)), min(255, int(base[2]+5*glow)))
    draw = ImageDraw.Draw(image)
    red = (235, 25, 42)
    for inset, width in ((38, 5), (58, 2)):
        draw.rounded_rectangle((inset, inset, w-inset, h-inset), radius=55, outline=red, width=width)
    # Film-strip accents.
    for y in (150, 1660):
        draw.line((0, y, w, y+90), fill=(85, 85, 92), width=22)
        for x in range(30, w, 105):
            draw.rectangle((x, y+8, x+48, y+27), fill=(12, 12, 15))
    mark = logo.resize((500, 500), Image.Resampling.LANCZOS)
    image.paste(mark, (290, 300), mark)
    draw = ImageDraw.Draw(image)
    title_font = _font(104)
    title = "EKRAN KESİTİ"
    box = draw.textbbox((0, 0), title, font=title_font)
    draw.text(((w-(box[2]-box[0]))/2, 875), title, font=title_font, fill=(245,245,245), stroke_width=2, stroke_fill=(80,80,80))
    # Red underline.
    draw.rounded_rectangle((160, 1005, 920, 1020), radius=8, fill=red)
    tagline = "Kaçırdığın anlar burada!"
    tagline_font = _font(44, False)
    box = draw.textbbox((0,0), tagline, font=tagline_font)
    draw.text(((w-(box[2]-box[0]))/2, 1080), tagline, font=tagline_font, fill=(225,225,230))
    # Subscribe button.
    draw.rounded_rectangle((170, 1290, 910, 1470), radius=55, fill=(205, 10, 28), outline=(255,75,85), width=7)
    sub_font = _font(76)
    label = "▶  ABONE OL"
    box = draw.textbbox((0,0), label, font=sub_font)
    draw.text(((w-(box[2]-box[0]))/2, 1335), label, font=sub_font, fill=(255,255,255))
    footer = "BEĞEN  •  YORUM YAP  •  PAYLAŞ"
    foot_font = _font(34)
    box = draw.textbbox((0,0), footer, font=foot_font)
    draw.text(((w-(box[2]-box[0]))/2, 1570), footer, font=foot_font, fill=(230,230,235))
    return image


def ensure_default_branding_assets() -> dict[str, Path]:
    root = get_data_directory() / "default-branding"
    root.mkdir(parents=True, exist_ok=True)
    logo_path = root / "ekran-kesiti-logo.png"
    poster_path = root / "ekran-kesiti-outro.png"
    video_path = root / "ekran-kesiti-outro-3s.mp4"
    logo = _draw_logo()
    if not logo_path.is_file():
        logo.save(logo_path, format="PNG", optimize=True)
    if not video_path.is_file() or video_path.stat().st_size < 10_000:
        _draw_outro(logo).save(poster_path, format="PNG", optimize=True)
        command = [
            get_ffmpeg_path(), "-v", "error", "-y", "-loop", "1", "-i", str(poster_path),
            "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=0.35",
            "-vf", "scale=1080:1920,zoompan=z='min(zoom+0.00035,1.03)':d=90:s=1080x1920:fps=30,fade=t=out:st=2.65:d=0.35",
            "-af", "aformat=channel_layouts=stereo,adelay=2200|2200,apad,atrim=0:3,afade=t=out:st=2.65:d=0.35", "-t", "3", "-r", "30",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(video_path),
        ]
        project_cancellation.run(command, check=True, capture_output=True, timeout=120)
    return {"logo": logo_path, "outro": video_path}
