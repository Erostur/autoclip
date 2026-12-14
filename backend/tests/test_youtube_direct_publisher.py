import pytest

from backend.services import youtube_direct_publisher as youtube


def test_status_reports_missing_upload_scope_without_claiming_disconnected(monkeypatch):
    monkeypatch.setattr(youtube, "_account", lambda: {
        "access": "token", "expires": 9999999999,
        "scopes": "https://www.googleapis.com/auth/youtube.readonly",
    })
    status = youtube.status()
    assert status["connected"] is True
    assert status["upload_scope"] is False
    assert status["needs_reconnect_for_upload"] is True


def test_start_publish_requires_explicit_upload_scope(monkeypatch):
    monkeypatch.setattr(youtube, "status", lambda: {
        "connected": True, "upload_scope": False, "needs_reconnect_for_upload": True,
    })
    with pytest.raises(RuntimeError, match="youtube_upload_scope_missing_reconnect_required"):
        youtube.start_publish(
            "project", "studio-0123456789abcdef0123456789abcdef",
            title="Test", category_id="24",
        )


def test_resumable_upload_uses_user_approved_category_and_reports_progress(tmp_path, monkeypatch):
    video = tmp_path / "short.mp4"
    video.write_bytes(b"mp4data")

    monkeypatch.setattr(youtube, "_account", lambda **_kwargs: {
        "access": "test-token", "expires": 9999999999,
        "scopes": youtube.UPLOAD_SCOPE,
    })
    monkeypatch.setattr(youtube, "list_categories", lambda _region: [{"id": "24", "title": "Entertainment"}])

    class InitResponse:
        headers = {"Location": "https://upload.example/session"}

    monkeypatch.setattr(youtube, "_request", lambda *_args, **_kwargs: InitResponse())

    class UploadResponse:
        status_code = 201
        headers = {}
        def json(self):
            return {"id": "video-123"}

    put_calls = []
    def fake_put(url, *, headers, data, timeout):
        put_calls.append((url, headers, data, timeout))
        return UploadResponse()
    monkeypatch.setattr(youtube.requests, "put", fake_put)

    progress = []
    result = youtube._upload_video(
        video, title="Kısa video", description="Açıklama", tags=["Müge Anlı", "short"],
        category_id="24", privacy="private", progress=progress.append,
    )
    assert result["video_id"] == "video-123"
    assert result["url"] == "https://www.youtube.com/watch?v=video-123"
    assert result["category_id"] == "24"
    assert progress == [100]
    assert len(put_calls) == 1
    assert put_calls[0][1]["Content-Range"] == "bytes 0-6/7"


def test_resumable_upload_rejects_category_not_returned_as_assignable(tmp_path, monkeypatch):
    video = tmp_path / "short.mp4"
    video.write_bytes(b"mp4data")
    monkeypatch.setattr(youtube, "list_categories", lambda _region: [{"id": "24", "title": "Entertainment"}])
    monkeypatch.setattr(youtube, "_request", lambda *_args, **_kwargs: pytest.fail("must not start upload"))
    with pytest.raises(ValueError, match="upload_category_not_assignable"):
        youtube._upload_video(
            video, title="Kısa video", description="", tags=[],
            category_id="999", privacy="private", progress=lambda _value: None,
        )


def test_gemini_category_suggestion_is_cached_per_clip(tmp_path, monkeypatch):
    import json
    from backend.services import publish_export

    project_dir = tmp_path / "project"
    metadata = project_dir / "metadata"
    metadata.mkdir(parents=True)
    (metadata / "youtube_category_suggestions.json").write_text(json.dumps({
        "studio-0123456789abcdef0123456789abcdef": {
            "category_id": "24", "reason": "Eğlence içeriği", "confidence": 0.91,
            "cached_at": youtube.time.time(),
        }
    }), encoding="utf-8")
    monkeypatch.setattr("backend.core.path_utils.get_project_directory", lambda _pid: project_dir)
    monkeypatch.setattr(publish_export, "load_clip_meta", lambda *_args: {"title": "Test klibi"})
    monkeypatch.setattr(youtube, "list_categories", lambda _region: [{"id": "24", "title": "Eğlence"}])
    monkeypatch.setattr("backend.services.ai_model_settings.for_editing", lambda: pytest.fail("Gemini should not be called"))

    result = youtube.suggest_category("project-1", "studio-0123456789abcdef0123456789abcdef")
    assert result["available"] is True
    assert result["cached"] is True
    assert result["category_id"] == "24"



def test_direct_youtube_publish_requires_explicit_category_approval(monkeypatch):
    monkeypatch.setattr(youtube, "status", lambda: {
        "connected": True, "upload_scope": True, "needs_reconnect_for_upload": False,
    })
    with pytest.raises(ValueError, match="youtube_category_not_approved"):
        youtube.start_publish(
            "project", "studio-0123456789abcdef0123456789abcdef",
            title="Test", category_id="24",
        )
