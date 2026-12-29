"""English YouTube captions, published separately from video download checkpoints."""
import html
import json
import logging
import re
import subprocess
import textwrap
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


def _timestamp(ms: int) -> str:
    seconds, milliseconds = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d},{milliseconds:03d}'


def _srt(data: bytes, fmt: str = 'json3') -> bytes:
    if fmt in {'vtt', 'srt'}:
        # Some manual tracks only have a text format. Limit FFmpeg to subtitle input.
        result = subprocess.run([
            'ffmpeg', '-nostdin', '-v', 'error', '-f', 'webvtt' if fmt == 'vtt' else 'srt',
            '-i', 'pipe:0', '-f', 'srt', 'pipe:1',
        ], input=data, capture_output=True, check=True)
        text = result.stdout.decode('utf-8-sig')
        if ' --> ' not in text:
            raise ValueError('YouTube returned an empty English subtitle track.')
        return '\r\n'.join(text.splitlines() + ['']).encode('utf-8-sig')

    # JSON3 separates spoken segments from the rolling window shown by the web player.
    # A VTT conversion of auto captions can put the previous line on screen twice.
    by_start = {}
    for event in json.loads(data).get('events', []):
        text = ''.join(seg.get('utf8', '') for seg in event.get('segs', []))
        text = ' '.join(html.unescape(text).split())
        start, length = event.get('tStartMs'), event.get('dDurationMs')
        if not text or not isinstance(start, int) or start < 0 or not isinstance(length, int) or length <= 0:
            continue
        end, previous = by_start.get(start, (0, ''))
        by_start[start] = max(end, start + length), f'{previous} {text}'.strip()
    return _render_cues(by_start)


def _render_cues(by_start: dict[int, tuple[int, str]]) -> bytes:
    if not by_start:
        raise ValueError('YouTube returned an empty English subtitle track.')
    starts = sorted(by_start)
    lines = []
    for number, start in enumerate(starts, 1):
        end, text = by_start[start]
        if number < len(starts):
            end = min(end, starts[number])
        wrapped = textwrap.wrap(text, width=42, break_long_words=False, break_on_hyphens=False)
        parts = ['\r\n'.join(wrapped[i:i + 2]) for i in range(0, len(wrapped), 2)]
        if end - start < 800 * len(parts):
            parts = ['\r\n'.join(wrapped)]
        total = sum(map(len, parts))
        offset = 0
        left = start
        for part in parts:
            offset += len(part)
            right = start + (end - start) * offset // total
            lines.append(f'{len(lines)+1}\r\n{_timestamp(left)} --> {_timestamp(right)}\r\n{part}\r\n\r\n')
            left = right
    return ''.join(lines).encode('utf-8-sig')


def _transcript_srt(transcript: Path, video: Path, url: str) -> bytes:
    """Convert an English YouTube transcript exported in the signed-in browser."""
    lines = transcript.read_text(encoding='utf-8-sig').splitlines()
    if not lines or lines[0].strip() != 'YouTube transcript':
        raise ValueError('Expected a timestamped YouTube transcript export.')
    headers = {}
    captions = []
    for line in lines[1:]:
        if not line.strip():
            continue
        match = re.fullmatch(r'\[(?:(\d+):)?(\d+):([0-5]\d)\]\s+(.+)', line.strip())
        if match:
            hours, minutes, seconds, text = match.groups()
            start = (int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)) * 1000
            captions.append((start, text))
        elif not captions and ':' in line:
            key, value = line.split(':', 1)
            headers[key.strip()] = value.strip()
        else:
            raise ValueError('Invalid timestamped line in the YouTube transcript.')
    if headers.get('Video ID') != parse_qs(urlsplit(url).query)['v'][0]:
        raise ValueError('The transcript video ID does not match the watch URL.')
    if not re.fullmatch(r'en(?:-[a-zA-Z0-9]+)*', headers.get('Language', ''), re.I):
        raise ValueError('An English YouTube transcript is required.')
    duration = subprocess.check_output([
        'ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', str(video),
    ], text=True)
    end_ms = int(float(duration) * 1000)
    by_start = {}
    for start, text in captions:
        if start < end_ms:
            # A text export has whole-second start times only. Avoid covering long pauses.
            _, previous = by_start.get(start, (0, ''))
            by_start[start] = min(start + 8000, end_ms), f'{previous} {text}'.strip()
    return _render_cues(by_start)


def _english_tracks(info: dict):
    for key, kind in [('subtitles', 'manual'), ('automatic_captions', 'automatic')]:
        tracks = info.get(key) or {}
        for lang in sorted(tracks, key=lambda code: (code not in {'en', 'en-orig'}, code)):
            if not re.fullmatch(r'en(?:-[a-zA-Z0-9]+)*', lang, re.I):
                continue
            for fmt in ('json3', 'srt', 'vtt'):
                for track in tracks[lang]:
                    url = track.get('url')
                    if not url or track.get('ext') != fmt:
                        continue
                    query = parse_qs(urlsplit(url).query, keep_blank_values=True)
                    if 'tlang' not in query and re.fullmatch(r'en(?:-[a-zA-Z0-9]+)*', query.get('lang', [lang])[0], re.I):
                        yield kind, url, fmt


def fetch_english_srt(url: str, request_overrides: dict | None = None) -> tuple[str, bytes]:
    """Request only the selected caption track, never the audio or video."""
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    options = {
        'noplaylist': True, 'skip_download': True, 'quiet': True, 'no_warnings': True,
        'logger': logging.Logger('videodl.subtitles', level=logging.CRITICAL),
        'socket_timeout': 15, 'extractor_retries': 1, 'cachedir': False,
        'js_runtimes': {'node': {}}, 'extractor_args': {'youtube': {'skip': ['translated_subs']}},
    }
    proxies = (request_overrides or {}).get('proxies') or {}
    if proxy := proxies.get('https') or proxies.get('http'):
        options['proxy'] = proxy
    with YoutubeDL(options) as client:
        try:
            info = client.extract_info(url, download=False)
        except DownloadError as error:
            if 'sign in' in str(error).lower():
                raise ValueError('YouTube requires sign-in to check captions. Import a signed-in browser export '
                                 'with --subs-only VIDEO --youtube-transcript FILE.') from error
            raise
        last_error = None
        for kind, track_url, fmt in _english_tracks(info):
            try:
                with client.urlopen(track_url) as response:
                    return kind, _srt(response.read(), fmt)
            except (ValueError, subprocess.CalledProcessError) as error:
                # Empty or malformed captions can still have a usable alternative format.
                last_error = error
        if last_error:
            raise ValueError('No readable English subtitle track returned.') from last_error
        raise ValueError('No original English subtitles available.')


def _find_export(folder: Path, url: str) -> Path | None:
    """Read only named transcript exports for the requested video."""
    video_id = parse_qs(urlsplit(url).query)['v'][0]
    if not re.fullmatch(r'[a-zA-Z0-9_-]{11}', video_id):
        raise ValueError('Invalid YouTube video ID.')
    candidates = [folder / f'{video_id}.txt', *sorted(folder.glob(f'youtube-{video_id}-*.txt'))]
    return next((p for p in candidates if not p.is_symlink() and p.is_file()), None)


def save_english_srt(video: Path, url: str, request_overrides: dict | None = None,
                     *, transcript: Path | None = None, transcript_dir: Path | None = None) -> str:
    """Save a same-stem UTF-8 SRT. Exclusive creation also works on exFAT."""
    if video.is_symlink() or video.name.startswith('._') or not video.is_file() or not video.stat().st_size:
        raise ValueError(f'Missing or invalid video: {video}')
    target = video.with_suffix('.srt')
    if target.is_symlink():
        raise ValueError(f'Refusing to write through a symlink: {target}')
    if target.exists():
        if target.is_file() and target.stat().st_size:
            return 'existing'
        raise FileExistsError(f'Check the existing subtitle path: {target}')
    if transcript is None and transcript_dir is not None:
        transcript = _find_export(transcript_dir, url)
    if transcript is not None:
        kind, data = 'YouTube transcript', _transcript_srt(transcript, video, url)
    else:
        kind, data = fetch_english_srt(url, request_overrides)
    with target.open('xb') as output:
        try:
            output.write(data)
            output.flush()
        except OSError:
            target.unlink(missing_ok=True)
            raise
    return kind
