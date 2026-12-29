'''
Function:
    Implementation of VideoClient
Author:
    Zhenchao Jin
WeChat Official Account (微信公众号):
    Charles的皮卡丘
'''
import sys
import copy
import json
import re
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import click
import json_repair
import requests
from pathvalidate import is_valid_filename
if __name__ == '__main__':
    from __init__ import __version__
    from modules.sources import YouTubeVideoClient
    from modules.utils.resume import BatchEntry, valid_media
    from modules.utils.io import FileLock
    from modules import BuildVideoClient, BuildCommonVideoClient, LoggerHandle, VideoClientBuilder, CommonVideoClientBuilder, WebMediaGrabber, BaseVideoClient, VideoInfo, printfullline
else:
    from .__init__ import __version__
    from .modules.sources import YouTubeVideoClient
    from .modules.utils.resume import BatchEntry, valid_media
    from .modules.utils.io import FileLock
    from .modules import BuildVideoClient, BuildCommonVideoClient, LoggerHandle, VideoClientBuilder, CommonVideoClientBuilder, WebMediaGrabber, BaseVideoClient, VideoInfo, printfullline


'''BASIC_INFO'''
BASIC_INFO = '''Function: Video Downloader --- v%s
Author: Zhenchao Jin
WeChat Official Account (微信公众号): Charles的皮卡丘
Operation Help:
    Enter `r`: Reinitialize the program (i.e., return to the main menu).
    Enter `q`: Exit the program.
Video Save Path:
    %s (root dir is the current directory if using relative path).'''


'''VideoClient'''
class VideoClient():
    def __init__(self, allowed_video_sources: list = None, init_video_clients_cfg: dict = None, clients_threadings: dict = None, requests_overrides: dict = None, apply_common_video_clients_only: bool = False):
        # init
        self.logger_handle = LoggerHandle(); allowed_video_sources = list(set(allowed_video_sources or []))
        if not allowed_video_sources: allowed_video_sources = list(VideoClientBuilder.REGISTERED_MODULES.keys()) + list(CommonVideoClientBuilder.REGISTERED_MODULES.keys())
        allowed_video_sources = sorted(allowed_video_sources, key={v: i for i, v in enumerate(list(VideoClientBuilder.REGISTERED_MODULES.keys()) + list(CommonVideoClientBuilder.REGISTERED_MODULES.keys()))}.get)
        if apply_common_video_clients_only: allowed_video_sources = [s for s in allowed_video_sources if s in CommonVideoClientBuilder.REGISTERED_MODULES]
        init_video_clients_cfg, clients_threadings, requests_overrides = init_video_clients_cfg or {}, clients_threadings or {}, requests_overrides or {}
        # instance video_clients (lazy instance to speed up parsing)
        default_video_client_cfg = dict(
            auto_set_proxies=False, random_update_ua=False, max_retries=5, maintain_session=False, logger_handle=self.logger_handle, disable_print=False, 
            work_dir='videodl_outputs', freeproxy_settings=None, default_search_cookies={}, default_download_cookies={}, default_parse_cookies={}
        )
        self.video_clients, self.work_dirs = dict(), dict()
        for vc_name in allowed_video_sources:
            if vc_name not in VideoClientBuilder.REGISTERED_MODULES: continue
            (per_default_video_client_cfg := copy.deepcopy(default_video_client_cfg))['type'] = vc_name
            if vc_name in init_video_clients_cfg: per_default_video_client_cfg.update(init_video_clients_cfg[vc_name])
            self.work_dirs[vc_name] = per_default_video_client_cfg['work_dir']
            self.video_clients[vc_name] = {'cfg': per_default_video_client_cfg, 'cls': VideoClientBuilder.REGISTERED_MODULES[vc_name]}
        # instance common_video_clients (lazy instance to speed up parsing)
        self.common_video_clients = dict()
        for cvc_name in allowed_video_sources:
            if cvc_name not in CommonVideoClientBuilder.REGISTERED_MODULES: continue
            (per_default_video_client_cfg := copy.deepcopy(default_video_client_cfg))['type'] = cvc_name
            if cvc_name in init_video_clients_cfg: per_default_video_client_cfg.update(init_video_clients_cfg[cvc_name])
            self.work_dirs[cvc_name] = per_default_video_client_cfg['work_dir']
            self.common_video_clients[cvc_name] = {'cfg': per_default_video_client_cfg, 'cls': CommonVideoClientBuilder.REGISTERED_MODULES[cvc_name]}
        # WebMediaGrabber
        init_web_media_grabber = copy.deepcopy(default_video_client_cfg)
        if 'WebMediaGrabber' in init_video_clients_cfg: init_web_media_grabber.update(init_video_clients_cfg['WebMediaGrabber'])
        self.web_media_grabber = WebMediaGrabber(**init_web_media_grabber)
        # set attributes
        self.clients_threadings = clients_threadings
        self.requests_overrides = requests_overrides
        self.allowed_video_sources = allowed_video_sources
        self.apply_common_video_clients_only = apply_common_video_clients_only
        self.rate_limited_sources: set[str] | None = None
    '''printbasicinfo'''
    def printbasicinfo(self):
        printfullline(ch='-')
        print(BASIC_INFO % (__version__, ', '.join([f'"{v} for {k}"' for k, v in self.work_dirs.items()])))
        printfullline(ch='-')
    '''startparseurlcmdui'''
    def startparseurlcmdui(self):
        while True:
            self.printbasicinfo()
            # process user inputs
            user_input = self.processinputs('Please enter video url for downloading: ')
            # parse and download
            video_infos = self.parsefromurl(url=user_input)
            self.download(video_infos=video_infos)
    '''parsefromurl'''
    def parsefromurl(self, url: str) -> list[VideoInfo]:
        video_infos: list[VideoInfo] = []
        # direct media link
        if self.web_media_grabber.isprobablydirectmedia(url, self.requests_overrides.get(self.web_media_grabber.source, {}))[0]: return self.web_media_grabber.parsefromurl(url, self.requests_overrides.get(self.web_media_grabber.source, {}))
        # platform-specific clients
        if not self.apply_common_video_clients_only:
            for vc_name in list(self.video_clients.keys()):
                if self.rate_limited_sources and vc_name in self.rate_limited_sources:
                    continue
                video_client: BaseVideoClient | dict[str, BaseVideoClient] = self.video_clients[vc_name]
                if not (video_client['cls'].belongto(url) if isinstance(video_client, dict) else video_client.belongto(url)): continue
                if isinstance(video_client, dict): self.video_clients[vc_name] = BuildVideoClient(module_cfg=video_client['cfg'])
                video_client: BaseVideoClient | dict[str, BaseVideoClient] = self.video_clients[vc_name]
                try:
                    video_infos = video_client.parsefromurl(url, request_overrides=self.requests_overrides.get(vc_name, {}))
                    if any(video_info.with_valid_download_url for video_info in (video_infos or [])): break
                except:
                    video_infos = []
                if self.rate_limited_sources is not None and video_client.rate_limited:
                    self.rate_limited_sources.add(vc_name)
        # generic parsers
        if not any(video_info.with_valid_download_url for video_info in (video_infos or [])):
            for cvc_name in list(self.common_video_clients.keys()):
                if self.rate_limited_sources and cvc_name in self.rate_limited_sources:
                    continue
                common_video_client: BaseVideoClient | dict[str, BaseVideoClient] = self.common_video_clients[cvc_name]
                if isinstance(common_video_client, dict): self.common_video_clients[cvc_name] = BuildCommonVideoClient(module_cfg=common_video_client['cfg'])
                common_video_client: BaseVideoClient | dict[str, BaseVideoClient] = self.common_video_clients[cvc_name]
                try:
                    video_infos = common_video_client.parsefromurl(url, request_overrides=self.requests_overrides.get(cvc_name, {}))
                    if any(video_info.with_valid_download_url for video_info in (video_infos or [])): break
                except:
                    video_infos = []
                if self.rate_limited_sources is not None and common_video_client.rate_limited:
                    self.rate_limited_sources.add(cvc_name)
        # no results found, try web_media_grabber
        if not video_infos: video_infos = self.web_media_grabber.parsefromurl(url, self.requests_overrides.get(self.web_media_grabber.source, {}))
        # return
        return video_infos
    '''download'''
    def download(self, video_infos: list[VideoInfo]) -> list[VideoInfo]:
        classified_video_infos: dict[str, list[VideoInfo]] = {}; downloaded_video_infos: list[VideoInfo] = []
        for video_info in video_infos:
            if video_info.source in classified_video_infos: classified_video_infos[video_info.source].append(video_info)
            else: classified_video_infos[video_info.source] = [video_info]
        for source, source_video_infos in classified_video_infos.items():
            if source in (self.web_media_grabber.source,): downloaded_video_infos.extend(self.web_media_grabber.download(video_infos=source_video_infos, num_threadings=self.clients_threadings.get(source, 5), request_overrides=self.requests_overrides.get(source, {})))
            elif source in self.video_clients:
                if isinstance(self.video_clients[source], dict): self.video_clients[source] = BuildVideoClient(module_cfg=self.video_clients[source]['cfg'])
                video_client: BaseVideoClient | dict[str, BaseVideoClient] = self.video_clients[source]
                downloaded_video_infos.extend(video_client.download(video_infos=source_video_infos, num_threadings=self.clients_threadings.get(source, 5), request_overrides=self.requests_overrides.get(source, {})))
            else:
                if isinstance(self.common_video_clients[source], dict): self.common_video_clients[source] = BuildCommonVideoClient(module_cfg=self.common_video_clients[source]['cfg'])
                common_video_client: BaseVideoClient | dict[str, BaseVideoClient] = self.common_video_clients[source]
                downloaded_video_infos.extend(common_video_client.download(video_infos=source_video_infos, num_threadings=self.clients_threadings.get(source, 5), request_overrides=self.requests_overrides.get(source, {})))
        return downloaded_video_infos
    '''processinputs'''
    def processinputs(self, input_tip='', prefix: str = '\n', restart_ui: str = 'startparseurlcmdui'):
        # accept user inputs
        user_input = input(prefix + input_tip)
        # quit
        if user_input.lower() == 'q': self.logger_handle.info('Goodbye — thanks for using videodl; come back anytime!'); sys.exit()
        # restart
        elif user_input.lower() == 'r': getattr(self, restart_ui)()
        # common inputs
        else: return user_input
    '''str'''
    def __str__(self):
        return 'Welcome to use videodl!\nYou can visit https://github.com/CharlesPikachu/videodl for more details.'


def _batch_input(inputs: tuple[str, ...], list_name: str | None) -> tuple[list[str], str] | None:
    """Return the URLs and folder name, or None for a regular single URL."""
    urls = list(inputs)
    if len(inputs) == 1:
        value = inputs[0].strip()
        if value.startswith('['):
            urls = json.loads(value)
        elif '://' not in value and (Path(value).suffix.lower() in {'.txt', '.list', '.json'} or Path(value).is_file()):
            path = Path(value)
            text = path.read_text(encoding='utf-8-sig')
            if list_name is None:
                list_name = path.stem
            if path.suffix.lower() == '.json' or text.lstrip().startswith('['):
                urls = json.loads(text)
            else:
                urls = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith('#')]
        elif list_name is None:
            return None
    return urls, list_name if list_name is not None else 'batch'


def _batch_stem(name: str, fallback: str, *, prefix: str = '', suffix: str = '') -> str:
    """Keep the entire stem, including numbering and collision suffixes, within 30 characters."""
    parts = []
    depth = 0
    for char in name:
        if char in '(（':
            depth += 1
        elif char in ')）':
            depth = max(0, depth - 1)
        elif not depth:
            parts.append(char)
    title = re.sub(r'[\W_]+', '-', ''.join(parts)).strip('-') or fallback
    limit = 30 - len(prefix) - len(suffix)
    return prefix + title[:limit].rstrip('-') + suffix


def _batch_folder_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip() or name.strip() in {'.', '..'} or re.search(r'[/\\\x00]', name):
        raise ValueError('The list name must be a single valid folder name.')
    return _batch_stem(name, 'batch')


def _batch_video_name(source: Path, prefix: str = '', collision: int = 0) -> str:
    extension = source.suffix if re.fullmatch(r'\.[a-zA-Z0-9]+', source.suffix) else ''
    title = source.stem if extension else source.name
    suffix = f'-{collision}' if collision else ''
    stem = _batch_stem(title, 'video', prefix=prefix, suffix=suffix)
    return stem + extension


def _publish_video(source: Path, folder: Path, prefix: str = '', *, name: Path | None = None) -> Path:
    """Publish a finished file without overwriting a concurrent or earlier download."""
    if not source.is_file() or not source.stat().st_size:
        raise OSError(f'Missing or empty output: {source.name}')
    collision = 0
    while True:
        destination = folder / _batch_video_name(name or source, prefix, collision)
        try:
            destination.hardlink_to(source)
            return destination
        except FileExistsError:
            if not destination.is_symlink() and destination.is_file() and destination.samefile(source):
                return destination
            collision += 1


def _adopt_old_file(entry: BatchEntry, url: str, prefix: str, metadata: tuple[str, int | None] | None) -> bool:
    """Recognize files created before batch checkpoints were introduced."""
    if entry.files:
        return False
    if metadata:
        title, duration = metadata
        if not title or not duration:
            return False
        name = _batch_video_name(Path(f'{title}.mp4'), prefix)
    elif WebMediaGrabber.guessextfromurl(url):
        name = _batch_video_name(Path(WebMediaGrabber.hashedfilename(url)), prefix)
        duration = None
    else:
        return False
    path = entry.folder / name
    if not valid_media(path, audio=bool(metadata), duration=duration):
        return False
    entry.record('0', path)
    entry.finish(['0'])
    return True


def _reuse_batch_url(entry: BatchEntry, prefix: str, metadata: tuple[str, int | None] | None) -> bool:
    """Link all outputs of a completed URL, keeping the destination list's numbering."""
    for previous in entry.completed_siblings():
        keys = list(previous.files)
        if '0' not in keys or not entry.files.keys() <= previous.files.keys():
            continue
        for key in keys:
            if entry.has_file(key):
                continue
            source = previous.folder / previous.files[key]['name']
            name = source
            if metadata and len(keys) == 1 and metadata[0]:
                name = Path(metadata[0].replace('/', '-') + source.suffix)
            elif prefix:
                name = Path(re.sub(r'^\d{2,}-', '', source.name))
            try:
                if metadata and shutil.which('ffprobe') and not valid_media(source, audio=True, duration=metadata[1]):
                    break
                destination = _publish_video(source, entry.folder, prefix, name=name)
            except OSError:
                # The source may have disappeared or be on a different filesystem.
                break
            entry.record(key, destination)
        else:
            entry.finish(keys)
            return True
    return False


def _download_batch_item(client: VideoClient, entry: BatchEntry, info: VideoInfo, key: str,
                         prefix: str, duration: int | None) -> None:
    if entry.has_file(key):
        return
    info.resume_dir = str(entry.partial / key)
    if not sys.stdout.isatty() and info.enable_nm3u8dlre is None:
        info.enable_nm3u8dlre = False
    downloaded = client.download([info])
    if not downloaded:
        raise OSError('Download failed.')
    source = Path(downloaded[0].save_path)
    if (info.with_valid_audio_download_url or duration) and shutil.which('ffprobe'):
        if not valid_media(source, audio=info.with_valid_audio_download_url, duration=duration):
            raise OSError('The file failed audio/video verification.')
    entry.record(key, _publish_video(source, entry.folder, prefix))


def _download_batch_url(client: VideoClient, url: str, entry: BatchEntry, prefix: str,
                        duration: int | None) -> None:
    infos = []
    for attempt in range(3):
        try:
            if not infos:
                infos = [info for info in client.parsefromurl(url) if info.with_valid_download_url]
            if not infos:
                raise OSError('No downloadable videos found.')
            keys = [str(index) for index in range(len(infos))]
            for key, info in zip(keys, infos):
                _download_batch_item(client, entry, info, key, prefix, duration)
            entry.finish(keys)
            return
        except OSError as error:
            if attempt == 2:
                raise
            delay = 2 ** attempt
            if isinstance(error, requests.HTTPError) and error.response is not None:
                status = error.response.status_code
                if status in {401, 403, 404, 410}:
                    infos = []  # Refresh expired media URLs while retaining the completed tracks.
                if status == 429:
                    retry_after = error.response.headers.get('Retry-After', '')
                    if not retry_after.isdigit() or int(retry_after) > 60:
                        raise
                    delay = max(delay, int(retry_after))
            click.echo(f'Retrying ({attempt + 1}/2) in {delay}s: {error}', err=True)
            time.sleep(delay)


def download_batch(urls: list[str], list_name: str = 'batch', *, numbered: bool = False,
                   playlist_items: dict[str, tuple[str, int | None]] | None = None, **client_options) -> list[str]:
    """Download a named list and return the URLs that failed, in input order."""
    if not isinstance(urls, list) or not urls or not all(isinstance(url, str) and url.strip() for url in urls):
        raise ValueError('Expected a non-empty list of URL strings.')
    list_name = _batch_folder_name(list_name)
    if not is_valid_filename(list_name):
        raise ValueError('The list name must be a single valid folder name.')
    configs = client_options.pop('init_video_clients_cfg', None) or {}
    roots = {Path(cfg['work_dir']) for cfg in configs.values() if 'work_dir' in cfg}
    if len(roots) > 1:
        raise ValueError('A batch requires a shared work_dir for all sources.')
    root = next(iter(roots), Path('videodl_outputs'))
    folder = root / list_name
    if folder.is_symlink() or (folder / '.videodl').is_symlink() or (root / '.videodl').is_symlink():
        raise ValueError('The list folder must not be a symbolic link.')
    folder.mkdir(parents=True, exist_ok=True)
    sources = [*VideoClientBuilder.REGISTERED_MODULES, *CommonVideoClientBuilder.REGISTERED_MODULES, WebMediaGrabber.source]
    failed = []
    skipped = 0
    reused = 0
    rate_limited_sources = set()
    playlist_items = playlist_items or {}
    width = max(2, len(str(len(urls))))
    for index, url in enumerate(urls, 1):
        url = url.strip()
        prefix = f'{index:0{width}d}-' if numbered else ''
        click.echo(f'[{index}/{len(urls)}] {url}')
        try:
            parsed = urlsplit(url)
            if parsed.scheme not in {'http', 'https'} or not parsed.hostname or any(ch.isspace() for ch in url):
                raise ValueError('Invalid HTTP(S) URL.')
            with FileLock(folder / '.videodl' / 'batch.lock'):
                entry = BatchEntry(folder, url)
                metadata = playlist_items.get(url)
                if entry.complete or _adopt_old_file(entry, url, prefix, metadata):
                    skipped += 1
                    click.echo('Already downloaded. Skipping.')
                    continue
                # Concurrent lists must check for a completed copy after the first transfer finishes.
                with FileLock(root / '.videodl' / entry.state.with_suffix('.lock').name):
                    if _reuse_batch_url(entry, prefix, metadata):
                        reused += 1
                        click.echo('Reused from another list via hard link.')
                        continue
                    with TemporaryDirectory(dir=folder) as work_dir:
                        staging = {name: {'max_retries': 1, **configs.get(name, {}), 'work_dir': work_dir} for name in sources}
                        client = VideoClient(init_video_clients_cfg=staging, **client_options)
                        client.rate_limited_sources = rate_limited_sources
                        _download_batch_url(client, url, entry, prefix, metadata[1] if metadata else None)
        except Exception as error:
            failed.append(url)
            click.echo(f'[{index}/{len(urls)}] Failed: {error}', err=True)
    downloaded = len(urls) - len(failed) - skipped - reused
    click.echo(f'Batch {folder}: {downloaded} downloaded, {reused} reused, {skipped} skipped, {len(failed)} failed.')
    return failed


'''VideoClientCMD'''
@click.command()
@click.version_option(version=__version__)
@click.option('-i', '--index-url', '--index_url', multiple=True, help='Video or YouTube playlist URL, URL list file or JSON array. Repeat -i for multiple URLs. Omit for interactive mode.')
@click.option('--list-name', help='Batch folder name. Defaults to the playlist title, list file stem or "batch".')
@click.option('-a', '--allowed-video-sources', '--allowed_video_sources', default=None, help='Platforms to search. Separate multiple platforms with "," (e.g., "AcFunVideoClient,PipixVideoClient"). If not specified, videodl will search all supported platforms globally and use the first one that can download the video url.', type=str, show_default=True)
@click.option('-c', '--init-video-clients-cfg', '--init_video_clients_cfg', default=None, help='Config such as `work_dir` for each video client as a JSON string.', type=str, show_default=True)
@click.option('-r', '--requests-overrides', '--requests_overrides', default=None, help='Requests.get kwargs such as `headers` and `proxies` for each video client as a JSON string.', type=str, show_default=True)
@click.option('-t', '--clients-threadings', '--clients_threadings', default=None, help='Number of threads used for each video client as a JSON string.', type=str, show_default=True)
@click.option('-g', '--apply-common-video-clients-only', '--apply_common_video_clients_only', is_flag=True, default=False, help='Only apply common video clients.', show_default=True)
def VideoClientCMD(index_url: tuple[str, ...], allowed_video_sources: str, init_video_clients_cfg: str, requests_overrides: str, clients_threadings: str, apply_common_video_clients_only: bool, list_name: str = None):
    # load settings
    safe_load_func = lambda s: (json_repair.loads(s) or {}) if s else {}
    allowed_video_sources = [s.strip() for s in allowed_video_sources.strip().split(',')] if allowed_video_sources else []
    init_video_clients_cfg = safe_load_func(init_video_clients_cfg); requests_overrides = safe_load_func(requests_overrides); clients_threadings = safe_load_func(clients_threadings)
    client_options = dict(allowed_video_sources=allowed_video_sources, init_video_clients_cfg=init_video_clients_cfg,
                          clients_threadings=clients_threadings, requests_overrides=requests_overrides,
                          apply_common_video_clients_only=apply_common_video_clients_only)
    if not index_url:
        if list_name is not None:
            raise click.UsageError('--list-name requires -i.')
        VideoClient(**client_options).startparseurlcmdui()
        return
    try:
        playlist_id = YouTubeVideoClient.playlist_id(index_url[0]) if len(index_url) == 1 else None
        if playlist_id:
            source = YouTubeVideoClient.source
            youtube = YouTubeVideoClient(**init_video_clients_cfg.get(source, {}))
            title, urls = youtube.parse_playlist(playlist_id, requests_overrides.get(source))
            click.echo(f'{title}: {len(urls)} videos')
            batch = urls, title if list_name is None else list_name
        else:
            batch = _batch_input(index_url, list_name)
        if batch is not None:
            urls, name = batch
            if download_batch(urls, name, numbered=bool(playlist_id),
                              playlist_items=youtube.playlist_items if playlist_id else None, **client_options):
                raise click.exceptions.Exit(1)
            return
    except (ValueError, OSError) as error:
        raise click.ClickException(str(error)) from error
    video_client = VideoClient(**client_options)
    print(video_client)
    video_client.download(video_infos=video_client.parsefromurl(url=index_url[0]))


'''tests'''
if __name__ == '__main__':
    music_client = VideoClient(apply_common_video_clients_only=True)
    music_client.startparseurlcmdui()
