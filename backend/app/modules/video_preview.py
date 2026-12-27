"""On-demand playback copies. Original uploads stay immutable."""
import logging
import subprocess
from functools import lru_cache
from pathlib import Path
from threading import Lock
from time import time

from fastapi import BackgroundTasks, HTTPException

_encoder = Lock()
_input_options = ["-v", "error", "-protocol_whitelist", "file", "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,ogg"]


@lru_cache(maxsize=256)
def needs_preview(source: Path) -> bool:
    try:
        result = subprocess.run(
            ["ffprobe", *_input_options, "-select_streams", "V:0", "-show_entries", "stream=codec_name",
             "-of", "csv=p=0", str(source)],
            capture_output=True, timeout=6, check=True,
        )
        return result.stdout.strip() in (b"hevc", b"mpeg4", b"prores")
    except (OSError, subprocess.SubprocessError):
        return False


def encode_preview(source: Path):
    target = source.with_suffix(".mp4")
    partial = source.with_suffix(".part.mp4")
    failed = source.with_suffix(".failed")
    try:
        subprocess.run([
            "nice", "-n", "15", "ffmpeg", "-nostdin", "-y", *_input_options,
            "-threads", "1", "-filter_threads", "1", "-i", str(source), "-map", "0:V:0", "-map", "0:a:0?",
            "-map_metadata", "-1", "-map_chapters", "-1",
            "-vf", "scale=w='min(iw,1280)':h='min(ih,1280)':force_original_aspect_ratio=decrease:force_divisible_by=2",
            "-c:v", "libx264", "-threads", "1", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(partial),
        ], check=True, timeout=900, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not partial.stat().st_size:
            raise OSError("Empty video preview")
        partial.replace(target)
        failed.unlink(missing_ok=True)
    except (OSError, subprocess.SubprocessError):
        if source.exists():
            logging.exception("Cannot prepare video preview %s", source.name)
            failed.touch()
    finally:
        partial.unlink(missing_ok=True)
        # The original may have been purged while ffmpeg still had it open.
        if not source.exists():
            target.unlink(missing_ok=True)
            failed.unlink(missing_ok=True)


def prepare_preview(source: Path, background: BackgroundTasks, force: bool) -> bool:
    if source.with_suffix(".mp4").is_file():
        return True
    if not source.is_file():
        raise HTTPException(404, "附件不存在或已撤回")
    if not force and not needs_preview(source):
        return True
    failed = source.with_suffix(".failed")
    if failed.exists() and time() - failed.stat().st_mtime < 300:
        raise HTTPException(422, "视频转换失败，请下载原文件查看。")
    if _encoder.acquire(blocking=False):
        background.add_task(_run_encoder, source)
    return False


def _run_encoder(source: Path):
    try:
        if not source.with_suffix(".mp4").exists():
            encode_preview(source)
    finally:
        _encoder.release()
