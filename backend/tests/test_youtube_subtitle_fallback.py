"""YouTube 备用字幕策略：视频已下载，重试时只取字幕，不再重复下载视频"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from backend.api.v1 import youtube


class _RecordingYDL:
    calls = []

    def __init__(self, opts):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def download(self, urls):
        _RecordingYDL.calls.append(self.opts)
        return 0


def test_subtitle_fallbacks_do_not_download_the_video(tmp_path, monkeypatch):
    _RecordingYDL.calls = []
    monkeypatch.setattr(youtube.yt_dlp, "YoutubeDL", _RecordingYDL)
    url = "https://www.youtube.com/watch?v=x"

    assert asyncio.run(youtube._try_download_with_different_formats(url, tmp_path)) == ""
    assert asyncio.run(youtube._try_download_with_different_langs(url, tmp_path)) == ""

    # 2 种字幕格式 + 5 组语言，每次都只应下载字幕
    assert len(_RecordingYDL.calls) == 7
    for opts in _RecordingYDL.calls:
        assert opts.get("skip_download") is True
        assert "format" not in opts


def test_turkish_youtube_auto_captions_are_prioritized(monkeypatch):
    monkeypatch.setenv("AUTOCLIP_YT_SUBTITLE_LANGS", "en,en-US,de")
    langs = youtube.get_subtitle_langs()
    assert langs[:2] == ["tr", "tr-TR"]
    assert langs[2:] == ["en", "en-US", "de"]


def test_youtube_subtitle_strategy_requests_automatic_captions_first(tmp_path, monkeypatch):
    _RecordingYDL.calls = []
    monkeypatch.setattr(youtube.yt_dlp, "YoutubeDL", _RecordingYDL)
    url = "https://www.youtube.com/watch?v=x"
    asyncio.run(youtube._try_download_with_different_formats(url, tmp_path))
    assert _RecordingYDL.calls
    for opts in _RecordingYDL.calls:
        assert opts.get("skip_download") is True
        assert opts.get("writeautomaticsub") is True
        assert "tr" in opts.get("subtitleslangs", [])
        assert "format" not in opts


def test_download_pipeline_never_starts_local_whisper_implicitly():
    """API-first mode must not launch a local Whisper model when YouTube has no captions."""
    import inspect

    source = inspect.getsource(youtube.process_youtube_download_task)
    assert "generate_subtitle_for_video" not in source
    assert "Yerel Whisper otomatik başlatılmadı" in source
    assert "altyazısız proje hazırlanıyor" in source
