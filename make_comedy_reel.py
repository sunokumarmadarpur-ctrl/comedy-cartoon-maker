import os
import re
import math
import asyncio
import random
import requests
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

if not hasattr(Image, "ANTIALIAS"):
    Image.ANTIALIAS = Image.LANCZOS

import edge_tts
from moviepy.editor import (
    AudioFileClip,
    ImageClip,
    CompositeVideoClip,
    CompositeAudioClip,
    concatenate_audioclips,
)
from moviepy.audio.AudioClip import AudioArrayClip

SCRIPT_TEXT = os.environ.get(
    "REEL_SCRIPT",
    "एक कंजूस सेठ ने यमराज को भी उधार पर टरका दिया! यमराज बोले चलो तुम्हारा समय पूरा हुआ। सेठ बोला भाईसाब कल आना आज खाता बंद है। यमराज भी हंसकर बोले तू पक्का पक्का हिसाब किताब वाला है!",
).strip()

HOOK_TEXT = os.environ.get(
    "REEL_HOOK",
    "जब कंजूस सेठ ने यमराज को ही उधार पर टरका दिया!",
).strip()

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
    """कहानी सुनाने वाली दमदार आवाज़ + किरदारों के डायलॉग में हल्का पिच बदलाव"""
    raw_lines = [ln.strip() for ln in re.split(r"[।\.?!]+", full_text) if ln.strip()]
    if not raw_lines:
        raw_lines = [full_text]

    audio_clips = []
    all_timings = []
    line_boundaries = []
    current_offset = 0.0

    for idx, line in enumerate(raw_lines):
        part_mp3 = f"line_{idx}.mp3"
        # नैरेटर और किरदारों के बीच हल्का टोन बदलाव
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


def create_comedy_bgm_and_sfx(duration, line_boundaries, fps=44100):
    """मज़ेदार कार्टून प्लक म्यूज़िक + पॉप/बोइंग कॉमेडी साउंड इफ़ेक्ट्स"""
    num_samples = int(fps * duration)
    t = np.linspace(0, duration, num_samples, endpoint=False)

    # हल्का मज़ेदार पिज़िकाटो (Pluck) कार्टून मेलोडी लूप
    notes = [261.63, 329.63, 392.00, 329.63, 293.66, 349.23, 440.00, 392.00]
    step_dur = 0.32
    step_idx = (t / step_dur).astype(int)
    local_t = np.mod(t, step_dur)
    freqs = np.array([notes[i % len(notes)] for i in step_idx])
    pluck = np.sin(2.0 * np.pi * freqs * local_t) * np.exp(-11.0 * local_t)

    # हल्का बेस बाउंस
    bass_freqs = np.array([130.81 if (i % 2 == 0) else 196.00 for i in step_idx])
    bass = np.sin(2.0 * np.pi * bass_freqs * local_t) * np.exp(-8.0 * local_t) * 0.6

    fade_out = np.clip((duration - t) / 0.8, 0.0, 1.0)
    bgm = (pluck * 0.09 + bass * 0.08) * fade_out

    # हर नई लाइन पर कार्टून 'Pop' साउंड और अंत में 'Boing/Comedy' पंच साउंड
    sfx = np.zeros_like(bgm)
    for start_t, end_t, idx in line_boundaries:
        s_idx = int(start_t * fps)
        pop_len = int(0.14 * fps)
        if s_idx + pop_len < num_samples:
            pt = np.linspace(0, 0.14, pop_len, endpoint=False)
            p_freq = 320.0 + 580.0 * (pt / 0.14)
            pop_wave = np.sin(2.0 * np.pi * np.cumsum(p_freq) / fps) * np.exp(-22.0 * pt) * 0.25
            sfx[s_idx : s_idx + pop_len] += pop_wave

    # आखिरी पंचलाइन पर कॉमेडी 'Boing' इफ़ेक्ट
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


def draw_cartoon_character(draw, cx, cy, scale, shirt_color, skin_color, hair_color, t, is_talking=False, mood="happy", facing=1):
    """2D फ्लैट वेक्टर कार्टून किरदार बनाता है जो सांस लेता, हाथ हिलाता और बोलता है"""
    bob = int(math.sin(t * 6.0) * 8 * scale)
    cy = cy + bob

    # पैर (Legs)
    leg_w = int(26 * scale)
    leg_h = int(120 * scale)
    draw.rounded_rectangle([cx - int(42 * scale), cy + int(90 * scale), cx - int(42 * scale) + leg_w, cy + int(90 * scale) + leg_h], radius=12, fill=(45, 55, 72))
    draw.rounded_rectangle([cx + int(16 * scale), cy + int(90 * scale), cx + int(16 * scale) + leg_w, cy + int(90 * scale) + leg_h], radius=12, fill=(45, 55, 72))

    # जूते (Shoes)
    draw.ellipse([cx - int(52 * scale), cy + int(195 * scale), cx - int(5 * scale), cy + int(222 * scale)], fill=(20, 20, 25))
    draw.ellipse([cx + int(10 * scale), cy + int(195 * scale), cx + int(58 * scale), cy + int(222 * scale)], fill=(20, 20, 25))

    # शरीर / शर्ट (Torso)
    draw.rounded_rectangle(
        [cx - int(65 * scale), cy - int(40 * scale), cx + int(65 * scale), cy + int(105 * scale)],
        radius=int(32 * scale),
        fill=shirt_color,
        outline=(25, 25, 30),
        width=5,
    )

    # हाथ (Animated Arms)
    arm_wave = math.sin(t * 10.0) * 28 if is_talking else math.sin(t * 3.0) * 8
    # बायाँ हाथ
    lx1, ly1 = cx - int(62 * scale), cy - int(15 * scale)
    lx2 = lx1 - int(55 * scale)
    ly2 = ly1 + int((65 - arm_wave) * scale)
    draw.line([(lx1, ly1), (lx2, ly2)], fill=skin_color, width=int(24 * scale))
    draw.ellipse([lx2 - int(16 * scale), ly2 - int(16 * scale), lx2 + int(16 * scale), ly2 + int(16 * scale)], fill=skin_color, outline=(25, 25, 30), width=3)

    # दायाँ हाथ
    rx1, ry1 = cx + int(62 * scale), cy - int(15 * scale)
    rx2 = rx1 + int(55 * scale)
    ry2 = ry1 + int((65 + arm_wave) * scale)
    draw.line([(rx1, ry1), (rx2, ry2)], fill=skin_color, width=int(24 * scale))
    draw.ellipse([rx2 - int(16 * scale), ry2 - int(16 * scale), rx2 + int(16 * scale), ry2 + int(16 * scale)], fill=skin_color, outline=(25, 25, 30), width=3)

    # सिर (Head)
    head_r = int(78 * scale)
    hy = cy - int(125 * scale)
    draw.ellipse(
        [cx - head_r, hy - head_r, cx + head_r, hy + head_r],
        fill=skin_color,
        outline=(25, 25, 30),
        width=5,
    )

    # बाल (Hair)
    draw.chord(
        [cx - head_r - 2, hy - head_r - 8, cx + head_r + 2, hy + int(15 * scale)],
        start=185,
        end=355,
        fill=hair_color,
    )

    # आँखें (Eyes + Blinking)
    blink = (int(t * 3.0) % 7 == 0) and ((t * 3.0) % 1.0 < 0.14)
    eye_dx = int(26 * scale)
    eye_y = hy - int(10 * scale)
    eye_r = int(15 * scale) if mood != "shock" else int(20 * scale)

    for ex in [cx - eye_dx, cx + eye_dx]:
        if blink:
            draw.line([(ex - eye_r, eye_y), (ex + eye_r, eye_y)], fill=(25, 25, 30), width=5)
        else:
            draw.ellipse([ex - eye_r, eye_y - eye_r, ex + eye_r, eye_y + eye_r], fill=(255, 255, 255), outline=(25, 25, 30), width=3)
            pupil_shift = int(4 * scale * facing)
            pr = int(7 * scale)
            draw.ellipse([ex - pr + pupil_shift, eye_y - pr, ex + pr + pupil_shift, eye_y + pr], fill=(20, 20, 25))

    # भौंहें (Eyebrows)
    brow_y = eye_y - int(24 * scale)
    if mood == "shock":
        brow_y -= int(8 * scale)
    draw.line([(cx - eye_dx - 14, brow_y), (cx - eye_dx + 14, brow_y - 4)], fill=hair_color, width=6)
    draw.line([(cx + eye_dx - 14, brow_y - 4), (cx + eye_dx + 14, brow_y)], fill=hair_color, width=6)

    # मुँह (Talking Lip-Sync Animation)
    mouth_y = hy + int(34 * scale)
    if is_talking:
        mouth_open = int((12 + 12 * abs(math.sin(t * 18.0))) * scale)
        draw.ellipse(
            [cx - int(22 * scale), mouth_y - mouth_open // 2, cx + int(22 * scale), mouth_y + mouth_open],
            fill=(180, 40, 50),
            outline=(25, 25, 30),
            width=4,
        )
    elif mood == "shock":
        draw.ellipse([cx - int(18 * scale), mouth_y - int(14 * scale), cx + int(18 * scale), mouth_y + int(18 * scale)], fill=(180, 40, 50), outline=(25, 25, 30), width=4)
    else:
        draw.arc([cx - int(24 * scale), mouth_y - int(12 * scale), cx + int(24 * scale), mouth_y + int(16 * scale)], start=15, end=165, fill=(25, 25, 30), width=5)


def render_scene_frame(t, total_dur, line_boundaries):
    """हर फ्रेम के लिए रंगीन 2D कार्टून बैकग्राउंड + 2 किरदार + एनिमेशन बनाता है"""
    active_line = 0
    for s_t, e_t, idx in line_boundaries:
        if s_t <= t <= e_t:
            active_line = idx
            break

    # सीन के हिसाब से बदलता बैकग्राउंड थीम
    scene_theme = active_line % 3
    img = Image.new("RGB", (W, H), (25, 30, 45))
    draw = ImageDraw.Draw(img)

    if scene_theme == 0:
        # दिन का चमकदार गाँव/बाज़ार सीन
        draw.rectangle([0, 0, W, 1280], fill=(115, 205, 255))
        draw.ellipse([80, 260, 240, 420], fill=(255, 230, 80))
        # बादल
        cloud_x = int((t * 35) % (W + 300)) - 150
        draw.ellipse([cloud_x, 340, cloud_x + 220, 420], fill=(255, 255, 255))
        draw.ellipse([cloud_x + 60, 310, cloud_x + 260, 410], fill=(255, 255, 255))
        # पहाड़ और हरियाली
        draw.polygon([(0, 1280), (320, 860), (680, 1280)], fill=(76, 155, 110))
        draw.polygon([(420, 1280), (820, 820), (1080, 1280)], fill=(62, 138, 95))
        draw.rectangle([0, 1280, W, H], fill=(88, 175, 75))
        draw.rectangle([0, 1360, W, 1580], fill=(210, 180, 130))
    elif scene_theme == 1:
        # शाम/ट्विस्ट वाला सुनहरा-नारंगी सीन
        draw.rectangle([0, 0, W, 1280], fill=(255, 165, 95))
        draw.ellipse([420, 520, 660, 760], fill=(255, 235, 130))
        draw.polygon([(0, 1280), (260, 920), (560, 1280)], fill=(120, 75, 95))
        draw.polygon([(500, 1280), (850, 890), (1080, 1280)], fill=(95, 60, 85))
        draw.rectangle([0, 1280, W, H], fill=(65, 110, 75))
    else:
        # रहस्यमयी डार्क कॉमेडी नाइट सीन
        draw.rectangle([0, 0, W, 1280], fill=(28, 36, 72))
        draw.ellipse([820, 280, 950, 410], fill=(245, 245, 220))
        for sx, sy in [(150, 320), (340, 270), (560, 350), (720, 260), (240, 440)]:
            draw.ellipse([sx, sy, sx + 8, sy + 8], fill=(255, 255, 210))
        draw.rectangle([0, 1280, W, H], fill=(38, 65, 58))

    # दोनों मुख्य कार्टून किरदार (बाएँ और दाएँ)
    char1_talking = (active_line % 2 == 0)
    char2_talking = (active_line % 2 == 1)
    is_last_line = (active_line == len(line_boundaries) - 1) if line_boundaries else False

    draw_cartoon_character(
        draw,
        cx=310,
        cy=1170,
        scale=1.22,
        shirt_color=(255, 195, 15),
        skin_color=(255, 212, 175),
        hair_color=(30, 30, 35),
        t=t,
        is_talking=char1_talking,
        mood="happy" if not is_last_line else "shock",
        facing=1,
    )

    draw_cartoon_character(
        draw,
        cx=770,
        cy=1170,
        scale=1.22,
        shirt_color=(230, 65, 75),
        skin_color=(245, 195, 155),
        hair_color=(45, 35, 30),
        t=t + 0.5,
        is_talking=char2_talking,
        mood="shock" if is_last_line else "happy",
        facing=-1,
    )

    return np.array(img)


def create_hook_banner(hook_text, duration):
    """ऊपर की तरफ लाल-पीला हाई-अटेंशन हुक बैनर बनाता है"""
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
    """सैंपल वीडियो जैसा नीचे काले बॉक्स में सफेद + पीले हाइलाइट वाला सबटाइटल"""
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

    # 2D कार्टून एनिमेटेड वीडियो क्लिप
    from moviepy.editor import VideoClip
    cartoon_bg = VideoClip(
        lambda t: render_scene_frame(t, total_dur, line_boundaries),
        duration=total_dur,
    ).set_fps(24)

    hook_banner = create_hook_banner(HOOK_TEXT, total_dur)

    # 4-4 शब्दों के ग्रुप में हाइलाइटेड सबटाइटल्स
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
