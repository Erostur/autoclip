"""Gemini multimodal speaker-to-visible-face timeline estimation.

The service sends a short, low-resolution preview with synchronized audio/video to the
user-configured Gemini API. It never identifies people or infers names; uncertain intervals
are explicitly marked unknown so the renderer can keep a wide frame.
"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from backend.core.project_cancellation import JobStopped, ProjectDeleted, ServiceRestarted, checkpoint


class SpeakerSegment(BaseModel):
    start_sec: float = Field(ge=0)
    end_sec: float = Field(ge=0)
    position: Literal["left", "center", "right", "unknown"] = "unknown"
    confidence: float = Field(ge=0, le=1)
    evidence: str = ""


class SpeakerTimeline(BaseModel):
    segments: list[SpeakerSegment] = Field(default_factory=list)


def _gemini_binding():
    from backend.services import ai_model_settings
    settings = ai_model_settings.for_editing()
    for assignment in (settings.vision, settings.analysis):
        if not assignment:
            continue
        try:
            connection = ai_model_settings.connection_for(settings, assignment)
        except Exception:
            continue
        model = str(assignment.model or "")
        if connection.provider == "gemini" and connection.api_key and "flash" in model.lower() and "2.5-flash" not in model.lower():
            return connection.api_key, model
    return None


def _preview(video: Path, start: float, end: float, target: Path) -> None:
    from backend.utils.ffmpeg_utils import get_ffmpeg_path
    from backend.core import project_cancellation

    duration = max(1.0, float(end) - float(start))
    command = [
        get_ffmpeg_path(), "-y", "-loglevel", "error", "-ss", f"{start:.3f}",
        "-t", f"{duration:.3f}", "-i", str(video),
        "-vf", "fps=2,scale=512:-2:flags=fast_bilinear",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "32",
        "-c:a", "aac", "-b:a", "40k", "-ac", "1", "-ar", "16000",
        "-movflags", "+faststart", str(target),
    ]
    project_cancellation.run(
        command, check=True, capture_output=True, text=True,
        timeout=max(90, int(duration * 3)),
    )


def analyze(video: Path, start: float, end: float, workdir: Path | None = None) -> dict:
    started = time.perf_counter()
    if os.environ.get("AUTOCLIP_SPEAKER_FACE_GEMINI_ENABLED", "true").strip().lower() in {"0", "false", "off", "no"}:
        return {"available": False, "configured": False, "disabled": True, "segments": [], "reason": "disabled"}
    if float(end) <= float(start):
        return {"available": False, "configured": False, "segments": [], "reason": "invalid_interval"}
    try:
        binding = _gemini_binding()
        if not binding:
            return {"available": False, "configured": False, "segments": [], "reason": "gemini_not_configured"}
        api_key, model = binding
        from google import genai
        from google.genai import types

        with tempfile.TemporaryDirectory(prefix="ac-speaker-") as directory:
            preview = Path(directory) / "speaker-preview.mp4"
            _preview(Path(video), float(start), float(end), preview)
            data = preview.read_bytes()
            if not data or len(data) > 18 * 1024 * 1024:
                return {"available": False, "configured": True, "segments": [], "reason": "preview_size_invalid"}
            checkpoint()
            prompt = (
                "Analyze synchronized video AND audio. Return consecutive intervals relative to the start "
                "of the supplied preview. For each interval, estimate which visible face is speaking by "
                "matching audible speech timing with visible mouth movement. Return only horizontal position: "
                "left, center, right, or unknown. Do not choose the largest face by default. Distinguish the "
                "active speaker from listeners, reaction shots, silent people and off-screen voices. Do not "
                "infer names, identity, age or other personal attributes. Use 1–3 second intervals and cover "
                "the entire clip. If evidence is uncertain, use position unknown and confidence below 0.82."
            )
            part = types.Part.from_bytes(data=data, mime_type="video/mp4")
            client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=90000))
            response = client.models.generate_content(
                model=model,
                contents=[part, prompt],
                config={
                    "temperature": 0.1,
                    "max_output_tokens": 5000,
                    "response_mime_type": "application/json",
                    "response_schema": SpeakerTimeline,
                },
            )
            checkpoint()
            raw = getattr(response, "text", "") or ""
            if not raw.strip():
                raise RuntimeError("gemini_empty_speaker_timeline")
            timeline = SpeakerTimeline.model_validate_json(
                raw.strip().removeprefix("```json").removesuffix("```").strip()
            )

        clip_duration = float(end) - float(start)
        rows = []
        for segment in timeline.segments:
            left = max(0.0, float(segment.start_sec))
            right = min(clip_duration, float(segment.end_sec))
            if right <= left:
                continue
            rows.append({
                "start_sec": round(left, 3),
                "end_sec": round(right, 3),
                "position": segment.position,
                "confidence": round(float(segment.confidence), 3),
                "evidence": str(segment.evidence or "")[:160],
            })
        rows.sort(key=lambda row: (row["start_sec"], row["end_sec"]))
        if not rows:
            raise RuntimeError("gemini_no_usable_speaker_intervals")
        trusted = sorted(
            (row for row in rows if row["confidence"] >= 0.82 and row["position"] != "unknown"),
            key=lambda row: (row["start_sec"], row["end_sec"]),
        )
        covered = 0.0
        union_start = union_end = None
        for row in trusted:
            if union_start is None:
                union_start, union_end = row["start_sec"], row["end_sec"]
            elif row["start_sec"] <= union_end:
                union_end = max(union_end, row["end_sec"])
            else:
                covered += union_end - union_start
                union_start, union_end = row["start_sec"], row["end_sec"]
        if union_start is not None:
            covered += union_end - union_start
        coverage = min(1.0, covered / max(1.0, clip_duration))
        return {
            "available": True,
            "model": model,
            "start_sec": round(float(start), 3),
            "end_sec": round(float(end), 3),
            "segments": rows,
            "trusted_coverage": round(coverage, 3),
            "verified": coverage >= 0.82,
            "confidence_threshold": 0.82,
            "analysis_seconds": round(time.perf_counter() - started, 3),
        }
    except (JobStopped, ProjectDeleted, ServiceRestarted):
        raise
    except Exception as error:
        return {
            "available": False,
            "configured": True,
            "segments": [],
            "reason": f"{type(error).__name__}: {str(error)[:240]}",
            "analysis_seconds": round(time.perf_counter() - started, 3),
        }



def verify_rendered_center(video: Path, duration: float) -> dict:
    """Re-analyze the rendered clip and verify the audible speaker remains centered."""
    if float(duration) <= 0:
        return {"available": False, "verified": False, "reason": "invalid_duration"}
    result = analyze(Path(video), 0.0, float(duration))
    if not result.get("available"):
        return {
            "available": False,
            "verified": False,
            "reason": result.get("reason", "post_render_analysis_unavailable"),
            "analysis_seconds": result.get("analysis_seconds"),
        }

    segments = result.get("segments") or []

    def union_seconds(rows: list[dict]) -> float:
        intervals = sorted(
            (
                (max(0.0, float(row.get("start_sec") or 0)), min(float(duration), float(row.get("end_sec") or 0)))
                for row in rows
            ),
            key=lambda item: (item[0], item[1]),
        )
        total = 0.0
        left = right = None
        for start, end in intervals:
            if end <= start:
                continue
            if left is None:
                left, right = start, end
            elif start <= right:
                right = max(right, end)
            else:
                total += right - left
                left, right = start, end
        if left is not None:
            total += right - left
        return total

    trusted = [
        row for row in segments
        if float(row.get("confidence") or 0) >= 0.82 and row.get("position") != "unknown"
    ]
    centered = [row for row in trusted if row.get("position") == "center"]
    trusted_seconds = union_seconds(trusted)
    centered_seconds = union_seconds(centered)
    center_share = centered_seconds / trusted_seconds if trusted_seconds > 0 else 0.0
    trusted_coverage = float(result.get("trusted_coverage") or 0)
    verified = trusted_coverage >= 0.82 and center_share >= 0.82
    return {
        "available": True,
        "verified": verified,
        "trusted_coverage": round(trusted_coverage, 3),
        "centered_speech_share": round(center_share, 3),
        "trusted_speech_seconds": round(trusted_seconds, 3),
        "centered_speech_seconds": round(centered_seconds, 3),
        "analysis_seconds": result.get("analysis_seconds"),
        "model": result.get("model"),
    }
