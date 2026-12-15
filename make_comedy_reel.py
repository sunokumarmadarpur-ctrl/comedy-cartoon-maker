import os
import re
import math
import time
import base64
import asyncio
import random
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
    concatenate_audioclips,
)
from moviepy.audio.AudioClip import AudioArrayClip

CF_ACCOUNT_ID = "673e04d697487a044459a4d3a30333d6"
CF_API_TOKEN = "cfut_nCW8uixYk8yLOw9G8qMozhaGW2vIQ7tWqDJE3ZoN30ebac87"

SCRIPT_TEXT = os.environ.get(
    "REEL_SCRIPT",
    "एक कंजूस सेठ के पास यमराज आए और बोले तुम्हारे पास सिर्फ 10 मिनट बचे हैं। सेठ ने तुरंत ₹100 का नोट निकाला और बोला ये लो एडवांस बाकी ₹500 कल ले जाना। यमराज भी हंसकर बोले भाई तू तो मुझसे भी बड़ा उस्ताद निकला!",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "जब कंजूस सेठ ने ₹100 देकर यमराज को ही टरका दिया!",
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
            await asyncio.sleep(1.2)

    fallback_google_tts(text, out_mp3)
    return []


def extract_callout_badge(line_text):
    """हर लाइन में से ₹100, ₹500, नंबर या मुख्य पंच-शब्द निकालता है जो किरदार के बगल में दिखेगा"""
    rupee_match = re.search(r"(₹\s*\d+|\d+\s*रुपये|\d+\s*हजार|\d+\s*लाख|\d+\s*करोड़|\d+\s*मिनट|\d+\s*दिन|\d+\s*साल|\d+%)", line_text)
    if rupee_match:
        return rupee_match.group(1).strip()

    num_match = re.search(r"\b(\d+)\b", line_text)
    if num_match:
        return f"नंबर: {num_match.group(1)}"

    words = [re.sub(r"[।\.?!,]", "", w).strip() for w in line_text.split()]
    long_words = [w for w in words if len(w) >= 4]
    if len(long_words) >= 2:
        return f"{long_words[-2]} {long_words[-1]}"
    elif long_words:
        return long_words[0]
    return ""


async def generate_story_voice(full_text):
    raw_lines = [ln.strip() for ln in re.split(r"[।\.?!]+", full_text) if ln.strip()]
    if not raw_lines:
        raw_lines = [full_text]

    audio_clips = []
    all_timings = []
    line_meta = []
    current_offset = 0.0

    for idx, line in enumerate(raw_lines):
        part_mp3 = f"line_{idx}.mp3"
        if idx == 0:
            voice, rate, pitch = "hi-IN-MadhurNeural", "-1%", "-2Hz"
        elif idx % 2 == 1:
            voice, rate, pitch = "hi-IN-MadhurNeural", "-3%", "-4Hz"
        else:
            voice, rate, pitch = "hi-IN-MadhurNeural", "+2%", "+3Hz"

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

        callout = extract_callout_badge(line)
        line_meta.append(
            {
                "start": current_offset,
                "end": current_offset + clip.duration,
                "idx": idx,
                "text": line,
                "callout": callout,
            }
        )
        current_offset += clip.duration

    merged_voice = concatenate_audioclips(audio_clips)
    merged_voice.write_audiofile("voice.mp3", fps=44100, logger=None)
    return all_timings, line_meta


def save_and_enhance_image(raw_bytes, out_path):
    with open(out_path, "wb") as f:
        f.write(raw_bytes)
    img = Image.open(out_path).convert("RGB")
    img = img.resize((W, H), Image.LANCZOS)
    img = ImageEnhance.Color(img).enhance(1.16)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img = ImageEnhance.Sharpness(img).enhance(1.18)
    img.save(out_path, quality=96)
    return out_path


def generate_wide_cartoon_backgrounds(scene_prompts, count):
    """Cloudflare AI से वाइड-एंगल 2D कार्टून बैकग्राउंड बनाता है (बिना बड़े क्लोज़-अप चेहरों के)"""
    cf_headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }
    flux_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    sdxl_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/stabilityai/stable-diffusion-xl-base-1.0"

    valid_images = []
    target_count = min(max(count, 3), 5)

    for idx in range(target_count):
        base_prompt = scene_prompts[idx % len(scene_prompts)]
        full_prompt = (
            f"wide angle establishing shot, 2D flat vector cartoon background scenery, {base_prompt}, "
            "clean flat illustration style, simple crisp lines, bright daylight Indian town or shop interior, "
            "open foreground space, NO close up faces, NO 3D plastic render, NO text, NO watermark"
        )
        out_path = f"bg_{idx}.jpg"
        success = False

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
                        b64_img = res.json().get("result", {}).get("image")
                        if b64_img:
                            raw = base64.b64decode(b64_img)
                            if len(raw) > 10000:
                                save_and_enhance_image(raw, out_path)
                                valid_images.append(out_path)
                                success = True
                                break
                    elif len(res.content) > 10000:
                        save_and_enhance_image(res.content, out_path)
                        valid_images.append(out_path)
                        success = True
                        break
            except Exception as e:
                print(f"Flux bg {idx} retry {attempt + 1}: {e}")
            time.sleep(1.2)

        if not success:
            try:
                res = requests.post(
                    sdxl_url,
                    headers=cf_headers,
                    json={"prompt": full_prompt, "width": 768, "height": 1344},
                    timeout=45,
                )
                if res.status_code == 200 and len(res.content) > 10000:
                    save_and_enhance_image(res.content, out_path)
                    valid_images.append(out_path)
                    success = True
            except Exception as e:
                print(f"SDXL bg {idx} error: {e}")

        time.sleep(1.2)

    # अगर कम से कम 1 भी चित्र बन गया तो उसी को अलग-अलग एंगल से इस्तेमाल करेंगे (नीला-हरा बॉक्स कभी नहीं आएगा)
    if not valid_images:
        fallback = Image.new("RGB", (W, H), (242, 236, 220))
        d = ImageDraw.Draw(fallback)
        d.rectangle([0, 1280, W, H], fill=(195, 175, 145))
        fallback.save("bg_fallback.jpg")
        valid_images.append("bg_fallback.jpg")

    return valid_images


def draw_animated_host(overlay_draw, cx, cy, scale, t, is_talking, point_dir=1):
    """साफ-सुथरा छोटा 2D कार्टून किरदार जो बोलते समय हाथ डोलाता है, पलकें झपकाता है और होंठ चलाता है"""
    bob = int(math.sin(t * 5.5) * 6 * scale)
    cy = cy + bob

    # पैर (Legs)
    draw = overlay_draw
    draw.rounded_rectangle(
        [cx - int(34 * scale), cy + int(75 * scale), cx - int(10 * scale), cy + int(175 * scale)],
        radius=10,
        fill=(38, 48, 68, 255),
        outline=(20, 20, 25, 255),
        width=3,
    )
    draw.rounded_rectangle(
        [cx + int(10 * scale), cy + int(75 * scale), cx + int(34 * scale), cy + int(175 * scale)],
        radius=10,
        fill=(38, 48, 68, 255),
        outline=(20, 20, 25, 255),
        width=3,
    )

    # जूते (Shoes)
    draw.ellipse([cx - int(44 * scale), cy + int(162 * scale), cx - int(4 * scale), cy + int(186 * scale)], fill=(25, 25, 30, 255))
    draw.ellipse([cx + int(4 * scale), cy + int(162 * scale), cx + int(44 * scale), cy + int(186 * scale)], fill=(25, 25, 30, 255))

    # शरीर / शर्ट (Torso)
    draw.rounded_rectangle(
        [cx - int(54 * scale), cy - int(35 * scale), cx + int(54 * scale), cy + int(85 * scale)],
        radius=int(26 * scale),
        fill=(255, 190, 20, 255),
        outline=(20, 20, 25, 255),
        width=4,
    )
    # टाई (Red Tie)
    draw.polygon(
        [
            (cx, cy - int(25 * scale)),
            (cx - int(10 * scale), cy + int(35 * scale)),
            (cx, cy + int(50 * scale)),
            (cx + int(10 * scale), cy + int(35 * scale)),
        ],
        fill=(220, 45, 55, 255),
    )

    # डोलता हुआ हाथ (Animated Waving/Pointing Arm)
    skin = (255, 214, 178, 255)
    wave_angle = math.sin(t * 9.5) * 0.42 if is_talking else math.sin(t * 3.0) * 0.12

    # शांत हाथ (कमर के पास)
    idle_x1 = cx - int(52 * scale * point_dir)
    idle_y1 = cy - int(12 * scale)
    idle_x2 = idle_x1 - int(26 * scale * point_dir)
    idle_y2 = idle_y1 + int(58 * scale)
    draw.line([(idle_x1, idle_y1), (idle_x2, idle_y2)], fill=skin, width=int(20 * scale))
    draw.ellipse([idle_x2 - int(13 * scale), idle_y2 - int(13 * scale), idle_x2 + int(13 * scale), idle_y2 + int(13 * scale)], fill=skin, outline=(20, 20, 25, 255), width=3)

    # मुख्य डोलता हुआ हाथ (बगल वाले पॉप-अप कार्ड की तरफ़ इशारा करता हुआ)
    sh_x = cx + int(52 * scale * point_dir)
    sh_y = cy - int(12 * scale)
    el_x = sh_x + int(42 * scale * point_dir)
    el_y = sh_y + int((18 + math.sin(t * 9.5) * 14) * scale)
    hand_x = el_x + int(48 * math.cos(wave_angle) * scale * point_dir)
    hand_y = el_y - int((32 + 26 * math.sin(wave_angle)) * scale)

    draw.line([(sh_x, sh_y), (el_x, el_y)], fill=skin, width=int(20 * scale))
    draw.line([(el_x, el_y), (hand_x, hand_y)], fill=skin, width=int(18 * scale))
    draw.ellipse(
        [hand_x - int(15 * scale), hand_y - int(15 * scale), hand_x + int(15 * scale), hand_y + int(15 * scale)],
        fill=skin,
        outline=(20, 20, 25, 255),
        width=3,
    )

    # सिर (Head)
    head_r = int(66 * scale)
    hy = cy - int(105 * scale)
    draw.ellipse([cx - head_r, hy - head_r, cx + head_r, hy + head_r], fill=skin, outline=(20, 20, 25, 255), width=4)

    # बाल (Hair)
    draw.chord([cx - head_r - 2, hy - head_r - 6, cx + head_r + 2, hy + int(12 * scale)], start=185, end=355, fill=(28, 28, 35, 255))

    # आँखें (Eyes + Blinking)
    blink = (int(t * 3.0) % 6 == 0) and ((t * 3.0) % 1.0 < 0.14)
    eye_dx = int(22 * scale)
    eye_y = hy - int(8 * scale)
    eye_r = int(13 * scale)
    for ex in [cx - eye_dx, cx + eye_dx]:
        if blink:
            draw.line([(ex - eye_r, eye_y), (ex + eye_r, eye_y)], fill=(20, 20, 25, 255), width=4)
        else:
            draw.ellipse([ex - eye_r, eye_y - eye_r, ex + eye_r, eye_y + eye_r], fill=(255, 255, 255, 255), outline=(20, 20, 25, 255), width=3)
            ps = int(4 * scale * point_dir)
            pr = int(6 * scale)
            draw.ellipse([ex - pr + ps, eye_y - pr, ex + pr + ps, eye_y + pr], fill=(20, 20, 25, 255))

    # भौंहें (Eyebrows)
    brow_y = eye_y - int(20 * scale) - (int(4 * scale * abs(math.sin(t * 6.0))) if is_talking else 0)
    draw.line([(cx - eye_dx - 12, brow_y), (cx - eye_dx + 12, brow_y - 3)], fill=(28, 28, 35, 255), width=5)
    draw.line([(cx + eye_dx - 12, brow_y - 3), (cx + eye_dx + 12, brow_y)], fill=(28, 28, 35, 255), width=5)

    # बोलता हुआ मुँह (Lip-Sync Mouth)
    mouth_y = hy + int(28 * scale)
    if is_talking:
        m_open = int((10 + 11 * abs(math.sin(t * 19.0))) * scale)
        draw.ellipse(
            [cx - int(19 * scale), mouth_y - m_open // 2, cx + int(19 * scale), mouth_y + m_open],
            fill=(185, 40, 50, 255),
            outline=(20, 20, 25, 255),
            width=3,
        )
    else:
        draw.arc([cx - int(20 * scale), mouth_y - int(10 * scale), cx + int(20 * scale), mouth_y + int(12 * scale)], start=15, end=165, fill=(20, 20, 25, 255), width=4)


def draw_side_callout(overlay_draw, text, box_x, box_y, local_t):
    """किरदार के बगल में ₹100 / ₹500 या मुख्य शब्द वाला पॉप-अप कार्ड बनाता है"""
    if not text:
        return
    pop = min(local_t / 0.18, 1.0)
    if pop <= 0.05:
        return

    font = get_font(text, 52 if "₹" in text or any(c.isdigit() for c in text) else 44)
    bbox = overlay_draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    pad_x, pad_y = 34, 24
    bw = min(max(tw + pad_x * 2, 230), 500)
    bh = th + pad_y * 2 + 10

    # हल्का बाउंस इफ़ेक्ट
    y_offset = int((1.0 - pop) * 28)
    x1, y1 = box_x, box_y + y_offset
    x2, y2 = x1 + bw, y1 + bh

    # शैडो + चमकदार कार्ड
    overlay_draw.rounded_rectangle([x1 + 8, y1 + 10, x2 + 8, y2 + 10], radius=26, fill=(0, 0, 0, 150))
    overlay_draw.rounded_rectangle([x1, y1, x2, y2], radius=26, fill=(255, 230, 45, 248), outline=(20, 20, 25, 255), width=5)

    tx = x1 + (bw - tw) // 2
    ty = y1 + pad_y - 2
    overlay_draw.text((tx, ty), text, font=font, fill=(20, 20, 25, 255))


def create_main_video_clip(total_dur, line_meta, bg_paths):
    loaded_bgs = [Image.open(p).convert("RGB") for p in bg_paths]

    def make_frame(t):
        active_meta = line_meta[-1]
        for m in line_meta:
            if m["start"] <= t <= m["end"]:
                active_meta = m
                break

        idx = active_meta["idx"]
        local_t = max(t - active_meta["start"], 0.0)
        line_dur = max(active_meta["end"] - active_meta["start"], 0.1)
        prog = min(local_t / line_dur, 1.0)

        # 1. साफ वाइड-एंगल 2D कार्टून बैकग्राउंड (हल्का स्मूथ पैन, ताकि पिक्सल बिल्कुल न फटें)
        bg = loaded_bgs[idx % len(loaded_bgs)]
        if (idx // len(loaded_bgs)) % 2 == 1:
            bg = bg.transpose(Image.FLIP_LEFT_RIGHT)

        scale = 1.03 + 0.04 * prog
        zw, zh = int(W * scale), int(H * scale)
        resized = bg.resize((zw, zh), Image.LANCZOS)
        pan_x = int((prog - 0.5) * 28) if idx % 2 == 0 else int((0.5 - prog) * 28)
        left = min(max((zw - W) // 2 + pan_x, 0), max(zw - W, 0))
        top = max((zh - H) // 2, 0)
        frame = resized.crop((left, top, left + W, top + H)).convert("RGBA")

        # 2. पारदर्शी लेयर पर छोटा हाथ डोलाता किरदार + बगल में पॉप-अप कार्ड
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)

        # हर सीन में किरदार बाएँ या दाएँ तरफ़ बदलेगा और दूसरी तरफ़ कार्ड दिखेगा
        on_left = (idx % 2 == 0)
        host_cx = 275 if on_left else 805
        point_dir = 1 if on_left else -1
        callout_x = 510 if on_left else 70

        draw_animated_host(
            odraw,
            cx=host_cx,
            cy=1190,
            scale=0.92,
            t=t,
            is_talking=(t < total_dur - 0.4),
            point_dir=point_dir,
        )

        draw_side_callout(
            odraw,
            text=active_meta["callout"],
            box_x=callout_x,
            box_y=950,
            local_t=local_t,
        )

        combined = Image.alpha_composite(frame, overlay).convert("RGB")
        return np.array(combined)

    return VideoClip(make_frame, duration=total_dur).set_fps(24)


def create_comedy_bgm_and_sfx(duration, line_meta, fps=44100):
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
    bgm = (pluck * 0.08 + bass * 0.07) * fade_out

    sfx = np.zeros_like(bgm)
    for m in line_meta:
        s_idx = int(m["start"] * fps)
        pop_len = int(0.14 * fps)
        if s_idx + pop_len < num_samples:
            pt = np.linspace(0, 0.14, pop_len, endpoint=False)
            p_freq = 360.0 + 620.0 * (pt / 0.14)
            pop_wave = np.sin(2.0 * np.pi * np.cumsum(p_freq) / fps) * np.exp(-22.0 * pt) * 0.24
            sfx[s_idx : s_idx + pop_len] += pop_wave

    if line_meta:
        last_start = line_meta[-1]["start"]
        b_idx = int(last_start * fps)
        b_len = int(0.45 * fps)
        if b_idx + b_len < num_samples:
            bt = np.linspace(0, 0.45, b_len, endpoint=False)
            b_freq = 220.0 + 95.0 * np.sin(2.0 * np.pi * 16.0 * bt) + 180.0 * bt
            boing = np.sin(2.0 * np.pi * np.cumsum(b_freq) / fps) * np.exp(-4.5 * bt) * 0.28
            sfx[b_idx : b_idx + b_len] += boing

    mix = np.clip(bgm + sfx, -1.0, 1.0)
    stereo = np.column_stack((mix, mix)).astype(np.float32)
    return AudioArrayClip(stereo, fps=fps).set_duration(duration)


def create_hook_banner(hook_text, duration):
    banner_h = 215
    img = Image.new("RGBA", (W, banner_h), (15, 15, 20, 238))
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

    y = 40 if len(lines) == 2 else 74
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
    draw.rounded_rectangle([0, 0, total_w, total_h], radius=24, fill=(15, 15, 20, 230), outline=(255, 215, 0, 210), width=3)

    curr_x = pad_x
    for idx, w in enumerate(words_list):
        color = (255, 225, 40, 255) if idx == active_idx else (255, 255, 255, 255)
        draw.text((curr_x, pad_y), w, font=font, fill=color)
        curr_x += word_widths[idx] + space_w

    return np.array(img)


def build_video():
    timings, line_meta = asyncio.run(generate_story_voice(SCRIPT_TEXT))
    voice_audio = AudioFileClip("voice.mp3")
    total_dur = voice_audio.duration + 0.5

    raw_scenes = [s.strip() for s in SCENES_TEXT.split("\n") if s.strip()]
    if not raw_scenes:
        raw_scenes = [
            "colorful Indian grocery shop street wide background",
            "traditional Indian courtyard with trees and sky wide view",
            "funny royal palace gate with clouds wide landscape",
        ]

    bg_paths = generate_wide_cartoon_backgrounds(raw_scenes, len(line_meta))
    main_video = create_main_video_clip(total_dur, line_meta, bg_paths)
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
                .set_position(("center", 1510))
            )
            sub_clips.append(clip)

    bgm_sfx = create_comedy_bgm_and_sfx(total_dur, line_meta)
    final_audio = CompositeAudioClip([voice_audio, bgm_sfx]).set_duration(total_dur).set_fps(44100)

    final = CompositeVideoClip([main_video, hook_banner] + sub_clips).set_audio(final_audio)
    final.write_videofile(
        "final_reel.mp4",
        fps=24,
        codec="libx264",
        audio_codec="aac",
        preset="veryfast",
        ffmpeg_params=["-crf", "18", "-pix_fmt", "yuv420p"],
        threads=4,
    )


if __name__ == "__main__":
    build_video()
