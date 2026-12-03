#!/usr/bin/env python3


















from __future__ import annotations

import argparse
import base64
import concurrent.futures
import gc
import html as html_mod
import inspect
import wave
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional





VERSION = "5.1.0"

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset(
    {".mp3", ".mp4", ".webm", ".wav", ".m4a", ".mov", ".aac", ".flac", ".ogg"}
)

SUPPORTED_FORMATS: frozenset[str] = frozenset({"md", "html", "txt", "srt"})

DEFAULT_BATCH_SIZE_CUDA = 16
DEFAULT_BATCH_SIZE_CPU = 4
DEFAULT_MAX_MERGE_GAP = 1.0
DEFAULT_MODEL = "large-v3"
DEFAULT_LOG_LEVEL = "info"
DEFAULT_CHAPTER_GAP = 30.0
DEFAULT_CHAPTER_MIN_DUR = 60.0
DEFAULT_WATCH_INTERVAL = 5
DEFAULT_WORKERS = 1





logger = logging.getLogger("stt_plus")
_DLL_HANDLES: list[Any] = []


class ProgressConsoleHandler(logging.StreamHandler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            from tqdm import tqdm
        except ImportError:
            super().emit(record)
            return
        try:
            tqdm.write(self.format(record), file=self.stream)
            self.flush()
        except Exception:
            self.handleError(record)


def setup_logging(output_dir: Path, log_level: str, log_file: Optional[Path]) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, log_level.upper(), logging.INFO)
    logger.setLevel(logging.DEBUG)
    logger.handlers.clear()
    logger.propagate = False

    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s: %(message)s", "%Y-%m-%d %H:%M:%S"
    )

    console = ProgressConsoleHandler(sys.stderr)
    console.setFormatter(formatter)
    console.setLevel(level)
    logger.addHandler(console)

    resolved_log = (
        output_dir / "run.log"
        if log_file is None
        else log_file.expanduser().resolve()
    )
    resolved_log.parent.mkdir(parents=True, exist_ok=True)

    file_handler = logging.FileHandler(resolved_log, encoding="utf-8")
    file_handler.setFormatter(formatter)
    file_handler.setLevel(logging.DEBUG)
    logger.addHandler(file_handler)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(console)
    root.addHandler(file_handler)
    root.setLevel(level)
    logging.captureWarnings(True)
    return resolved_log






def _make_progress(total: int, desc: str, enabled: bool) -> Any:
    if not enabled:
        return _NoOpProgress()
    try:
        from tqdm import tqdm
        return tqdm(total=total, desc=desc, unit="step", ascii=True,
                    ncols=78, file=sys.stderr, disable=None,
                    bar_format="{desc}: {n_fmt}/{total_fmt} |{bar}| [{elapsed}]")
    except ImportError:
        logger.debug("tqdm not installed; progress bars disabled.")
        return _NoOpProgress()


class _NoOpProgress:
    def update(self, n: int = 1) -> None: ...
    def set_description(self, desc: str) -> None: ...
    def close(self) -> None: ...
    def __enter__(self) -> "_NoOpProgress": return self
    def __exit__(self, *_: Any) -> None: ...






@dataclass
class ProcessingConfig:
    model: str
    task: str
    device: str
    compute_type: str
    batch_size: int
    language: Optional[str]
    initial_prompt: Optional[str]
    no_align: bool
    max_merge_gap: float
    normalize_text: bool
    skip_existing: bool
    progress: bool

    formats: set[str]

    vad: bool
    vad_method: str

    chapters: bool
    chapter_gap: float
    chapter_min_dur: float

    min_confidence: float

    workers: int

    @classmethod
    def from_args(cls, args: argparse.Namespace, torch: Any) -> "ProcessingConfig":
        device = _resolve_device(args.device, torch)
        compute_type = _resolve_compute_type(args.compute_type, device)
        batch_size = (
            args.batch_size
            if args.batch_size > 0
            else (DEFAULT_BATCH_SIZE_CUDA if device == "cuda" else DEFAULT_BATCH_SIZE_CPU)
        )
        formats = {f.strip().lower() for f in args.format.split(",")}
        invalid = formats - SUPPORTED_FORMATS
        if invalid:
            _fail(f"Unknown format(s): {invalid}. Supported: {SUPPORTED_FORMATS}")
        return cls(
            model=args.model,
            task=args.task,
            device=device,
            compute_type=compute_type,
            batch_size=batch_size,
            language=args.language,
            initial_prompt=args.initial_prompt,
            no_align=args.no_align,
            max_merge_gap=args.max_merge_gap,
            normalize_text=not args.no_normalize_text,
            skip_existing=args.skip_existing,
            progress=args.progress,
            formats=formats,
            vad=args.vad,
            vad_method=args.vad_method,
            chapters=args.chapters,
            chapter_gap=args.chapter_gap,
            chapter_min_dur=args.chapter_min_dur,
            min_confidence=args.min_confidence,
            workers=max(1, args.workers),
        )






def _fail(message: str, exit_code: int = 1) -> None:
    logger.error(message)
    raise SystemExit(exit_code)


def configure_ffmpeg() -> None:

    if os.name != "nt":
        return
    project = Path(__file__).resolve().parent
    override = os.environ.get("STT_FFMPEG_BIN")
    candidates = [Path(override)] if override else []
    if not override:
        for folder in (project / "ffmpeg-shared", project / "ffmpeg"):
            if folder.is_dir():
                candidates.extend(p.parent for p in folder.rglob("ffmpeg.exe"))
        current = shutil.which("ffmpeg")
        if current:
            candidates.append(Path(current).parent)
        candidates.sort(key=lambda p: not any(p.glob("avcodec-*.dll")))
    for folder in candidates:
        folder = folder.resolve()
        if not (folder / "ffmpeg.exe").is_file():
            continue
        os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            _DLL_HANDLES.append(os.add_dll_directory(str(folder)))
        logger.info("FFmpeg directory: %s (shared DLLs: %s)", folder,
                    "yes" if any(folder.glob("avcodec-*.dll")) else "no")
        return
    if override:
        _fail(f"STT_FFMPEG_BIN does not contain ffmpeg.exe: {override}")


def require_ffmpeg() -> None:
    for executable in ("ffmpeg", "ffprobe"):
        if shutil.which(executable) is None:
            _fail(f"{executable} is not installed or not on PATH.")


def load_pcm_audio(path: Path) -> Any:

    import numpy as np
    with wave.open(str(path), "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected mono, 16-bit PCM WAV at 16 kHz")
        raw = f.readframes(f.getnframes())
    if not raw:
        raise ValueError("Audio contains no samples")
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def _run_cmd(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    logger.debug("Running: %s", " ".join(cmd))
    return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def convert_to_wav(input_path: Path, wav_path: Path) -> None:
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(input_path),
        "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-f", "wav", str(wav_path),
    ]
    result = _run_cmd(cmd)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{result.stderr.strip()}")


def media_duration_seconds(input_path: Path) -> Optional[float]:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(input_path),
    ]
    result = _run_cmd(cmd)
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def ffmpeg_version() -> Optional[str]:
    result = _run_cmd(["ffmpeg", "-version"])
    if result.returncode != 0:
        return None
    return result.stdout.splitlines()[0] if result.stdout else None






def _resolve_device(device_arg: str, torch: Any) -> str:
    if device_arg == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if device_arg == "cuda" and not torch.cuda.is_available():
        _fail("--device cuda requested but CUDA is not available.")
    return device_arg


def _resolve_compute_type(compute_type_arg: str, device: str) -> str:
    if compute_type_arg == "auto":
        return "float16" if device == "cuda" else "int8"
    return compute_type_arg


def clear_cuda_cache(device: str) -> None:
    gc.collect()
    if device == "cuda":
        try:
            import torch
            torch.cuda.empty_cache()
        except Exception:
            pass






def _validate_input_file(path: Path) -> None:
    if not path.exists():
        _fail(f"Input file does not exist: {path}")
    if not path.is_file():
        _fail(f"Input path is not a file: {path}")
    if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        supported = ", ".join(sorted(SUPPORTED_EXTENSIONS))
        _fail(f"Unsupported extension {path.suffix!r}. Supported: {supported}")


def discover_inputs(path: Path, recursive: bool) -> list[Path]:
    path = path.expanduser().resolve()
    if path.is_file():
        _validate_input_file(path)
        return [path]
    if not path.exists():
        _fail(f"Input path does not exist: {path}")
    if not path.is_dir():
        _fail(f"Input path is neither file nor directory: {path}")
    pattern = "**/*" if recursive else "*"
    files = [
        p for p in path.glob(pattern)
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
    ]
    if not files:
        _fail(f"No supported media files found in: {path}")
    return sorted(files)






_QUOTE_REPLACEMENTS: dict[str, str] = {
    "\u2018": "'", "\u2019": "'", "`": "'", "\u00b4": "'",
    "\u201c": '"', "\u201d": '"', "\u2026": "...",
}


def format_timestamp(seconds: Any, fmt: str = "hms") -> str:







    try:
        value = max(float(seconds), 0.0)
    except (TypeError, ValueError):
        value = 0.0
    if fmt == "s":
        return f"{value:.3f}"
    whole = math.floor(value)
    millis = round((value - whole) * 1000)
    if millis >= 1000:
        whole += 1
        millis = 0
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    if fmt == "hms":
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    sep = "," if fmt == "srt" else "."
    return f"{hours:02d}:{minutes:02d}:{secs:02d}{sep}{millis:03d}"


def clean_text(text: Any, normalize: bool = True) -> str:
    value = re.sub(r"\s+", " ", str(text or "").strip())
    if not normalize:
        return value
    for old, new in _QUOTE_REPLACEMENTS.items():
        value = value.replace(old, new)
    return value.strip()


def safe_name(value: str) -> str:
    name = re.sub(r'[^\w. -]+', "_", value, flags=re.UNICODE).strip(" ._")
    return name or "output"






def apply_vad(audio: Any, device: str) -> Optional[list[tuple[float, float]]]:




    try:
        import torch
        logger.info("Loading Silero VAD model...")
        vad_model, utils = torch.hub.load(
            repo_or_dir="snakers4/silero-vad",
            model="silero_vad",
            force_reload=False,
            onnx=False,
            verbose=False,
        )
        (get_speech_timestamps, *_) = utils

        wav = torch.from_numpy(audio)
        speech_timestamps = get_speech_timestamps(
            wav, vad_model,
            sampling_rate=16000,
            threshold=0.5,
            min_speech_duration_ms=250,
            min_silence_duration_ms=300,
        )
        if not speech_timestamps:
            logger.warning("VAD: no speech detected in audio.")
            return []

        segments = [
            (ts["start"] / 16000, ts["end"] / 16000)
            for ts in speech_timestamps
        ]
        total_speech = sum(e - s for s, e in segments)
        logger.info(
            "VAD: %d speech segment(s), %.1fs total speech detected.",
            len(segments), total_speech,
        )
        return segments

    except Exception as exc:
        logger.warning("VAD failed (%s); proceeding without it.", exc)
        return None


def filter_segments_by_vad(
    segments: list[dict[str, Any]],
    vad_windows: list[tuple[float, float]],
    overlap_threshold: float = 0.3,
) -> list[dict[str, Any]]:




    if not vad_windows:
        return segments

    kept: list[dict[str, Any]] = []
    for seg in segments:
        s_start = float(seg.get("start") or 0.0)
        s_end = float(seg.get("end") or s_start)
        duration = max(s_end - s_start, 1e-6)

        overlap = 0.0
        for v_start, v_end in vad_windows:
            overlap += max(0.0, min(s_end, v_end) - max(s_start, v_start))

        if overlap / duration >= overlap_threshold:
            kept.append(seg)
        else:
            logger.debug(
                "VAD: dropped segment [%.1f–%.1f] (overlap=%.2f): %r",
                s_start, s_end, overlap / duration,
                str(seg.get("text", ""))[:60],
            )

    dropped = len(segments) - len(kept)
    if dropped:
        logger.info("VAD: filtered out %d low-speech segment(s).", dropped)
    return kept






def filter_low_confidence_turns(
    turns: list[dict[str, Any]],
    segments: list[dict[str, Any]],
    min_confidence: float,
) -> tuple[list[dict[str, Any]], int]:
    if min_confidence <= 0.0:
        return turns, 0

    seg_words: dict[str, list[dict[str, Any]]] = {}
    for seg in segments:
        key = f"{seg.get('start', 0.0):.3f}"
        seg_words[key] = seg.get("words") or []

    for turn in turns:
        key = f"{turn['start']:.3f}"
        turn["_words"] = seg_words.get(key, [])

    kept, dropped = [], 0
    for turn in turns:
        words = turn.pop("_words", [])
        probs = [w.get("probability") for w in words if w.get("probability") is not None]
        conf = sum(probs) / len(probs) if probs else None
        if conf is not None and conf < min_confidence:
            logger.debug(
                "Dropped low-confidence turn [%.1f–%.1f] (conf=%.2f): %r",
                turn["start"], turn["end"], conf, turn["text"][:60],
            )
            dropped += 1
        else:
            kept.append(turn)

    if dropped:
        logger.info("Confidence filter: dropped %d turn(s) below %.2f", dropped, min_confidence)
    return kept, dropped






@dataclass
class Chapter:
    index: int
    start: float
    end: float
    title: str
    turns: list[dict[str, Any]]

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def start_ts(self) -> str:
        return format_timestamp(self.start)

    @property
    def end_ts(self) -> str:
        return format_timestamp(self.end)


def detect_chapters(
    turns: list[dict[str, Any]],
    chapter_gap: float = DEFAULT_CHAPTER_GAP,
    chapter_min_dur: float = DEFAULT_CHAPTER_MIN_DUR,
    total_duration: Optional[float] = None,
) -> list[Chapter]:
    if len(turns) < 2:
        return []

    boundaries: list[int] = [0]
    for i in range(1, len(turns)):
        gap = turns[i]["start"] - turns[i - 1]["end"]
        if gap >= chapter_gap:
            boundaries.append(i)

    if len(boundaries) < 2:
        logger.debug("Chapter detection: no gaps >= %.1fs found.", chapter_gap)
        return []

    end_ts = total_duration or turns[-1]["end"]
    raw: list[tuple[int, int]] = []
    for i, start_idx in enumerate(boundaries):
        end_idx = boundaries[i + 1] if i + 1 < len(boundaries) else len(turns)
        raw.append((start_idx, end_idx))

    merged: list[tuple[int, int]] = []
    carry: Optional[tuple[int, int]] = None
    for chunk in raw:
        start_idx, end_idx = chunk
        ch_start = turns[start_idx]["start"]
        ch_end = turns[end_idx - 1]["end"] if end_idx <= len(turns) else end_ts
        duration = ch_end - ch_start
        if carry is not None:
            carry = (carry[0], end_idx)
            ms = turns[carry[0]]["start"]
            me = turns[carry[1] - 1]["end"] if carry[1] <= len(turns) else end_ts
            if me - ms >= chapter_min_dur or chunk == raw[-1]:
                merged.append(carry)
                carry = None
        elif duration < chapter_min_dur:
            carry = chunk
        else:
            merged.append(chunk)

    if carry is not None:
        if merged:
            merged[-1] = (merged[-1][0], carry[1])
        else:
            merged.append(carry)

    chapters: list[Chapter] = []
    for idx, (start_idx, end_idx) in enumerate(merged, start=1):
        ch_turns = turns[start_idx:end_idx]
        ch_start = ch_turns[0]["start"]
        ch_end = (
            ch_turns[-1]["end"]
            if idx < len(merged)
            else (end_ts or ch_turns[-1]["end"])
        )
        chapters.append(Chapter(
            index=idx, start=ch_start, end=ch_end,
            title=f"Chapter {idx}", turns=ch_turns,
        ))

    logger.info("Chapters: %d detected (gap >= %.1fs, min_dur >= %.1fs)",
                len(chapters), chapter_gap, chapter_min_dur)
    return chapters






def build_turns(
    segments: Iterable[dict[str, Any]],
    max_merge_gap: float = DEFAULT_MAX_MERGE_GAP,
    normalize_text: bool = True,
) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for segment in segments:
        text = clean_text(segment.get("text", ""), normalize=normalize_text)
        if not text:
            continue
        try:
            start = float(segment.get("start") or 0.0)
        except (TypeError, ValueError):
            start = 0.0
        try:
            end = float(segment.get("end") or start)
        except (TypeError, ValueError):
            end = start

        if turns and start - turns[-1]["end"] <= max_merge_gap:
            turns[-1]["end"] = max(turns[-1]["end"], end)
            turns[-1]["text"] = clean_text(
                f"{turns[-1]['text']} {text}", normalize=normalize_text
            )
        else:
            turns.append({"start": start, "end": end, "text": text})

    return turns







def _fmt_header(
    source_file: Path,
    language: Optional[str],
    duration: Optional[float],
    warnings: list[str],
) -> dict[str, str]:

    date_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    dur_str = ""
    if duration:
        mins, secs = divmod(int(duration), 60)
        hrs, mins = divmod(mins, 60)
        dur_str = f"{hrs:02d}:{mins:02d}:{secs:02d}"
    return {
        "filename": source_file.name,
        "date": date_str,
        "language": language or "",
        "duration": dur_str,
        "warnings": warnings,
    }


def write_markdown(
    path: Path,
    turns: list[dict[str, Any]],
    chapters: list[Chapter],
    source_file: Path,
    language: Optional[str],
    duration: Optional[float],
    warnings: list[str],
) -> None:
    h = _fmt_header(source_file, language, duration, warnings)
    with path.open("w", encoding="utf-8") as f:
        f.write(f"# Transcript: {h['filename']}\n\n")
        f.write(f"**Date:** {h['date']}  \n")
        if h["language"]:
            f.write(f"**Language:** {h['language']}  \n")
        if h["duration"]:
            f.write(f"**Duration:** {h['duration']}  \n")
        f.write("\n")

        if h["warnings"]:
            f.write("## Warnings\n\n")
            for w in h["warnings"]:
                f.write(f"- {w}\n")
            f.write("\n")

        if chapters:
            f.write("## Table of Contents\n\n")
            for ch in chapters:
                f.write(
                    f"- [{ch.title}](#chapter-{ch.index}) — "
                    f"{ch.start_ts} → {ch.end_ts} (~{ch.duration / 60:.1f} min)\n"
                )
            f.write("\n---\n\n")
            for ch in chapters:
                f.write(
                    f"## Chapter {ch.index} — {ch.start_ts} → {ch.end_ts}"
                    f"  *(~{ch.duration / 60:.1f} min)*\n\n"
                )
                for turn in ch.turns:
                    ts = f"`{format_timestamp(turn['start'])} – {format_timestamp(turn['end'])}`"
                    f.write(f"{ts}  \n{turn['text']}\n\n")
        else:
            f.write("## Transcript\n\n")
            for turn in turns:
                ts = f"`{format_timestamp(turn['start'])} – {format_timestamp(turn['end'])}`"
                f.write(f"{ts}  \n{turn['text']}\n\n")


def write_txt(
    path: Path,
    turns: list[dict[str, Any]],
) -> None:
    with path.open("w", encoding="utf-8") as f:
        for turn in turns:
            ts = f"[{format_timestamp(turn['start'])} - {format_timestamp(turn['end'])}]"
            f.write(f"{ts}  {turn['text']}\n")


def write_srt(path: Path, turns: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8") as f:
        for idx, turn in enumerate(turns, start=1):
            start = format_timestamp(turn["start"], fmt="srt")
            end = format_timestamp(turn["end"], fmt="srt")
            f.write(f"{idx}\n{start} --> {end}\n{turn['text']}\n\n")


def write_html(
    path: Path,
    turns: list[dict[str, Any]],
    chapters: list[Chapter],
    source_file: Path,
    language: Optional[str],
    duration: Optional[float],
    warnings: list[str],
) -> None:







    audio_tag = ""
    suffix = source_file.suffix.lower()
    mime_map = {
        ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg",
        ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac",
        ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    }
    mime = mime_map.get(suffix, "audio/mpeg")
    file_size = source_file.stat().st_size
    max_embed = 50 * 1024 * 1024

    if file_size <= max_embed:
        logger.info("Embedding audio in HTML (%.1f MB)...", file_size / 1024 / 1024)
        audio_b64 = base64.b64encode(source_file.read_bytes()).decode("ascii")
        audio_src = f"data:{mime};base64,{audio_b64}"
    else:
        logger.info(
            "Audio file too large to embed (%.1f MB > 50 MB); linking instead.",
            file_size / 1024 / 1024,
        )
        audio_src = source_file.resolve().as_uri()

    is_video = suffix in {".mp4", ".webm", ".mov"}
    media_elem = "video" if is_video else "audio"
    audio_tag = (
        f'<{media_elem} id="player" controls style="width:100%">'
        f'<source src="{html_mod.escape(audio_src, quote=True)}" type="{mime}">'
        f'Your browser does not support the {media_elem} element.'
        f'</{media_elem}>'
    )


    def turn_html(turn: dict[str, Any]) -> str:
        s = format_timestamp(turn["start"], fmt="s")
        ts_display = format_timestamp(turn["start"])
        text = html_mod.escape(turn["text"])
        return (
            f'<div class="turn" data-start="{s}" onclick="seekTo({s})">'
            f'<span class="ts">{ts_display}</span>'
            f'<span class="text">{text}</span>'
            f'</div>'
        )


    sidebar_html = ""
    if chapters:
        items = "".join(
            f'<li><a href="#ch{ch.index}" onclick="seekTo({format_timestamp(ch.start, fmt="s")})">'
            f'{html_mod.escape(ch.title)} <small>{ch.start_ts}</small></a></li>'
            for ch in chapters
        )
        sidebar_html = f'<nav id="sidebar"><h3>Chapters</h3><ul>{items}</ul></nav>'


    if chapters:
        content_parts = []
        for ch in chapters:
            turns_html = "".join(turn_html(t) for t in ch.turns)
            content_parts.append(
                f'<section id="ch{ch.index}">'
                f'<h2>{html_mod.escape(ch.title)} '
                f'<small>({ch.start_ts} → {ch.end_ts})</small></h2>'
                f'{turns_html}</section>'
            )
        content_html = "".join(content_parts)
    else:
        content_html = "".join(turn_html(t) for t in turns)


    dur_str = ""
    if duration:
        mins, secs = divmod(int(duration), 60)
        hrs, mins = divmod(mins, 60)
        dur_str = f"{hrs:02d}:{mins:02d}:{secs:02d}"

    meta_items = [f"<b>Date:</b> {html_mod.escape(datetime.now().strftime('%Y-%m-%d %H:%M'))}"]
    if language:
        meta_items.append(f"<b>Language:</b> {html_mod.escape(language)}")
    if dur_str:
        meta_items.append(f"<b>Duration:</b> {dur_str}")
    meta_html = " &nbsp;·&nbsp; ".join(meta_items)

    warnings_html = ""
    if warnings:
        items = "".join(f"<li>{html_mod.escape(w)}</li>" for w in warnings)
        warnings_html = f'<div class="warnings"><b>⚠ Warnings:</b><ul>{items}</ul></div>'

    page_title = html_mod.escape(source_file.name)

    html_content = f"""<!DOCTYPE html>
<html lang="{language or 'en'}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{page_title}</title>
<style>
  *, *::before, *::after {{ box-sizing: border-box; }}
  body {{
    margin: 0; font-family: system-ui, sans-serif;
    background: #f5f5f7; color: #1d1d1f;
    display: flex; flex-direction: column; min-height: 100vh;
  }}
  header {{
    background: #fff; border-bottom: 1px solid #d2d2d7;
    padding: 12px 24px; position: sticky; top: 0; z-index: 10;
  }}
  header h1 {{ margin: 0 0 4px; font-size: 1.1rem; }}
  .meta {{ font-size: 0.82rem; color: #6e6e73; }}
  .player-wrap {{ background: #fff; padding: 12px 24px; border-bottom: 1px solid #d2d2d7; }}
  .body {{ display: flex; flex: 1; }}
  #sidebar {{
    width: 220px; flex-shrink: 0; background: #fff;
    border-right: 1px solid #d2d2d7;
    padding: 16px 12px; position: sticky; top: 120px;
    height: calc(100vh - 120px); overflow-y: auto;
  }}
  #sidebar h3 {{ margin: 0 0 8px; font-size: 0.9rem; color: #6e6e73; }}
  #sidebar ul {{ list-style: none; margin: 0; padding: 0; }}
  #sidebar li {{ margin: 4px 0; }}
  #sidebar a {{
    display: block; padding: 5px 8px; border-radius: 6px;
    text-decoration: none; color: #1d1d1f; font-size: 0.85rem;
  }}
  #sidebar a:hover {{ background: #f0f0f5; }}
  #sidebar small {{ color: #6e6e73; }}
  main {{ flex: 1; padding: 20px 28px; max-width: 860px; }}
  .warnings {{
    background: #fff7e6; border: 1px solid #ffd591;
    border-radius: 8px; padding: 10px 14px; margin-bottom: 16px;
    font-size: 0.85rem;
  }}
  section h2 {{ font-size: 1rem; color: #6e6e73; margin: 20px 0 8px; }}
  .turn {{
    display: flex; gap: 12px; align-items: flex-start;
    padding: 6px 10px; border-radius: 8px; cursor: pointer;
    transition: background 0.15s;
  }}
  .turn:hover {{ background: #e8e8ed; }}
  .turn.active {{ background: #e3f2fd; }}
  .ts {{
    flex-shrink: 0; font-size: 0.78rem; font-variant-numeric: tabular-nums;
    color: #0071e3; font-family: monospace; padding-top: 2px; min-width: 56px;
  }}
  .text {{ font-size: 0.93rem; line-height: 1.55; }}
</style>
</head>
<body>
<header>
  <h1>📄 {page_title}</h1>
  <div class="meta">{meta_html}</div>
</header>
<div class="player-wrap">{audio_tag}</div>
<div class="body">
  {sidebar_html}
  <main>
    {warnings_html}
    {content_html}
  </main>
</div>
<script>
  const player = document.getElementById('player');
  function seekTo(t) {{
    player.currentTime = t;
    player.play();
  }}
  const turns = Array.from(document.querySelectorAll('.turn'));
  player.addEventListener('timeupdate', () => {{
    const ct = player.currentTime;
    let active = null;
    for (let i = turns.length - 1; i >= 0; i--) {{
      if (parseFloat(turns[i].dataset.start) <= ct) {{
        active = turns[i]; break;
      }}
    }}
    turns.forEach(t => t.classList.toggle('active', t === active));
    if (active) {{
      active.scrollIntoView({{ behavior: 'smooth', block: 'nearest' }});
    }}
  }});
</script>
</body>
</html>"""

    path.write_text(html_content, encoding="utf-8")


def write_all_formats(
    output_dir: Path,
    base_name: str,
    turns: list[dict[str, Any]],
    chapters: list[Chapter],
    source_file: Path,
    language: Optional[str],
    duration: Optional[float],
    warnings: list[str],
    formats: set[str],
) -> list[Path]:
    written: list[Path] = []

    if "md" in formats:
        p = output_dir / f"{base_name}.md"
        write_markdown(p, turns, chapters, source_file, language, duration, warnings)
        written.append(p)
        logger.info("Written: %s", p)

    if "txt" in formats:
        p = output_dir / f"{base_name}.txt"
        write_txt(p, turns)
        written.append(p)
        logger.info("Written: %s", p)

    if "srt" in formats:
        p = output_dir / f"{base_name}.srt"
        write_srt(p, turns)
        written.append(p)
        logger.info("Written: %s", p)

    if "html" in formats:
        p = output_dir / f"{base_name}.html"
        write_html(p, turns, chapters, source_file, language, duration, warnings)
        written.append(p)
        logger.info("Written: %s", p)

    return written






_STAGE_STEPS = {
    "convert":    1,
    "load_audio": 1,
    "vad":        1,
    "asr":        4,
    "align":      2,
    "postprocess":1,
    "write":      1,
}
_TOTAL_STEPS = sum(_STAGE_STEPS.values())


def run_asr_stage(
    audio: Any,
    whisperx: Any,
    cfg: ProcessingConfig,
    progress: Any,
) -> dict[str, Any]:
    logger.info("Loading ASR model: %s ...", cfg.model)
    load_kwargs: dict[str, Any] = {"compute_type": cfg.compute_type,
                                   "vad_method": cfg.vad_method}
    if cfg.language:
        load_kwargs["language"] = cfg.language
    if cfg.initial_prompt:
        load_kwargs["asr_options"] = {"initial_prompt": cfg.initial_prompt}
    model = whisperx.load_model(cfg.model, cfg.device, **load_kwargs)

    try:
        logger.info("Transcribing...")
        progress.set_description("Transcribing")
        transcribe_kwargs: dict[str, Any] = {"batch_size": cfg.batch_size}
        params = inspect.signature(model.transcribe).parameters
        if "task" in params:
            transcribe_kwargs["task"] = cfg.task
        elif cfg.task != "transcribe":
            raise RuntimeError("This WhisperX version does not support --task translate")
        if cfg.language and "language" in params:
            transcribe_kwargs["language"] = cfg.language
        if "print_progress" in params:
            transcribe_kwargs["print_progress"] = False
        result = model.transcribe(audio, **transcribe_kwargs)
        if cfg.language and not result.get("language"):
            result["language"] = cfg.language
    finally:
        del model
        clear_cuda_cache(cfg.device)
    progress.update(_STAGE_STEPS["asr"])
    return result


def run_align_stage(
    result: dict[str, Any],
    audio: Any,
    whisperx: Any,
    cfg: ProcessingConfig,
    warnings: list[str],
    progress: Any,
) -> dict[str, Any]:
    if cfg.no_align or cfg.task == "translate":
        progress.update(_STAGE_STEPS["align"])
        return result

    language_code = result.get("language") or cfg.language
    if not language_code:
        msg = "Language unknown; skipping alignment."
        logger.warning(msg)
        warnings.append(msg)
        progress.update(_STAGE_STEPS["align"])
        return result

    model_a = None
    try:
        logger.info("Aligning word timestamps for language=%s...", language_code)
        progress.set_description("Aligning")
        model_a, metadata = whisperx.load_align_model(
            language_code=language_code, device=cfg.device
        )
        aligned = whisperx.align(
            result["segments"], model_a, metadata, audio, cfg.device,
            return_char_alignments=False,
        )
        aligned["language"] = language_code
        result = aligned
    except Exception as exc:
        msg = f"Alignment failed; using ASR timestamps. {exc}"
        logger.warning(msg)
        warnings.append(msg)
    finally:
        del model_a
        clear_cuda_cache(cfg.device)

    progress.update(_STAGE_STEPS["align"])
    return result






def _primary_output_exists(output_dir: Path, base_name: str, formats: set[str]) -> bool:

    return bool(formats) and all(
        (p := output_dir / f"{base_name}.{fmt}").is_file() and p.stat().st_size > 0
        for fmt in formats
    )


def process_file(
    input_path: Path,
    cfg: ProcessingConfig,
    whisperx: Any,
    output_dir: Path,
) -> None:
    input_path = input_path.expanduser().resolve()
    base_name = safe_name(input_path.stem)

    if cfg.skip_existing and _primary_output_exists(output_dir, base_name, cfg.formats):
        logger.info("Skipping existing output for: %s", input_path.name)
        return

    warnings: list[str] = []
    logger.info("Input: %s", input_path)
    logger.info("Output dir: %s | formats: %s", output_dir, ", ".join(sorted(cfg.formats)))
    logger.info("Device: %s | compute_type: %s | batch_size: %s | model: %s",
                cfg.device, cfg.compute_type, cfg.batch_size, cfg.model)

    duration = media_duration_seconds(input_path)

    with _make_progress(_TOTAL_STEPS, input_path.name, cfg.progress) as pbar:

        pbar.set_description("Converting to WAV")
        with tempfile.TemporaryDirectory(prefix="stt_") as tmp:
            wav_path = Path(tmp) / f"{base_name}.16k.wav"
            logger.info("Converting to 16 kHz mono WAV...")
            convert_to_wav(input_path, wav_path)
            pbar.update(_STAGE_STEPS["convert"])

            pbar.set_description("Loading audio")
            logger.info("Loading audio...")
            audio = load_pcm_audio(wav_path)
            pbar.update(_STAGE_STEPS["load_audio"])


            vad_windows: Optional[list[tuple[float, float]]] = None
            if cfg.vad:
                pbar.set_description("Running VAD")
                vad_windows = apply_vad(audio, cfg.device)
            pbar.update(_STAGE_STEPS["vad"])


            result = run_asr_stage(audio, whisperx, cfg, pbar)


            result = run_align_stage(
                audio=audio, result=result, whisperx=whisperx,
                cfg=cfg, warnings=warnings, progress=pbar,
            )


        pbar.set_description("Post-processing")
        raw_segments = result.get("segments", [])


        if vad_windows is not None:
            raw_segments = filter_segments_by_vad(raw_segments, vad_windows)

        dropped_count = 0
        if cfg.min_confidence > 0:
            kept_segments = []
            for segment in raw_segments:
                scores = [w.get("score", w.get("probability"))
                          for w in (segment.get("words") or [])]
                scores = [v for v in scores if isinstance(v, (int, float)) and math.isfinite(v)]
                if scores and sum(scores) / len(scores) < cfg.min_confidence:
                    dropped_count += 1
                else:
                    kept_segments.append(segment)
            raw_segments = kept_segments
        turns = build_turns(
            raw_segments,
            max_merge_gap=cfg.max_merge_gap,
            normalize_text=cfg.normalize_text,
        )
        if dropped_count:
            warnings.append(
                f"Confidence filter: dropped {dropped_count} segment(s) below {cfg.min_confidence:.2f}"
            )

        chapters: list[Chapter] = []
        if cfg.chapters:
            chapters = detect_chapters(
                turns,
                chapter_gap=cfg.chapter_gap,
                chapter_min_dur=cfg.chapter_min_dur,
                total_duration=duration,
            )
            if not chapters:
                warnings.append(f"Chapter detection found no gaps >= {cfg.chapter_gap}s.")

        pbar.update(_STAGE_STEPS["postprocess"])


        pbar.set_description("Writing outputs")
        output_dir.mkdir(parents=True, exist_ok=True)
        write_all_formats(
            output_dir=output_dir,
            base_name=base_name,
            turns=turns,
            chapters=chapters,
            source_file=input_path,
            language=result.get("language"),
            duration=duration,
            warnings=warnings,
            formats=cfg.formats,
        )
        pbar.update(_STAGE_STEPS["write"])
        pbar.set_description("Done")

    logger.info("Done: %s", input_path.name)






def watch_directory(
    watch_path: Path,
    cfg: ProcessingConfig,
    whisperx: Any,
    output_dir: Path,
    interval: int,
) -> None:
    watch_path = watch_path.expanduser().resolve()
    if not watch_path.is_dir():
        _fail(f"--watch requires a directory, got: {watch_path}")

    logger.info("Watching %s every %ds. Press Ctrl+C to stop.", watch_path, interval)
    seen: set[Path] = set()

    for p in watch_path.iterdir():
        if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS:
            if _primary_output_exists(output_dir, safe_name(p.stem), cfg.formats):
                seen.add(p)

    try:
        while True:
            current = {
                p for p in watch_path.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
            }
            for input_path in sorted(current - seen):
                if _primary_output_exists(output_dir, safe_name(input_path.stem), cfg.formats):
                    seen.add(input_path)
                    continue
                logger.info("New file detected: %s", input_path.name)
                try:
                    process_file(input_path, cfg, whisperx, output_dir)
                except SystemExit:
                    raise
                except Exception as exc:
                    logger.exception("Failed to process %s: %s", input_path, exc)
                else:
                    seen.add(input_path)
            time.sleep(interval)
    except KeyboardInterrupt:
        logger.info("Watch mode stopped.")






def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Transcribe audio/video to text with optional VAD and HTML player.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("input", type=Path, help="Path to media file or directory.")
    parser.add_argument("-o", "--output-dir", type=Path, default=Path("transcripts"),
                        help="Output directory (created if absent).")
    parser.add_argument("--recursive", action="store_true",
                        help="Process files recursively when input is a directory.")


    parser.add_argument("--model", default=DEFAULT_MODEL,
                        help="Whisper model name (e.g. large-v3, medium, small).")
    parser.add_argument("--language", default=None,
                        help="Language code, e.g. uk, en, pl. Auto-detects if omitted.")
    parser.add_argument("--task", choices=["transcribe", "translate"], default="transcribe")
    parser.add_argument("--initial-prompt", default=None,
                        help="Hint with names, terms, or context for the ASR model.")
    parser.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    parser.add_argument("--compute-type", choices=["auto", "float16", "float32", "int8"],
                        default="auto", help="auto → float16 on CUDA, int8 on CPU.")
    parser.add_argument("--batch-size", type=int, default=0,
                        help=f"0 = auto ({DEFAULT_BATCH_SIZE_CUDA} CUDA / {DEFAULT_BATCH_SIZE_CPU} CPU).")


    parser.add_argument(
        "--format", default="md", metavar="FMT[,FMT...]",
        help="Output format(s): md, html, txt, srt. Comma-separated. Example: md,html",
    )


    parser.add_argument("--vad", action="store_true",
                        help="Additional Silero-based post-filter of ASR segments.")
    parser.add_argument("--vad-method", choices=["pyannote", "silero"], default="pyannote",
                        help="WhisperX voice activity detection backend.")


    parser.add_argument("--no-align", action="store_true",
                        help="Skip WhisperX word-alignment step.")
    parser.add_argument("--max-merge-gap", type=float, default=DEFAULT_MAX_MERGE_GAP,
                        help="Merge adjacent turns with gap up to this many seconds.")
    parser.add_argument("--no-normalize-text", action="store_true",
                        help="Disable smart-quote normalization.")


    parser.add_argument("--min-confidence", type=float, default=0.0, metavar="0-1",
                        help="Drop ASR segments whose avg word alignment score is below this (0 = off).")


    parser.add_argument("--chapters", action="store_true",
                        help="Detect chapter boundaries from silence gaps.")
    parser.add_argument("--chapter-gap", type=float, default=DEFAULT_CHAPTER_GAP,
                        help="Min silence gap (seconds) to start a new chapter.")
    parser.add_argument("--chapter-min-dur", type=float, default=DEFAULT_CHAPTER_MIN_DUR,
                        help="Chapters shorter than this are merged into the adjacent one.")


    parser.add_argument("--progress", action="store_true",
                        help="Show tqdm progress bars. Requires: pip install tqdm")
    parser.add_argument("--watch", action="store_true",
                        help="Watch input directory and auto-process new files.")
    parser.add_argument("--watch-interval", type=int, default=DEFAULT_WATCH_INTERVAL,
                        metavar="SEC", help="Polling interval for --watch mode.")


    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help="Number of parallel workers for batch processing. "
                             "Use >1 only on CPU; GPU models should stay at 1.")


    parser.add_argument("--resume", "--skip-existing", dest="skip_existing", action="store_true",
                        help="Skip a file if all requested nonempty outputs already exist.")
    parser.add_argument("--log-level", choices=["debug", "info", "warning", "error"],
                        default=DEFAULT_LOG_LEVEL)
    parser.add_argument("--log-file", type=Path, default=None,
                        help="Explicit log file path (default: <output-dir>/run.log).")
    return parser.parse_args()






def main() -> None:
    args = parse_args()
    args.output_dir = args.output_dir.expanduser().resolve()
    log_path = setup_logging(args.output_dir, args.log_level, args.log_file)
    logger.debug("Log file: %s", log_path)

    configure_ffmpeg()
    require_ffmpeg()

    if args.min_confidence < 0.0 or args.min_confidence > 1.0:
        _fail("--min-confidence must be between 0.0 and 1.0")

    try:
        import torch


        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
        import whisperx
    except Exception as exc:
        _fail(f"Could not import required packages; check the existing environment.\n{exc}")

    cfg = ProcessingConfig.from_args(args, torch)
    logger.info("stt_plus v%s | device=%s | compute_type=%s | model=%s | formats=%s",
                VERSION, cfg.device, cfg.compute_type, cfg.model, ", ".join(sorted(cfg.formats)))

    if cfg.device == "cuda" and cfg.workers > 1:
        logger.warning("CUDA: limiting workers to 1 to avoid competing GPU models.")
        cfg.workers = 1
    if cfg.workers > 1 and cfg.progress:
        logger.info("Parallel workers: disabling shared progress bars; logging remains active.")
        cfg.progress = False

    if args.watch:
        watch_directory(
            watch_path=args.input,
            cfg=cfg,
            whisperx=whisperx,
            output_dir=args.output_dir,
            interval=args.watch_interval,
        )
        return

    inputs = discover_inputs(args.input, args.recursive)
    wall_start = time.monotonic()
    failed = 0

    if cfg.workers > 1 and len(inputs) > 1:
        logger.info("Parallel mode: %d workers for %d file(s).", cfg.workers, len(inputs))
        if cfg.device == "cuda":
            logger.warning(
                "Using --workers > 1 with CUDA may cause OOM errors. "
                "Consider --device cpu for parallel batch jobs."
            )

        def _process(path: Path) -> Optional[str]:
            try:
                process_file(path, cfg, whisperx, args.output_dir)
                return None
            except Exception as exc:
                return str(exc)

        with concurrent.futures.ThreadPoolExecutor(max_workers=cfg.workers) as pool:
            futures = {pool.submit(_process, p): p for p in inputs}
            for fut in concurrent.futures.as_completed(futures):
                path = futures[fut]
                err = fut.result()
                if err:
                    logger.error("Failed: %s — %s", path.name, err)
                    failed += 1
    else:
        for input_path in inputs:
            try:
                process_file(input_path, cfg, whisperx, args.output_dir)
            except SystemExit:
                raise
            except Exception as exc:
                logger.exception("Failed to process %s: %s", input_path, exc)
                failed += 1

    elapsed = time.monotonic() - wall_start
    logger.info("Finished %d file(s) in %.1fs. Failed: %d.", len(inputs), elapsed, failed)

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
