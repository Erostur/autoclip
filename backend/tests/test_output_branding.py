import subprocess
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def outro_cache(tmp_path, monkeypatch):
    from backend.services import output_branding
    cache = tmp_path / 'outro-cache'
    cache.mkdir()
    monkeypatch.setattr(output_branding, '_cache_dir', lambda: cache)
    return cache


@pytest.fixture
def source(tmp_path):
    path = tmp_path / 'content.mp4'
    subprocess.run([
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=640x360:d=2:r=30',
        '-f', 'lavfi', '-i', 'sine=f=440:d=2', '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-y', str(path),
    ], check=True)
    return path


def probe(path: Path):
    raw = subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,width,height:format=duration', '-of', 'json', str(path),
    ], text=True)
    import json
    return json.loads(raw)


def test_default_channel_logo_and_three_second_outro_need_no_upload(tmp_path, monkeypatch):
    from backend.services import default_channel_branding, output_branding

    monkeypatch.setattr(default_channel_branding, 'get_data_directory', lambda: tmp_path)
    assets = default_channel_branding.ensure_default_branding_assets()
    assert assets['logo'].is_file() and assets['logo'].stat().st_size > 0
    assert assets['outro'].is_file() and assets['outro'].stat().st_size > 0
    result = probe(assets['outro'])
    assert {stream['codec_type'] for stream in result['streams']} == {'video', 'audio'}
    assert 2.95 <= float(result['format']['duration']) <= 3.05

    monkeypatch.setattr(output_branding, 'custom_logo_path', lambda: tmp_path / 'missing-logo.png')
    monkeypatch.setattr(output_branding, 'custom_outro_path', lambda: tmp_path / 'missing-outro.mp4')
    assert output_branding.get_custom_logo_info()['is_default'] is True
    assert output_branding.get_custom_logo_info()['available'] is True
    assert output_branding.get_custom_outro_info()['is_default'] is True
    assert output_branding.get_custom_outro_info()['available'] is True


def test_append_outro_preserves_video_and_audio(source, tmp_path):
    from backend.services.output_branding import append_outro

    output = tmp_path / 'branded.mp4'
    append_outro(source, output, width=640, height=360, enabled=True)
    result = probe(output)
    stream_types = {stream['codec_type'] for stream in result['streams']}
    video = next(stream for stream in result['streams'] if stream['codec_type'] == 'video')
    assert output.exists() and output.stat().st_size > 0
    assert video['width'] == 640 and video['height'] == 360
    assert stream_types == {'video', 'audio'}
    assert 4.7 <= float(result['format']['duration']) <= 5.2  # 2 s content + the 3 s branded channel outro


def test_disabled_outro_moves_content_without_extra_second(source, tmp_path, monkeypatch):
    from backend.services import output_branding
    append_outro = output_branding.append_outro
    # Isolate the no-logo/no-outro path; default channel logo is enabled in production.
    monkeypatch.setattr(output_branding, 'load_settings', lambda: output_branding.BrandingSettings(logo_enabled=False))

    output = tmp_path / 'plain.mp4'
    append_outro(source, output, width=640, height=360, enabled=False)
    result = probe(output)
    assert 1.8 <= float(result['format']['duration']) <= 2.2
    assert output.exists() and not source.exists()


@pytest.mark.parametrize('timescale', ['16000', '90000'])
def test_outro_frames_play_for_a_full_second_when_timescales_differ(tmp_path, timescale):
    """Real Studio output uses a 1/16000 video time base; the outro must still get real frame time."""
    from backend.services.output_branding import append_outro

    content = tmp_path / 'content.mp4'
    subprocess.run([
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=640x360:d=2:r=30',
        '-f', 'lavfi', '-i', 'sine=f=440:d=2:sample_rate=44100', '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-video_track_timescale', timescale, '-y', str(content),
    ], check=True)
    output = tmp_path / 'branded.mp4'
    append_outro(content, output, width=640, height=360, enabled=True)
    raw = subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'frame=pts_time', '-of', 'csv=p=0', str(output),
    ], text=True)
    pts = [float(line.split(',')[0]) for line in raw.split() if line.strip(',')]
    assert len(pts) >= 110
    assert pts[-1] - pts[-54] >= 1.6, 'outro frames must span the whole animation, not collapse onto one timestamp'
    assert all(later > earlier for earlier, later in zip(pts[-55:], pts[-54:]))


def test_the_designed_outro_is_used_and_cached_per_output_spec(source, tmp_path, outro_cache):
    from backend.services.output_branding import append_outro
    for name in ('a.mp4', 'b.mp4'):
        content = tmp_path / f'content-{name}'
        content.write_bytes(source.read_bytes())
        append_outro(content, tmp_path / name, width=640, height=360, enabled=True)
    assert len(list(outro_cache.glob('*.mp4'))) == 1  # conformed once, reused
    # The chime plays in the outro: the last second is not silent.
    level = subprocess.run(['ffmpeg', '-v', 'info', '-sseof', '-1.2', '-i', str(tmp_path / 'a.mp4'), '-af', 'volumedetect', '-f', 'null', '-'],
                           capture_output=True, text=True).stderr
    peak = float(level.split('max_volume:')[1].split('dB')[0])
    assert peak > -40
    # The animation's near-black background, not the blue content, ends the video.
    frame = subprocess.run(['ffmpeg', '-v', 'error', '-sseof', '-0.2', '-i', str(tmp_path / 'a.mp4'), '-frames:v', '1', '-vf', 'scale=1:1',
                            '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
    assert max(frame) < 60


def test_a_failed_required_outro_does_not_deliver_an_unbranded_success(tmp_path, monkeypatch):
    from backend.services import output_branding

    def broken(*_args):
        raise subprocess.CalledProcessError(1, 'ffmpeg')
    monkeypatch.setattr(output_branding, '_append', broken)
    source, destination = tmp_path / 'render.mp4', tmp_path / 'final.mp4'
    source.write_bytes(b'video')
    with pytest.raises(RuntimeError, match='outro olmadan çıktı teslim edilmeyecek'):
        output_branding.append_outro(source, destination, width=1080, height=1920)
    assert source.read_bytes() == b'video'
    assert not destination.exists()
    assert not list(tmp_path.glob('*.branding.part.mp4'))


def test_windows_font_paths_survive_the_drawtext_parser(monkeypatch):
    from backend.services import output_branding
    monkeypatch.setattr(output_branding, 'resolve_cjk_font', lambda: 'C:\\Windows\\Fonts\\msyh.ttc')
    assert output_branding._font_arg() == "fontfile='C\\:/Windows/Fonts/msyh.ttc'"



def test_custom_outro_is_validated_trimmed_to_three_seconds_and_concatenated(source, tmp_path, monkeypatch):
    from backend.services import output_branding

    custom = tmp_path / 'custom.mov'
    subprocess.run([
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
        'color=c=red:s=640x360:d=4:r=30', '-f', 'lavfi', '-i', 'sine=f=660:d=4',
        '-shortest', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-y', str(custom),
    ], check=True)
    target = tmp_path / 'saved-outro'
    monkeypatch.setattr(output_branding, 'custom_outro_path', lambda: target)
    info = output_branding.install_custom_outro(custom)
    assert info['available'] is True
    assert info['applied_duration_seconds'] == 3.0
    output = tmp_path / 'final.mp4'
    output_branding.append_outro(source, output, width=640, height=360, enabled=True)
    result = probe(output)
    assert 4.7 <= float(result['format']['duration']) <= 5.2
    assert {stream['codec_type'] for stream in result['streams']} == {'video', 'audio'}


def test_custom_outro_without_audio_gets_silent_audio_track(source, tmp_path, monkeypatch):
    from backend.services import output_branding

    custom = tmp_path / 'silent.mp4'
    subprocess.run([
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'lavfi', '-i',
        'color=c=red:s=640x360:d=2:r=30', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
        '-an', '-y', str(custom),
    ], check=True)
    target = tmp_path / 'saved-outro'
    monkeypatch.setattr(output_branding, 'custom_outro_path', lambda: target)
    output_branding.install_custom_outro(custom)
    final = tmp_path / 'final.mp4'
    output_branding.append_outro(source, final, width=640, height=360, enabled=True)
    result = probe(final)
    assert {stream['codec_type'] for stream in result['streams']} == {'video', 'audio'}
    assert 4.7 <= float(result['format']['duration']) <= 5.2  # 2 s content + fixed 3 s custom Outro



def test_custom_channel_logo_is_burned_into_clips_even_when_outro_is_disabled(source, tmp_path, monkeypatch):
    from PIL import Image
    from backend.services import output_branding

    logo_source = tmp_path / 'channel-logo.png'
    Image.new('RGBA', (128, 128), (255, 0, 0, 220)).save(logo_source)
    logo_target = tmp_path / 'stored-logo.png'
    settings_file = tmp_path / 'branding.json'
    monkeypatch.setattr(output_branding, 'custom_logo_path', lambda: logo_target)
    monkeypatch.setattr(output_branding, 'settings_path', lambda: settings_file)
    output_branding.install_custom_logo(logo_source)
    output_branding.save_settings(output_branding.BrandingSettings(
        enabled=False, logo_enabled=True, logo_position='top-left', logo_size=15, logo_opacity=0.7,
    ))
    final = tmp_path / 'logo-only.mp4'
    applied = output_branding.append_outro(source, final, width=640, height=360, enabled=False)
    assert applied is False
    assert final.is_file() and final.stat().st_size > 0
    assert source.is_file()
    result = probe(final)
    assert 1.8 <= float(result['format']['duration']) <= 2.2
    assert {stream['codec_type'] for stream in result['streams']} == {'video', 'audio'}


def test_text_outro_fallback_is_three_seconds(tmp_path, monkeypatch):
    from backend.services import output_branding

    captured = []
    monkeypatch.setattr(output_branding, '_ffmpeg', lambda command, timeout, **_kwargs: captured.append(command))
    monkeypatch.setattr(output_branding, '_font_arg', lambda: 'fontfile=/tmp/font.ttf')
    output_branding._text_outro(
        tmp_path / 'fallback.mp4', 1080, 1920,
        {'fps': '30', 'channels': 2, 'sample_rate': '48000', 'timescale': '48000'},
    )
    command = captured[0]
    assert any('d=3:r=30' in value for value in command)
    assert command[command.index('-t') + 1] == '3'
