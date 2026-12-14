from backend.services import publish_records, shorts_packaging


def test_analytics_targets_only_completed_autoclip_shorts_ids(monkeypatch):
    monkeypatch.setattr(publish_records, "list_global_records", lambda: [
        {
            "status": "completed", "platforms": ["youtube"], "content_type": "shorts",
            "results": [{"platform": "youtube", "video_id": "short-123"}],
        },
        {
            "status": "failed", "platforms": ["youtube"], "content_type": "shorts",
            "results": [{"platform": "youtube", "video_id": "failed-123"}],
        },
        {
            "status": "completed", "platforms": ["youtube"], "content_type": "long_video",
            "results": [{"platform": "youtube", "video_id": "long-123"}],
        },
    ])
    assert shorts_packaging._clipsmith_uploaded_shorts_ids() == ["short-123"]


def test_video_analytics_queries_uploaded_shorts_by_video_id(monkeypatch):
    monkeypatch.setattr(publish_records, "list_global_records", lambda: [{
        "status": "completed", "platforms": ["youtube"], "content_type": "shorts",
        "results": [{"platform": "youtube", "video_id": "short-123"}],
    }])
    calls = []
    def fake_get(url, params):
        calls.append((url, dict(params)))
        if url == shorts_packaging.ANALYTICS:
            return {
                "columnHeaders": [{"name": "video"}, {"name": "views"}],
                "rows": [["short-123", 321]],
            }
        return {"items": [{"id": "short-123", "snippet": {"title": "AutoClip Shorts"}}]}
    monkeypatch.setattr(shorts_packaging, "_yt_get", fake_get)
    monkeypatch.setattr(shorts_packaging, "_collect_search_terms", lambda *_args: {
        "available": True, "terms": [{"term": "AutoClip", "views": 5}],
    })
    result = shorts_packaging._collect_video_analytics()
    assert calls[0][1]["filters"] == "video==short-123"
    assert result["source"] == "autoclip_uploaded_shorts"
    assert result["videos"][0]["autoclip_uploaded_shorts"] is True
    assert result["videos"][0]["video_title"] == "AutoClip Shorts"
