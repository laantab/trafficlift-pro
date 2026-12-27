"""The stock-footage renderer on real FFmpeg, with a stand-in voice. No network."""
import json
import shutil
import subprocess

import numpy as np
import pytest

from backend import growth_plan as growth
from backend import stock_video
from backend.campaign_editor import verified

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="FFmpeg not installed")


def tone(lines):
    rate, clips = 24000, []
    for i, line in enumerate(lines):
        t = np.arange(int(rate * (1.2 + .05 * len(line.split())))) / rate
        clips.append((.3 * np.sin(2 * np.pi * (180 + 40 * i) * t) * (.6 + .4 * np.sin(2 * np.pi * 3 * t))).astype(np.float32))
    return clips, rate


def test_clips_and_photos_become_one_checked_vertical_video(tmp_path, monkeypatch):
    monkeypatch.setattr(stock_video, "speak", tone)
    wide, tall, photo = tmp_path / "wide.mp4", tmp_path / "tall.mp4", tmp_path / "photo.jpg"
    for source, target, extra in (("testsrc2=size=1280x720:rate=30", wide, ["-t", "2"]),
                                  ("testsrc=size=720x1280:rate=24", tall, ["-t", "1"]),
                                  ("color=c=teal:size=1600x1200", photo, ["-frames:v", "1"])):
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", source, *extra, "-pix_fmt",
                        "yuvj420p" if target is photo else "yuv420p", str(target)], check=True)
    item = growth.stock_entry(1)
    lines = [scene["say"] for scene in item["scenes"]]
    product = {"name": growth.ACCOUNT, "destination": growth.PROFILE, "feature": item["topic"], "prompt": "",
               "affiliate": False, "cover_text": item["cover_text"]}
    out = tmp_path / "job"
    out.mkdir()
    stock_video.render_stock_video(out, product, [wide, tall, photo, wide], lines)   # short clips loop to fit
    assert sorted(p.name for p in out.iterdir()) == ["editorial.json", "video.mp4"]
    assert verified(out, "video") and json.loads((out / "editorial.json").read_text())["speech_scenes_checked"] == 4
    probe = json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(out / "video.mp4")]))
    video = next(s for s in probe["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"], video["pix_fmt"]) == (1080, 1920, "yuv420p")


def test_a_loud_voice_that_the_sound_encoder_pushes_too_high_is_turned_down_not_failed(tmp_path, monkeypatch):
    def loud(lines):
        clips, rate = tone(lines)
        return [(.89 * np.sign(np.sin(2 * np.pi * 200 * np.arange(len(c)) / rate))).astype(np.float32) for c in clips], rate
    monkeypatch.setattr(stock_video, "speak", loud)
    photo = tmp_path / "photo.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=teal:size=1600x1200", "-frames:v", "1",
                    "-pix_fmt", "yuvj420p", str(photo)], check=True)
    item = growth.stock_entry(1)
    product = {"name": growth.ACCOUNT, "destination": growth.PROFILE, "feature": item["topic"], "prompt": "",
               "affiliate": False, "cover_text": item["cover_text"]}
    out = tmp_path / "job"
    out.mkdir()
    stock_video.render_stock_video(out, product, [photo] * 4, [scene["say"] for scene in item["scenes"]])
    assert verified(out, "video") and not (out / "audio-headroom.mp4").exists()


def test_a_kitchen_tip_moves_in_every_scene_and_may_stop_on_its_last_step(tmp_path, monkeypatch):
    monkeypatch.setattr(stock_video, "speak", tone)
    photo, clip = tmp_path / "photo.jpg", tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=1200x1600", "-frames:v", "1",
                    "-pix_fmt", "yuvj420p", str(photo)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", str(photo), "-t", "1", "-r", "30", "-pix_fmt", "yuv420p",
                    str(clip)], check=True)      # a clip in which nothing moves, to show the cut in
    item = growth.stock_entry(growth.kitchen_push.NO_ENDING[0])
    product = {"name": growth.ACCOUNT, "destination": growth.PROFILE, "feature": item["topic"], "prompt": "",
               "affiliate": False, "cover_text": item["cover_text"], "no_ending": item["no_ending"], "moving": True}
    out = tmp_path / "job"
    out.mkdir()
    lines = [scene["say"] for scene in item["scenes"]]
    stock_video.render_stock_video(out, product, [photo, clip, photo, clip], lines)
    assert verified(out, "video")
    raw = subprocess.check_output(["ffmpeg", "-v", "error", "-i", str(out / "video.mp4"), "-vf", "crop=1080:500:0:560,scale=54:25,format=gray",
                                   "-f", "rawvideo", "pipe:1"])
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 25, 54).astype(int)
    start = 0
    for clip_audio in tone(lines)[0]:
        length = int((len(clip_audio) / 24000 + .38) * 25)
        assert np.abs(frames[start + 2] - frames[start + length - 4]).mean() > 4, "a scene held still"
        start += length + 1
    with pytest.raises(Exception, match="closing line"):
        stock_video.render_stock_video(out, {**product, "no_ending": False}, [photo] * 4, lines)
