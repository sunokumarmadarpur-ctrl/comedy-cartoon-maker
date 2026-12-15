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
    "दो पक्के कंजूस दोस्त होटल में खाना खाने गए। जब ₹500 का बिल आया तो पहला बोला अरे भाई आज तो मेरा व्रत है। दूसरा दोस्त हंसकर बोला भाई मैंने तो तेरे हिस्से का भी खा लिया अब ₹250 निकाल। वेटर भी सुनकर हंसने लगा और बोला साहब ऐसा दोस्त तो दुश्मन को भी न मिले!",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "₹500 के बिल पर दो कंजूस दोस्तों का गजब कारनामा!",
).strip()

SCENES_TEXT = os.environ.get("REEL_SCENES", "").strip()

# क्रिस्प 1080x1920 हाई-बिटरेट आउटपुट (Instagram Reels का सबसे शार्प स्टैंडर्ड)
W, H = 1080, 1920

VOICE_PROFILES = {
    "narrator": {"voice": "hi-IN-SwaraNeural", "rate": "+1%", "pitch": "+0Hz"},
    "male_young": {"voice": "hi-IN-MadhurNeural", "rate": "+4%", "pitch": "+5Hz"},
    "male_deep": {"voice": "hi-IN-MadhurNeural", "rate": "-3%", "pitch": "-6Hz"},
    "male_funny": {"voice": "hi-IN-MadhurNeural", "rate": "+7%", "pitch": "+8Hz"},
    "female_sweet": {"voice": "hi-IN-SwaraNeural", "rate": "+3%", "pitch": "+5Hz"},
    "female_elder": {"voice": "hi-IN-SwaraNeural", "rate": "-4%", "pitch": "-5Hz"},
}


def get_font(text, size):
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
    if any(w in line_text for w in ["दादी", "काकी", "माँ", "अम्मा", "बूढ़ी"]):
        return VOICE_PROFILES["female_elder"]
    if any(w in line_text for w in ["पत्नी", "दीदी", "लड़की", "बहन", "बोली", "कही"]):
        return VOICE_PROFILES["female_sweet"]
    if any(w in line_text for w in ["सेठ", "बॉस", "साहब", "चाचा", "अंकल", "वेटर", "मकान मालिक"]):
        return VOICE_PROFILES["male_deep"]
    if any(w in line_text for w in ["दोस्त", "लड़का", "बेटा", "छात्र", "बोला", "पूछा", "पहला", "दूसरा"]):
        return VOICE_PROFILES["male_young"] if idx % 2 == 0 else VOICE_PROFILES["male_funny"]
    return VOICE_PROFILES["narrator"]


def extract_money_callout(line_text):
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
    y, x = np.ogrid[:h, :w]
    cx, cy = w / 2.0, h / 2.0
    dist = np.sqrt(((x - cx) / (w * 0.60)) ** 2 + ((y - cy) / (h * 0.60)) ** 2)
    vig = np.clip(1.0 - 0.28 * (dist ** 2.2), 0.70, 1.0)
    return vig[:, :, np.newaxis]


VIGNETTE = create_vignette_mask(W, H)


def save_and_polish_4k_scene(raw_bytes, out_path):
    """4K-जैसी क्रिस्प शार्पनेस, गहरे रंग और हाई-कंट्रास्ट के साथ इमेज को पॉलिश करता है"""
    with open(out_path, "wb") as f:
        f.write(raw_bytes)
    img = Image.open(out_path).convert("RGB")
    img = img.resize((W, H), Image.LANCZOS)
    # अनशार्प मास्क (UnsharpMask) से 4K जैसा क्रिस्प एज और डिटेल लाना
    img = img.filter(ImageFilter.UnsharpMask(radius=1.6, percent=135, threshold=2))
    img = ImageEnhance.Color(img).enhance(1.28)
    img = ImageEnhance.Contrast(img).enhance(1.12)
    img.save(out_path, quality=98)
    return out_path


def generate_story_scenes(scene_prompts, count):
    """Cloudflare AI और Pollinations से असली 2D कार्टून कहानी के रंगीन दृश्य बनाता है"""
    cf_headers = {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }
    flux_url = f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-1-schnell"

    valid_images = []
    target_count = min(max(count, 5), 7)

    for idx in range(target_count):
        base_prompt = scene_prompts[idx % len(scene_prompts)]
        camera_angle = (
            "wide full scene shot" if idx % 3 == 0
            else ("medium two-character shot" if idx % 3 == 1 else "dramatic close-up reaction shot")
        )
        full_prompt = (
            f"ultra crisp 4K 2D animated cartoon movie still, {camera_angle}, {base_prompt}, "
            "vibrant rich colors, expressive Indian cartoon characters, detailed background environment, "
            "clean bold lineart, warm cinematic lighting, modern 2D animation masterpiece, "
            "no text, no watermark, no blurry edges"
        )
        out_path = f"scene_{idx}.jpg"
        success = False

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
                                save_and_polish_4k_scene(raw, out_path)
                                valid_images.append(out_path)
                                success = True
                                print(f"Scene {idx} generated via Cloudflare Flux!")
                                break
                    elif len(res.content) > 8000:
                        save_and_polish_4k_scene(res.content, out_path)
                        valid_images.append(out_path)
                        success = True
                        print(f"Scene {idx} generated via Cloudflare binary!")
                        break
            except Exception as e:
                print(f"Cloudflare scene {idx} retry {attempt + 1}: {e}")
            time.sleep(1.1)

        if not success:
            try:
                encoded = urllib.parse.quote(full_prompt)
                seed = random.randint(100, 99999)
                poll_url = f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&seed={seed}&nologo=true"
                res = requests.get(poll_url, timeout=40)
                if res.status_code == 200 and len(res.content) > 12000:
                    save_and_polish_4k_scene(res.content, out_path)
                    valid_images.append(out_path)
                    success = True
            except Exception as e:
                print(f"Pollinations scene {idx} error: {e}")

        time.sleep(1.0)

    if not valid_images:
        fallback = Image.new("RGB", (W, H), (35, 85, 140))
        d = ImageDraw.Draw(fallback)
        for y_i in range(H):
            r = int(35 + 165 * (y_i / H))
            g = int(85 + 120 * (y_i / H))
            b = int(140 + 65 * (y_i / H))
            d.line([(0, y_i), (W, y_i)], fill=(r, g, b))
        fallback.save("scene_fallback.jpg")
        valid_images.append("scene_fallback.jpg")

    return valid_images


PARTICLES = [
    {
        "x": random.uniform(0, W),
        "y": random.uniform(240, 1480),
        "r": random.randint(3, 5),
        "vx": random.uniform(-16, 16),
        "vy": random.uniform(-32, -10),
        "phase": random.uniform(0, 6.28),
    }
    for _ in range(20)
]


def animate_cinematic_scene(img_path, duration, scene_idx, callout_text):
    """स्मूथ कैमरा मूवमेंट (बिना ज़्यादा ज़ूम किए ताकि 4K जैसी शार्पनेस बनी रहे) और गोल्डन पार्टिकल्स"""
    base_img = Image.open(img_path).convert("RGB")
    mode = scene_idx % 4

    def make_frame(t):
        prog = min(max(t / max(duration, 0.01), 0.0), 1.0)
        smooth_p = prog * prog * (3.0 - 2.0 * prog)

        # बहुत हल्का कैमरा मूवमेंट (1.02x से 1.07x) ताकि पिक्सल बिल्कुल न फटें
        if mode == 0:
            scale = 1.02 + 0.05 * smooth_p
            pan_x, pan_y = 0, int(-10 * smooth_p)
        elif mode == 1:
            scale = 1.07 - 0.05 * smooth_p
            pan_x, pan_y = 0, 0
        elif mode == 2:
            scale = 1.05
            pan_x = int((smooth_p - 0.5) * 36)
            pan_y = 0
        else:
            scale = 1.03 + 0.04 * smooth_p
            pan_x = int((0.5 - smooth_p) * 36)
            pan_y = 0

        zw, zh = int(W * scale), int(H * scale)
        resized = base_img.resize((zw, zh), Image.LANCZOS)

        max_x = max(zw - W, 0)
        max_y = max(zh - H, 0)
        left = min(max((zw - W) // 2 + pan_x, 0), max_x)
        top = min(max((zh - H) // 2 + pan_y, 0), max_y)

        cropped = resized.crop((left, top, left + W, top + H))
        arr = np.array(cropped, dtype=np.float32) * VIGNETTE
        frame_img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8)).convert("RGBA")

        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)

        global_t = t + scene_idx * 3.5
        for p in PARTICLES:
            px = (p["x"] + p["vx"] * global_t) % W
            py = 240 + ((p["y"] - 240 + p["vy"] * global_t) % 1240)
            alpha = int(70 + 60 * math.sin(global_t * 2.5 + p["phase"]))
            r = p["r"]
            odraw.ellipse([px - r, py - r, px + r, py + r], fill=(255, 240, 180, max(alpha, 20)))

        if callout_text:
            pop = min(t / 0.20, 1.0)
            if pop > 0.05:
                font = get_font(callout_text, 46)
                bbox = odraw.textbbox((0, 0), callout_text, font=font)
                tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
                bw, bh = tw + 50, th + 30
                bx = W - bw - 46
                by = 250 + int((1.0 - pop) * 16)
                odraw.rounded_rectangle([bx + 5, by + 6, bx + bw + 5, by + bh + 6], radius=20, fill=(0, 0, 0, 140))
                odraw.rounded_rectangle([bx, by, bx + bw, by + bh], radius=20, fill=(255, 220, 40, 248), outline=(25, 25, 30, 255), width=4)
                odraw.text((bx + 25, by + 12), callout_text, font=font, fill=(20, 20, 25, 255))

        combined = Image.alpha_composite(frame_img, overlay).convert("RGB")
        return np.array(combined)

    clip = VideoClip(make_frame, duration=duration).set_fps(24)
    if scene_idx > 0 and duration > 0.45:
        clip = clip.crossfadein(0.22)
    return clip


def create_comedy_bgm(duration, fps=44100):
    num_samples = int(fps * duration)
    t = np.linspace(0, duration, num_samples, endpoint=False)

    notes = [261.63, 329.63, 392.00, 493.88, 440.00, 392.00, 329.63, 293.66]
    step_dur = 0.34
    step_idx = (t / step_dur).astype(int)
    local_t = np.mod(t, step_dur)
    freqs = np.array([notes[i % len(notes)] for i in step_idx])

    pluck = np.sin(2.0 * np.pi * freqs * local_t) * np.exp(-9.5 * local_t)
    warm_pad = (
        np.sin(2.0 * np.pi * 130.81 * t) * 0.45
        + np.sin(2.0 * np.pi * 196.00 * t) * 0.35
        + np.sin(2.0 * np.pi * 246.94 * t) * 0.20
    )

    fade_in = np.clip(t / 0.5, 0.0, 1.0)
    fade_out = np.clip((duration - t) / 0.8, 0.0, 1.0)
    bgm = (pluck * 0.075 + warm_pad * 0.04) * fade_in * fade_out

    stereo = np.column_stack((bgm, bgm)).astype(np.float32)
    return AudioArrayClip(stereo, fps=fps).set_duration(duration)


def create_hook_banner(hook_text, duration):
    banner_h = 205
    img = Image.new("RGBA", (W, banner_h), (12, 12, 16, 238))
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

    y = 36 if len(lines) == 2 else 70
    for idx, ln in enumerate(lines):
        bbox = draw.textbbox((0, 0), ln, font=font)
        tw = bbox[2] - bbox[0]
        color = (255, 230, 50, 255) if idx == 0 else (255, 255, 255, 255)
        draw.text(((W - tw) // 2, y), ln, font=font, fill=color, stroke_width=3, stroke_fill=(0, 0, 0, 255))
        y += 66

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
        fill=(12, 12, 16, 228),
        outline=(255, 215, 0, 200),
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
            "two funny stingy Indian friends eating happily at a colorful restaurant table",
            "waiter bringing a ₹500 bill and the first friend making a shocked excuse",
            "second friend laughing mischievously and pointing finger asking for ₹250",
            "waiter laughing loudly holding his stomach in the bright Indian restaurant",
        ]

    # तेज़ कट्स के लिए हर सीन को 2 हिस्सों (Wide + Close-up) में बाँटना ताकि हर ~2.5 सेकंड में दृश्य बदले
    scene_images = generate_story_scenes(raw_scenes, max(len(line_meta), 6))

    sub_segments = []
    for idx, m in enumerate(line_meta):
        seg_start = m["start"]
        seg_end = total_dur if idx == len(line_meta) - 1 else m["end"]
        seg_dur = seg_end - seg_start
        if seg_dur > 4.4:
            mid = seg_start + (seg_dur / 2.0)
            sub_segments.append({"start": seg_start, "end": mid, "callout": m["callout"]})
            sub_segments.append({"start": mid, "end": seg_end, "callout": m["callout"]})
        else:
            sub_segments.append({"start": seg_start, "end": seg_end, "callout": m["callout"]})

    scene_clips = []
    for s_idx, seg in enumerate(sub_segments):
        dur = max(seg["end"] - seg["start"], 0.4)
        img_file = scene_images[s_idx % len(scene_images)]
        scene_clips.append(animate_cinematic_scene(img_file, dur, s_idx, seg["callout"]))

    story_video = concatenate_videoclips(scene_clips, method="compose", padding=-0.20 if len(scene_clips) > 1 else 0)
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

    bgm = create_comedy_bgm(total_dur)
    final_audio = CompositeAudioClip([voice_audio, bgm]).set_duration(total_dur).set_fps(44100)

    final = CompositeVideoClip([story_video, hook_banner] + sub_clips).set_audio(final_audio)
    final.write_videofile(
        "final_reel.mp4",
        fps=24,
        codec="libx264",
        audio_codec="aac",
        preset="veryfast",
        bitrate="8000k",
        ffmpeg_params=["-crf", "16", "-pix_fmt", "yuv420p"],
        threads=4,
    )


if __name__ == "__main__":
    build_video()
