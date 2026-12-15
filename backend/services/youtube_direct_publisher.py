"""Native YouTube Data API publisher for completed AutoClip outputs.

Uses the channel OAuth token already stored by replay_channels. Uploads are resumable,
progress is persisted for the UI, and secrets are never written to job records.
"""
from __future__ import annotations

import json
import mimetypes
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests

from backend.services import replay_channels

YT = "https://www.googleapis.com/youtube/v3/"
UPLOAD = "https://www.googleapis.com/upload/youtube/v3/videos"
UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024
_CHUNK_BYTES = 8 * 1024 * 1024
_job_lock = threading.RLock()


def _job_path(job_id: str) -> Path:
    if not re.fullmatch(r"yd_[a-f0-9]{16}", str(job_id or "")):
        raise ValueError("youtube_upload_job_invalid")
    from backend.core.path_utils import get_data_directory
    root = get_data_directory() / "publish_jobs"
    root.mkdir(parents=True, exist_ok=True)
    return root / f"{job_id}.json"


def _write_job(state: dict[str, Any]) -> None:
    path = _job_path(str(state["job_id"]))
    temporary = path.with_suffix(".json.part")
    payload = json.dumps(state, ensure_ascii=False, indent=2)
    with _job_lock:
        temporary.write_text(payload, encoding="utf-8")
        temporary.replace(path)


def get_job(job_id: str) -> dict[str, Any] | None:
    try:
        path = _job_path(job_id)
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _account(*, require_upload: bool = False) -> dict[str, Any]:
    account = replay_channels.credentials("youtube")
    if not account:
        raise RuntimeError("youtube_channel_not_connected")
    if float(account.get("expires") or 0) <= time.time() + 60:
        replay_channels.refresh("youtube", account)
    scopes = set(str(account.get("scopes") or "").split())
    if require_upload and UPLOAD_SCOPE not in scopes:
        raise RuntimeError("youtube_upload_scope_missing_reconnect_required")
    return account


def status() -> dict[str, Any]:
    try:
        account = _account()
    except Exception:
        return {"connected": False, "upload_scope": False, "needs_reconnect_for_upload": False}
    scopes = set(str(account.get("scopes") or "").split())
    has_upload = UPLOAD_SCOPE in scopes
    return {
        "connected": True,
        "upload_scope": has_upload,
        "needs_reconnect_for_upload": not has_upload,
        "channel_id": str(account.get("channel") or ""),
    }


def _request(method: str, url: str, *, params=None, headers=None, data=None, timeout=30,
             require_upload: bool = False):
    account = _account(require_upload=require_upload)
    request_headers = {"Authorization": "Bearer " + str(account["access"])}
    request_headers.update(headers or {})
    response = requests.request(method, url, params=params, headers=request_headers, data=data, timeout=timeout)
    if response.status_code == 401:
        replay_channels.refresh("youtube", account)
        request_headers["Authorization"] = "Bearer " + str(account["access"])
        response = requests.request(method, url, params=params, headers=request_headers, data=data, timeout=timeout)
    if response.status_code >= 400:
        try:
            message = (response.json().get("error") or {}).get("message") or response.text[:300]
        except Exception:
            message = response.text[:300]
        raise RuntimeError(f"youtube_api_{response.status_code}: {message}")
    return response


def list_categories(region_code: str = "TR") -> list[dict[str, str]]:
    region = re.sub(r"[^A-Za-z]", "", str(region_code or "TR")).upper()[:2] or "TR"
    payload = _request("GET", YT + "videoCategories", params={"part": "snippet", "regionCode": region}).json()
    return [
        {"id": str(item["id"]), "title": str((item.get("snippet") or {}).get("title") or "")}
        for item in payload.get("items", [])
        if item.get("id") and (item.get("snippet") or {}).get("assignable") is True
    ]


def _upload_video(path: Path, *, title: str, description: str, tags: list[str],
                  category_id: str, privacy: str, progress: Callable[[int], None]) -> dict[str, Any]:
    if not path.is_file() or path.stat().st_size <= 0:
        raise RuntimeError("upload_file_missing")
    if privacy not in {"public", "unlisted", "private"}:
        raise ValueError("upload_privacy_invalid")
    if not str(category_id).isdigit():
        raise ValueError("upload_category_invalid")
    allowed = {item["id"] for item in list_categories("TR")}
    if str(category_id) not in allowed:
        raise ValueError("upload_category_not_assignable")
    clean_title = re.sub(r"[<>]", "", str(title or "")).strip()[:100]
    if not clean_title:
        raise ValueError("upload_title_required")
    clean_description = re.sub(r"[<>]", "", str(description or ""))[:4900]
    clean_tags: list[str] = []
    used = 0
    for value in tags or []:
        tag = str(value or "").strip().lstrip("#")
        if not tag or tag in clean_tags:
            continue
        cost = len(tag.encode("utf-8")) + (1 if clean_tags else 0)
        if used + cost > 480:
            continue
        clean_tags.append(tag)
        used += cost

    size = path.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        raise ValueError("upload_file_size_invalid")
    mime = mimetypes.guess_type(path.name)[0] or "video/mp4"
    metadata = {
        "snippet": {
            "title": clean_title,
            "description": clean_description,
            "categoryId": str(category_id),
            "tags": clean_tags,
        },
        "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False},
    }
    init = _request(
        "POST", UPLOAD,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(size),
            "X-Upload-Content-Type": mime,
        },
        data=json.dumps(metadata, ensure_ascii=False),
        timeout=30,
        require_upload=True,
    )
    location = init.headers.get("Location")
    if not location or not location.startswith("https://"):
        raise RuntimeError("youtube_upload_session_missing")

    offset = 0
    result = None
    with path.open("rb") as handle:
        while offset < size:
            handle.seek(offset)
            block = handle.read(min(_CHUNK_BYTES, size - offset))
            if not block:
                raise RuntimeError("youtube_upload_stream_empty")
            end = offset + len(block) - 1
            attempts = 0
            while True:
                attempts += 1
                account = _account(require_upload=True)
                try:
                    response = requests.put(
                        location,
                        headers={
                            "Authorization": "Bearer " + str(account["access"]),
                            "Content-Length": str(len(block)),
                            "Content-Type": mime,
                            "Content-Range": f"bytes {offset}-{end}/{size}",
                        },
                        data=block,
                        timeout=180,
                    )
                except requests.RequestException as error:
                    if attempts < 4:
                        time.sleep(min(8, 2 ** (attempts - 1)))
                        continue
                    raise RuntimeError(f"youtube_upload_network: {type(error).__name__}") from error

                if response.status_code == 401:
                    replay_channels.refresh("youtube", account)
                    if attempts < 4:
                        continue
                if response.status_code in (200, 201):
                    result = response.json()
                    offset = size
                    break
                if response.status_code == 308:
                    accepted = response.headers.get("Range", "")
                    match = re.search(r"bytes=0-(\d+)", accepted)
                    next_offset = int(match.group(1)) + 1 if match else end + 1
                    if next_offset <= offset:
                        if attempts < 4:
                            time.sleep(min(8, 2 ** (attempts - 1)))
                            continue
                        raise RuntimeError("youtube_upload_no_progress")
                    offset = min(size, next_offset)
                    break
                if response.status_code in (500, 502, 503, 504) and attempts < 4:
                    time.sleep(min(8, 2 ** (attempts - 1)))
                    continue
                try:
                    message = (response.json().get("error") or {}).get("message") or response.text[:300]
                except Exception:
                    message = response.text[:300]
                raise RuntimeError(f"youtube_upload_failed_{response.status_code}: {message}")
            progress(round(offset * 100 / max(1, size)))

    if not result or not result.get("id"):
        raise RuntimeError("youtube_upload_incomplete")
    video_id = str(result["id"])
    return {
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "category_id": str(category_id),
        "privacy": privacy,
    }



def _persist_publish_record(state: dict[str, Any], status_value: str, *, result=None, error: str = "") -> None:
    from backend.core.path_utils import get_project_directory

    project_id = str(state.get("project_id") or "")
    record_id = str(state.get("record_id") or state.get("job_id") or "")
    if not project_id or not re.fullmatch(r"yd_[a-f0-9]{16}", record_id):
        return
    directory = get_project_directory(project_id) / "output" / "publish"
    directory.mkdir(parents=True, exist_ok=True)
    now = datetime.now(timezone.utc).isoformat()
    payload = {
        "record_id": record_id,
        "request_id": record_id,
        "project_id": project_id,
        "clip_id": str(state.get("clip_id") or ""),
        "channel": "youtube_direct",
        "provider": "youtube_direct",
        "platforms": ["youtube"],
        "title": str(state.get("title") or "")[:100],
        "description": str(state.get("description") or "")[:4900],
        "tags": list(state.get("tags") or []),
        "category_id": str(state.get("category_id") or ""),
        "category_approved": bool(state.get("category_approved")),
        "content_type": "shorts",
        "aspect": "9:16",
        "duration_sec": state.get("duration_sec"),
        "visibility": str(state.get("privacy") or "private"),
        "mode": "instant",
        "status": status_value,
        "created_at": datetime.fromtimestamp(float(state.get("created_at") or time.time()), timezone.utc).isoformat(),
        "submitted_at": now,
        "results": [{
            "platform": "youtube",
            "status": status_value,
            "url": (result or {}).get("url") if isinstance(result, dict) else None,
            "video_id": (result or {}).get("video_id") if isinstance(result, dict) else None,
            "error": str(error or "")[:500] or None,
        }],
    }
    path = directory / f"{record_id}.json"
    temporary = path.with_suffix(".json.part")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)

def start_publish(project_id: str, clip_id: str, *, title: str, description: str = "",
                  tags: list[str] | None = None, category_id: str, category_approved: bool = False,
                  privacy: str = "private",
                  subtitles: bool = True, title_card: bool = True) -> dict[str, Any]:
    current = status()
    if not current.get("connected"):
        raise RuntimeError("youtube_channel_not_connected")
    if current.get("needs_reconnect_for_upload"):
        raise RuntimeError("youtube_upload_scope_missing_reconnect_required")
    if privacy not in {"public", "unlisted", "private"}:
        raise ValueError("upload_privacy_invalid")
    if not str(category_id).isdigit():
        raise ValueError("upload_category_invalid")
    if category_approved is not True:
        raise ValueError("youtube_category_not_approved")
    job_id = "yd_" + uuid.uuid4().hex[:16]
    state: dict[str, Any] = {
        "job_id": job_id, "record_id": job_id, "project_id": project_id, "clip_id": clip_id,
        "status": "queued", "stage": "queued", "progress": 0,
        "title": str(title or "")[:100], "description": str(description or "")[:4900],
        "tags": list(tags or []), "category_id": str(category_id),
        "category_approved": True,
        "privacy": privacy, "created_at": time.time(), "updated_at": time.time(),
    }
    _write_job(state)
    _persist_publish_record(state, "submitted")

    def update(**changes):
        state.update(changes)
        state["updated_at"] = time.time()
        _write_job(state)

    def run():
        try:
            update(status="running", stage="rendering", progress=0)
            from backend.services.publish_export import ExportRequest, export_clip
            exported = export_clip(ExportRequest(
                project_id=project_id, clip_id=clip_id, preset="shorts",
                subtitles=bool(subtitles), title_card=bool(title_card), brand_outro=True,
            ))
            video_path = Path(str(exported.get("path") or ""))
            if not video_path.is_file() or video_path.stat().st_size <= 0:
                raise RuntimeError("youtube_upload_render_missing")
            update(
                status="running", stage="uploading", progress=0,
                duration_sec=float(exported.get("duration_sec") or 0), aspect="9:16",
            )
            _persist_publish_record(state, "submitted")
            result = _upload_video(
                video_path,
                title=title,
                description=description,
                tags=list(tags or []),
                category_id=str(category_id),
                privacy=privacy,
                progress=lambda value: update(progress=value),
            )
            update(status="completed", stage="completed", progress=100, result=result)
            _persist_publish_record(state, "completed", result=result)
        except Exception as error:  # noqa: BLE001 - persisted job exposes safe error, not credentials
            message = str(getattr(error, "detail", None) or error)
            update(status="failed", stage="failed", error=message[:500])
            _persist_publish_record(state, "failed", error=message)

    from backend.services.publish_runner import get_publish_runner
    try:
        get_publish_runner().submit(job_id, run)
    except Exception as error:
        message = str(error)[:500]
        update(status="failed", stage="failed", error=message)
        _persist_publish_record(state, "failed", error=message)
        raise
    return {"job_id": job_id, "status": "queued", "progress": 0}


def list_jobs(*, project_id: str | None = None) -> list[dict[str, Any]]:
    """Return persisted direct-upload jobs, optionally scoped to one project."""
    from backend.core.path_utils import get_data_directory

    root = get_data_directory() / "publish_jobs"
    if not root.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(root.glob("yd_*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(row, dict):
            continue
        if project_id is not None and str(row.get("project_id") or "") != str(project_id):
            continue
        rows.append(row)
    return rows



def _clip_transcript(project_id: str, clip_id: str, clip: dict[str, Any]) -> str:
    from backend.services.publish_export import _load_srt_entries
    entries = _load_srt_entries(project_id)
    if clip_id.startswith("studio-"):
        try:
            from backend.services.studio import store, packaging
            from backend.services.studio.publishing import completed_job
            job_id = clip_id[len("studio-"):]
            job = completed_job(store.read(project_id), job_id)
            scenes = (job.get("snapshot") or {}).get("scenes") or []
            lines = packaging.draft_lines(entries, scenes)
            transcript = " ".join(str(row.get("text") or "") for row in lines if row.get("text"))
            if transcript.strip():
                return transcript[:14000]
        except Exception:
            pass
    try:
        from backend.pipeline.quality import to_seconds
        start = to_seconds(clip.get("start_time")) if clip.get("start_time") else None
        end = to_seconds(clip.get("end_time")) if clip.get("end_time") else None
        if start is not None and end is not None and end > start:
            selected = []
            for row in entries:
                row_start = to_seconds(row.get("start_time"))
                row_end = to_seconds(row.get("end_time"))
                if row_end > start and row_start < end:
                    selected.append(str(row.get("text") or ""))
            if selected:
                return " ".join(selected)[:14000]
    except Exception:
        pass
    return " ".join(str(row.get("text") or "") for row in entries[:400])[:14000]


def suggest_category(project_id: str, clip_id: str) -> dict[str, Any]:
    """Ask the configured Gemini API for a category; never silently assign its suggestion."""
    from pydantic import BaseModel, Field

    class CategoryRecommendation(BaseModel):
        category_id: str
        reason: str = Field(max_length=320)
        confidence: float = Field(ge=0, le=1)

    try:
        from backend.core.path_utils import get_project_directory
        from backend.services.publish_export import load_clip_meta
        clip = load_clip_meta(project_id, clip_id)
        categories = list_categories("TR")
        if not categories:
            return {"available": False, "reason": "youtube_categories_unavailable"}
        category_ids = {item["id"] for item in categories}
        metadata = get_project_directory(project_id) / "metadata"
        cache_path = metadata / "youtube_category_suggestions.json"
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            cache = {}
        cached = cache.get(clip_id) if isinstance(cache, dict) else None
        if (
            isinstance(cached, dict)
            and cached.get("category_id") in category_ids
            and time.time() - float(cached.get("cached_at") or 0) < 30 * 24 * 60 * 60
        ):
            return {
                "available": True, "provider": "Gemini API",
                "category_id": cached["category_id"],
                "category_name": next(item["title"] for item in categories if item["id"] == cached["category_id"]),
                "reason": cached.get("reason") or "",
                "confidence": cached.get("confidence", 0.0),
                "requires_user_approval": True, "cached": True,
            }
        from backend.services import ai_model_settings
        settings = ai_model_settings.for_editing()
        binding = None
        for assignment in (settings.analysis, settings.vision):
            if not assignment:
                continue
            try:
                connection = ai_model_settings.connection_for(settings, assignment)
            except Exception:
                continue
            if connection.provider == "gemini" and connection.api_key and "flash" in str(assignment.model).lower() and "2.5-flash" not in str(assignment.model).lower():
                binding = (connection.api_key, assignment.model)
                break
        if not binding:
            return {"available": False, "reason": "gemini_api_model_not_configured"}
        from google import genai
        from google.genai import types
        transcript = _clip_transcript(project_id, clip_id, clip)
        title = str(clip.get("title") or clip.get("generated_title") or "")[:300]
        category_rows = [{"id": item["id"], "title": item["title"]} for item in categories]
        prompt = (
            "You are selecting the single most accurate official YouTube video category for a Turkish video. "
            "Choose ONLY one category ID from the supplied assignable categories. Do not choose by channel niche; "
            "classify the actual clip content. If a reality-show interview or general entertainment segment fits, "
            "Entertainment is appropriate; choose News & Politics only for actual news/political reporting, and Sports "
            "only for actual sports content. Never invent category IDs. Return a concise factual reason in Turkish.\n"
            + "TITLE:\n" + title + "\nCATEGORIES:\n" + json.dumps(category_rows, ensure_ascii=False)
            + "\nTRANSCRIPT:\n" + transcript[:14000]
        )
        client = genai.Client(api_key=binding[0], http_options=types.HttpOptions(timeout=90000))
        response = client.models.generate_content(
            model=binding[1], contents=[prompt],
            config={
                "temperature": 0.1,
                "max_output_tokens": 512,
                "response_mime_type": "application/json",
                "response_schema": CategoryRecommendation,
            },
        )
        raw = getattr(response, "text", "") or ""
        if not raw.strip():
            return {"available": False, "reason": "gemini_empty_category_response"}
        result = CategoryRecommendation.model_validate_json(raw.strip().removeprefix("```json").removesuffix("```").strip())
        matched = next((item for item in categories if item["id"] == result.category_id), None)
        if not matched:
            return {"available": False, "reason": "gemini_returned_non_assignable_category"}
        cache = cache if isinstance(cache, dict) else {}
        cache[clip_id] = {
            "category_id": matched["id"], "reason": result.reason,
            "confidence": result.confidence, "cached_at": time.time(),
        }
        try:
            metadata.mkdir(parents=True, exist_ok=True)
            temporary = cache_path.with_suffix(".json.part")
            temporary.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(cache_path)
        except OSError:
            pass
        return {
            "available": True,
            "provider": "Gemini API",
            "category_id": matched["id"],
            "category_name": matched["title"],
            "reason": result.reason,
            "confidence": result.confidence,
            "requires_user_approval": True,
            "cached": False,
        }
    except Exception as error:
        return {"available": False, "reason": type(error).__name__}
