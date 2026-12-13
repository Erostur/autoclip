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
        "channel_analytics": {"available": True, "videos": [{"views": 1000}]},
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
