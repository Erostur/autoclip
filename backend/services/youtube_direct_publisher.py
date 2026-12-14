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


def start_publish(project_id: str, clip_id: str, *, title: str, description: str = "",
                  tags: list[str] | None = None, category_id: str, privacy: str = "private",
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
    job_id = "yd_" + uuid.uuid4().hex[:16]
    state: dict[str, Any] = {
        "job_id": job_id, "project_id": project_id, "clip_id": clip_id,
        "status": "queued", "stage": "queued", "progress": 0,
        "title": str(title or "")[:100], "category_id": str(category_id),
        "privacy": privacy, "created_at": time.time(), "updated_at": time.time(),
    }
    _write_job(state)

    def update(**changes):
        state.update(changes)
        state["updated_at"] = time.time()
        _write_job(state)

    def run():
        try:
            update(status="rendering", stage="rendering", progress=0)
            from backend.services.publish_export import ExportRequest, export_clip
            exported = export_clip(ExportRequest(
                project_id=project_id, clip_id=clip_id, preset="shorts",
                subtitles=bool(subtitles), title_card=bool(title_card), brand_outro=True,
            ))
            video_path = Path(str(exported.get("path") or ""))
            if not video_path.is_file() or video_path.stat().st_size <= 0:
                raise RuntimeError("youtube_upload_render_missing")
            update(status="uploading", stage="uploading", progress=0)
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
        except Exception as error:  # noqa: BLE001 - persisted job exposes safe error, not credentials
            message = str(getattr(error, "detail", None) or error)
            update(status="failed", stage="failed", error=message[:500])

    from backend.services.publish_runner import get_publish_runner
    get_publish_runner().submit(job_id, run)
    return {"job_id": job_id, "status": "queued", "progress": 0}
