from pathlib import Path

from backend.services.studio.jobs_parts import framing_packaging


def test_gemini_speaker_timeline_drives_crop_and_uncertain_intervals_fit(monkeypatch):
    timeline = {
        "available": True,
        "verified": True,
        "model": "gemini-3.0-flash",
        "trusted_coverage": 0.90,
        "segments": [
            {"start_sec": 0, "end_sec": 2, "position": "left", "confidence": 0.93},
            {"start_sec": 2, "end_sec": 3, "position": "unknown", "confidence": 0.41},
            {"start_sec": 3, "end_sec": 4, "position": "right", "confidence": 0.90},
        ],
    }
    calls = []
    monkeypatch.setattr(
        "backend.services.clipsmith_speaker.analyze",
        lambda *args: calls.append(args) or timeline,
    )
    value = {"scenes": [{"id": "scene-1", "start": 10.0, "end": 14.0}]}
    scans = {}
    scenes, state = framing_packaging._gemini_speaker_scenes(
        value, Path("input.mp4"), window=(1080, 1920),
        info={"width": 1920, "height": 1080}, scans=scans,
    )
    assert state == "speaker"
    assert len(calls) == 1
    track = scenes[0]["crop_track"]
    assert [point["mode"] for point in track] == ["crop", "fit", "crop"]
    assert track[0]["crop_x"] < 0.5
    assert track[2]["crop_x"] > 0.5


def test_gemini_speaker_low_confidence_uses_full_frame_fallback(monkeypatch):
    monkeypatch.setattr(
        "backend.services.clipsmith_speaker.analyze",
        lambda *_args: {
            "available": True, "verified": False, "trusted_coverage": 0.22,
            "segments": [{"start_sec": 0, "end_sec": 4, "position": "left", "confidence": 0.5}],
        },
    )
    scenes, state = framing_packaging._gemini_speaker_scenes(
        {"scenes": [{"id": "scene-1", "start": 0.0, "end": 4.0}]},
        Path("input.mp4"), window=None, info={"width": 1920, "height": 1080}, scans={},
    )
    assert scenes is None
    assert state == "uncertain"


def test_gemini_speaker_timeline_is_cached_across_output_windows(monkeypatch):
    calls = []
    timeline = {
        "available": True, "verified": True, "trusted_coverage": 0.90,
        "segments": [{"start_sec": 0, "end_sec": 4, "position": "center", "confidence": 0.9}],
    }
    monkeypatch.setattr(
        "backend.services.clipsmith_speaker.analyze",
        lambda *args: calls.append(args) or timeline,
    )
    value = {"scenes": [{"id": "scene-1", "start": 5.0, "end": 9.0}]}
    scans = {}
    first = framing_packaging._gemini_speaker_scenes(
        value, Path("input.mp4"), window=None, info={"width": 1920, "height": 1080}, scans=scans,
    )
    second = framing_packaging._gemini_speaker_scenes(
        value, Path("input.mp4"), window=(1080, 810), info={"width": 1920, "height": 1080}, scans=scans,
    )
    assert first[1] == second[1] == "speaker"
    assert len(calls) == 1


def test_gemini_speaker_preview_preserves_job_cancellation(monkeypatch):
    import pytest
    from backend.core.project_cancellation import JobStopped

    monkeypatch.setattr("backend.services.clipsmith_speaker._gemini_binding", lambda: ("api-key", "gemini-3-flash"))
    monkeypatch.setattr("backend.services.clipsmith_speaker._preview", lambda *_args: (_ for _ in ()).throw(JobStopped()))
    with pytest.raises(JobStopped):
        __import__("backend.services.clipsmith_speaker", fromlist=["analyze"]).analyze(
            Path("input.mp4"), 0.0, 5.0,
        )



def test_post_render_speaker_center_verification_requires_centered_trusted_speech(monkeypatch):
    from backend.services import clipsmith_speaker

    monkeypatch.setattr(
        clipsmith_speaker,
        "analyze",
        lambda *_args: {
            "available": True,
            "verified": True,
            "trusted_coverage": 0.91,
            "model": "gemini-3-flash",
            "segments": [
                {"start_sec": 0.0, "end_sec": 4.5, "position": "center", "confidence": 0.95},
                {"start_sec": 4.5, "end_sec": 5.0, "position": "left", "confidence": 0.91},
            ],
        },
    )
    report = clipsmith_speaker.verify_rendered_center(Path("rendered.mp4"), 5.0)
    assert report["available"] is True
    assert report["verified"] is True
    assert report["centered_speech_share"] >= 0.82


def test_post_render_speaker_center_verification_rejects_off_center_speech(monkeypatch):
    from backend.services import clipsmith_speaker

    monkeypatch.setattr(
        clipsmith_speaker,
        "analyze",
        lambda *_args: {
            "available": True,
            "verified": True,
            "trusted_coverage": 0.91,
            "segments": [
                {"start_sec": 0.0, "end_sec": 1.0, "position": "center", "confidence": 0.95},
                {"start_sec": 1.0, "end_sec": 5.0, "position": "right", "confidence": 0.91},
            ],
        },
    )
    report = clipsmith_speaker.verify_rendered_center(Path("rendered.mp4"), 5.0)
    assert report["available"] is True
    assert report["verified"] is False
    assert report["centered_speech_share"] < 0.82
