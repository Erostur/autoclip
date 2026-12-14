import json

from backend.services import publish_records, session_report
from backend.services.studio import store


def test_session_report_aggregates_project_evidence_and_publish_results(tmp_path, monkeypatch):
    project_dir = tmp_path / "project-1"
    metadata = project_dir / "metadata"
    metadata.mkdir(parents=True)
    (metadata / "quality_report.json").write_text(json.dumps({
        "selection": {"candidates": 12, "selected": 7, "fallback_selected": 0, "truncated": 0}
    }), encoding="utf-8")
    (metadata / "duration_profile.json").write_text(json.dumps({
        "min_clip_sec": 57.2, "target_clip_sec": [65, 82], "max_clip_sec": 85.3
    }), encoding="utf-8")
    (metadata / "growth_packaging_report.json").write_text(json.dumps({
        "applied": True, "clips_enriched": 7
    }), encoding="utf-8")
    (metadata / "competitor_research.json").write_text(json.dumps({
        "available": True, "videos": [{"video_id": "competitor-1"}]
    }), encoding="utf-8")
    (metadata / "video_audience_context.json").write_text(json.dumps({
        "available": True, "videos": [{"views": 1000}]
    }), encoding="utf-8")
    (metadata / "step4_titles.json").write_text(json.dumps([
        {"generated_title": "Başlık 1"}, {"generated_title": "Başlık 2"}
    ]), encoding="utf-8")
    (metadata / "speaker_timeline_0_78000.json").write_text(json.dumps({
        "available": True, "verified": True, "start_sec": 0.0, "end_sec": 78.0,
        "trusted_coverage": 0.84, "model": "gemini-3-flash",
    }), encoding="utf-8")

    monkeypatch.setattr("backend.core.path_utils.get_project_directory", lambda _pid: project_dir)
    monkeypatch.setattr("backend.core.path_utils.get_data_directory", lambda: tmp_path / "data")
    monkeypatch.setattr(store, "read", lambda _pid: {
        "jobs": [{"job_id": "job-1", "status": "completed", "title": "Render 1",
                  "result": {"duration_sec": 78.0, "speaker_center_verification": {
                      "available": True, "verified": False, "centered_speech_share": 0.52,
                      "fallback_applied": True, "fallback_layout": "blur",
                  }},
                  "qa": {"mode": "shadow", "duration_ms": 800, "checks": [
                      {"checker": "face", "outcome": "pass", "bucket": "centered"}
                  ]}}],
        "output_variants": [{"id": "variant-1", "strategy_id": "youtube_shorts",
                             "status": "completed", "render_job_id": "job-1"}],
    })
    monkeypatch.setattr(publish_records, "list_global_records", lambda **_kwargs: [
        {"record_id": "yd_0123456789abcdef", "status": "completed", "platforms": ["youtube"]}
    ])
    monkeypatch.setattr(
        "backend.services.youtube_direct_publisher.list_jobs",
        lambda **_kwargs: [{"job_id": "yd_0123456789abcdef", "status": "completed"}],
    )

    report = session_report.build_session_report("project-1")
    assert report["summary"]["candidate_count"] == 12
    assert report["summary"]["quality_approved_count"] == 7
    assert report["summary"]["rendered_count"] == 1
    assert report["summary"]["upload_count"] == 1
    assert report["summary"]["upload_success_count"] == 1
    assert report["audience"]["competitor_research"]["available"] is True
    assert report["seo"]["clips_enriched"] == 7
    assert report["rendering"]["jobs"][0]["render_duration_sec"] == 78.0
    assert report["rendering"]["jobs"][0]["qa"]["checks"][0]["checker"] == "face"
    assert report["rendering"]["speaker_timelines"][0]["verified"] is True
    assert report["rendering"]["jobs"][0]["speaker_center_verification"]["fallback_applied"] is True
    assert any("güvenli tam-kare" in warning for warning in report["warnings"])


def test_session_report_tolerates_missing_optional_evidence(tmp_path, monkeypatch):
    project_dir = tmp_path / "project-2"
    project_dir.mkdir()
    monkeypatch.setattr("backend.core.path_utils.get_project_directory", lambda _pid: project_dir)
    monkeypatch.setattr("backend.core.path_utils.get_data_directory", lambda: tmp_path / "data")
    monkeypatch.setattr(studio.store, "read", lambda _pid: {})
    monkeypatch.setattr(publish_records, "list_global_records", lambda **_kwargs: [])
    report = session_report.build_session_report("project-2")
    assert report["summary"]["candidate_count"] == 0
    assert report["summary"]["rendered_count"] == 0
    assert report["warnings"]
