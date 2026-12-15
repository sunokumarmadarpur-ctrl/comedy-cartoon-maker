import os
import re
import math
import base64
import asyncio
import random
import urllib.parse
import requests
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageEnhance

if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.LANCZOS

import edge_tts
from moviepy.editor import (
    AudioFileClip,
    ImageClip,
    VideoClip,
    CompositeVideoClip,
    CompositeAudioClip,
    concatenate_videoclips,
    concatenate_audioclips,
)
from moviepy.audio.AudioClip import AudioArrayClip

CF_ACCOUNT_ID = "673e04d697487a044459a4d3a30333d6"
CF_API_TOKEN = "cfut_nCW8uixYk8yLOw9G8qMozhaGW2vIQ7tWqDJE3ZoN30ebac87"

SCRIPT_TEXT = os.environ.get(
    "REEL_SCRIPT",
    "एक कंजूस सेठ ने यमराज को भी उधार पर टरका दिया। यमराज बोले चलो तुम्हारा समय पूरा हुआ। सेठ बोला भाईसाब कल आना आज खाता बंद है।",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "जब कंजूस सेठ ने यमराज को ही उधार पर टरका दिया!",
).strip()

SCENES_TEXT = os.environ.get("REEL_SCENES", "").strip()

W, H = 1080, 1920


def get_font(text, size):
    is_ascii = all(ord(c) < 128 for c in text)
    if is_ascii:
        for path in [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]:
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
    for path in [
        "/usr/share/fonts/truetype/noto/NotoSansDevanagari-Bold.ttf",
        "/tmp/fonts/NotoSansDevanagari-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def fallback_google_tts(text, out_mp3):
    url = "https://translate.googleapis.com/translate_tts"
    params = {"ie": "UTF-8", "client": "gtx", "tl": "hi", "q": text}
    headers = {"User-Agent": "Mozilla/5.0"}
    res = requests.get(url, params=params, headers=headers, timeout=15)
    if res.status_code == 200 and len(res.content) > 500:
        with open(out_mp3, "wb") as f:
            f.write(res.content)
        return True
    raise RuntimeError(f"Fallback TTS failed: {res.status_code}")


async def generate_single_line_voice(text, voice_name, rate, pitch, out_mp3):
    voices_to_try = [voice_name, "hi-IN-MadhurNeural", "hi-IN-SwaraNeural"]
    for attempt in range(3):
        current_voice = voices_to_try[attempt % len(voices_to_try)]
        try:
            communicate = edge_tts.Communicate(text, current_voice, rate=rate, pitch=pitch)
            word_timings = []
            has_audio = False
            with open(out_mp3, "wb") as f:
                async for chunk in communicate.stream():
                    if chunk["type"] == "audio":
                        f.write(chunk["data"])
                        has_audio = True
                    elif chunk["type"] == "WordBoundary":
                        start_sec = chunk["offset"] / 10_000_000
                        dur_sec = chunk["duration"] / 10_000_000
                        word_timings.append(
                            {
                                "word": chunk["text"],
                                "start": start_sec,
                                "end": start_sec + max(dur_sec, 0.14),
                            }
                        )
            if has_audio and os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 500:
                return word_timings
        except Exception as e:
            print(f"TTS attempt {attempt + 1} failed: {e}")
            await asyncio.sleep(1.5)

    fallback_google_tts(text, out_mp3)
    return []


async def generate_story_voice(full_text):
    raw_lines = [ln.strip() for ln in re.split(r"[।\.?!]+", full_text) if ln.strip()]
    if not raw_lines:
        raw_lines = [full_text]

    audio_clips = []
    all_timings = []
    line_boundaries = []
    current_offset = 0.0

    for idx, line in enumerate(raw_lines):
        part_mp3 = f"line_{idx}.mp3"
        if idx == 0:
            voice, rate, pitch = "hi-IN-MadhurNeural", "-2%", "-3Hz"
        elif idx % 2 == 1:
            voice, rate, pitch = "hi-IN-MadhurNeural", "-4%", "-5Hz"
        else:
            voice, rate, pitch = "hi-IN-MadhurNeural", "+2%", "+4Hz"

        line_timings = await generate_single_line_voice(line + "।", voice, rate, pitch, part_mp3)
        clip = AudioFileClip(part_mp3)
        audio_clips.append(clip)

        if not line_timings:
            words = line.split()
            step = clip.duration / max(len(words), 1)
            line_timings = [{"word": w, "start": i * step, "end": (i + 1) * step} for i, w in enumerate(words)]

        for item in line_timings:
            clean_w = re.sub(r"[।\.?!]", "", item["word"]).strip()
            if clean_w:
                all_timings.append(
                    {
                        "word": clean_w,
                        "start": current_offset + item["start"],
                        "end": current_offset + item["end"],
                        "line_idx": idx,
                    }
                )

        line_boundaries.append((current_offset, current_offset + clip.duration, idx))
        current_offset += clip.duration

    merged_voice = concatenate_audioclips(audio_clips)
    merged_voice.write_audiofile("voice.mp3", fps=44100, logger=None)
    return all_timings, line_boundaries


def save_and_enhance_image(raw_bytes, out_path):
    with open(out_path, "wb") as f:
        f.write(raw_bytes)
    img = Image.open(out_path).convert("RGB")
    img = img.resize((W, H), Image.LANCZOS)
    img = ImageEnhance.Color(img).enhance(1.20)
    img = ImageEnhance.Contrast(img).enhance(1.10)
    img = ImageEnhance.Sharpness(img).enhance(1.12)
    img.save(out_path, quality=95)
    return out_path


def generate_cartoon_scene_image(prompt_text, out_path, seed):
    """Cloudflare Workers AI (Flux-1-Schnell + SDXL) से असली 2D कार्टून चित्र बनाता है"""
    full_prompt = (
        f"{prompt_text}, vibrant 2D flat vector cartoon animation frame, "
        "expressive funny Indian cartoon characters, rich detailed colorful background, "
        "clean bold black outlines, Pixar and Disney 2D style, no text, no watermark"
    )

    cf_headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }

    # 1. प्राइमरी मॉडल: Cloudflare Flux-1-Schnell (बेहद तेज और साफ 2D कार्टून)
    flux_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    for attempt in range(2):
        try:
            res = requests.post(
                flux_url,
                headers=cf_headers,
                json={"prompt": full_prompt, "steps": 6},
                timeout=45,
            )
            if res.status_code == 200:
                ctype = res.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    data = res.json()
                    b64_img = data.get("result", {}).get("image")
                    if b64_img:
                        img_bytes = base64.b64decode(b64_img)
                        if len(img_bytes) > 10000:
                            print(f"Scene generated via Cloudflare Flux-1-Schnell: {out_path}")
                            return save_and_enhance_image(img_bytes, out_path)
                elif len(res.content) > 10000:
                    print(f"Scene generated via Cloudflare Flux binary: {out_path}")
                    return save_and_enhance_image(res.content, out_path)
            else:
                print(f"Cloudflare Flux status {res.status_code}: {res.text[:200]}")
        except Exception as e:
            print(f"Cloudflare Flux attempt {attempt + 1} error: {e}")

    # 2. बैकअप मॉडल: Cloudflare Stable Diffusion XL
    sdxl_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/stabilityai/stable-diffusion-xl-base-1.0"
    try:
        res = requests.post(
            sdxl_url,
            headers=cf_headers,
            json={"prompt": full_prompt, "width": 768, "height": 1344},
            timeout=50,
        )
        if res.status_code == 200 and len(res.content) > 10000:
            print(f"Scene generated via Cloudflare SDXL: {out_path}")
            return save_and_enhance_image(res.content, out_path)
    except Exception as e:
        print(f"Cloudflare SDXL error: {e}")

    # 3. आखिरी बैकअप: Pollinations AI
    encoded = urllib.parse.quote(full_prompt)
    poll_url = f"https://image.pollinations.ai/prompt/{encoded}?width=768&height=1344&seed={seed}&nologo=true"
    try:
        res = requests.get(poll_url, timeout=35)
        if res.status_code == 200 and len(res.content) > 15000:
            return save_and_enhance_image(res.content, out_path)
    except Exception as e:
        print(f"Pollinations fallback error: {e}")

    # इमरजेंसी बैकअप
    fallback = Image.new("RGB", (W, H), (55, 115, 195))
    d = ImageDraw.Draw(fallback)
    d.rectangle([0, 1250, W, H], fill=(75, 165, 85))
    d.ellipse([120, 280, 280, 440], fill=(255, 225, 70))
    fallback.save(out_path)
    return out_path


def animate_cartoon_scene(img_path, duration, scene_idx):
    """हर कार्टून चित्र पर स्मूथ कैमरा ज़ूम, पैन और सीन बदलने पर कार्टून बाउंस लगाता है"""
    base_img = Image.open(img_path).convert("RGB")
    mode = scene_idx % 4

    def make_frame(t):
        prog = min(max(t / max(duration, 0.01), 0.0), 1.0)
        if mode == 0:
            scale = 1.04 + 0.14 * prog
            pan_x, pan_y = 0, 0
        elif mode == 1:
            scale = 1.18 - 0.13 * prog
            pan_x, pan_y = 0, 0
        elif mode == 2:
            scale = 1.14
            pan_x = int((prog - 0.5) * 90)
            pan_y = 0
        else:
            scale = 1.14
            pan_x = int((0.5 - prog) * 90)
            pan_y = int(math.sin(prog * math.pi) * -25)

        if t < 0.25 and scene_idx > 0:
            decay = 1.0 - (t / 0.25)
            scale += 0.08 * (decay ** 2)
            pan_x += int(math.sin(t * 65.0) * 24 * decay)

        zw, zh = int(W * scale), int(H * scale)
        resized = base_img.resize((zw, zh), Image.LANCZOS)

        max_x = max(zw - W, 0)
        max_y = max(zh - H, 0)
        left = min(max((zw - W) // 2 + pan_x, 0), max_x)
        top = min(max((zh - H) // 2 + pan_y, 0), max_y)

        cropped = resized.crop((left, top, left + W, top + H))
        return np.array(cropped)

    return VideoClip(make_frame, duration=duration).set_fps(24)


def create_comedy_bgm_and_sfx(duration, line_boundaries, fps=44100):
    num_samples = int(fps * duration)
    t = np.linspace(0, duration, num_samples, endpoint=False)

    notes = [261.63, 329.63, 392.00, 329.63, 293.66, 349.23, 440.00, 392.00]
    step_dur = 0.32
    step_idx = (t / step_dur).astype(int)
    local_t = np.mod(t, step_dur)
    freqs = np.array([notes[i % len(notes)] for i in step_idx])
    pluck = np.sin(2.0 * np.pi * freqs * local_t) * np.exp(-11.0 * local_t)

    bass_freqs = np.array([130.81 if (i % 2 == 0) else 196.00 for i in step_idx])
    bass = np.sin(2.0 * np.pi * bass_freqs * local_t) * np.exp(-8.0 * local_t) * 0.6

    fade_out = np.clip((duration - t) / 0.8, 0.0, 1.0)
    bgm = (pluck * 0.09 + bass * 0.08) * fade_out

    sfx = np.zeros_like(bgm)
    for start_t, end_t, idx in line_boundaries:
        s_idx = int(start_t * fps)
        pop_len = int(0.14 * fps)
        if s_idx + pop_len < num_samples:
            pt = np.linspace(0, 0.14, pop_len, endpoint=False)
            p_freq = 320.0 + 580.0 * (pt / 0.14)
            pop_wave = np.sin(2.0 * np.pi * np.cumsum(p_freq) / fps) * np.exp(-22.0 * pt) * 0.25
            sfx[s_idx : s_idx + pop_len] += pop_wave

    if line_boundaries:
        last_start = line_boundaries[-1][0]
        b_idx = int(last_start * fps)
        b_len = int(0.45 * fps)
        if b_idx + b_len < num_samples:
            bt = np.linspace(0, 0.45, b_len, endpoint=False)
            b_freq = 220.0 + 95.0 * np.sin(2.0 * np.pi * 16.0 * bt) + 180.0 * bt
            boing = np.sin(2.0 * np.pi * np.cumsum(b_freq) / fps) * np.exp(-4.5 * bt) * 0.30
            sfx[b_idx : b_idx + b_len] += boing

    mix = np.clip(bgm + sfx, -1.0, 1.0)
    stereo = np.column_stack((mix, mix)).astype(np.float32)
    return AudioArrayClip(stereo, fps=fps).set_duration(duration)


def create_hook_banner(hook_text, duration):
    banner_h = 220
    img = Image.new("RGBA", (W, banner_h), (15, 15, 20, 235))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, banner_h - 10, W, banner_h], fill=(255, 215, 0, 255))

    font = get_font(hook_text, 48)
    words = hook_text.split()
    lines = []
    curr = ""
    for w in words:
        test = (curr + " " + w).strip()
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) > (W - 90) and curr:
            lines.append(curr)
            curr = w
        else:
            curr = test
    if curr:
        lines.append(curr)
    lines = lines[:2]

    y = 42 if len(lines) == 2 else 75
    for idx, ln in enumerate(lines):
        bbox = draw.textbbox((0, 0), ln, font=font)
        tw = bbox[2] - bbox[0]
        color = (255, 230, 50, 255) if idx == 0 else (255, 255, 255, 255)
        draw.text(((W - tw) // 2, y), ln, font=font, fill=color, stroke_width=3, stroke_fill=(0, 0, 0, 255))
        y += 68

    return ImageClip(np.array(img)).set_duration(duration).set_position((0, 0))


def render_subtitle_box(words_list, active_idx):
    font = get_font("हिंदी", 56)
    pad_x, pad_y = 36, 22
    space_w = 18

    dummy = Image.new("RGBA", (10, 10))
    d = ImageDraw.Draw(dummy)

    word_widths = []
    max_h = 0
    for w in words_list:
        bbox = d.textbbox((0, 0), w, font=font)
        word_widths.append(bbox[2] - bbox[0])
        max_h = max(max_h, bbox[3] - bbox[1])

    total_w = min(sum(word_widths) + space_w * max(len(words_list) - 1, 0) + pad_x * 2, W - 60)
    total_h = max_h + pad_y * 2 + 12

    img = Image.new("RGBA", (total_w, total_h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, total_w, total_h], radius=24, fill=(15, 15, 20, 225), outline=(255, 215, 0, 200), width=3)

    curr_x = pad_x
    for idx, w in enumerate(words_list):
        color = (255, 225, 40, 255) if idx == active_idx else (255, 255, 255, 255)
        draw.text((curr_x, pad_y), w, font=font, fill=color)
        curr_x += word_widths[idx] + space_w

    return np.array(img)


def build_video():
    timings, line_boundaries = asyncio.run(generate_story_voice(SCRIPT_TEXT))
    voice_audio = AudioFileClip("voice.mp3")
    total_dur = voice_audio.duration + 0.5

    raw_scenes = [s.strip() for s in SCENES_TEXT.split("\n") if s.strip()]
    if not raw_scenes:
        raw_scenes = [
            "2D flat vector cartoon illustration of Yamraj with golden crown riding a black buffalo arriving at an Indian shop",
            "2D flat vector cartoon illustration of a greedy Indian shopkeeper counting money nervously",
            "2D flat vector cartoon illustration of Yamraj laughing loudly slapping his forehead",
        ]

    num_scenes = max(len(line_boundaries), 1)
    base_seed = random.randint(100, 99999)

    scene_clips = []
    for idx in range(num_scenes):
        if idx < len(line_boundaries):
            s_t, e_t, _ = line_boundaries[idx]
            dur = (total_dur - s_t) if idx == (num_scenes - 1) else max(e_t - s_t, 0.5)
        else:
            dur = total_dur / num_scenes

        scene_prompt = raw_scenes[idx % len(raw_scenes)]
        img_file = generate_cartoon_scene_image(scene_prompt, f"scene_{idx}.jpg", base_seed + idx * 13)
        scene_clips.append(animate_cartoon_scene(img_file, dur, idx))

    cartoon_bg = concatenate_videoclips(scene_clips, method="compose")
    hook_banner = create_hook_banner(HOOK_TEXT, total_dur)

    groups = []
    curr = []
    for item in timings:
        if curr and (curr[-1]["line_idx"] != item["line_idx"] or len(curr) >= 4):
            groups.append(curr)
            curr = []
        curr.append(item)
    if curr:
        groups.append(curr)

    sub_clips = []
    for g_idx, group in enumerate(groups):
        words_list = [x["word"] for x in group]
        for w_idx, item in enumerate(group):
            t_start = item["start"]
            if (w_idx + 1) < len(group):
                t_end = group[w_idx + 1]["start"]
            elif (g_idx + 1) < len(groups):
                t_end = groups[g_idx + 1][0]["start"]
            else:
                t_end = min(item["end"] + 0.4, voice_audio.duration)

            dur = max(t_end - t_start, 0.12)
            box_arr = render_subtitle_box(words_list, w_idx)
            clip = (
                ImageClip(box_arr)
                .set_start(t_start)
                .set_duration(dur)
                .set_position(("center", 1500))
            )
            sub_clips.append(clip)

    bgm_sfx = create_comedy_bgm_and_sfx(total_dur, line_boundaries)
    final_audio = CompositeAudioClip([voice_audio, bgm_sfx]).set_duration(total_dur).set_fps(44100)

    final = CompositeVideoClip([cartoon_bg, hook_banner] + sub_clips).set_audio(final_audio)
    final.write_videofile("final_reel.mp4", fps=24, codec="libx264", audio_codec="aac", preset="fast", threads=4)


if __name__ == "__main__":
    build_video()
