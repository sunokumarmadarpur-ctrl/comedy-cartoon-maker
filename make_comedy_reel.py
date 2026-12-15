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
    "दो कंजूस दोस्त होटल में खाना खाने गए। जब ₹500 का बिल आया तो पहला बोला अरे भाई आज तो मेरा व्रत है। दूसरा दोस्त हंसकर बोला भाई मैंने तो तेरे हिस्से का भी खा लिया अब ₹250 निकाल। वेटर भी सुनकर हंसने लगा और बोला साहब ऐसा दोस्त सबको मिले!",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "₹500 के बिल पर दो कंजूस दोस्तों का गजब कारनामा!",
).strip()

SCENES_TEXT = os.environ.get("REEL_SCENES", "").strip()

W, H = 1080, 1920

# 12 अलग-अलग आवाज़ प्रोफाइल ताकि हर किरदार की आवाज़ का रंग अलग सुनाई दे
MALE_VOICES = [
    {"voice": "hi-IN-MadhurNeural", "rate": "+4%", "pitch": "+5Hz"},   # चुलबुला युवा लड़का
    {"voice": "hi-IN-MadhurNeural", "rate": "-4%", "pitch": "-7Hz"},   # भारी आवाज़ वाला सेठ/अंकल
    {"voice": "hi-IN-MadhurNeural", "rate": "+8%", "pitch": "+2Hz"},   # तेज़ बोलने वाला दुकानदार/ठग
    {"voice": "hi-IN-MadhurNeural", "rate": "-2%", "pitch": "-3Hz"},   # शांत कहानीकार
    {"voice": "hi-IN-MadhurNeural", "rate": "+6%", "pitch": "+8Hz"},   # शरारती छात्र/दोस्त
    {"voice": "hi-IN-MadhurNeural", "rate": "-6%", "pitch": "-10Hz"},  # बूढ़े दादाजी/बॉस
    {"voice": "hi-IN-MadhurNeural", "rate": "+2%", "pitch": "+4Hz"},   # भोला गाँव वाला
    {"voice": "hi-IN-MadhurNeural", "rate": "+5%", "pitch": "-2Hz"},   # चालाक वेटर/अफसर
]

FEMALE_VOICES = [
    {"voice": "hi-IN-SwaraNeural", "rate": "+3%", "pitch": "+5Hz"},    # चुलबुली पत्नी/लड़की
    {"voice": "hi-IN-SwaraNeural", "rate": "-3%", "pitch": "-4Hz"},    # समझदार महिला/माँ
    {"voice": "hi-IN-SwaraNeural", "rate": "+7%", "pitch": "+8Hz"},    # तेज़ और गुस्सैल आवाज़
    {"voice": "hi-IN-SwaraNeural", "rate": "+0%", "pitch": "+1Hz"},    # सामान्य महिला आवाज़
]

# अलग-अलग चेहरे, हेयरस्टाइल, मूंछें, चश्मे और कपड़ों के डिज़ाइन
MALE_STYLES = [
    {"shirt": (255, 190, 20), "pants": (38, 52, 78), "skin": (255, 214, 178), "hair": (25, 25, 30), "mustache": True, "glasses": True, "cap": False, "tie": True},
    {"shirt": (225, 65, 65), "pants": (45, 45, 55), "skin": (245, 198, 160), "hair": (35, 25, 20), "mustache": False, "glasses": False, "cap": True, "tie": False},
    {"shirt": (46, 175, 110), "pants": (65, 50, 40), "skin": (235, 185, 145), "hair": (20, 20, 25), "mustache": True, "glasses": False, "cap": False, "tie": False},
    {"shirt": (65, 130, 230), "pants": (30, 35, 50), "skin": (255, 220, 188), "hair": (70, 70, 78), "mustache": True, "glasses": True, "cap": False, "tie": True},
]

FEMALE_STYLES = [
    {"top": (255, 195, 35), "bottom": (230, 50, 110), "skin": (255, 216, 182), "hair": (25, 25, 30), "bun": True, "glasses": False},
    {"top": (65, 185, 210), "bottom": (40, 95, 165), "skin": (248, 202, 168), "hair": (35, 25, 20), "bun": False, "glasses": True},
]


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


def analyze_story_cast(full_text):
    """कहानी पढ़कर तय करता है कि इसमें दो पुरुष हैं या एक महिला और एक पुरुष"""
    female_words = ["पत्नी", "महिला", "लड़की", "बहन", "माँ", "मम्मी", "दादी", "भाभी", "औरत", "मैडम", "बोली", "कही"]
    has_female = any(w in full_text for w in female_words)
    if has_female:
        return ("female", "male")
    return ("male", "male")


def detect_active_speaker(line_text, idx, cast):
    female_clues = ["पत्नी", "महिला", "लड़की", "बहन", "माँ", "मम्मी", "दादी", "भाभी", "औरत", "मैडम", "बोली", "कही"]
    if cast[0] == "female":
        for w in female_clues:
            if w in line_text:
                return "left"
        return "left" if idx % 2 == 0 else "right"
    return "left" if idx % 2 == 0 else "right"


def extract_money_or_number_only(line_text):
    rupee_match = re.search(
        r"(₹\s*\d+|\d+\s*रुपये|\d+\s*हजार|\d+\s*लाख|\d+\s*करोड़|पाँच\s*सौ|सत्रह\s*सौ|बाईस\s*सौ|एक\s*हजार|दो\s*सौ|सौ\s*रुपये)",
        line_text,
    )
    if rupee_match:
        val = rupee_match.group(1).strip()
        word_to_num = {
            "पाँच सौ": "₹500",
            "सत्रह सौ": "₹1700",
            "बाईस सौ": "₹2200",
            "एक हजार": "₹1000",
            "दो सौ": "₹200",
            "सौ रुपये": "₹100",
        }
        return word_to_num.get(val, val)

    num_match = re.search(r"\b(\d+)\b", line_text)
    if num_match:
        return f"₹{num_match.group(1)}"

    return ""


async def generate_story_voice(full_text):
    raw_lines = [ln.strip() for ln in re.split(r"[।\.?!]+", full_text) if ln.strip()]
    if not raw_lines:
        raw_lines = [full_text]

    cast = analyze_story_cast(full_text)
    left_gender, right_gender = cast

    # हर किरदार के लिए अलग आवाज़ चुनना (12 वॉइस पूल में से)
    m_pool = random.sample(MALE_VOICES, len(MALE_VOICES))
    f_pool = random.sample(FEMALE_VOICES, len(FEMALE_VOICES))

    left_voice = f_pool[0] if left_gender == "female" else m_pool[0]
    right_voice = f_pool[1] if right_gender == "female" else m_pool[1]
    narrator_voice = m_pool[2]

    audio_clips = []
    all_timings = []
    line_meta = []
    current_offset = 0.0

    for idx, line in enumerate(raw_lines):
        part_mp3 = f"line_{idx}.mp3"
        side = detect_active_speaker(line, idx, cast)

        # अगर लाइन में कोई तीसरा किरदार (जैसे वेटर, पुलिस, दादाजी) बोले तो तीसरी अलग आवाज़ लगेगी
        if any(w in line for w in ["वेटर", "पुलिस", "दादा", "बॉस", "तीसरा", "अफसर"]):
            voice_cfg = narrator_voice
        elif side == "left":
            voice_cfg = left_voice
        else:
            voice_cfg = right_voice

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

        callout = extract_money_or_number_only(line)
        line_meta.append(
            {
                "start": current_offset,
                "end": current_offset + clip.duration,
                "idx": idx,
                "side": side,
                "callout": callout,
            }
        )
        current_offset += clip.duration

    merged_voice = concatenate_audioclips(audio_clips)
    merged_voice.write_audiofile("voice.mp3", fps=44100, logger=None)
    return all_timings, line_meta, cast


def save_and_enhance_image(raw_bytes, out_path):
    with open(out_path, "wb") as f:
        f.write(raw_bytes)
    img = Image.open(out_path).convert("RGB")
    img = img.resize((W, H), Image.LANCZOS)
    img = ImageEnhance.Color(img).enhance(1.20)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img.save(out_path, quality=96)
    return out_path


def generate_wide_cartoon_backgrounds(scene_prompts, count):
    """Cloudflare Flux-1-Schnell और Pollinations से असली 2D कार्टून शहर, सड़क और बाज़ार बनाता है"""
    cf_headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }
    flux_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"

    valid_images = []
    target_count = min(max(count, 3), 4)

    for idx in range(target_count):
        base_prompt = scene_prompts[idx % len(scene_prompts)]
        full_prompt = (
            f"2D flat vector cartoon background illustration, {base_prompt}, "
            "colorful Indian city street or market scenery with buildings trees and road, "
            "clean bold outlines, bright sunny daylight, NO close up faces, NO text, NO watermark"
        )
        out_path = f"bg_{idx}.jpg"
        success = False

        # 1. Cloudflare Flux-1-Schnell (सिर्फ prompt भेजने पर तुरंत काम करता है)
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
                                save_and_enhance_image(raw, out_path)
                                valid_images.append(out_path)
                                success = True
                                print(f"Cloudflare Flux BG {idx} created!")
                                break
                    elif len(res.content) > 8000:
                        save_and_enhance_image(res.content, out_path)
                        valid_images.append(out_path)
                        success = True
                        print(f"Cloudflare Flux binary BG {idx} created!")
                        break
                else:
                    print(f"Cloudflare status {res.status_code}: {res.text[:150]}")
            except Exception as e:
                print(f"Cloudflare BG {idx} retry {attempt + 1}: {e}")
            time.sleep(1.2)

        # 2. बैकअप: Pollinations AI
        if not success:
            try:
                encoded = urllib.parse.quote(full_prompt)
                seed = random.randint(100, 99999)
                poll_url = f"https://image.pollinations.ai/prompt/{encoded}?width=768&height=1344&seed={seed}&nologo=true"
                res = requests.get(poll_url, timeout=35)
                if res.status_code == 200 and len(res.content) > 12000:
                    save_and_enhance_image(res.content, out_path)
                    valid_images.append(out_path)
                    success = True
            except Exception as e:
                print(f"Pollinations BG {idx} error: {e}")

        time.sleep(1.0)

    # 3. इमरजेंसी कार्टून सड़क दृश्य (ताकि कभी खाली डिब्बा न बने)
    if not valid_images:
        fallback = Image.new("RGB", (W, H), (115, 200, 250))
        d = ImageDraw.Draw(fallback)
        # इमारतें और पेड़
        d.rectangle([40, 320, 340, 960], fill=(255, 205, 130), outline=(40, 40, 50), width=5)
        d.rectangle([380, 240, 720, 960], fill=(180, 225, 175), outline=(40, 40, 50), width=5)
        d.rectangle([750, 360, 1050, 960], fill=(250, 175, 165), outline=(40, 40, 50), width=5)
        # सड़क और फुटपाथ
        d.rectangle([0, 960, W, 1180], fill=(90, 95, 105))
        d.rectangle([0, 1180, W, H], fill=(185, 165, 135))
        fallback.save("bg_fallback.jpg")
        valid_images.append("bg_fallback.jpg")

    return valid_images


def draw_moving_vehicles_and_clouds(draw, t):
    """सड़क पर चलती हुई लाल बस, पीली टैक्सी/ऑटो और तैरते बादल बनाता है ताकि दृश्य ज़िंदा और चलता हुआ लगे"""
    # 1. आसमान में चलते हुए बादल
    for c_idx, speed in enumerate([35, 22]):
        cx = int((t * speed + c_idx * 550) % (W + 320)) - 160
        cy = 270 + c_idx * 75
        draw.ellipse([cx, cy, cx + 150, cy + 55], fill=(255, 255, 255, 210))
        draw.ellipse([cx + 45, cy - 22, cx + 185, cy + 45], fill=(255, 255, 255, 210))

    # 2. पीछे सड़क पर बाएँ से दाएँ चलती हुई लाल बस (Moving Red Bus)
    road_y = 975
    bus_x = int((t * 190) % (W + 460)) - 260
    # बस की बॉडी
    draw.rounded_rectangle([bus_x, road_y - 95, bus_x + 230, road_y], radius=18, fill=(225, 45, 55, 245), outline=(25, 25, 30, 255), width=4)
    draw.rectangle([bus_x + 8, road_y - 42, bus_x + 222, road_y - 30], fill=(255, 215, 40, 255))
    # बस की खिड़कियाँ
    for wx in range(bus_x + 18, bus_x + 195, 44):
        draw.rounded_rectangle([wx, road_y - 82, wx + 32, road_y - 48], radius=5, fill=(195, 238, 255, 255), outline=(25, 25, 30, 255), width=2)
    # घूमते हुए पहिए
    for wheel_x in [bus_x + 48, bus_x + 182]:
        draw.ellipse([wheel_x - 20, road_y - 18, wheel_x + 20, road_y + 22], fill=(30, 30, 35, 255), outline=(255, 255, 255, 255), width=3)
        spoke_dx = int(math.cos(t * 14) * 10)
        spoke_dy = int(math.sin(t * 14) * 10)
        draw.line([(wheel_x - spoke_dx, road_y + 2 - spoke_dy), (wheel_x + spoke_dx, road_y + 2 + spoke_dy)], fill=(200, 200, 200, 255), width=3)

    # 3. दाएँ से बाएँ चलती हुई पीली कार / ऑटो (Moving Yellow Taxi)
    car_y = 1030
    car_x = W + 220 - int(((t * 250) + 400) % (W + 460))
    draw.rounded_rectangle([car_x + 25, car_y - 68, car_x + 125, car_y - 32], radius=14, fill=(255, 205, 25, 245), outline=(25, 25, 30, 255), width=3)
    draw.rounded_rectangle([car_x, car_y - 38, car_x + 150, car_y], radius=12, fill=(255, 205, 25, 245), outline=(25, 25, 30, 255), width=4)
    draw.rectangle([car_x + 35, car_y - 60, car_x + 70, car_y - 38], fill=(195, 238, 255, 255))
    draw.rectangle([car_x + 80, car_y - 60, car_x + 115, car_y - 38], fill=(195, 238, 255, 255))
    for wheel_x in [car_x + 32, car_x + 118]:
        draw.ellipse([wheel_x - 16, car_y - 14, wheel_x + 16, car_y + 18], fill=(30, 30, 35, 255), outline=(255, 255, 255, 255), width=2)


def draw_unique_character(draw, cx, cy, scale, t, is_talking, gender, style, facing=1):
    """हर किरदार के लिए अलग चेहरा, हेयरस्टाइल, मूंछ, चश्मा, टोपी और कपड़े बनाता है"""
    bob = int(math.sin(t * 5.8) * 5 * scale) if is_talking else int(math.sin(t * 2.5) * 2 * scale)
    cy = cy + bob
    skin = (*style["skin"], 255)
    hair_col = (*style["hair"], 255)

    if gender == "female":
        top_col = (*style["top"], 255)
        bot_col = (*style["bottom"], 255)
        draw.ellipse([cx - int(36 * scale), cy + int(162 * scale), cx - int(4 * scale), cy + int(184 * scale)], fill=(140, 30, 55, 255))
        draw.ellipse([cx + int(4 * scale), cy + int(162 * scale), cx + int(36 * scale), cy + int(184 * scale)], fill=(140, 30, 55, 255))
        draw.polygon(
            [
                (cx - int(42 * scale), cy + int(30 * scale)),
                (cx + int(42 * scale), cy + int(30 * scale)),
                (cx + int(58 * scale), cy + int(172 * scale)),
                (cx - int(58 * scale), cy + int(172 * scale)),
            ],
            fill=bot_col,
            outline=(25, 20, 25, 255),
        )
        draw.rounded_rectangle(
            [cx - int(45 * scale), cy - int(35 * scale), cx + int(45 * scale), cy + int(38 * scale)],
            radius=int(20 * scale),
            fill=top_col,
            outline=(25, 20, 25, 255),
            width=4,
        )
        if style.get("bun"):
            draw.line([(cx - int(38 * scale), cy - int(32 * scale)), (cx + int(42 * scale), cy + int(44 * scale))], fill=bot_col, width=int(20 * scale))
    else:
        shirt_col = (*style["shirt"], 255)
        pants_col = (*style["pants"], 255)
        draw.rounded_rectangle([cx - int(32 * scale), cy + int(75 * scale), cx - int(10 * scale), cy + int(174 * scale)], radius=9, fill=pants_col, outline=(20, 20, 25, 255), width=3)
        draw.rounded_rectangle([cx + int(10 * scale), cy + int(75 * scale), cx + int(32 * scale), cy + int(174 * scale)], radius=9, fill=pants_col, outline=(20, 20, 25, 255), width=3)
        draw.ellipse([cx - int(42 * scale), cy + int(162 * scale), cx - int(4 * scale), cy + int(185 * scale)], fill=(25, 25, 30, 255))
        draw.ellipse([cx + int(4 * scale), cy + int(162 * scale), cx + int(42 * scale), cy + int(185 * scale)], fill=(25, 25, 30, 255))
        draw.rounded_rectangle([cx - int(50 * scale), cy - int(35 * scale), cx + int(50 * scale), cy + int(84 * scale)], radius=int(24 * scale), fill=shirt_col, outline=(20, 20, 25, 255), width=4)
        if style.get("tie"):
            draw.polygon([(cx, cy - int(25 * scale)), (cx - int(9 * scale), cy + int(35 * scale)), (cx, cy + int(48 * scale)), (cx + int(9 * scale), cy + int(35 * scale))], fill=(220, 45, 55, 255))

    # डोलते हुए हाथ
    wave_angle = math.sin(t * 9.5) * 0.44 if is_talking else math.sin(t * 2.5) * 0.08
    idle_x1 = cx - int(48 * scale * facing)
    idle_y1 = cy - int(12 * scale)
    idle_x2 = idle_x1 - int(24 * scale * facing)
    idle_y2 = idle_y1 + int(56 * scale)
    draw.line([(idle_x1, idle_y1), (idle_x2, idle_y2)], fill=skin, width=int(18 * scale))
    draw.ellipse([idle_x2 - int(12 * scale), idle_y2 - int(12 * scale), idle_x2 + int(12 * scale), idle_y2 + int(12 * scale)], fill=skin, outline=(20, 20, 25, 255), width=3)

    sh_x = cx + int(48 * scale * facing)
    sh_y = cy - int(12 * scale)
    el_x = sh_x + int(38 * scale * facing)
    el_y = sh_y + int((16 + (math.sin(t * 9.5) * 14 if is_talking else 4)) * scale)
    hand_x = el_x + int(44 * math.cos(wave_angle) * scale * facing)
    hand_y = el_y - int((28 + 24 * math.sin(wave_angle)) * scale)

    draw.line([(sh_x, sh_y), (el_x, el_y)], fill=skin, width=int(18 * scale))
    draw.line([(el_x, el_y), (hand_x, hand_y)], fill=skin, width=int(16 * scale))
    draw.ellipse([hand_x - int(13 * scale), hand_y - int(13 * scale), hand_x + int(13 * scale), hand_y + int(13 * scale)], fill=skin, outline=(20, 20, 25, 255), width=3)

    # अलग-अलग चेहरा और बाल
    head_r = int(62 * scale)
    hy = cy - int(102 * scale)
    if gender == "female":
        if style.get("bun"):
            draw.ellipse([cx - int(26 * scale * facing) - int(24 * scale), hy - int(55 * scale), cx - int(26 * scale * facing) + int(24 * scale), hy - int(5 * scale)], fill=hair_col)
        else:
            # लंबी चोटी
            draw.rounded_rectangle([cx - int(42 * scale * facing) - int(14 * scale), hy - int(10 * scale), cx - int(42 * scale * facing) + int(14 * scale), hy + int(95 * scale)], radius=12, fill=hair_col)

    draw.ellipse([cx - head_r, hy - head_r, cx + head_r, hy + head_r], fill=skin, outline=(20, 20, 25, 255), width=4)
    draw.chord([cx - head_r - 2, hy - head_r - 6, cx + head_r + 2, hy + int(10 * scale)], start=185, end=355, fill=hair_col)

    # टोपी (Cap)
    if style.get("cap"):
        draw.chord([cx - head_r - 4, hy - head_r - 12, cx + head_r + 4, hy - int(14 * scale)], start=180, end=360, fill=(220, 45, 55, 255), outline=(20, 20, 25, 255), width=3)
        visor_x1 = cx if facing == 1 else cx - int(82 * scale)
        visor_x2 = cx + int(82 * scale) if facing == 1 else cx
        draw.rectangle([visor_x1, hy - int(22 * scale), visor_x2, hy - int(12 * scale)], fill=(220, 45, 55, 255), outline=(20, 20, 25, 255), width=2)

    if gender == "female":
        draw.ellipse([cx - int(5 * scale), hy - int(26 * scale), cx + int(5 * scale), hy - int(16 * scale)], fill=(220, 20, 40, 255))

    # आँखें और चश्मा (Glasses)
    blink = (int(t * 3.0) % 6 == 0) and ((t * 3.0) % 1.0 < 0.14)
    eye_dx = int(20 * scale)
    eye_y = hy - int(6 * scale)
    eye_r = int(12 * scale)
    for ex in [cx - eye_dx, cx + eye_dx]:
        if blink:
            draw.line([(ex - eye_r, eye_y), (ex + eye_r, eye_y)], fill=(20, 20, 25, 255), width=4)
        else:
            draw.ellipse([ex - eye_r, eye_y - eye_r, ex + eye_r, eye_y + eye_r], fill=(255, 255, 255, 255), outline=(20, 20, 25, 255), width=3)
            ps = int(4 * scale * facing)
            pr = int(6 * scale)
            draw.ellipse([ex - pr + ps, eye_y - pr, ex + pr + ps, eye_y + pr], fill=(20, 20, 25, 255))
        if style.get("glasses"):
            gr = int(18 * scale)
            draw.ellipse([ex - gr, eye_y - gr, ex + gr, eye_y + gr], outline=(25, 25, 35, 255), width=4)
    if style.get("glasses"):
        draw.line([(cx - int(4 * scale), eye_y), (cx + int(4 * scale), eye_y)], fill=(25, 25, 35, 255), width=4)

    # मूंछ (Mustache)
    if style.get("mustache"):
        my = hy + int(14 * scale)
        draw.chord([cx - int(24 * scale), my - int(8 * scale), cx + int(24 * scale), my + int(10 * scale)], start=180, end=360, fill=hair_col)

    # बोलता हुआ मुँह
    mouth_y = hy + int(30 * scale)
    if is_talking:
        m_open = int((9 + 10 * abs(math.sin(t * 19.0))) * scale)
        draw.ellipse([cx - int(17 * scale), mouth_y - m_open // 2, cx + int(17 * scale), mouth_y + m_open], fill=(185, 40, 50, 255), outline=(20, 20, 25, 255), width=3)
    else:
        draw.arc([cx - int(18 * scale), mouth_y - int(8 * scale), cx + int(18 * scale), mouth_y + int(10 * scale)], start=15, end=165, fill=(20, 20, 25, 255), width=4)


def draw_money_popup(overlay_draw, text, box_x, box_y, local_t):
    if not text:
        return
    pop = min(local_t / 0.18, 1.0)
    if pop <= 0.05:
        return

    font = get_font(text, 56)
    bbox = overlay_draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]

    pad_x, pad_y = 36, 22
    bw = max(tw + pad_x * 2, 220)
    bh = th + pad_y * 2 + 10

    y_offset = int((1.0 - pop) * 24)
    x1, y1 = box_x, box_y + y_offset
    x2, y2 = x1 + bw, y1 + bh

    overlay_draw.rounded_rectangle([x1 + 8, y1 + 10, x2 + 8, y2 + 10], radius=24, fill=(0, 0, 0, 150))
    overlay_draw.rounded_rectangle([x1, y1, x2, y2], radius=24, fill=(255, 230, 45, 250), outline=(20, 20, 25, 255), width=5)
    overlay_draw.text((x1 + (bw - tw) // 2, y1 + pad_y - 2), text, font=font, fill=(20, 20, 25, 255))


def create_main_video_clip(total_dur, line_meta, bg_paths, cast):
    loaded_bgs = [Image.open(p).convert("RGB") for p in bg_paths]

    # बाएँ और दाएँ किरदार के लिए दो अलग-अलग चेहरे व कपड़े चुनना
    m_styles = random.sample(MALE_STYLES, 2)
    f_styles = random.sample(FEMALE_STYLES, 2)
    left_style = f_styles[0] if cast[0] == "female" else m_styles[0]
    right_style = f_styles[1] if cast[1] == "female" else m_styles[1]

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

        bg = loaded_bgs[idx % len(loaded_bgs)]
        scale = 1.03 + 0.04 * prog
        zw, zh = int(W * scale), int(H * scale)
        resized = bg.resize((zw, zh), Image.LANCZOS)
        pan_x = int((prog - 0.5) * 28) if idx % 2 == 0 else int((0.5 - prog) * 28)
        left = min(max((zw - W) // 2 + pan_x, 0), max(zw - W, 0))
        top = max((zh - H) // 2, 0)
        frame = resized.crop((left, top, left + W, top + H)).convert("RGBA")

        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)

        # पीछे सड़क पर चलती हुई लाल बस, पीली कार और बादल
        draw_moving_vehicles_and_clouds(odraw, t)

        is_audio_playing = t < (total_dur - 0.4)
        left_talking = is_audio_playing and (active_meta["side"] == "left")
        right_talking = is_audio_playing and (active_meta["side"] == "right")

        # बाईं और दाईं तरफ दो अलग-अलग चेहरे वाले किरदार
        draw_unique_character(odraw, cx=260, cy=1215, scale=0.88, t=t, is_talking=left_talking, gender=cast[0], style=left_style, facing=1)
        draw_unique_character(odraw, cx=820, cy=1215, scale=0.88, t=t + 0.4, is_talking=right_talking, gender=cast[1], style=right_style, facing=-1)

        # ₹ रकम या नंबर आने पर ही चमकता पॉप-अप कार्ड
        if active_meta["callout"]:
            draw_money_popup(odraw, text=active_meta["callout"], box_x=420, box_y=830, local_t=local_t)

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
        if m["callout"]:
            s_idx = int(m["start"] * fps)
            pop_len = int(0.14 * fps)
            if s_idx + pop_len < num_samples:
                pt = np.linspace(0, 0.14, pop_len, endpoint=False)
                p_freq = 360.0 + 620.0 * (pt / 0.14)
                pop_wave = np.sin(2.0 * np.pi * np.cumsum(p_freq) / fps) * np.exp(-22.0 * pt) * 0.25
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
    timings, line_meta, cast = asyncio.run(generate_story_voice(SCRIPT_TEXT))
    voice_audio = AudioFileClip("voice.mp3")
    total_dur = voice_audio.duration + 0.5

    raw_scenes = [s.strip() for s in SCENES_TEXT.split("\n") if s.strip()]
    if not raw_scenes:
        raw_scenes = [
            "colorful Indian city street and market with shops and road in daylight",
            "sunny Indian village bus stop and green trees beside road",
            "vibrant Indian restaurant and street outside view in daylight",
        ]

    bg_paths = generate_wide_cartoon_backgrounds(raw_scenes, len(line_meta))
    main_video = create_main_video_clip(total_dur, line_meta, bg_paths, cast)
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
