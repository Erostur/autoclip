"""Regression tests for evidence-grounded Shorts hooks and SEO packaging."""
from __future__ import annotations

import pytest

pytestmark = pytest.mark.stdlib_only


def test_grounded_hook_intro_rejects_unrelated_claims():
    from backend.services.studio.hooks import _grounded_intro

    transcript = "Müge Anlı programında Esra Erol ile ilgili konuşuldu ve olayın ayrıntıları anlatıldı."
    assert _grounded_intro("Müge Anlı programında olayın ayrıntıları anlatıldı.", transcript)
    assert _grounded_intro("Beyoncé dünya turnesi için yeni tarih açıkladı.", transcript) == ""


def test_seo_phrase_grounding_rejects_unrelated_entities():
    from backend.services.studio.post_copy import _grounded_phrases

    transcript = "Müge Anlı programında Esra Erol ile ilgili konuşuldu."
    phrases = _grounded_phrases(
        ["Müge Anlı Esra Erol", "Beyoncé dünya turnesi", "MügeAnlı"],
        transcript,
        limit=8,
    )
    assert "Müge Anlı Esra Erol" in phrases
    assert "MügeAnlı" in phrases
    assert "Beyoncé dünya turnesi" not in phrases


def test_studio_post_copy_receives_hook_intro_and_real_research_context():
    from backend.services.studio.post_copy import build_posts

    payloads = []

    def fake_call(_prompt, payload):
        payloads.append(payload)
        return {
            "posts": {
                "youtube_shorts": {
                    "title": "Müge Anlı ve Esra Erol hakkında konuşuldu",
                    "description": "Programdaki konuşmanın ayrıntıları.",
                    "tags": ["Müge Anlı"],
                    "search_queries": ["Müge Anlı Esra Erol"],
                    "entities": ["Müge Anlı", "Esra Erol"],
                    "hashtags": ["MügeAnlı", "EsraErol"],
                }
            }
        }

    research = {
        "channel_analytics": {"available": True, "videos": [{"views": 1000}],
                              "youtube_search_terms": {"available": True, "terms": [{"term": "Müge Anlı son bölüm"}]},
                              "reporting_archive": {"available": True, "archived_reports": 8}},
        "competitor_research": {"available": True, "videos": [{"title": "Müge Anlı özel yayın", "top_comments": ["Ayrıntıları merak ettim."]}]},
    }
    posts = build_posts(
        "Müge Anlı ve Esra Erol",
        ["Müge Anlı programında Esra Erol ile ilgili konuşuldu."],
        ["youtube_shorts"],
        hook="Bu konuşmanın ayrıntısı",
        intro_text="Müge Anlı programında konuya ilişkin açıklamalar yapıldı.",
        research_context=research,
        requested_language="tr",
        ui_locale="tr",
        call=fake_call,
    )
    assert len(payloads) == 1
    assert payloads[0]["opening_hook"] == "Bu konuşmanın ayrıntısı"
    assert payloads[0]["factual_intro_context"].startswith("Müge Anlı")
    assert payloads[0]["research_context"]["competitor_research"]["available"] is True
    assert posts["youtube_shorts"]["search_queries"] == ["Müge Anlı Esra Erol"]
    assert posts["youtube_shorts"]["seo_research"]["competitor_video_count"] == 1
    assert posts["youtube_shorts"]["seo_research"]["owned_search_term_count"] == 1
    assert posts["youtube_shorts"]["seo_research"]["reporting_archive_available"] is True
    assert posts["youtube_shorts"]["seo_research"]["daily_reports_archived"] == 8
    assert {"youtube", "keşfet", "short", "viral"}.issubset(set(posts["youtube_shorts"]["hashtags"]))


def test_collect_search_terms_uses_real_owned_channel_youtube_search_data(monkeypatch):
    from datetime import date
    from backend.services import shorts_packaging as packaging

    seen = {}
    def fake_get(url, params):
        seen.update(params)
        return {
            "columnHeaders": [{"name": "insightTrafficSourceDetail"}, {"name": "views"}],
            "rows": [["Müge Anlı son bölüm", 17], ["Esra Erol canlı", 4]],
        }
    monkeypatch.setattr(packaging, "_yt_get", fake_get)
    result = packaging._collect_search_terms(["video-1", "video-2"], date(2026, 11, 1), date(2026, 11, 28))
    assert result["available"] is True
    assert result["terms"][0] == {"term": "Müge Anlı son bölüm", "views": 17}
    assert seen["dimensions"] == "insightTrafficSourceDetail"
    assert seen["filters"] == "video==video-1,video-2;insightTrafficSourceType==YT_SEARCH"


def test_reporting_archive_creates_daily_jobs_and_downloads_each_report_once(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend.services import shorts_packaging as packaging

    jobs = []
    reports = {}
    downloads = []
    def fake_pages(url, key, params=None):
        if url.endswith("reportTypes"):
            return [{"id": "channel_basic_a3"}, {"id": "channel_traffic_source_a3"}]
        if url.endswith("/jobs"):
            return jobs
        job_id = url.split("/jobs/", 1)[1].split("/", 1)[0]
        return reports.get(job_id, [])
    def fake_request(method, url, *, params=None, body=None):
        if method == "POST":
            job = {"id": f"job-{len(jobs)+1}", "reportTypeId": body["reportTypeId"]}
            jobs.append(job)
            reports[job["id"]] = [{
                "id": f"report-{len(jobs)}", "downloadUrl": f"https://reports.example/{len(jobs)}",
                "startTime": "2026-12-13T00:00:00Z", "endTime": "2026-12-14T00:00:00Z",
            }]
            return SimpleNamespace(json=lambda: job)
        downloads.append(url)
        return SimpleNamespace(content=b"date,views\\n2026-12-13,17\\n")
    monkeypatch.setattr(packaging, "_reporting_pages", fake_pages)
    monkeypatch.setattr(packaging, "_reporting_request", fake_request)

    first = packaging._sync_reporting_archive(tmp_path)
    second = packaging._sync_reporting_archive(tmp_path)
    assert first["available"] is True and first["jobs"] == 2
    assert first["downloaded"] == 2
    assert second["downloaded"] == 0
    assert len(downloads) == 2
    assert len(list(tmp_path.glob("*.csv"))) == 2
    assert (tmp_path / "manifest.json").is_file()


def test_selected_clip_seo_prompt_receives_search_terms_and_reporting_archive(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from backend.services import shorts_packaging as packaging

    analytics = {
        "available": True,
        "youtube_search_terms": {"available": True, "terms": [{"term": "Müge Anlı son bölüm", "views": 17}]},
        "reporting_archive": {"available": True, "jobs": 2, "archived_reports": 8},
    }
    monkeypatch.setattr(packaging, "collect_channel_analytics", lambda metadata_dir=None: analytics)
    monkeypatch.setattr(packaging, "_competitor_research", lambda clips: {"available": False, "videos": []})
    clip = SimpleNamespace(clip_id="clip-1", thesis="Olayın ayrıntıları", payoff_quote="ayrıntıları anlattı", start_row=0, end_row=0)
    doc = SimpleNamespace(rows=[SimpleNamespace(text="Müge Anlı programında olayın ayrıntıları konuşuldu.")])
    clips = [{"id": "clip-1", "generated_title": "Müge Anlı programındaki konuşma"}]
    payloads = []
    def fake_call(prompt, payload):
        payloads.append(payload)
        return {"clips": [{"clip_id": "clip-1", "hook": "Müge Anlı ayrıntıyı açıkladı",
                           "intro_text": "Müge Anlı programında olayın ayrıntıları konuşuldu.",
                           "entities": ["Müge Anlı"], "search_queries": ["Müge Anlı son bölüm"],
                           "hashtags": ["MügeAnlı"], "tags": ["Müge Anlı"]}]}
    packaging.enrich_selected_clips(clips, [clip], doc, fake_call, metadata_dir=tmp_path)
    assert payloads[0]["channel_youtube_search_terms"]["terms"][0]["term"] == "Müge Anlı son bölüm"
    assert payloads[0]["daily_reporting_archive"]["archived_reports"] == 8
    assert {"youtube", "keşfet", "short", "viral"}.issubset(set(clips[0]["seo_package"]["hashtags"]))



def test_selection_performance_context_is_cached_and_ranked_by_retention(tmp_path, monkeypatch):
    from backend.services import shorts_packaging as packaging

    calls = []
    payload = {
        "available": True,
        "start_date": "2026-11-01",
        "end_date": "2026-11-28",
        "source": "autoclip_uploaded_shorts",
        "videos": [
            {"video_title": "High retention", "views": 120, "averageViewPercentage": 88.5,
             "averageViewDuration": 54, "likes": 12, "subscribersGained": 2},
            {"video_title": "High views", "views": 900, "averageViewPercentage": 41.0,
             "averageViewDuration": 21, "likes": 30, "subscribersGained": 1},
        ],
        "youtube_search_terms": {"available": True, "terms": [{"term": "Müge Anlı son bölüm", "views": 17}]},
    }
    monkeypatch.setattr(packaging, "_collect_video_analytics", lambda: calls.append(1) or payload)

    first = packaging.collect_selection_performance_context(tmp_path)
    second = packaging.collect_selection_performance_context(tmp_path)

    assert first["available"] is True
    assert first["top_by_retention"][0]["title"] == "High retention"
    assert first["top_by_views"][0]["title"] == "High views"
    assert first["youtube_search_terms"][0]["term"] == "Müge Anlı son bölüm"
    assert second == first
    assert calls == [1]



def test_video_analytics_fetches_video_titles_and_search_terms_once(monkeypatch):
    from backend.services import shorts_packaging as packaging

    calls = []
    monkeypatch.setattr(packaging, "_clipsmith_uploaded_shorts_ids", lambda: ["video-1"])
    monkeypatch.setattr(
        packaging,
        "_collect_search_terms",
        lambda video_ids, start, end: calls.append(("search_terms", list(video_ids))) or {
            "available": True, "terms": [{"term": "Müge Anlı", "views": 12}],
        },
    )

    def fake_get(url, params):
        calls.append((url, params))
        if url == packaging.ANALYTICS:
            return {
                "columnHeaders": [
                    {"name": "video"}, {"name": "views"}, {"name": "averageViewDuration"},
                    {"name": "averageViewPercentage"}, {"name": "likes"}, {"name": "comments"},
                    {"name": "shares"}, {"name": "subscribersGained"}, {"name": "subscribersLost"},
                ],
                "rows": [["video-1", 100, 32, 88, 10, 1, 2, 1, 0]],
            }
        if url == packaging.YT + "videos":
            return {"items": [{"id": "video-1", "snippet": {"title": "Müge Anlı kısa video"}}]}
        raise AssertionError(f"Unexpected YouTube API URL: {url}")

    monkeypatch.setattr(packaging, "_yt_get", fake_get)
    result = packaging._collect_video_analytics()

    assert result["available"] is True
    assert result["videos"][0]["video_title"] == "Müge Anlı kısa video"
    assert result["youtube_search_terms"]["terms"][0]["term"] == "Müge Anlı"
    assert sum(1 for item in calls if isinstance(item, tuple) and item[0] == packaging.YT + "videos") == 1
    assert sum(1 for item in calls if isinstance(item, tuple) and item[0] == "search_terms") == 1
