"""Final output branding shared by Studio and legacy exports.

The outro is a designed 1.8 s animation (logo, wordmark, chime; source in docs/design/outro-v5),
shipped pre-rendered in vertical and horizontal. It is conformed once per output spec (size,
frame rate, time base, audio layout) and cached, then joined to the content by stream copy.
"""
from __future__ import annotations

import hashlib
import json
import math
import logging
import os
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from typing import Literal

from backend.services.publish_export import resolve_cjk_font
from backend.utils.ffmpeg_utils import get_ffmpeg_path, get_ffprobe_path

logger = logging.getLogger(__name__)
_unreadable_logged = False

OUTRO_SECONDS = 3.0
OUTRO_VERSION = "v7"
OUTRO_DIR = Path(__file__).resolve().parents[1] / 'assets' / 'outro'
OUTRO_BACKGROUND = '0x080809'  # the animation's own background, for padding other aspect ratios
_cache_lock = threading.Lock()


class BrandingSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    enabled: StrictBool = True
    logo_enabled: StrictBool = True
    logo_position: Literal[
        'top-left', 'top-center', 'top-right', 'middle-left', 'center',
        'middle-right', 'bottom-left', 'bottom-center', 'bottom-right',
    ] = 'bottom-right'
    logo_size: int = Field(default=12, ge=4, le=35)
    logo_opacity: float = Field(default=0.85, ge=0.1, le=1.0)

def settings_path() -> Path:
    from backend.core.path_utils import get_data_directory
    return get_data_directory() / 'output-branding.json'


def custom_logo_path() -> Path:
    from backend.core.path_utils import get_data_directory
    return get_data_directory() / 'channel-logo.png'


def get_custom_logo_info() -> dict:
    custom = custom_logo_path()
    if custom.is_file():
        return {'available': True, 'name': custom.name, 'is_default': False, 'custom_available': True}
    try:
        from backend.services.default_channel_branding import ensure_default_branding_assets
        default = ensure_default_branding_assets()['logo']
        return {'available': default.is_file(), 'name': 'EKRAN KESİTİ varsayılan logosu', 'is_default': True, 'custom_available': False}
    except Exception as error:
        logger.warning('Default channel logo could not be generated: %s', type(error).__name__)
        return {'available': False, 'name': '', 'is_default': True, 'custom_available': False}


def install_custom_logo(source: Path) -> dict:
    from PIL import Image
    try:
        with Image.open(source) as image:
            if image.format not in {'PNG', 'JPEG', 'WEBP'}:
                raise ValueError('Logo PNG, JPG veya WebP biçiminde olmalı.')
            if image.width < 16 or image.height < 16 or image.width > 6000 or image.height > 6000:
                raise ValueError('Logo boyutları desteklenmiyor.')
            image.load()
            rgba = image.convert('RGBA')
            target = custom_logo_path()
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(f'{target.name}.{uuid.uuid4().hex}.tmp')
            try:
                rgba.save(temporary, format='PNG')
                replace_file_with_retry(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
    except (OSError, ValueError) as error:
        if isinstance(error, ValueError):
            raise
        raise ValueError('Logo dosyası okunamadı.') from error
    return get_custom_logo_info()


def remove_custom_logo() -> None:
    custom_logo_path().unlink(missing_ok=True)


def _apply_channel_logo(source: Path, destination: Path, width: int, height: int) -> None:
    settings = load_settings()
    logo = custom_logo_path()
    if not logo.is_file():
        from backend.services.default_channel_branding import ensure_default_branding_assets
        logo = ensure_default_branding_assets()['logo']
    if not settings.logo_enabled or not logo.is_file():
        raise FileNotFoundError('channel_logo_disabled_or_missing')
    size = max(16, round(width * settings.logo_size / 100))
    margin = max(8, round(width * 0.025))
    positions = {
        'top-left': (str(margin), str(margin)),
        'top-center': ('(W-w)/2', str(margin)),
        'top-right': (f'W-w-{margin}', str(margin)),
        'middle-left': (str(margin), '(H-h)/2'),
        'center': ('(W-w)/2', '(H-h)/2'),
        'middle-right': (f'W-w-{margin}', '(H-h)/2'),
        'bottom-left': (str(margin), f'H-h-{margin}'),
        'bottom-center': ('(W-w)/2', f'H-h-{margin}'),
        'bottom-right': (f'W-w-{margin}', f'H-h-{margin}'),
    }
    x, y = positions[settings.logo_position]
    partial = destination.with_suffix('.logo-part.mp4')
    try:
        _ffmpeg([
            get_ffmpeg_path(), '-v', 'error', '-i', str(source), '-i', str(logo),
            '-filter_complex',
            f'[1:v]scale={size}:-1,format=rgba,colorchannelmixer=aa={settings.logo_opacity}[mark];'
            f'[0:v][mark]overlay=x={x}:y={y}:format=auto[v]',
            '-map', '[v]', '-map', '0:a:0?', '-c:v', 'libx264', '-preset', 'veryfast',
            '-crf', '18', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k',
            '-movflags', '+faststart', '-y', str(partial),
        ], timeout=180)
        _validate_rendered_output(partial, _media_seconds(source) or 0.1)
        replace_file_with_retry(partial, destination)
    finally:
        partial.unlink(missing_ok=True)


def custom_outro_path() -> Path:
    from backend.core.path_utils import get_data_directory
    return get_data_directory() / 'custom-outro-source'


def get_custom_outro_info() -> dict:
    path = custom_outro_path()
    if not path.is_file():
        try:
            from backend.services.default_channel_branding import ensure_default_branding_assets
            default = ensure_default_branding_assets()['outro']
            if default.is_file():
                return {'available': True, 'name': 'EKRAN KESİTİ varsayılan Outro', 'duration_seconds': 3.0,
                        'applied_duration_seconds': 3.0, 'is_default': True, 'custom_available': False}
        except Exception as error:
            logger.warning('Default channel outro could not be generated: %s', type(error).__name__)
        return {'available': False, 'name': '', 'duration_seconds': 0.0, 'applied_duration_seconds': 0.0,
                'is_default': True, 'custom_available': False}
    try:
        raw = _ffmpeg([
            get_ffprobe_path(), '-v', 'error', '-show_entries', 'stream=codec_type:format=duration',
            '-of', 'json', str(path),
        ], timeout=30, text=True).stdout
        data = json.loads(raw or '{}')
        streams = data.get('streams', [])
        if not any(item.get('codec_type') == 'video' for item in streams):
            return {'available': False, 'name': '', 'duration_seconds': 0.0, 'applied_duration_seconds': 0.0}
        duration = float((data.get('format') or {}).get('duration') or 0)
        return {
            'available': duration > 0,
            'name': 'Özel outro videosu',
            'duration_seconds': round(duration, 2),
            'applied_duration_seconds': round(min(duration, 3.0), 2),
            'is_default': False,
            'custom_available': True,
        }
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return {'available': False, 'name': '', 'duration_seconds': 0.0, 'applied_duration_seconds': 0.0}


def install_custom_outro(source: Path) -> dict:
    """Validate the uploaded media before atomically replacing the user's outro."""
    try:
        raw = _ffmpeg([
            get_ffprobe_path(), '-v', 'error', '-show_entries', 'stream=codec_type:format=duration',
            '-of', 'json', str(source),
        ], timeout=30, text=True).stdout
        data = json.loads(raw or '{}')
        streams = data.get('streams', [])
        duration = float((data.get('format') or {}).get('duration') or 0)
        if not any(item.get('codec_type') == 'video' for item in streams):
            raise ValueError('Yüklenen dosyada video akışı bulunamadı.')
        if not math.isfinite(duration) or duration < 0.5:
            raise ValueError('Outro videosu en az 0,5 saniye olmalı.')
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        if isinstance(error, ValueError) and str(error).startswith('Yüklenen'):
            raise
        raise ValueError('Video dosyası okunamadı veya desteklenmiyor.') from error
    target = custom_outro_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'{target.name}.{uuid.uuid4().hex}.tmp')
    try:
        import shutil
        shutil.copyfile(source, temporary)
        replace_file_with_retry(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return get_custom_outro_info()


def remove_custom_outro() -> None:
    custom_outro_path().unlink(missing_ok=True)



def load_settings() -> BrandingSettings:
    path = settings_path()
    if not path.exists():
        return BrandingSettings()
    try:
        return BrandingSettings.model_validate_json(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        _warn_unreadable()
        return BrandingSettings()


def _warn_unreadable() -> None:
    global _unreadable_logged
    if _unreadable_logged:
        return
    _unreadable_logged = True
    logger.warning('output-branding.json is unreadable; outro stays on')


def save_settings(settings: BrandingSettings) -> BrandingSettings:
    settings = BrandingSettings.model_validate(settings.model_dump())
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f'.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(settings.model_dump_json(), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return settings


def _font_arg() -> str:
    font = resolve_cjk_font()
    if not font:
        return "font='Sans'"
    # Forward slashes: drawtext's option parser eats Windows backslashes (C:\\Windows\\Fonts\\...).
    path = str(font).replace('\\', '/').replace(':', r'\:').replace("'", r"\'")
    return f"fontfile='{path}'"


def _parse_fps_ratio(raw: str) -> float | None:
    text = str(raw or '').strip()
    if not text:
        return None
    parts = text.split('/')
    try:
        if len(parts) == 2:
            num, den = int(parts[0]), int(parts[1])
            return (num / den) if num > 0 and den > 0 else None
        if len(parts) == 1:
            val = float(text)
            return val if val > 0 else None
    except ValueError:
        return None
    return None


def _stream_params(source: Path) -> dict:
    """Video time base / fps and audio layout of the content, so the outro concatenates by copy."""
    raw = _ffmpeg([
        get_ffprobe_path(), '-v', 'error', '-show_entries', 'stream=codec_type,time_base,r_frame_rate,avg_frame_rate,sample_rate,channels',
        '-of', 'json', str(source),
    ], timeout=30, text=True).stdout
    streams = json.loads(raw).get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'), {})
    audio = next((s for s in streams if s.get('codec_type') == 'audio'), {})
    timescale = str(video.get('time_base', '1/15360')).split('/')[-1]
    raw_fps = str(video.get('r_frame_rate') or '').strip()
    r_val = _parse_fps_ratio(raw_fps)
    avg_val = _parse_fps_ratio(video.get('avg_frame_rate') or '')
    if r_val is not None and 10.0 <= r_val <= 60.5:
        valid_fps = raw_fps
    elif avg_val is not None and 10.0 <= avg_val <= 60.5:
        from backend.services.video_encoder import resolve_target_fps
        valid_fps = f'{resolve_target_fps(avg_val)}/1'
    else:
        valid_fps = '30'
    return {
        'timescale': timescale if timescale.isdigit() else '15360',
        'fps': valid_fps,
        'sample_rate': str(audio.get('sample_rate') or 48000),
        'channels': int(audio.get('channels') or 2),
    }


def _cache_dir() -> Path:
    from backend.core.path_utils import get_data_directory
    path = get_data_directory() / 'cache' / 'outro'
    path.mkdir(parents=True, exist_ok=True)
    return path


def replace_file_with_retry(src: Path, dst: Path) -> None:
    """Retry atomic file replacement briefly when Windows AV/Explorer locks a freshly written mp4."""
    import time
    delays = (0.05, 0.1, 0.2, 0.4, 0.8)
    for attempt in range(len(delays) + 1):
        try:
            os.replace(src, dst)
            return
        except PermissionError as error:
            if getattr(error, 'winerror', None) not in (5, 32, 33) or attempt == len(delays):
                raise
            time.sleep(delays[attempt])


def _designed_outro(width: int, height: int, params: dict) -> Path | None:
    """Conform the user's uploaded outro when present; otherwise use the bundled animation."""
    custom = custom_outro_path()
    is_custom = custom.is_file()
    if is_custom:
        asset = custom
    else:
        try:
            from backend.services.default_channel_branding import ensure_default_branding_assets
            asset = ensure_default_branding_assets()['outro']
        except Exception as error:
            # Shutdown is a hard fence: do not swallow it and fall through to legacy FFmpeg.
            from backend.core.project_cancellation import ServiceRestarted
            if isinstance(error, ServiceRestarted):
                raise
            asset = OUTRO_DIR / ('outro-vertical.mp4' if height > width else 'outro-horizontal.mp4')
    if not asset.is_file():
        return None
    stat = asset.stat()
    key = hashlib.sha1(json.dumps([
        OUTRO_VERSION, str(asset), stat.st_size, stat.st_mtime_ns, width, height, params, is_custom,
    ], sort_keys=True).encode()).hexdigest()[:16]
    target = _cache_dir() / f'{key}.mp4'
    with _cache_lock:
        if target.is_file() and target.stat().st_size:
            return target
        layout = 'mono' if params['channels'] == 1 else 'stereo'
        partial = target.with_suffix('.part.mp4')
        command = [
            get_ffmpeg_path(), '-v', 'error', '-i', str(asset),
        ]
        if is_custom:
            # User clips are capped at three seconds. If the uploaded video has no audio,
            # add silence so stream-copy concatenation still sees identical A/V layouts.
            probe = _ffmpeg([
                get_ffprobe_path(), '-v', 'error', '-show_entries', 'stream=codec_type',
                '-of', 'json', str(asset),
            ], timeout=30, text=True).stdout
            has_audio = any(item.get('codec_type') == 'audio' for item in json.loads(probe or '{}').get('streams', []))
            if not has_audio:
                command += ['-f', 'lavfi', '-i', f"anullsrc=channel_layout={layout}:sample_rate={params['sample_rate']}"]
        pad_tail = ",tpad=stop_mode=clone:stop_duration=3" if is_custom else ""
        command += [
            '-vf', f"scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color={OUTRO_BACKGROUND}{pad_tail},fps={params['fps']},format=yuv420p",
            '-map', '0:v:0',
        ]
        if is_custom and not has_audio:
            command += ['-map', '1:a:0']
        else:
            command += ['-map', '0:a:0?']
        command += [
            '-af', f"aresample={params['sample_rate']},aformat=channel_layouts={layout},apad",
            '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '18', '-r', params['fps'],
            '-video_track_timescale', params['timescale'],
            '-c:a', 'aac', '-b:a', '160k', '-ar', params['sample_rate'], '-ac', str(params['channels']),
        ]
        command += ['-t', '3']
        command += ['-movflags', '+faststart', '-y', str(partial)]
        _ffmpeg(command, timeout=120)
        replace_file_with_retry(partial, target)
        return target

def append_outro(source: Path, destination: Path, *, width: int, height: int, enabled: bool = True, report: dict | None = None) -> bool:
    """Apply the channel logo to every rendered clip and optionally append its outro."""
    partial = destination.with_name(f'{destination.stem}.branding.part.mp4')
    partial.unlink(missing_ok=True)
    settings = load_settings()
    logo_active = bool(settings.logo_enabled)
    if not enabled and not logo_active:
        replace_file_with_retry(source, destination)
        return False
    try:
        source_seconds = _media_seconds(source)
        if source_seconds is None or not math.isfinite(source_seconds) or source_seconds <= 0:
            raise ValueError('source_duration_invalid')
        with tempfile.TemporaryDirectory(prefix='ac-logo-') as logo_tmp:
            content_source = source
            if logo_active:
                logo_source = Path(logo_tmp) / 'logo-content.mp4'
                try:
                    _apply_channel_logo(source, logo_source, width, height)
                    content_source = logo_source
                except (OSError, subprocess.SubprocessError, ValueError, KeyError, RuntimeError) as logo_error:
                    logger.warning('Channel logo skipped: %s', type(logo_error).__name__)
            if enabled:
                seconds = _append(content_source, partial, width, height)
                if not (isinstance(seconds, float) and math.isfinite(seconds) and seconds > 0):
                    raise OutroDurationUnavailable('invalid_duration')
                _validate_rendered_output(partial, source_seconds + seconds)
                replace_file_with_retry(partial, destination)
                if report is not None:
                    report['outro_seconds'] = seconds
                return True
            # Logo-only mode: move the temporary branded video into the destination.
            if content_source == source:
                replace_file_with_retry(source, destination)
            else:
                _validate_rendered_output(content_source, source_seconds)
                replace_file_with_retry(content_source, destination)
            return False
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
        reason = error.reason if isinstance(error, OutroDurationUnavailable) else type(error).__name__
        if isinstance(error, OutroDurationUnavailable):
            logger.warning('Outro skipped: %s', reason)
        else:
            logger.warning('Output branding skipped: %s', reason)
        partial.unlink(missing_ok=True)
        if enabled:
            # A clip without its required channel outro must never be reported as a
            # successful branded export. Keep the original render for diagnosis/retry.
            if report is not None:
                report['outro_error'] = reason
            raise RuntimeError(
                'Zorunlu kanal outrosu eklenemedi; outro olmadan çıktı teslim edilmeyecek.'
            ) from error
        replace_file_with_retry(source, destination)
        return False

class OutroDurationUnavailable(ValueError):
    """the outro's own duration could not be proven, so it is treated as not added."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _ffmpeg(cmd: list[str], timeout: float, **kwargs) -> subprocess.CompletedProcess:
    """Every branding child (ffprobe, outro conform, text outro, concat) starts here.

    Bound renders use the project process group so cancel reaches the child. Once the
    desktop shell exits (``begin_shutdown``) no new child may start, bound or not —
    check and spawn share ``project_cancellation``'s lock with ``begin_shutdown``.
    """
    from backend.core import project_cancellation
    return project_cancellation.run(cmd, check=True, capture_output=True, timeout=timeout, **kwargs)


def _validate_rendered_output(path: Path, expected_minimum: float) -> None:
    if not path.is_file() or path.stat().st_size <= 0:
        raise ValueError('rendered_output_missing')
    raw = _ffmpeg([
        get_ffprobe_path(), '-v', 'error', '-show_entries', 'stream=codec_type:format=duration',
        '-of', 'json', str(path),
    ], timeout=30, text=True).stdout
    data = json.loads(raw or '{}')
    streams = data.get('streams', [])
    if not any(item.get('codec_type') == 'video' for item in streams):
        raise ValueError('rendered_output_has_no_video')
    duration = float((data.get('format') or {}).get('duration') or 0)
    if not math.isfinite(duration) or duration + 0.5 < expected_minimum:
        raise ValueError('rendered_output_duration_invalid')


def _media_seconds(path: Path) -> float | None:
    """Video stream duration of the outro actually concatenated (format duration as fallback)."""
    raw = _ffmpeg([
        get_ffprobe_path(), '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=duration:format=duration',
        '-of', 'json', str(path),
    ], timeout=30, text=True).stdout
    data = json.loads(raw or '{}')
    for value in [*(s.get('duration') for s in data.get('streams', [])), (data.get('format') or {}).get('duration')]:
        try:
            seconds = float(value)
        except (TypeError, ValueError):
            continue
        if seconds > 0:
            return seconds
    return None


def _append(source: Path, partial: Path, width: int, height: int) -> float:
    with tempfile.TemporaryDirectory(prefix='ac-outro-') as tmp:
        concat = Path(tmp) / 'concat.txt'
        ffmpeg = get_ffmpeg_path()
        params = _stream_params(source)
        # Stream copy concat keeps packet timestamps in each file's own time base; the outro
        # must share the content's video timescale and frame rate or its frames collapse.
        try:
            outro = _designed_outro(width, height, params)
        except (OSError, subprocess.SubprocessError):
            outro = None
        if outro is None:
            outro = Path(tmp) / 'outro.mp4'
            _text_outro(outro, width, height, params)
        # prove the outro duration before concatenating. A probe timeout, garbage
        # output or empty duration means the outro is not added (the validated body ships).
        try:
            seconds = _media_seconds(outro)
        except subprocess.TimeoutExpired as error:
            raise OutroDurationUnavailable('probe_timeout') from error
        except (OSError, subprocess.SubprocessError) as error:
            raise OutroDurationUnavailable('probe_failed') from error
        except ValueError as error:
            raise OutroDurationUnavailable('probe_unreadable') from error
        if seconds is None or not math.isfinite(seconds) or seconds <= 0:
            raise OutroDurationUnavailable('probe_empty_duration')
        quote = lambda path: str(path).replace("'", "'\\''")  # noqa: E731 - concat list syntax for an apostrophe in a path
        concat.write_text(f"file '{quote(source)}'\nfile '{quote(outro)}'\n", encoding='utf-8')
        fps_val = _parse_fps_ratio(params.get('fps', ''))
        # At 24fps (and other non-30fps rates), Matroska 1ms quantization + AAC priming
        # (~21ms = 0.504 frame at 24fps) causes CFR decode DTS collisions unless negative
        # timestamps are shifted to zero cleanly during concat. Keep 30fps argv unchanged.
        ts_args = ['-avoid_negative_ts', 'make_zero'] if (fps_val is None or abs(fps_val - 30.0) > 0.5) else []
        _ffmpeg([
            ffmpeg, '-v', 'error', '-f', 'concat', '-safe', '0', '-i', str(concat), '-map', '0:v:0', '-map', '0:a:0?',
            '-c', 'copy', *ts_args, '-movflags', '+faststart', '-y', str(partial),
        ], timeout=120)
        return float(seconds)


def _text_outro(outro: Path, width: int, height: int, params: dict) -> None:
    """Fallback when the designed animation is missing: one dark second with the credit line."""
    ffmpeg = get_ffmpeg_path()
    layout = 'mono' if params['channels'] == 1 else 'stereo'
    drawtext = f"drawtext={_font_arg()}:text='Made with AutoClip':x=(w-text_w)/2:y=(h-text_h)/2:fontsize={max(22, round(width * .035))}:fontcolor=white"
    _ffmpeg([
        ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', f"color=c=0x1A1A19:s={width}x{height}:d=3:r={params['fps']}",
        '-f', 'lavfi', '-i', f"anullsrc=channel_layout={layout}:sample_rate={params['sample_rate']}", '-t', '3',
        '-vf', drawtext, '-map', '0:v:0', '-map', '1:a:0', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-r', params['fps'],
        '-video_track_timescale', params['timescale'],
        '-c:a', 'aac', '-b:a', '160k', '-ar', params['sample_rate'], '-ac', str(params['channels']),
        '-movflags', '+faststart', '-y', str(outro),
    ], timeout=60)
