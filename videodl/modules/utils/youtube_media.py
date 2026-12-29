"""YouTube stream preferences and compatibility checks for new downloads."""
import json
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit


def watch_url(url: str) -> str | None:
    """Use a single public video URL for captions, including for playlist entries."""
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    if parsed.scheme not in {'http', 'https'}:
        return None
    parts = parsed.path.strip('/').split('/')
    if host in {'youtu.be', 'www.youtu.be'}:
        video_id = parts[0]
    elif host == 'youtube.com' or host.endswith('.youtube.com'):
        if parts == ['watch']:
            video_id = parse_qs(parsed.query).get('v', [''])[0]
        elif len(parts) == 2 and parts[0] in {'shorts', 'embed', 'live'}:
            video_id = parts[1]
        else:
            return None
    else:
        return None
    if re.fullmatch(r'[a-zA-Z0-9_-]{11}', video_id):
        return f'https://www.youtube.com/watch?v={video_id}'
    return None


def codec_rank(media: dict, *, audio: bool = False) -> int:
    """Prefer explicit codecs over container hints. MP4 alone can also contain AV1."""
    fields = ('codec', 'codecs', 'mimeType', 'mime_type', 'format', 'quality', 'label',
              'mediaCodec', 'mediaName', 'mediaQuality',
              'acodec' if audio else 'vcodec', 'audioCodec' if audio else 'videoCodec')
    description = ' '.join(str(media.get(key) or '') for key in fields).lower()
    if re.search(r'\b(aac|mp4a)' if audio else r'\b(avc[13]?|h[. ]?264)', description):
        return 3
    if re.search(r'\b(opus|vorbis)' if audio else r'\b(av01|av1|vp0?[89]|hevc|h\.?265)', description):
        return 0
    ext = str(media.get('ext') or media.get('mediaExtension') or '').lower()
    compatible_exts = {'m4a', 'aac', 'mp4'} if audio else {'mp4'}
    if ext in compatible_exts:
        return 2
    return 0 if ext in {'webm', 'opus'} else 1


def _probe(path: Path) -> tuple[dict, dict, dict]:
    result = subprocess.run([
        'ffprobe', '-v', 'error', '-show_entries',
        'stream=codec_type,codec_name,profile,pix_fmt,width,height,level,avg_frame_rate,channels,sample_rate,duration:'
        'format=format_name,duration:format_tags=major_brand', '-of', 'json', str(path),
    ], capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    streams = data.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'), {})
    audio = next((s for s in streams if s.get('codec_type') == 'audio'), {})
    if not video.get('codec_name') or not audio.get('codec_name'):
        raise ValueError('Missing a video or audio track.')
    return video, audio, data.get('format', {})


def _video_ok(video: dict, *, existing: bool = False) -> bool:
    # Keep previously downloaded, playable 1080p lessons at their original quality.
    profiles = {'Baseline', 'Constrained Baseline', 'Main'}
    if existing:
        profiles.add('High')
    try:
        fps = Fraction(video['avg_frame_rate'])
    except (KeyError, ValueError, ZeroDivisionError):
        return False
    return (video['codec_name'] == 'h264' and video.get('pix_fmt') == 'yuv420p'
            and video.get('profile') in profiles and 0 < fps <= 30
            and 0 < video.get('level', 0) <= (42 if existing else 31)
            and 0 < video.get('width', 0) <= (1920 if existing else 1280)
            and 0 < video.get('height', 0) <= (1080 if existing else 720))


def _audio_ok(audio: dict) -> bool:
    return (audio['codec_name'] == 'aac' and audio.get('profile') == 'LC'
            and audio.get('channels') in {1, 2} and audio.get('sample_rate') in {'32000', '44100', '48000'})


def _verify(path: Path, streams: tuple[dict, dict, dict], original: dict) -> None:
    video, audio, container = streams
    if not (_video_ok(video) and _audio_ok(audio) and 'mp4' in container.get('format_name', '').split(',')):
        raise ValueError('The result is not a compatible H.264/AAC MP4.')
    duration = float(container.get('duration') or 0)
    if duration <= 0 or abs(duration - float(original.get('duration') or duration)) > 0.5:
        raise ValueError('Missing or changed video duration.')
    for stream in (video, audio):
        if stream.get('duration') and abs(float(stream['duration']) - duration) > 1:
            raise ValueError('Audio and video durations do not match.')
    # Packet copy alone cannot detect frames that fail to decode.
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
                    '-map', '0:v:0', '-map', '0:a:0', '-f', 'null', '-'], check=True)


def compatible_mp4(source: Path, *, existing: bool = False) -> Path:
    """Keep just one MP4. Only replace a source after the staged file passes validation."""
    if source.is_symlink() or source.name.startswith('._') or not source.is_file():
        raise ValueError(f'Invalid video path: {source}')
    if not shutil.which('ffprobe') or not shutil.which('ffmpeg'):
        raise OSError('FFmpeg and ffprobe are required for projector-compatible downloads.')
    video, audio, container = _probe(source)
    is_mp4 = (source.suffix.lower() == '.mp4' and 'mp4' in container.get('format_name', '').split(',')
              and container.get('tags', {}).get('major_brand', '').strip() != 'qt')
    copy_video = _video_ok(video)
    copy_audio = _audio_ok(audio)
    if is_mp4 and copy_audio and _video_ok(video, existing=existing):
        if not existing:
            _verify(source, (video, audio, container), container)
        return source

    target = source if source.suffix.lower() == '.mp4' else source.with_suffix('.mp4')
    if target != source and (target.exists() or target.is_symlink()):
        raise FileExistsError(f'Cannot replace {target.name}')
    video_args = ['-c:v', 'copy'] if copy_video else [
        '-vf', "scale='min(iw,1280)':'min(ih,720)':force_original_aspect_ratio=decrease:force_divisible_by=2",
        '-c:v', 'libx264', '-profile:v', 'main', '-level:v', '3.1', '-pix_fmt', 'yuv420p',
        '-fpsmax', '30', '-crf', '21', '-preset', 'veryfast', '-maxrate', '10M', '-bufsize', '10M',
    ]
    audio_args = ['-c:a', 'copy'] if copy_audio else [
        '-c:a', 'aac', '-profile:a', 'aac_low', '-b:a', '160k', '-ac', '2', '-ar', '48000',
    ]
    with TemporaryDirectory(dir=source.parent, prefix='.videodl-convert-') as work:
        temp = Path(work) / 'converted.mp4'
        subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(source),
            '-map', '0:v:0', '-map', '0:a:0', *video_args, *audio_args,
            '-movflags', '+faststart', str(temp),
        ], check=True)
        _verify(temp, _probe(temp), container)
        if target == source:
            temp.replace(source)
        else:
            target.touch(exist_ok=False)
            try:
                temp.replace(target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
            source.unlink()
    return target
