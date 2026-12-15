from backend.services.studio.jobs_parts.render_export import _is_plain_fallback_eligible
from backend.services.studio.models import Draft, Scene


def test_required_outro_failure_cannot_be_retried_as_plain_render():
    draft = Draft(
        id="draft-outro",
        title="Test",
        aspect="portrait",
        layout="crop",
        language="tr",
        subtitles=True,
        original_audio=True,
        scenes=[Scene(id="scene-1", start=0.0, end=70.0)],
    )
    error = RuntimeError("Zorunlu kanal outrosu eklenemedi; outro olmadan çıktı teslim edilmeyecek.")
    assert _is_plain_fallback_eligible(error, draft, {"brand_outro": True}) is False
