from backend.services.publish_capabilities import validate_publish_request
from backend.services.publish_records import normalize_record


def test_native_youtube_direct_record_is_visible_in_unified_history():
    record = normalize_record({
        "record_id": "yd_0123456789abcdef",
        "project_id": "project-1",
        "clip_id": "studio-0123456789abcdef0123456789abcdef",
        "channel": "youtube_direct",
        "platforms": ["youtube"],
        "title": "Kısa video",
        "visibility": "private",
        "status": "completed",
        "content_type": "shorts",
        "aspect": "9:16",
        "duration_sec": 72.5,
        "results": [{
            "platform": "youtube",
            "status": "completed",
            "url": "https://www.youtube.com/watch?v=video-123",
            "video_id": "video-123",
        }],
    }, project_id="project-1")
    assert record["channel"] == "youtube_direct"
    assert record["platforms"] == ["youtube"]
    assert record["status"] == "completed"
    assert record["content_type"] == "shorts"
    assert record["aspect"] == "9:16"
    assert record["duration_sec"] == 72.5
    assert record["results"][0]["video_id"] == "video-123"


def test_native_youtube_direct_supports_private_instant_publish():
    capabilities = validate_publish_request(
        "youtube_direct", ["youtube"], visibility="private", scheduled_date=None,
    )
    assert len(capabilities) == 1
    assert capabilities[0].supports_private is True
    assert capabilities[0].supports_schedule is False
