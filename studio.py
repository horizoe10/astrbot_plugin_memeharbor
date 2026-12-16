"""Pictures the plugin makes: captions on templates, quote cards, GIF edits,
chat reports and guessing-game crops. Pure Pillow, independent of AstrBot."""

from __future__ import annotations

import io
import random

from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageSequence

from .library import MAX_PIXELS, font

MAX_FRAMES = 300
STYLE_COLORS = {
    "white": ("#ffffff", "#000000"),
    "black": ("#000000", "#ffffff"),
    "yellow": ("#ffd400", "#000000"),
}
DEFAULT_BOX = (0.05, 0.72, 0.9, 0.25)
QUOTE_STYLES = {"语录": "quote", "气泡": "bubble", "报纸": "news", "头条": "news"}
ANIMATED_ONLY = {"倒放", "加速", "慢放"}
EDITS = ("倒放", "加速", "慢放", "鬼畜", "镜像", "翻转", "旋转", "裁边", "黑白")


def load_frames(source):
    """RGBA frames, per-frame durations (ms) and the loop count of a picture."""
    with Image.open(
        io.BytesIO(source) if isinstance(source, bytes) else source
    ) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("图片像素过大")
        loop = image.info.get("loop", 0)
        frames, durations = [], []
        for frame in ImageSequence.Iterator(image):
            frames.append(ImageOps.exif_transpose(frame).convert("RGBA"))
            durations.append(max(20, int(frame.info.get("duration", 80) or 80)))
            if len(frames) >= MAX_FRAMES:
                break
    return frames, durations, loop


def encode(frames, durations, loop=0):
    """GIF bytes for an animation, PNG bytes for a single frame; with the suffix."""
    buffer = io.BytesIO()
    if len(frames) == 1:
        frames[0].save(buffer, format="PNG", optimize=True)
        return buffer.getvalue(), ".png"
    frames[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=loop,
        disposal=2,
        optimize=True,
    )
    return buffer.getvalue(), ".gif"


def wrap(draw, text, face, width):
    """Lines of text that fit a width, breaking anywhere (CJK has no spaces)."""
    lines = []
    for paragraph in text.split("\n"):
        line = ""
        for char in paragraph:
            if line and draw.textlength(line + char, font=face) > width:
                lines.append(line)
                line = char
            else:
                line += char
        lines.append(line)
    return lines


def fit(draw, text, width, height, largest, smallest=12):
    """The largest font size (and its lines) whose wrapped text fits the box."""
    size = max(smallest, int(largest))
    while True:
        face = font(size)
        lines = wrap(draw, text, face, width)
        if size <= smallest or len(lines) * size * 1.25 <= height:
            return size, lines
        size -= 2


# ---------- captions on templates ----------


def caption(source, text, box=None, style="white"):
    """Write text into a box of a picture (every frame of a GIF)."""
    text = text.strip()
    if not text:
        raise ValueError("请写上要配的文字")
    frames, durations, loop = load_frames(source)
    width, height = frames[0].size
    x, y, w, h = box or DEFAULT_BOX
    left, top = int(x * width), int(y * height)
    box_width, box_height = max(8, int(w * width)), max(8, int(h * height))
    measure = ImageDraw.Draw(frames[0])
    size, lines = fit(measure, text, box_width, box_height, box_height * 0.8)
    fill, stroke = STYLE_COLORS.get(style, STYLE_COLORS["white"])
    face = font(size)
    line_height = size * 1.25
    start = top + (box_height - line_height * len(lines)) / 2
    for frame in frames:
        draw = ImageDraw.Draw(frame)
        for index, line in enumerate(lines):
            offset = (box_width - draw.textlength(line, font=face)) / 2
            draw.text(
                (left + offset, start + index * line_height),
                line,
                font=face,
                fill=fill,
                stroke_width=max(1, size // 10),
                stroke_fill=stroke,
            )
    return encode(frames, durations, loop)


# ---------- quote cards (入典) ----------


def avatar_circle(data, name, size, grey=False):
    """A round avatar; without a picture, the name's first character on a colour."""
    if data:
        with Image.open(io.BytesIO(data)) as source:
            face = ImageOps.fit(source.convert("RGB"), (size, size))
        if grey:
            face = ImageOps.grayscale(face).convert("RGB")
    else:
        palette = ("#5b8def", "#ef7d5b", "#4fb286", "#b26fd6", "#e0a526")
        face = Image.new("RGB", (size, size), palette[sum(map(ord, name or "?")) % 5])
        draw = ImageDraw.Draw(face)
        letter = (name or "?")[0]
        letter_face = font(int(size * 0.5))
        draw.text(
            ((size - draw.textlength(letter, font=letter_face)) / 2, size * 0.2),
            letter,
            font=letter_face,
            fill="white",
        )
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
    result = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    result.paste(face, (0, 0), mask)
    return result


def quote_card(text, name, avatar=None, style="quote", date=""):
    """A shareable card for a member's memorable line; PNG bytes."""
    text, name = text.strip()[:200], (name or "群友").strip()[:20]
    probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    if style == "bubble":
        size, lines = fit(probe, text, 560, 10_000, 34, 34)
        bubble_height = int(len(lines) * size * 1.3 + 44)
        bubble_width = int(
            max(probe.textlength(line, font=font(size)) for line in lines) + 52
        )
        canvas = Image.new("RGB", (760, bubble_height + 110), "#ededed")
        draw = ImageDraw.Draw(canvas)
        face = avatar_circle(avatar, name, 84)
        canvas.paste(face, (28, 30), face)
        draw.text((136, 26), name, font=font(22), fill="#7a7a7a")
        draw.rounded_rectangle(
            (130, 62, 130 + bubble_width, 62 + bubble_height), radius=18, fill="white"
        )
        draw.polygon([(130, 84), (116, 96), (130, 104)], fill="white")
        for index, line in enumerate(lines):
            draw.text(
                (156, 84 + index * size * 1.3), line, font=font(size), fill="#111111"
            )
    elif style == "news":
        size, lines = fit(probe, text, 780, 10_000, 58, 58)
        height = int(330 + len(lines) * size * 1.3)
        canvas = Image.new("RGB", (900, height), "#f3eee2")
        draw = ImageDraw.Draw(canvas)
        title = "群 聊 日 报"
        draw.text(
            ((900 - draw.textlength(title, font=font(64))) / 2, 34),
            title,
            font=font(64),
            fill="#1c1c1c",
            stroke_width=1,
            stroke_fill="#1c1c1c",
        )
        draw.line((50, 124, 850, 124), fill="#1c1c1c", width=4)
        draw.line((50, 132, 850, 132), fill="#1c1c1c", width=1)
        draw.text((52, 142), date or "本期头条", font=font(22), fill="#5c5446")
        for index, line in enumerate(lines):
            draw.text(
                (60, 196 + index * size * 1.3),
                line,
                font=font(size),
                fill="#111111",
                stroke_width=1,
                stroke_fill="#111111",
            )
        byline = f"—— 本报记者 {name} 报道"
        draw.text(
            (850 - draw.textlength(byline, font=font(26)), height - 80),
            byline,
            font=font(26),
            fill="#5c5446",
        )
    else:
        size, lines = fit(probe, text, 520, 10_000, 44, 44)
        height = max(420, int(len(lines) * size * 1.35 + 220))
        canvas = Image.new("RGB", (900, height), "#0d0d0d")
        draw = ImageDraw.Draw(canvas)
        face = avatar_circle(avatar, name, 240, grey=True)
        canvas.paste(face, (50, (height - 240) // 2), face)
        draw.text((330, 60), "“", font=font(96), fill="#4a4a4a")
        top = (height - len(lines) * size * 1.35) / 2 - 20
        for index, line in enumerate(lines):
            draw.text(
                (340, top + index * size * 1.35), line, font=font(size), fill="#f5f5f5"
            )
        signature = f"—— {name}"
        draw.text(
            (860 - draw.textlength(signature, font=font(30)), height - 90),
            signature,
            font=font(30),
            fill="#9a9a9a",
        )
    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


# ---------- picture edits (改图) ----------


def trim_box(frame):
    """The content box inside a plain border: the corner's colour, or transparency."""
    alpha = frame.getchannel("A")
    if alpha.getpixel((0, 0)) < 8:
        return alpha.point(lambda v: 255 if v > 8 else 0).getbbox()
    rgb = frame.convert("RGB")
    background = Image.new("RGB", rgb.size, rgb.getpixel((0, 0)))
    difference = ImageChops.difference(rgb, background).convert("L")
    return difference.point(lambda v: 255 if v > 24 else 0).getbbox()


def edit(source, operation):
    """Apply one 改图 operation; returns (bytes, suffix)."""
    if operation not in EDITS:
        raise ValueError("可以用的改图：" + "、".join(EDITS) + "，以及「闪图」")
    frames, durations, loop = load_frames(source)
    animated = len(frames) > 1
    if operation in ANIMATED_ONLY and not animated:
        raise ValueError(
            f"这张不是动图，不能{operation}；可以试试镜像、翻转、鬼畜或裁边"
        )
    if operation == "倒放":
        frames, durations = frames[::-1], durations[::-1]
    elif operation == "加速":
        if min(durations) <= 30:
            # GIF delays below ~20 ms are ignored by players; drop frames instead.
            frames, durations = frames[::2], [d * 2 for d in durations[::2]]
        durations = [max(20, d // 2) for d in durations]
    elif operation == "慢放":
        durations = [min(1000, d * 2) for d in durations]
    elif operation == "鬼畜":
        if animated:
            back = frames[-2:0:-1]
            frames = frames + back
            durations = [max(20, int(d * 0.6)) for d in durations + durations[-2:0:-1]]
        else:
            base = frames[0]
            shaken = []
            rng = random.Random(7)
            shift = max(2, min(base.size) // 25)
            for _ in range(8):
                frame = Image.new("RGBA", base.size, (0, 0, 0, 0))
                moved = base.rotate(
                    rng.uniform(-6, 6), resample=Image.Resampling.BICUBIC
                )
                frame.paste(
                    moved,
                    (rng.randint(-shift, shift), rng.randint(-shift, shift)),
                    moved,
                )
                shaken.append(frame)
            frames, durations = shaken, [60] * len(shaken)
    elif operation == "镜像":
        frames = [ImageOps.mirror(f) for f in frames]
    elif operation == "翻转":
        frames = [ImageOps.flip(f) for f in frames]
    elif operation == "旋转":
        frames = [f.rotate(-90, expand=True) for f in frames]
    elif operation == "黑白":
        frames = [
            Image.merge("RGBA", [ImageOps.grayscale(f)] * 3 + [f.getchannel("A")])
            for f in frames
        ]
    elif operation == "裁边":
        box = trim_box(frames[0])
        if not box or box == (0, 0, *frames[0].size):
            raise ValueError("这张图没有可以裁掉的纯色边")
        frames = [f.crop(box) for f in frames]
    return encode(frames, durations, loop)


def flash(sources, interval=120):
    """Alternate two or more pictures as a flashing GIF."""
    if len(sources) < 2:
        raise ValueError(
            "闪图需要两张图：同时附上两张，或写两个编号，例如「改图 闪图 12 34」"
        )
    firsts = [load_frames(source)[0][0] for source in sources[:6]]
    size = firsts[0].size
    scale = min(1.0, 512 / max(size))
    size = (max(16, int(size[0] * scale)), max(16, int(size[1] * scale)))
    frames = [ImageOps.pad(f, size, color=(255, 255, 255, 0)) for f in firsts]
    return encode(frames, [interval] * len(frames), 0)


# ---------- guessing game ----------


def crop_challenge(source, level=0, mode="局部", seed=None):
    """A hint picture: a random part of it (larger each level) or a mosaic."""
    frames, _, _ = load_frames(source)
    image = frames[len(frames) // 2].convert("RGB")
    rng = random.Random(seed)
    if mode == "马赛克":
        block = max(2, min(image.size) // (6 + level * 6))
        small = image.resize(
            (max(1, image.width // block), max(1, image.height // block)),
            Image.Resampling.BILINEAR,
        )
        result = small.resize(image.size, Image.Resampling.NEAREST)
    else:
        share = (0.35, 0.6, 0.85)[min(level, 2)]
        width, height = (
            max(8, int(image.width * share)),
            max(8, int(image.height * share)),
        )
        left = rng.randint(0, image.width - width)
        top = rng.randint(0, image.height - height)
        result = image.crop((left, top, left + width, top + height))
    scale = 360 / max(result.size)
    result = result.resize(
        (max(16, int(result.width * scale)), max(16, int(result.height * scale))),
        Image.Resampling.LANCZOS,
    )
    buffer = io.BytesIO()
    result.save(buffer, format="PNG")
    return buffer.getvalue()


# ---------- monthly and yearly reports ----------


def report_card(title, period, data, pictures):
    """A long JPEG summarising a group's month or year; pictures are (path, sends)."""
    width = 900
    sections = [
        ("斗图王", [f"{name} · 发起 {n} 次" for name, n in data["senders"]]),
        ("进货王", [f"{name} · 收了 {n} 张" for name, n in data["collectors"]]),
        ("猜图王", [f"{name} · 猜对 {n} 次" for name, n in data["winners"]]),
        ("热门说法", [f"{word} · {n} 次" for word, n in data["words"]]),
        ("没搜到的词", [f"{word} · {n} 次" for word, n in data["misses"]]),
    ]
    sections = [(head, lines) for head, lines in sections if lines]
    rows = (len(pictures) + 2) // 3
    height = 330 + rows * 300 + sum(70 + 44 * len(lines) for _, lines in sections) + 60
    canvas = Image.new("RGB", (width, height), "#f4f6fb")
    draw = ImageDraw.Draw(canvas)
    draw.rectangle((0, 0, width, 170), fill="#2f6bea")
    draw.text((40, 34), title, font=font(46), fill="white")
    draw.text((42, 104), period, font=font(26), fill="#dbe6ff")
    stats = [
        ("发图", data["sends"], "次"),
        ("搜图", data["searches"], "次"),
        ("新收", data["collected"], "张"),
    ]
    for index, (label, value, unit) in enumerate(stats):
        x = 40 + index * 286
        draw.rounded_rectangle((x, 196, x + 264, 296), radius=16, fill="white")
        draw.text((x + 22, 208), label, font=font(22), fill="#6b778c")
        draw.text((x + 22, 238), f"{value} {unit}", font=font(38), fill="#132340")
    y = 330
    if pictures:
        draw.text((40, y - 8), "本期最常发的图", font=font(28), fill="#132340")
        y += 40
        for index, (path, sends) in enumerate(pictures):
            x, top = 40 + (index % 3) * 280, y + (index // 3) * 300
            draw.rounded_rectangle(
                (x, top, x + 260, top + 280), radius=14, fill="white"
            )
            try:
                with Image.open(path) as source:
                    tile = ImageOps.pad(
                        source.convert("RGB"), (240, 220), color="#ffffff"
                    )
                canvas.paste(tile, (x + 10, top + 10))
            except (AttributeError, OSError, ValueError):
                # path is None when the picture's original is gone.
                draw.text(
                    (x + 60, top + 100), "原图缺失", font=font(22), fill="#b35454"
                )
            draw.text(
                (x + 14, top + 240),
                f"第 {index + 1} 名 · 发了 {sends} 次",
                font=font(20),
                fill="#526075",
            )
        y += rows * 300
    for head, lines in sections:
        draw.text((40, y + 10), head, font=font(28), fill="#132340")
        y += 56
        for line in lines:
            draw.text((60, y), line[:40], font=font(24), fill="#3b4658")
            y += 44
        y += 14
    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=88)
    return buffer.getvalue()
