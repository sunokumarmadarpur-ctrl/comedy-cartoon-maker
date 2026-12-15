import os
import re
import math
import time
import base64
import random
import asyncio
import urllib.parse
import requests
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageEnhance, ImageFilter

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
    "गांव के बस स्टॉप पर बाबू भैया सिर्फ ₹10 में गरमागरम पनीर बिरयानी बेचते थे। राजू ने हैरान होकर पूछा भाई ₹10 में तो आजकल चाय भी नहीं मिलती फिर तुम पनीर कैसे खिलाते हो। बाबू भैया मुस्कुराकर बोले अरे भाई जवान ग्राहकों को पनीर ढूंढने की कसरत करवाता हूं। लेकिन शाम को वही बिरयानी बड़े पनीर के साथ गांव की अकेली दादी को ₹10 में देकर आते थे। यह राज़ जानकर राजू की आंखें भर आईं और उसने बाबू भैया को गले लगा लिया!",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "₹10 में पनीर बिरयानी बेचने वाले का असली राज़!",
).strip()

SCENES_TEXT = os.environ.get("REEL_SCENES", "").strip()

W, H = 1080, 1920

# मल्टी-वॉइस पूल (कहानीकार + अलग-अलग किरदार)
VOICE_PROFILES = {
    "narrator": {"voice": "hi-IN-SwaraNeural", "rate": "-2%", "pitch": "-2Hz"},
    "male_young": {"voice": "hi-IN-MadhurNeural", "rate": "+3%", "pitch": "+4Hz"},
    "male_deep": {"voice": "hi-IN-MadhurNeural", "rate": "-4%", "pitch": "-6Hz"},
    "male_funny": {"voice": "hi-IN-MadhurNeural", "rate": "+6%", "pitch": "+7Hz"},
    "female_sweet": {"voice": "hi-IN-SwaraNeural", "rate": "+2%", "pitch": "+4Hz"},
    "female_elder": {"voice": "hi-IN-SwaraNeural", "rate": "-5%", "pitch": "-5Hz"},
}


def get_font(text, size):
    """हिंदी और अंग्रेज़ी दोनों के लिए सही फ़ॉन्ट चुनता है ताकि कभी डिब्बे (□□□) न दिखें"""
    has_devanagari = any("\u0900" <= c <= "\u097F" for c in text)
    if not has_devanagari:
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


async def generate_single_line_voice(text, voice_cfg, out_mp3):
    voices_to_try = [voice_cfg["voice"], "hi-IN-MadhurNeural", "hi-IN-SwaraNeural"]
    for attempt in range(3):
        current_voice = voices_to_try[attempt % len(voices_to_try)]
        try:
            communicate = edge_tts.Communicate(
                text, current_voice, rate=voice_cfg["rate"], pitch=voice_cfg["pitch"]
            )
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
            await asyncio.sleep(1.0)

    fallback_google_tts(text, out_mp3)
    return []


def pick_voice_for_line(line_text, idx):
    """हर लाइन के भाव और किरदार के हिसाब से अलग आवाज़ चुनता है"""
    if any(w in line_text for w in ["दादी", "काकी", "माँ", "अम्मा", "बूढ़ी"]):
        return VOICE_PROFILES["female_elder"]
    if any(w in line_text for w in ["पत्नी", "दीदी", "लड़की", "बहन", "मीना", "बोली", "कही"]):
        return VOICE_PROFILES["female_sweet"]
    if any(w in line_text for w in ["सेठ", "बॉस", "साहब", "चाचा", "अंकल", "बाबू"]):
        return VOICE_PROFILES["male_deep"]
    if any(w in line_text for w in ["राजू", "दोस्त", "लड़का", "बेटा", "छात्र", "बोला", "पूछा"]):
        return VOICE_PROFILES["male_young"] if idx % 2 == 0 else VOICE_PROFILES["male_funny"]
    return VOICE_PROFILES["narrator"]


def extract_money_callout(line_text):
    """सिर्फ़ ₹ रकम आने पर ही स्क्रीन पर साफ-सुथरा बैज दिखाता है"""
    m = re.search(r"(₹\s*\d+|\d+\s*रुपये|\d+\s*हजार|\d+\s*लाख)", line_text)
    return m.group(1).strip() if m else ""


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
        voice_cfg = pick_voice_for_line(line, idx)

        line_timings = await generate_single_line_voice(line + "।", voice_cfg, part_mp3)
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

        line_meta.append(
            {
                "start": current_offset,
                "end": current_offset + clip.duration,
                "idx": idx,
                "text": line,
                "callout": extract_money_callout(line),
            }
        )
        current_offset += clip.duration

    merged_voice = concatenate_audioclips(audio_clips)
    merged_voice.write_audiofile("voice.mp3", fps=44100, logger=None)
    return all_timings, line_meta


def create_vignette_mask(w, h):
    """किनारों पर हल्की सिनेमाई गहराई (Vignette) बनाता है ताकि बीच का सीन उभरकर दिखे"""
    y, x = np.ogrid[:h, :w]
    cx, cy = w / 2.0, h / 2.0
    dist = np.sqrt(((x - cx) / (w * 0.58)) ** 2 + ((y - cy) / (h * 0.58)) ** 2)
    vig = np.clip(1.0 - 0.32 * (dist ** 2.2), 0.65, 1.0)
    return vig[:, :, np.newaxis]


VIGNETTE = create_vignette_mask(W, H)


def save_and_polish_scene(raw_bytes, out_path):
    with open(out_path, "wb") as f:
        f.write(raw_bytes)
    img = Image.open(out_path).convert("RGB")
    img = img.resize((W, H), Image.LANCZOS)
    # सिनेमाई कलर ग्रेडिंग और शार्पनेस
    img = ImageEnhance.Color(img).enhance(1.22)
    img = ImageEnhance.Contrast(img).enhance(1.10)
    img = ImageEnhance.Sharpness(img).enhance(1.16)
    img.save(out_path, quality=96)
    return out_path


def generate_story_scenes(scene_prompts, count):
    """हर सीन के लिए Cloudflare AI और Pollinations से असली 2D कार्टून कहानी के चित्र बनाता है"""
    cf_headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }
    flux_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"

    valid_images = []
    target_count = min(max(count, 4), 6)

    for idx in range(target_count):
        base_prompt = scene_prompts[idx % len(scene_prompts)]
        shot_type = "wide establishing shot" if idx % 2 == 0 else "medium cinematic shot"
        full_prompt = (
            f"{shot_type}, high quality 2D animated Indian story frame, {base_prompt}, "
            "expressive Indian characters in traditional or casual clothes, warm golden sunlight, "
            "rich detailed village or town environment, clean smooth 2D animation art style, "
            "Studio Ghibli and modern Indian 2D animation inspired, no text, no watermark, no ugly distortion"
        )
        out_path = f"scene_{idx}.jpg"
        success = False

        # 1. Cloudflare Flux-1-Schnell
        for attempt in range(2):
            try:
                res = requests.post(
                    flux_url,
                    headers=cf_headers,
                    json={"prompt": full_prompt},
                    timeout=45,
                )
                if res.status_code == 200:
                    ctype = res.headers.get("Content-Type", "")
                    if "application/json" in ctype:
                        b64_img = res.json().get("result", {}).get("image")
                        if b64_img:
                            raw = base64.b64decode(b64_img)
                            if len(raw) > 8000:
                                save_and_polish_scene(raw, out_path)
                                valid_images.append(out_path)
                                success = True
                                print(f"Scene {idx} generated via Cloudflare Flux!")
                                break
                    elif len(res.content) > 8000:
                        save_and_polish_scene(res.content, out_path)
                        valid_images.append(out_path)
                        success = True
                        print(f"Scene {idx} generated via Cloudflare binary!")
                        break
                else:
                    print(f"Cloudflare status {res.status_code}: {res.text[:140]}")
            except Exception as e:
                print(f"Cloudflare scene {idx} retry {attempt + 1}: {e}")
            time.sleep(1.2)

        # 2. बैकअप: Pollinations AI
        if not success:
            try:
                encoded = urllib.parse.quote(full_prompt)
                seed = random.randint(100, 99999)
                poll_url = f"https://image.pollinations.ai/prompt/{encoded}?width=768&height=1344&seed={seed}&nologo=true"
                res = requests.get(poll_url, timeout=35)
                if res.status_code == 200 and len(res.content) > 12000:
                    save_and_polish_scene(res.content, out_path)
                    valid_images.append(out_path)
                    success = True
            except Exception as e:
                print(f"Pollinations scene {idx} error: {e}")

        time.sleep(1.0)

    # अगर कम से कम 1 भी सीन बन गया तो बाकी सीन में उसी को री-यूज़ करेंगे
    if not valid_images:
        fallback = Image.new("RGB", (W, H), (45, 95, 145))
        d = ImageDraw.Draw(fallback)
        for y_i in range(H):
            r = int(45 + 150 * (y_i / H))
            g = int(95 + 110 * (y_i / H))
            b = int(145 + 60 * (y_i / H))
            d.line([(0, y_i), (W, y_i)], fill=(r, g, b))
        fallback.save("scene_fallback.jpg")
        valid_images.append("scene_fallback.jpg")

    return valid_images


# सुनहरे तैरते हुए धूल/रोशनी के कण (Cinematic Floating Particles)
PARTICLES = [
    {
        "x": random.uniform(0, W),
        "y": random.uniform(250, 1500),
        "r": random.randint(3, 6),
        "vx": random.uniform(-18, 18),
        "vy": random.uniform(-35, -12),
        "phase": random.uniform(0, 6.28),
    }
    for _ in range(22)
]


def animate_cinematic_scene(img_path, duration, scene_idx, callout_text):
    """प्रोफेशनल एडिटर जैसा स्मूथ कैमरा मूवमेंट, हल्का लाइट पल्स, विगनेट और गोल्डन पार्टिकल्स लगाता है"""
    base_img = Image.open(img_path).convert("RGB")
    if scene_idx >= 4 and scene_idx % 2 == 1:
        base_img = base_img.transpose(Image.FLIP_LEFT_RIGHT)

    mode = scene_idx % 4

    def make_frame(t):
        prog = min(max(t / max(duration, 0.01), 0.0), 1.0)
        # स्मूथ ईज़-इन/ईज़-आउट कर्व (Ease-in-out)
        smooth_p = prog * prog * (3.0 - 2.0 * prog)

        if mode == 0:
            # धीमा सिनेमाई ज़ूम-इन
            scale = 1.03 + 0.09 * smooth_p
            pan_x, pan_y = 0, int(-15 * smooth_p)
        elif mode == 1:
            # धीमा ज़ूम-आउट
            scale = 1.12 - 0.08 * smooth_p
            pan_x, pan_y = 0, 0
        elif mode == 2:
            # बाएँ से दाएँ स्मूथ पैन
            scale = 1.09
            pan_x = int((smooth_p - 0.5) * 55)
            pan_y = 0
        else:
            # दाएँ से बाएँ स्मूथ पैन + हल्का ज़ूम
            scale = 1.05 + 0.05 * smooth_p
            pan_x = int((0.5 - smooth_p) * 55)
            pan_y = 0

        zw, zh = int(W * scale), int(H * scale)
        resized = base_img.resize((zw, zh), Image.LANCZOS)

        max_x = max(zw - W, 0)
        max_y = max(zh - H, 0)
        left = min(max((zw - W) // 2 + pan_x, 0), max_x)
        top = min(max((zh - H) // 2 + pan_y, 0), max_y)

        cropped = resized.crop((left, top, left + W, top + H))

        # सिनेमाई विगनेट अप्लाई करना
        arr = np.array(cropped, dtype=np.float32) * VIGNETTE
        frame_img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).convert("RGBA")

        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)

        # हल्के सुनहरे तैरते कण (Atmosphere)
        global_t = t + scene_idx * 4.0
        for p in PARTICLES:
            px = (p["x"] + p["vx"] * global_t) % W
            py = 250 + ((p["y"] - 250 + p["vy"] * global_t) % 1250)
            alpha = int(75 + 65 * math.sin(global_t * 2.5 + p["phase"]))
            r = p["r"]
            odraw.ellipse([px - r, py - r, px + r, py + r], fill=(255, 238, 175, max(alpha, 20)))

        # अगर इस सीन में ₹ रकम बोली गई है तो ऊपर कोने में क्लीन गोल्डन प्राइस टैग दिखाना
        if callout_text:
            pop = min(t / 0.22, 1.0)
            if pop > 0.05:
                font = get_font(callout_text, 46)
                bbox = odraw.textbbox((0, 0), callout_text, font=font)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                bw, bh = tw + 52, th + 32
                bx = W - bw - 48
                by = 255 + int((1.0 - pop) * 18)
                odraw.rounded_rectangle([bx + 5, by + 6, bx + bw + 5, by + bh + 6], radius=20, fill=(0, 0, 0, 140))
                odraw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=20, fill=(255, 220, 40, 245), outline=(25, 25, 30, 255), width=4)
                odraw.text((bx + 26, by + 13), callout_text, font=font, fill=(20, 20, 25, 255))

        combined = Image.alpha_composite(frame_img, overlay).convert("RGB")
        return np.array(combined)

    clip = VideoClip(make_frame, duration=duration).set_fps(24)
    if scene_idx > 0 and duration > 0.5:
        clip = clip.crossfadein(0.28)
    return clip


def create_emotional_comedy_bgm(duration, fps=44100):
    """मीठा, सुकून भरा और मज़ेदार प्लक + सॉफ्ट पैड बैकग्राउंड म्यूज़िक"""
    num_samples = int(fps * duration)
    t = np.linspace(0, duration, num_samples, endpoint=False)

    # मधुर और हल्का मज़ेदार स्केल (C Major / Pentatonic)
    notes = [261.63, 329.63, 392.00, 493.88, 440.00, 392.00, 329.63, 293.66]
    step_dur = 0.36
    step_idx = (t / step_dur).astype(int)
    local_t = np.mod(t, step_dur)
    freqs = np.array([notes[i % len(notes)] for i in step_idx])

    pluck = np.sin(2.0 * np.pi * freqs * local_t) * np.exp(-9.5 * local_t)
    warm_pad = (
        np.sin(2.0 * np.pi * 130.81 * t) * 0.45
        + np.sin(2.0 * np.pi * 196.00 * t) * 0.35
        + np.sin(2.0 * np.pi * 246.94 * t) * 0.20
    )

    fade_in = np.clip(t / 0.6, 0.0, 1.0)
    fade_out = np.clip((duration - t) / 1.0, 0.0, 1.0)
    bgm = (pluck * 0.075 + warm_pad * 0.045) * fade_in * fade_out

    stereo = np.column_stack((bgm, bgm)).astype(np.float32)
    return AudioArrayClip(stereo, fps=fps).set_duration(duration)


def create_hook_banner(hook_text, duration):
    banner_h = 210
    img = Image.new("RGBA", (W, banner_h), (14, 14, 18, 235))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, banner_h - 8, W, banner_h], fill=(255, 215, 0, 255))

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

    y = 38 if len(lines) == 2 else 72
    for idx, ln in enumerate(lines):
        bbox = draw.textbbox((0, 0), ln, font=font)
        tw = bbox[2] - bbox[0]
        color = (255, 230, 50, 255) if idx == 0 else (255, 255, 255, 255)
        draw.text(((W - tw) // 2, y), ln, font=font, fill=color, stroke_width=3, stroke_fill=(0, 0, 0, 255))
        y += 68

    return ImageClip(np.array(img)).set_duration(duration).set_position((0, 0))


def render_subtitle_box(words_list, active_idx):
    sample_text = " ".join(words_list)
    font = get_font(sample_text, 54)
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
    draw.rounded_rectangle(
        [0, 0, total_w, total_h],
        radius=24,
        fill=(14, 14, 18, 225),
        outline=(255, 215, 0, 190),
        width=3,
    )

    curr_x = pad_x
    for idx, w in enumerate(words_list):
        color = (255, 225, 45, 255) if idx == active_idx else (255, 255, 255, 255)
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
            "humble smiling Indian street food vendor at a clean village bus stop stall selling hot biryani with a ₹10 wooden sign",
            "curious young Indian village man talking to the friendly vendor near coconut trees and village road",
            "warm evening scene of the kind vendor delivering a hot food box to an elderly grandmother at her small village porch",
            "heartwarming moment as the young man hugs the smiling vendor in front of the stall at sunset",
        ]

    scene_images = generate_story_scenes(raw_scenes, len(line_meta))

    num_lines = max(len(line_meta), 1)
    scene_clips = []
    for idx in range(num_lines):
        m = line_meta[idx]
        dur = (total_dur - m["start"]) if idx == (num_lines - 1) else max(m["end"] - m["start"], 0.5)
        img_file = scene_images[idx % len(scene_images)]
        scene_clips.append(animate_cinematic_scene(img_file, dur, idx, m["callout"]))

    # स्मूथ क्रॉस-फेड के साथ सभी दृश्यों को जोड़ना
    story_video = concatenate_videoclips(scene_clips, method="compose", padding=-0.25 if len(scene_clips) > 1 else 0)
    story_video = story_video.set_duration(total_dur)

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

    bgm = create_emotional_comedy_bgm(total_dur)
    final_audio = CompositeAudioClip([voice_audio, bgm]).set_duration(total_dur).set_fps(44100)

    final = CompositeVideoClip([story_video, hook_banner] + sub_clips).set_audio(final_audio)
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
