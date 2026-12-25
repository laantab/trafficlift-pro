"""Real AAC regression: headroom is checked after encoding, not just on source PCM."""
import hashlib
import subprocess
import wave

import numpy as np

from backend.campaigns import repair_muxed_narration


def _fixture(tmp_path, samples, rate):
    with wave.open(str(tmp_path / "voice.wav"), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes((samples * 32767).astype("<i2").tobytes())
    seconds = len(samples) / rate
    subprocess.run([
        "ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
        "color=c=black:s=64x64:r=25", "-i", "voice.wav",
        "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "video.mp4"], cwd=tmp_path, check=True, timeout=30)
    return seconds


def _samples(path, rate):
    raw = subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1",
        "-ar", str(rate), "-f", "f32le", "pipe:1"], timeout=30)
    return np.frombuffer(raw, dtype="<f4")


def _video_hash(path):
    return subprocess.check_output([
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0",
        "-c", "copy", "-f", "hash", "-hash", "sha256", "pipe:1"], timeout=30)


def test_aac_reconstruction_clipping_is_repaired_without_changing_video(tmp_path):
    rate = 24000
    t = np.arange(3 * rate) / rate
    # Sharp attacks reliably expose AAC overshoot despite the 0.89 source ceiling.
    source = .89 * np.sign(np.sin(2 * np.pi * 200 * t))
    seconds = _fixture(tmp_path, source, rate)
    video = tmp_path / "video.mp4"
    before = _samples(video, rate)
    assert np.abs(source).max() < .999
    assert np.abs(before).max() >= .999
    visual_hash = _video_hash(video)
    repair_muxed_narration(tmp_path, rate, seconds)
    after = _samples(video, rate)
    assert np.abs(after).max() < .98
    assert np.sqrt(np.mean(after ** 2)) > .01
    assert _video_hash(video) == visual_hash
    assert len(after) >= len(source)
    assert np.corrcoef(after[:len(source)], source)[0, 1] > .88
    assert not (tmp_path / "audio-headroom.mp4").exists()


def test_clean_encoded_narration_is_left_unchanged(tmp_path):
    rate = 24000
    source = .2 * np.sin(2 * np.pi * 440 * np.arange(3 * rate) / rate)
    seconds = _fixture(tmp_path, source, rate)
    video = tmp_path / "video.mp4"
    before = hashlib.sha256(video.read_bytes()).digest()
    assert np.abs(_samples(video, rate)).max() < .98
    repair_muxed_narration(tmp_path, rate, seconds)
    assert hashlib.sha256(video.read_bytes()).digest() == before
