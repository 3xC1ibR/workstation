"""Render speech-driven cyan ribbon waves on a black television frame."""

import math
import subprocess
import wave
from functools import lru_cache
from pathlib import Path

import aggdraw
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

STYLE = {
    "width": 1280, "height": 720, "fps": 30, "render_scale": 1, "strand_width": 1.55,
    "background": (0, 0, 0), "cyan": (58, 227, 255), "blue": (21, 149, 212),
    "label_color": (182, 198, 207), "label_size": 25, "inset": 52,
    "lead_seconds": 0.8, "tail_seconds": 0.8,
    "ribbon_count": 4, "strands": 30, "points": 420,
    "ribbon_emphasis": (1.0, 0.82, 0.73, 0.67),
    "amplitude": 165, "spread": 91, "center": 0.53,
    "bloom_radius": 1.4, "bloom_amount": 0.28,
    "attack": 0.045, "release": 0.55,
}


def read_audio(path):
    with wave.open(str(path), "rb") as source:
        if source.getsampwidth() != 2 or source.getnchannels() != 1:
            raise ValueError("The visualizer needs mono 16-bit PCM audio.")
        rate = source.getframerate()
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768
    return samples, rate


def analyze_audio(path):
    samples, rate = read_audio(path)
    samples = np.pad(samples, (round(STYLE["lead_seconds"] * rate), round(STYLE["tail_seconds"] * rate)))
    count = math.ceil(len(samples) / rate * STYLE["fps"])
    window_size = 2048
    window = np.hanning(window_size)
    padded = np.pad(samples, (window_size // 2, window_size))
    frequencies = np.fft.rfftfreq(window_size, 1 / rate)
    bands = ((80, 350), (350, 1200), (1200, 3500), (3500, 9000))
    features = np.zeros((count, 5), dtype=np.float32)
    for frame in range(count):
        start = round(frame / STYLE["fps"] * rate)
        segment = padded[start:start + window_size]
        features[frame, 0] = np.sqrt(np.mean(segment ** 2))
        spectrum = np.abs(np.fft.rfft(segment * window)) ** 2
        for column, (lower, upper) in enumerate(bands, 1):
            selected = spectrum[(frequencies >= lower) & (frequencies < upper)]
            features[frame, column] = np.sqrt(np.mean(selected)) if len(selected) else 0
    for column in range(features.shape[1]):
        peak = np.percentile(features[:, column], 96)
        if peak > 1e-8:
            features[:, column] = np.clip(features[:, column] / peak, 0, 1)
        else:
            features[:, column] = 0
    previous = np.zeros(5, dtype=np.float32)
    for frame in range(count):
        seconds = np.where(features[frame] > previous, STYLE["attack"], STYLE["release"])
        weight = 1 - np.exp(-1 / STYLE["fps"] / seconds)
        previous += weight * (features[frame] - previous)
        features[frame] = previous
    return features


@lru_cache(maxsize=1)
def label_font():
    for filename in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(filename).is_file():
            return ImageFont.truetype(filename, STYLE["label_size"])
    return ImageFont.load_default(size=STYLE["label_size"])


def render_frame(seconds, features, sender):
    scale = STYLE["render_scale"]
    width, height = STYLE["width"] * scale, STYLE["height"] * scale
    image = Image.new("RGB", (width, height), STYLE["background"])
    x = np.linspace(-0.12, 1.12, STYLE["points"])
    pixels = x * width
    energy = float(features[0])
    for ribbon in range(STYLE["ribbon_count"]):
        layer = Image.new("RGB", (width, height), STYLE["background"])
        pen = aggdraw.Draw(layer)
        spectral = float(features[1 + ribbon])
        amplitude = scale * STYLE["amplitude"] * (0.36 + 0.64 * math.sqrt(energy)) * (0.72 + ribbon * 0.09)
        phase = x * math.pi * (2.2 + ribbon * 0.3) + seconds * (0.48 + ribbon * 0.12)
        phase += ribbon * 1.67
        carrier = np.sin(phase) + 0.32 * np.sin(phase * 1.7 - seconds * 0.21 + ribbon)
        center = height * STYLE["center"] + amplitude * carrier
        spread = scale * STYLE["spread"] * (0.45 + 0.55 * math.sqrt(energy)) * (0.7 + 0.3 * spectral)
        taper = 0.32 + 0.68 * np.sin(phase * 0.63 + ribbon) ** 2
        for strand in range(STYLE["strands"]):
            depth = strand / (STYLE["strands"] - 1)
            position = depth * 2 - 1
            y = center + position * spread * taper
            y += np.sin(phase * 1.1 + position * 1.7 + seconds * 0.18) * spread * 0.19
            luminosity = (0.2 + 0.8 * math.sin(math.pi * depth) ** 0.7) * (0.27 + 0.73 * math.sqrt(energy))
            luminosity *= STYLE["ribbon_emphasis"][ribbon] * 0.95
            mix = 0.5 + 0.5 * math.sin(ribbon * 1.5 + depth * math.pi)
            color = tuple(round((a * mix + b * (1 - mix)) * luminosity)
                          for a, b in zip(STYLE["cyan"], STYLE["blue"], strict=True))
            points = np.column_stack((pixels, y)).ravel().tolist()
            pen.path(aggdraw.Path(points), aggdraw.Pen(color, STYLE["strand_width"] * scale))
        pen.flush()
        image = ImageChops.add(image, layer)
    if scale != 1:
        image = image.resize((STYLE["width"], STYLE["height"]), Image.Resampling.LANCZOS)
    bloom = image.filter(ImageFilter.GaussianBlur(STYLE["bloom_radius"]))
    image = ImageChops.add(image, Image.blend(Image.new("RGB", image.size), bloom, STYLE["bloom_amount"]))
    fade = min(1, seconds / 0.5)
    if fade < 1:
        image = Image.blend(Image.new("RGB", image.size), image, fade)
    pen = ImageDraw.Draw(image)
    font = label_font()
    label = f"Message from {sender}"
    maximum = STYLE["width"] - 2 * STYLE["inset"]
    if pen.textlength(label, font=font) > maximum:
        while label and pen.textlength(label + "…", font=font) > maximum:
            label = label[:-1]
        label += "…"
    pen.text((STYLE["inset"], STYLE["inset"]), label, font=font, fill=STYLE["label_color"])
    return image


def render_video(audio, destination, sender):
    features = analyze_audio(audio)
    duration = len(features) / STYLE["fps"]
    command = [
        "ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{STYLE['width']}x{STYLE['height']}", "-r", str(STYLE["fps"]), "-i", "pipe:0",
        "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0",
        "-af", f"adelay={round(STYLE['lead_seconds'] * 1000)},apad=pad_dur={STYLE['tail_seconds']}",
        "-t", str(duration), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-profile:v", "high", "-level:v", "4.1", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
        str(destination),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            for frame, feature in enumerate(features):
                process.stdin.write(render_frame(frame / STYLE["fps"], feature, sender).tobytes())
            process.stdin.close()
            process.stderr.read()
            if process.wait(timeout=30):
                raise RuntimeError("The message video encoder failed.")
        except BaseException:
            process.terminate()
            process.wait(timeout=10)
            raise
    return duration
