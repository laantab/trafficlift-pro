"""Narrated vertical video over stock clips or photos, with captions burned in.

Same free local voice as the campaign renderer and the same audio checks. The
picture check differs: footage moves, so the editor confirms shape, length and
that every spoken scene matches its script.
"""
import json
import math
import os
import subprocess
import textwrap


# The server has 512 MB for the app and ffmpeg together. One thread per stage and no
# look-ahead keep a scene far smaller; the file is a little larger and looks the same.
LEAN_FILTERS = ("-filter_threads", "1", "-filter_complex_threads", "1")
LEAN_X264 = ("-threads", "1", "-x264-params", "rc-lookahead=0:sync-lookahead=0:mbtree=0:bframes=0:ref=1")


def release_memory():
    """Give memory Python has finished with back to the server before ffmpeg needs it."""
    import ctypes
    import gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass    # Windows and macOS


def overlay(path, name, line, cover, last=False):
    from PIL import Image, ImageDraw, ImageFont
    fontfile = os.getenv("TRAFFICLIFT_FONT") or ("C:/Windows/Fonts/arial.ttf" if os.name == "nt"
                                                 else "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    canvas = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    small = ImageFont.truetype(fontfile, 40)
    box = draw.textbbox((0, 0), name, font=small)
    draw.rounded_rectangle((540 - (box[2] - box[0]) // 2 - 28, 150, 540 + (box[2] - box[0]) // 2 + 28, 226),
                           radius=38, fill=(20, 51, 43, 205))
    draw.text((540, 188), name, font=small, fill="white", anchor="mm")
    from backend.campaigns import draw_site
    draw_site(draw, fontfile, 517, 290, big=last)
    if cover:
        big = ImageFont.truetype(fontfile, 84)
        while draw.textbbox((0, 0), cover, font=big)[2] > 920:
            big = ImageFont.truetype(fontfile, big.size - 4)
        draw.text((517, 440), cover, font=big, fill="white", anchor="mm", stroke_width=7, stroke_fill=(20, 51, 43))
    font = ImageFont.truetype(fontfile, 52)
    caption = textwrap.fill(line, 30, break_long_words=True)
    # Keep clear of TikTok/Reels/Shorts buttons and captions: nothing below y=1450 or right of x=980.
    while True:
        box = draw.multiline_textbbox((0, 0), caption, font=font, spacing=10)
        if box[2] - box[0] <= 820 and box[3] - box[1] <= 240:
            break
        font = ImageFont.truetype(fontfile, font.size - 2)
    draw.rounded_rectangle((54, 1170, 980, 1440), radius=30, fill=(20, 51, 43, 225))
    draw.multiline_text((517, 1305), caption, font=font, fill="white", anchor="mm", align="center", spacing=10)
    canvas.save(path)


def speak(lines):
    from backend.photo_video import narrate
    return narrate(lines)


def background(still, frames, moving):
    """The picture filter for one scene. A moving scene never holds the same view for its whole length."""
    fill = "scale={0}:{1}:force_original_aspect_ratio=increase,crop={0}:{1}"
    if not moving:
        return fill.format(1080, 1920) + ",fps=25,setsar=1"
    if still:       # a photo pushes in slowly; the larger working size keeps the push smooth
        return fill.format(1620, 2880) + f",zoompan=z='1+0.14*on/{frames}':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':d={frames}:s=1080x1920:fps=25,setsar=1"
    # a clip already moves, so it cuts in closer halfway through
    return fill.format(1080, 1920) + f",fps=25,zoompan=z='if(lt(on,{frames // 2}),1,1.18)':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':d=1:s=1080x1920:fps=25,setsar=1"


def render_stock_video(directory, product, media, lines):
    """media: four paths, each an .mp4 clip or a .jpg photo, in scene order."""
    import numpy as np
    import soundfile as sf
    from backend.photo_video import check_video, check_narration_audio
    from backend import campaign_editor as editor
    from backend.campaigns import posts, repair_muxed_narration
    editor.check_copy(product, lines, posts(product, lines))
    clips, rate = speak(lines)
    tracks, parts = [], []
    for i, (line, clip, source) in enumerate(zip(lines, clips, media)):
        duration = math.ceil((len(clip) / rate + (.95 if i == 3 else .38)) * 25) / 25
        track = np.zeros(round(duration * rate), dtype=np.float32)
        start = round(.09 * rate)
        track[start:start + len(clip)] = clip
        tracks.append(track)
        overlay(directory / f"overlay{i}.png", product["name"], line, product.get("cover_text") if i == 0 else "",
                last=(i == len(lines) - 1))
        still = str(source).lower().endswith((".jpg", ".jpeg", ".png"))
        frames, moving = round(duration * 25), bool(product.get("moving"))
        feed = (["-i", str(source)] if moving else ["-loop", "1", "-i", str(source)]) if still else ["-stream_loop", "-1", "-i", str(source)]
        release_memory()
        subprocess.run(["ffmpeg", "-v", "error", "-y", *LEAN_FILTERS, "-threads", "1", *feed, "-i", f"overlay{i}.png", "-filter_complex",
                        "[0:v]" + background(still, frames, moving) + "[bg];"
                        "[bg][1:v]overlay=0:0,scale=in_range=full:out_range=tv,format=yuv420p[v]",
                        "-map", "[v]", "-an", "-frames:v", str(frames), "-color_range", "tv",
                        "-c:v", "libx264", *LEAN_X264, "-preset", "veryfast", f"part{i}.mp4"],
                       cwd=directory, check=True, timeout=300)
        parts.append(f"file part{i}.mp4")
    (directory / "parts").write_text("\n".join(parts))
    audio = np.concatenate(tracks)
    sf.write(directory / "voice.wav", audio, rate)
    check_narration_audio(directory / "voice.wav")
    seconds = len(audio) / rate
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "parts", "-i", "voice.wav",
                    "-t", str(seconds), "-c:v", "copy", "-c:a", "aac", "-aac_pns", "0", "-b:a", "192k", "-movflags", "+faststart", "video.mp4"],
                   cwd=directory, check=True, timeout=300)
    repair_muxed_narration(directory, rate, seconds)     # AAC can push loud speech over full scale
    check_video(directory / "video.mp4", seconds)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "video.mp4", "-ss", str(sum(len(t) for t in tracks[:-1]) / rate),
                    "-vn", "-ac", "1", "closing.wav"], cwd=directory, check=True, timeout=45)
    check_narration_audio(directory / "closing.wav")
    scenes = editor.review_speech(directory, tracks, rate)
    report = {"version": 1, "frames_checked": round(seconds * 25), "speech_scenes_checked": scenes,
              "basis": "Free stock footage, written script, locally generated speech",
              "video": editor.digest(directory / "video.mp4")}
    (directory / "editorial.tmp").write_text(json.dumps(report))
    (directory / "editorial.tmp").replace(directory / "editorial.json")
    for name in ["voice.wav", "closing.wav", "parts", *(f"part{i}.mp4" for i in range(4)),
                 *(f"overlay{i}.png" for i in range(4))]:
        (directory / name).unlink(missing_ok=True)
