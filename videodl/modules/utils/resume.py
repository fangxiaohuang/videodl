"""Persistent batch downloads and HTTP range requests."""
import errno
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from requests.structures import CaseInsensitiveDict


def link_or_copy(source: Path, destination: Path) -> None:
    """Keep normal hard links on supported volumes and copy safely on exFAT."""
    try:
        destination.hardlink_to(source)
        return
    except OSError as error:
        if error.errno not in {errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.ENOSYS, errno.EINVAL}:
            raise
    with TemporaryDirectory(dir=destination.parent, prefix='.videodl-copy-') as folder:
        staged = Path(folder) / 'copy'
        shutil.copyfile(source, staged)
        if staged.stat().st_size != source.stat().st_size:
            raise OSError(f'Incomplete copy of {source.name}')
        destination.touch(exist_ok=False)
        try:
            staged.replace(destination)
        except OSError:
            destination.unlink(missing_ok=True)
            raise


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    temp.replace(path)


def _ignore_disappeared_file(func, path, error):
    # On macOS removing a file from exFAT may implicitly remove its ._ companion.
    if not isinstance(error, FileNotFoundError):
        raise error


class BatchEntry:
    """Associate completed files and unfinished tracks with the original URL."""
    def __init__(self, folder: Path, url: str):
        self.folder = folder
        self.url = url
        key = hashlib.sha256(url.encode()).hexdigest()
        self.state = folder / '.videodl' / f'{key}.json'
        self.partial = self.state.with_suffix('')
        self.data = _read(self.state)
        if not isinstance(self.data, dict):
            self.data = {}
        self.files = self.data.get('files', {})
        if not isinstance(self.files, dict):
            self.files = {}
        self.data['files'] = self.files

    def has_file(self, key: str, *, check_mtime: bool = True) -> bool:
        record = self.files.get(key)
        if not isinstance(record, dict):
            return False
        name = record.get('name')
        if not isinstance(name, str) or Path(name).name != name:
            return False
        path = self.folder / name
        if path.is_symlink() or not path.is_file():
            return False
        stat = path.stat()
        return (stat.st_size > 0 and stat.st_size == record.get('size')
                and (not check_mtime or stat.st_mtime_ns == record.get('mtime')))

    @property
    def complete(self) -> bool:
        return bool(self.data.get('complete') is True and self.files and all(self.has_file(key) for key in self.files))

    def completed_siblings(self):
        """Find complete records for the original URL in other lists under the same output root."""
        for folder in self.folder.parent.iterdir():
            if folder == self.folder or folder.name.startswith('.') or folder.is_symlink() or not folder.is_dir():
                continue
            state = folder / '.videodl' / self.state.name
            try:
                if state.parent.is_symlink() or state.is_symlink() or not state.is_file():
                    continue
                previous = BatchEntry(folder, self.url)
                if previous.complete:
                    yield previous
            except OSError:
                # A list may be removed or become inaccessible while scanning.
                continue

    def record(self, key: str, path: Path, *, projector_ready: bool = False) -> None:
        stat = path.stat()
        self.files[key] = {'name': path.name, 'size': stat.st_size, 'mtime': stat.st_mtime_ns}
        if projector_ready:
            self.files[key]['projector_ready'] = True
        self.data['complete'] = False
        _write(self.state, self.data)

    def finish(self, keys: list[str]) -> None:
        self.data['files'] = {key: self.files[key] for key in keys}
        self.data['complete'] = True
        _write(self.state, self.data)
        if self.partial.exists():
            if sys.version_info >= (3, 12):
                shutil.rmtree(self.partial, onexc=_ignore_disappeared_file)
            else:
                shutil.rmtree(self.partial, onerror=lambda f, p, exc: _ignore_disappeared_file(f, p, exc[1]))


def valid_media(path: Path, *, audio: bool = False, duration: int | None = None) -> bool:
    """Check both the container and the readable packets of an existing video."""
    if not path.is_file() or path.is_symlink() or not path.stat().st_size or not shutil.which('ffprobe'):
        return False
    probe = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=codec_type,duration:format=duration',
                            '-of', 'json', str(path)], capture_output=True, text=True)
    if probe.returncode or probe.stderr:
        return False
    data = json.loads(probe.stdout)
    tracks = {stream['codec_type']: stream for stream in data.get('streams', [])}
    if 'video' not in tracks or (audio and 'audio' not in tracks):
        return False
    if duration:
        for track in ('video', 'audio'):
            if track not in tracks:
                continue
            length = tracks.get(track, {}).get('duration', data.get('format', {}).get('duration'))
            if not length or length == 'N/A' or abs(float(length) - duration) > 3:
                return False
    if not shutil.which('ffmpeg'):
        return True
    result = subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-xerror', '-i', str(path),
                             '-map', '0:v:0', '-map', '0:a:0?', '-c', 'copy', '-f', 'null', '-'],
                            capture_output=True)
    return not result.returncode and not result.stderr


def _range_size(response, offset: int, state: dict) -> int | None:
    length = int(response.headers.get('Content-Length') or 0)
    if response.status_code == 200:
        return length or None
    match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', response.headers.get('Content-Range', ''))
    if response.status_code != 206 or not match:
        raise OSError('Invalid HTTP range response.')
    start, end, total = map(int, match.groups())
    if start != offset or end < start or end >= total or (length and length != end - start + 1):
        raise OSError('Unexpected HTTP range.')
    if offset and state.get('total') and state['total'] != total:
        raise OSError('Remote file size changed.')
    return total


def download_track(session, url: str, destination: Path, resume_dir: Path, track: str,
                   options: dict, progress, chunk_size: int) -> None:
    """Keep raw tracks separate from the temporary files used for muxing."""
    resume_dir.mkdir(parents=True, exist_ok=True)
    part = resume_dir / f'{track}.part'
    metadata = part.with_suffix('.json')
    state = _read(metadata)
    offset = part.stat().st_size if part.exists() else 0
    if offset and state.get('complete') and offset == state.get('total'):
        link_or_copy(part, destination)
        return
    if not state or (state.get('total') and offset > state['total']):
        offset = 0
    options = dict(options)
    headers = CaseInsensitiveDict(options.pop('headers', {}))
    headers.pop('Range', None)
    headers.pop('If-Range', None)
    headers['Accept-Encoding'] = 'identity'
    if offset:
        headers['Range'] = f'bytes={offset}-'
        if state.get('validator'):
            headers['If-Range'] = state['validator']
    options.setdefault('timeout', (15, 90))
    options['stream'] = True
    with session.get(url, headers=dict(headers), **options) as response:
        if response.status_code == 416 and offset:
            metadata.unlink(missing_ok=True)
        response.raise_for_status()
        if response.headers.get('Content-Type', '').lower().startswith(('text/html', 'application/json')):
            raise OSError('The media URL returned a page instead of a file.')
        if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
            raise OSError('Cannot resume an encoded media response.')
        validator = response.headers.get('ETag', '')
        if not validator or validator.startswith('W/'):
            validator = response.headers.get('Last-Modified')
        try:
            total = _range_size(response, offset, state)
            if (offset and response.status_code == 206 and state.get('validator')
                    and validator and validator != state['validator']):
                raise OSError('Remote file changed.')
        except OSError:
            metadata.unlink(missing_ok=True)
            raise
        if response.status_code == 200:
            # The server ignored Range or changed the resource. Restart this track only.
            offset = 0
        task = progress.add_task(track, total=total, completed=offset, kind='download')
        with part.open('ab' if offset else 'wb') as output:
            _write(metadata, {'total': total, 'validator': validator, 'complete': False})
            for chunk in response.iter_content(chunk_size=min(chunk_size, 64 * 1024)):
                if chunk:
                    output.write(chunk)
                    progress.update(task, advance=len(chunk))
    size = part.stat().st_size
    if not size or (total is not None and size != total):
        raise OSError(f'Incomplete {track}: {size}/{total} bytes.')
    _write(metadata, {'total': size, 'complete': True})
    link_or_copy(part, destination)
