import os
import re
import math
import time
import base64
import asyncio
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
    "पत्नी बोली देखो जी आज हमने सेल में ₹500 बचा लिए। पति ने सिर पकड़कर कहा तुमने कौन सी दुकान से यह कमाल कर दिया। पत्नी बोली ₹2200 की साड़ी थी और हमने सिर्फ ₹1700 दिए। पति रोने वाले चेहरे से बोला फिर तो हमने ₹500 कमाए नहीं बल्कि ₹1700 गंवा दिए। अब तुम ही बताओ समझदार कौन हुआ?",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "शॉपिंग में ₹500 बचाने का ऐसा जुगाड़ कभी नहीं देखा!",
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


def detect_speaker_gender(line_text, idx):
    """पहचानता है कि यह संवाद महिला/पत्नी का है या पुरुष/पति का"""
    female_clues = ["पत्नी", "महिला", "लड़की", "बहन", "माँ", "मम्मी", "दादी", "भाभी", "बोली", "कही"]
    male_clues = ["पति", "लड़का", "आदमी", "सेठ", "डॉक्टर", "टीचर", "बॉस", "पिता", "भाई", "बोला", "कहा"]
    for w in female_clues:
        if w in line_text:
            return "female"
    for w in male_clues:
        if w in line_text:
            return "male"
    return "female" if idx % 2 == 0 else "male"


def extract_money_or_number_only(line_text):
    """पॉप-अप कार्ड केवल तभी बनाएगा जब संवाद में ₹ रकम या कोई संख्या बोली जाए (हर लाइन पर नहीं)"""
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

    audio_clips = []
    all_timings = []
    line_meta = []
    current_offset = 0.0

    for idx, line in enumerate(raw_lines):
        part_mp3 = f"line_{idx}.mp3"
        speaker = detect_speaker_gender(line, idx)
        if speaker == "female":
            voice, rate, pitch = "hi-IN-SwaraNeural", "+2%", "+4Hz"
        else:
            voice, rate, pitch = "hi-IN-MadhurNeural", "-2%", "-3Hz"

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

        callout = extract_money_or_number_only(line)
        line_meta.append(
            {
                "start": current_offset,
                "end": current_offset + clip.duration,
                "idx": idx,
                "speaker": speaker,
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
    img = ImageEnhance.Color(img).enhance(1.18)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    img.save(out_path, quality=96)
    return out_path


def generate_wide_cartoon_backgrounds(scene_prompts, count):
    """Cloudflare AI से असली 2D कार्टून सीन (जैसे साड़ी की दुकान, घर का कमरा) बनाता है"""
    cf_headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }
    flux_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    sdxl_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/stabilityai/stable-diffusion-xl-base-1.0"

    valid_images = []
    target_count = min(max(count, 3), 4)

    for idx in range(target_count):
        base_prompt = scene_prompts[idx % len(scene_prompts)]
        full_prompt = (
            f"2D flat vector cartoon background illustration, {base_prompt}, "
            "colorful Indian cartoon scenery, clean bold lines, bright lighting, "
            "open floor space in foreground, NO close up faces, NO text, NO watermark"
        )
        out_path = f"bg_{idx}.jpg"
        success = False

        for attempt in range(2):
            try:
                res = requests.post(
                    flux_url,
                    headers=cf_headers,
                    json={"prompt": full_prompt, "num_steps": 6},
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
                                break
                    elif len(res.content) > 8000:
                        save_and_enhance_image(res.content, out_path)
                        valid_images.append(out_path)
                        success = True
                        break
                else:
                    print(f"Flux bg {idx} status {res.status_code}: {res.text[:160]}")
            except Exception as e:
                print(f"Flux bg {idx} retry {attempt + 1}: {e}")
            time.sleep(1.5)

        if not success:
            try:
                res = requests.post(
                    sdxl_url,
                    headers=cf_headers,
                    json={"prompt": full_prompt},
                    timeout=50,
                )
                if res.status_code == 200 and len(res.content) > 8000:
                    save_and_enhance_image(res.content, out_path)
                    valid_images.append(out_path)
                    success = True
            except Exception as e:
                print(f"SDXL bg {idx} error: {e}")

        time.sleep(1.5)

    # अगर कभी Cloudflare से इमेज न आ पाए तो कम से कम रंगीन कार्टून कमरा/दुकान का बैकग्राउंड बनेगा
    if not valid_images:
        fallback = Image.new("RGB", (W, H), (135, 206, 250))
        d = ImageDraw.Draw(fallback)
        d.rectangle([0, 350, W, 1280], fill=(255, 244, 214))
        d.rectangle([80, 460, 480, 920], fill=(180, 225, 255), outline=(110, 75, 45), width=12)
        d.rectangle([580, 460, 980, 1120], fill=(210, 145, 85), outline=(110, 75, 45), width=10)
        d.rectangle([0, 1280, W, H], fill=(175, 135, 95))
        fallback.save("bg_fallback.jpg")
        valid_images.append("bg_fallback.jpg")

    return valid_images


def draw_character(draw, cx, cy, scale, t, is_talking, gender="male", facing=1):
    """अलग-अलग पुरुष (पति) और महिला (पत्नी/साड़ी) 2D कार्टून किरदार बनाता है"""
    bob = int(math.sin(t * 5.5) * 5 * scale) if is_talking else int(math.sin(t * 2.5) * 2 * scale)
    cy = cy + bob
    skin = (255, 214, 178, 255)

    if gender == "female":
        # महिला किरदार (गुलाबी/लाल साड़ी व चोटी के साथ)
        # जूते
        draw.ellipse([cx - int(36 * scale), cy + int(162 * scale), cx - int(4 * scale), cy + int(184 * scale)], fill=(160, 30, 60, 255))
        draw.ellipse([cx + int(4 * scale), cy + int(162 * scale), cx + int(36 * scale), cy + int(184 * scale)], fill=(160, 30, 60, 255))
        # साड़ी का निचला हिस्सा (Saree Skirt)
        draw.polygon(
            [
                (cx - int(44 * scale), cy + int(30 * scale)),
                (cx + int(44 * scale), cy + int(30 * scale)),
                (cx + int(62 * scale), cy + int(172 * scale)),
                (cx - int(62 * scale), cy + int(172 * scale)),
            ],
            fill=(230, 50, 110, 255),
            outline=(25, 20, 25, 255),
        )
        # ब्लाउज़ / ऊपरी हिस्सा
        draw.rounded_rectangle(
            [cx - int(46 * scale), cy - int(35 * scale), cx + int(46 * scale), cy + int(38 * scale)],
            radius=int(20 * scale),
            fill=(255, 195, 35, 255),
            outline=(25, 20, 25, 255),
            width=4,
        )
        # साड़ी का पल्लू
        draw.line(
            [(cx - int(40 * scale), cy - int(32 * scale)), (cx + int(44 * scale), cy + int(45 * scale))],
            fill=(230, 50, 110, 255),
            width=int(22 * scale),
        )
    else:
        # पुरुष किरदार (नीली पैंट, पीली शर्ट और लाल टाई)
        draw.rounded_rectangle([cx - int(32 * scale), cy + int(75 * scale), cx - int(10 * scale), cy + int(174 * scale)], radius=9, fill=(38, 52, 78, 255), outline=(20, 20, 25, 255), width=3)
        draw.rounded_rectangle([cx + int(10 * scale), cy + int(75 * scale), cx + int(32 * scale), cy + int(174 * scale)], radius=9, fill=(38, 52, 78, 255), outline=(20, 20, 25, 255), width=3)
        draw.ellipse([cx - int(42 * scale), cy + int(162 * scale), cx - int(4 * scale), cy + int(185 * scale)], fill=(25, 25, 30, 255))
        draw.ellipse([cx + int(4 * scale), cy + int(162 * scale), cx + int(42 * scale), cy + int(185 * scale)], fill=(25, 25, 30, 255))
        draw.rounded_rectangle([cx - int(50 * scale), cy - int(35 * scale), cx + int(50 * scale), cy + int(84 * scale)], radius=int(24 * scale), fill=(255, 190, 20, 255), outline=(20, 20, 25, 255), width=4)
        draw.polygon([(cx, cy - int(25 * scale)), (cx - int(9 * scale), cy + int(35 * scale)), (cx, cy + int(48 * scale)), (cx + int(9 * scale), cy + int(35 * scale))], fill=(220, 45, 55, 255))

    # हाथ (बोलते समय डोलते हुए)
    wave_angle = math.sin(t * 9.5) * 0.42 if is_talking else math.sin(t * 2.5) * 0.08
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

    # सिर और बाल
    head_r = int(62 * scale)
    hy = cy - int(102 * scale)
    if gender == "female":
        # जूड़ा / लंबे बाल
        draw.ellipse([cx - int(26 * scale * facing) - int(26 * scale), hy - int(55 * scale), cx - int(26 * scale * facing) + int(26 * scale), hy - int(5 * scale)], fill=(25, 25, 30, 255))
    draw.ellipse([cx - head_r, hy - head_r, cx + head_r, hy + head_r], fill=skin, outline=(20, 20, 25, 255), width=4)
    draw.chord([cx - head_r - 2, hy - head_r - 6, cx + head_r + 2, hy + int(10 * scale)], start=185, end=355, fill=(25, 25, 30, 255))
    if gender == "female":
        # माथे पर बिंदी
        draw.ellipse([cx - int(5 * scale), hy - int(26 * scale), cx + int(5 * scale), hy - int(16 * scale)], fill=(220, 20, 40, 255))

    # आँखें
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

    # मुँह
    mouth_y = hy + int(28 * scale)
    if is_talking:
        m_open = int((9 + 10 * abs(math.sin(t * 19.0))) * scale)
        draw.ellipse([cx - int(17 * scale), mouth_y - m_open // 2, cx + int(17 * scale), mouth_y + m_open], fill=(185, 40, 50, 255), outline=(20, 20, 25, 255), width=3)
    else:
        draw.arc([cx - int(18 * scale), mouth_y - int(8 * scale), cx + int(18 * scale), mouth_y + int(10 * scale)], start=15, end=165, fill=(20, 20, 25, 255), width=4)


def draw_money_popup(overlay_draw, text, box_x, box_y, local_t):
    """केवल तब पॉप-अप दिखाता है जब संवाद में ₹ रकम या कोई संख्या बोली जाए"""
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

        bg = loaded_bgs[idx % len(loaded_bgs)]
        scale = 1.03 + 0.04 * prog
        zw, zh = int(W * scale), int(H * scale)
        resized = bg.resize((zw, zh), Image.LANCZOS)
        pan_x = int((prog - 0.5) * 26) if idx % 2 == 0 else int((0.5 - prog) * 26)
        left = min(max((zw - W) // 2 + pan_x, 0), max(zw - W, 0))
        top = max((zh - H) // 2, 0)
        frame = resized.crop((left, top, left + W, top + H)).convert("RGBA")

        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)

        is_audio_playing = t < (total_dur - 0.4)
        female_talking = is_audio_playing and (active_meta["speaker"] == "female")
        male_talking = is_audio_playing and (active_meta["speaker"] == "male")

        # बाईं तरफ पत्नी (महिला किरदार) और दाईं तरफ पति (पुरुष किरदार) — दोनों एक साथ दृश्य में!
        draw_character(odraw, cx=260, cy=1205, scale=0.88, t=t, is_talking=female_talking, gender="female", facing=1)
        draw_character(odraw, cx=820, cy=1205, scale=0.88, t=t + 0.4, is_talking=male_talking, gender="male", facing=-1)

        # ऊपर बीच में पॉप-अप कार्ड केवल तब दिखेगा जब ₹500 / ₹1700 जैसी रकम बोली जाए
        if active_meta["callout"]:
            draw_money_popup(odraw, text=active_meta["callout"], box_x=420, box_y=840, local_t=local_t)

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
    timings, line_meta = asyncio.run(generate_story_voice(SCRIPT_TEXT))
    voice_audio = AudioFileClip("voice.mp3")
    total_dur = voice_audio.duration + 0.5

    raw_scenes = [s.strip() for s in SCENES_TEXT.split("\n") if s.strip()]
    if not raw_scenes:
        raw_scenes = [
            "colorful Indian saree and clothing shop interior with shelves full of folded sarees wide view",
            "cozy Indian middle class living room with sofa and shopping bags wide cartoon background",
            "bright Indian market street with clothing stores in daylight wide cartoon background",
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
