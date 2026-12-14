"""Project-scoped, unified AutoClip session report.

Aggregates existing evidence files and durable render/publish records. It is read-only:
missing optional evidence is reported as unavailable, never fabricated.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _safe_job(row: dict[str, Any]) -> dict[str, Any]:
    result = row.get("result") if isinstance(row.get("result"), dict) else {}
    return {
        "job_id": str(row.get("job_id") or ""),
        "status": str(row.get("status") or "unknown"),
        "stage": str(row.get("stage") or ""),
        "progress": max(0, min(100, int(row.get("progress") or 0))),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "title": str(row.get("title") or "")[:160],
        "error": str(row.get("error") or "")[:500] or None,
        "result": {
            key: result.get(key)
            for key in ("video_id", "url", "category_id", "privacy")
            if result.get(key) is not None
        },
    }


def build_session_report(project_id: str) -> dict[str, Any]:
    from backend.core.path_utils import get_data_directory, get_project_directory
    from backend.services import publish_records
    from backend.services.studio import store

    project_dir = get_project_directory(project_id)
    metadata = project_dir / "metadata"
    quality = _read_json(metadata / "quality_report.json")
    duration = _read_json(metadata / "duration_profile.json")
    growth = _read_json(metadata / "growth_packaging_report.json")
    competitors = _read_json(metadata / "competitor_research.json")
    audience = _read_json(metadata / "video_audience_context.json")
    titles_path = metadata / "step4_titles.json"
    try:
        titles = json.loads(titles_path.read_text(encoding="utf-8"))
        if not isinstance(titles, list):
            titles = []
    except (OSError, ValueError, TypeError):
        titles = []

    reporting_manifest = _read_json(metadata / "youtube-reporting" / "manifest.json")
    speaker_timelines = [
        _read_json(path) for path in metadata.glob("speaker_timeline*.json")
        if path.is_file()
    ]
    speaker_timelines = sorted(
        (row for row in speaker_timelines if row),
        key=lambda row: float(row.get("start_sec") or 0),
    )
    speaker_timeline = speaker_timelines[-1] if speaker_timelines else {}
    try:
        workspace = store.read(project_id)
    except Exception:
        workspace = {}
    jobs = workspace.get("jobs", []) if isinstance(workspace, dict) else []
    variants = workspace.get("output_variants", []) if isinstance(workspace, dict) else []
    safe_jobs = []
    for row in jobs:
        if not isinstance(row, dict):
            continue
        result = row.get("result") if isinstance(row.get("result"), dict) else {}
        qa = row.get("qa") if isinstance(row.get("qa"), dict) else {}
        safe_jobs.append({
            "job_id": str(row.get("job_id") or ""),
            "status": str(row.get("status") or "unknown"),
            "title": str(row.get("title") or "")[:160],
            "created_at": row.get("created_at"),
            "completed_at": row.get("completed_at"),
            "error": str(row.get("error") or "")[:500] or None,
            "render_duration_sec": row.get("render_duration_sec") or result.get("duration_sec"),
            "degraded_plain_render": bool(result.get("degraded_plain_render")),
            "speaker_center_verification": result.get("speaker_center_verification")
            if isinstance(result.get("speaker_center_verification"), dict) else None,
            "qa": {
                "mode": qa.get("mode"),
                "duration_ms": qa.get("duration_ms"),
                "checks": qa.get("checks") if isinstance(qa.get("checks"), list) else [],
            } if qa else None,
        })
    safe_variants = [
        {
            "id": str(row.get("id") or ""),
            "strategy_id": str(row.get("strategy_id") or ""),
            "status": str(row.get("status") or "unknown"),
            "render_job_id": str(row.get("render_job_id") or ""),
            "language": str(row.get("language") or ""),
        }
        for row in variants if isinstance(row, dict)
    ]

    records = publish_records.list_global_records(project_id=project_id)
    publish_dir = get_data_directory() / "publish_jobs"
    direct_jobs = []
    if publish_dir.is_dir():
        for path in sorted(publish_dir.glob("yd_*.json")):
            row = _read_json(path)
            if str(row.get("project_id") or "") == str(project_id):
                direct_jobs.append(_safe_job(row))

    selected = quality.get("selection") if isinstance(quality.get("selection"), dict) else {}
    candidate_count = int(selected.get("candidates") or len(titles))
    selected_count = int(selected.get("selected") or 0)
    rendered_count = sum(1 for row in safe_variants if row["status"] == "completed")
    if not safe_variants:
        rendered_count = sum(1 for row in safe_jobs if row["status"] == "completed")
    upload_statuses = [str(row.get("status") or "").lower() for row in records]
    recorded_ids = {str(row.get("record_id") or "") for row in records}
    upload_statuses.extend(
        str(row.get("status") or "").lower()
        for row in direct_jobs if str(row.get("job_id") or "") not in recorded_ids
    )
    upload_success = sum(1 for status in upload_statuses if status in {"completed", "published"})
    upload_failed = sum(1 for status in upload_statuses if status in {"failed", "partial", "interrupted"})

    warnings: list[str] = []
    if not audience.get("available"):
        warnings.append("YouTube kanal Analytics verisi bu oturumda alınamadı veya bağlı kanal yok.")
    if safe_variants and not speaker_timelines:
        warnings.append("Gemini konuşmacı zaman çizelgesi kaydı yok; birden fazla yüz görülen sahnelerde sistem geniş kadrajı tercih eder.")
    if not reporting_manifest.get("reports"):
        warnings.append("YouTube Reporting API arşivinde henüz indirilen günlük rapor yok.")
    if not competitors.get("available"):
        warnings.append("Rakip araştırması verisi bulunmuyor; bu durum üretimi engellemez.")
    if any(row.get("status") == "failed" for row in safe_jobs):
        warnings.append("En az bir render işi başarısız.")
    if any(row.get("degraded_plain_render") for row in safe_jobs):
        warnings.append("Bir render işi sade yedek çıktıya düştü; kanal Outrosu ve görsel paketleme ayrıca doğrulanmalı.")
    if any(not row.get("verified") for row in speaker_timelines):
        warnings.append("Bazı kliplerde konuşmacı eşleşme güveni düşük; bu aralıklar geniş kadrajla bırakıldı.")
    if any(
        row.get("speaker_center_verification")
        and not row["speaker_center_verification"].get("verified")
        and not row["speaker_center_verification"].get("fallback_applied")
        for row in safe_jobs
    ):
        warnings.append("Render sonrası konuşmacı merkez doğrulaması tamamlanamadı; klip elle kontrol edilmeli.")
    if any(
        (row.get("speaker_center_verification") or {}).get("fallback_applied")
        for row in safe_jobs
    ):
        warnings.append("Konuşmacı merkez doğrulaması başarısız olan kliplerde güvenli tam-kare kadraj kullanıldı.")
    if any(
        check.get("checker") == "face" and check.get("outcome") == "fail"
        for row in safe_jobs for check in ((row.get("qa") or {}).get("checks") or [])
    ):
        warnings.append("Render sonrası yüz/kadraj kalite kontrolü en az bir klipte başarısız oldu.")
    if upload_failed:
        warnings.append("En az bir yayın/yükleme işi başarısız veya kesintiye uğramış.")

    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "project_id": str(project_id),
        "summary": {
            "candidate_count": candidate_count,
            "quality_approved_count": selected_count,
            "rendered_count": rendered_count,
            "upload_count": len(upload_statuses),
            "upload_success_count": upload_success,
            "upload_failed_count": upload_failed,
        },
        "selection": {
            "duration_profile": duration,
            "quality_report": quality,
            "titles": titles[:100],
        },
        "audience": {
            "analytics": audience,
            "reporting_archive": reporting_manifest,
            "competitor_research": competitors,
        },
        "seo": growth,
        "rendering": {
            "jobs": safe_jobs,
            "output_variants": safe_variants,
            "speaker_timeline": speaker_timeline,
            "speaker_timelines": speaker_timelines,
        },
        "publishing": {
            "records": records,
            "direct_youtube_jobs": direct_jobs,
        },
        "warnings": warnings,
    }
