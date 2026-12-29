"""Exercise batch retries against a local server that can interrupt a response."""
import errno
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
from yt_dlp import YoutubeDL

from videodl import videodl


class MediaHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        requested = self.headers.get('Range')
        self.server.requests.append((self.path, requested))
        data = self.server.media[self.path.split('?')[0]]
        offset = int(requested[6:-1]) if requested and not self.server.ignore_range else 0
        self.send_response(206 if offset else 200)
        if offset:
            start = offset + 1 if self.server.bad_range else offset
            self.send_header('Content-Range', f'bytes {start}-{len(data)-1}/{len(data)}')
        self.send_header('Content-Length', str(len(data) - offset))
        self.end_headers()
        if self.path == self.server.interrupt and self.server.failures:
            self.server.failures -= 1
            self.wfile.write(data[offset:offset + 65536])
        else:
            self.wfile.write(data[offset:])

    def do_POST(self):
        self.server.requests.append((self.path, None))
        self.send_error(429)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Requires FFmpeg and ffprobe')
class BatchResumeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.media = {}
        for name, source in [('video.mp4', 'testsrc2=size=320x180:rate=15'), ('audio.m4a', 'anoisesrc')]:
            file = Path(cls.temp.name) / name
            codec = ['-c:a', 'alac'] if name.endswith('m4a') else []
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', source, '-t', '4', *codec, str(file)], check=True)
            cls.media['/' + name] = file.read_bytes()

    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), MediaHandler)
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.server.media = self.media
        self.server.requests = []
        self.server.ignore_range = False
        self.server.bad_range = False
        self.server.interrupt = '/video.mp4'
        self.server.failures = 0
        self.url = f'http://127.0.0.1:{self.server.server_port}/video.mp4'
        self.runner = CliRunner()
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work.name)
        delay = patch('videodl.videodl.time.sleep')
        delay.start()
        self.addCleanup(delay.stop)

    def test_restarts_when_server_ignores_range(self):
        self.server.failures = 1
        self.server.ignore_range = True
        result = self.runner.invoke(videodl.VideoClientCMD, ['-i', json.dumps([self.url])])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.server.requests, [('/video.mp4', None), ('/video.mp4', 'bytes=65536-')])
        file = next(Path('videodl_outputs/batch').glob('*.mp4'))
        self.assertEqual(file.read_bytes(), self.media['/video.mp4'])

    def test_rejects_wrong_range_before_appending(self):
        self.server.failures = 1
        self.server.bad_range = True
        result = self.runner.invoke(videodl.VideoClientCMD, ['-i', json.dumps([self.url])])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.server.requests, [
            ('/video.mp4', None), ('/video.mp4', 'bytes=65536-'), ('/video.mp4', None),
        ])
        file = next(Path('videodl_outputs/batch').glob('*.mp4'))
        self.assertEqual(file.read_bytes(), self.media['/video.mp4'])

    def test_rate_limited_parser_is_skipped_for_the_rest_of_the_batch(self):
        class LimitedParser(videodl.BaseVideoClient):
            source = 'LimitedParser'

            def parsefromurl(self, url, request_overrides=None):
                self.post(url)
                return []

        urls = [self.url.replace('video.mp4', name) for name in ['one', 'two']]
        with patch.dict(videodl.CommonVideoClientBuilder.REGISTERED_MODULES, {'LimitedParser': LimitedParser}), \
                patch.object(videodl.WebMediaGrabber, 'isprobablydirectmedia', return_value=(False, None)), \
                patch.object(videodl.WebMediaGrabber, 'parsefromurl', return_value=[]):
            result = self.runner.invoke(videodl.VideoClientCMD, ['-i', json.dumps(urls), '-a', 'LimitedParser'])
        self.assertEqual(result.exit_code, 1, result.output)
        self.assertIn('2 failed', result.output)
        self.assertEqual(self.server.requests, [('/one', None)])

    def test_youtube_download_prepares_one_mp4_and_retries_only_missing_srt(self):
        url = 'https://www.youtube.com/watch?v=2BmkUa4Mv60'
        captions = {'events': [{'tStartMs': 400, 'dDurationMs': 1500, 'segs': [{'utf8': 'Repeat /ə/'}]}]}
        self.server.media = {**self.media, '/captions': json.dumps(captions).encode()}
        base = self.url.rsplit('/', 1)[0]

        def parse(client, url, request_overrides=None):
            out = Path(client.work_dir) / client.source
            return [videodl.VideoInfo(source=client.source, identifier='2BmkUa4Mv60', title='Lesson',
                                      save_path=str(out / 'Lesson.mp4'), audio_save_path=str(out / 'Lesson.m4a'),
                                      download_url=self.url, audio_download_url=base + '/audio.m4a')]

        for name, extra in [('Single', []), ('Playlist', ['--list-name', 'Test'])]:
            with self.subTest(name=name), patch.object(videodl.YouTubeVideoClient, 'parsefromurl', parse), \
                    patch.object(YoutubeDL, 'extract_info') as extract:
                extract.side_effect = [{}, {'subtitles': {'en': [{'ext': 'json3', 'url': base + '/captions'}]}}]
                args = ['-i', url, '-o', name, '-c', '{"YouTubeVideoClient":{"disable_print":true}}', *extra]
                self.server.requests.clear()
                out = self.runner.invoke(videodl.VideoClientCMD, args)
                self.assertEqual(out.exit_code, 0, out.output)
                self.assertIn('English subtitles failed', out.output)
                self.assertEqual(self.server.requests, [('/video.mp4', None), ('/audio.m4a', None)])
                folder = Path(name) / ('Test' if extra else 'YouTubeVideoClient')
                file = folder / 'Lesson.mp4'
                meta = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams',
                                                           '-of', 'json', str(file)]))
                video, audio = meta['streams']
                self.assertEqual((video['codec_name'], video['profile'], audio['codec_name']),
                                 ('h264', 'Main', 'aac'))
                self.assertTrue(videodl.BatchEntry(folder, url).complete)
                self.server.requests.clear()
                out = self.runner.invoke(videodl.VideoClientCMD, args)
                self.assertEqual(out.exit_code, 0, out.output)
                self.assertEqual(self.server.requests, [('/captions', None)])
                self.assertIn('Repeat /ə/', file.with_suffix('.srt').read_text(encoding='utf-8-sig'))
                self.assertEqual({f.name for f in folder.iterdir() if not f.name.startswith('.')},
                                 {'Lesson.mp4', 'Lesson.srt'})
                self.assertFalse(any(folder.rglob('*.part')))
                self.assertFalse(Path('videodl_outputs').exists())

    def test_resume_audio_on_next_invocation(self):
        self.server.interrupt = '/audio.m4a'
        self.server.failures = 3

        def split_tracks(client, url, request_overrides=None):
            folder = Path(client.work_dir) / client.source
            return [videodl.VideoInfo(source=client.source, title='Lesson', identifier='lesson',
                                      download_url=url, audio_download_url=url.replace('video.mp4', 'audio.m4a'),
                                      save_path=str(folder / 'Lesson.mp4'), audio_save_path=str(folder / 'Lesson.m4a'))]
        args = ['-i', json.dumps([self.url]), '-c', '{"WebMediaGrabber":{"disable_print":true}}']
        with patch.object(videodl.WebMediaGrabber, 'parsefromurl', split_tracks):
            failed = self.runner.invoke(videodl.VideoClientCMD, args)
            self.assertEqual(failed.exit_code, 1, failed.output)
            self.assertFalse(list(Path('videodl_outputs/batch').glob('*.mp4')))
            resumed = self.runner.invoke(videodl.VideoClientCMD, args)
            self.assertEqual(resumed.exit_code, 0, resumed.output)
            self.assertEqual(self.server.requests, [
                ('/video.mp4', None), ('/audio.m4a', None), ('/audio.m4a', 'bytes=65536-'),
                ('/audio.m4a', 'bytes=131072-'), ('/audio.m4a', 'bytes=196608-'),
            ])
            self.assertTrue(videodl.valid_media(Path('videodl_outputs/batch/Lesson.mp4'), audio=True))
            self.assertFalse(list(Path('videodl_outputs/batch').rglob('*.part')))
            self.server.requests.clear()
            skipped = self.runner.invoke(videodl.VideoClientCMD, args)
            self.assertIn('1 skipped', skipped.output)
            self.assertFalse(self.server.requests)

    def test_skip_by_url_and_recheck_truncated_output(self):
        urls = [self.url, self.url + '?episode=2']
        args = ['-i', json.dumps(urls)]
        result = self.runner.invoke(videodl.VideoClientCMD, args)
        self.assertEqual(result.exit_code, 0, result.output)
        self.server.requests.clear()
        result = self.runner.invoke(videodl.VideoClientCMD, ['-i', json.dumps(urls[::-1])])
        self.assertIn('2 skipped', result.output)
        self.assertFalse(self.server.requests)
        file = next(Path('videodl_outputs/batch').glob('*.mp4'))
        file.write_bytes(b'broken')
        result = self.runner.invoke(videodl.VideoClientCMD, args)
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(len(self.server.requests), 1)

    def test_reuse_across_lists_in_custom_output_root(self):
        args = ['-i', json.dumps([self.url]), '-c', '{"WebMediaGrabber":{"work_dir":"lessons"}}']
        first = self.runner.invoke(videodl.VideoClientCMD, [*args, '--list-name', 'first'])
        self.assertEqual(first.exit_code, 0, first.output)
        original = next(Path('lessons/first').glob('*.mp4'))
        self.server.requests.clear()

        second = self.runner.invoke(videodl.VideoClientCMD, [*args, '--list-name', 'second'])
        self.assertEqual(second.exit_code, 0, second.output)
        self.assertIn('0 downloaded, 1 reused, 0 skipped, 0 failed', second.output)
        linked = next(Path('lessons/second').glob('*.mp4'))
        try:
            test_link = original.with_suffix('.probe')
            test_link.hardlink_to(original)
        except OSError as error:
            self.assertIn(error.errno, {errno.ENOTSUP, errno.EPERM, errno.ENOSYS})
            self.assertEqual(linked.read_bytes(), original.read_bytes())
        else:
            test_link.unlink()
            self.assertTrue(linked.samefile(original))
        self.assertFalse(self.server.requests)

        original.unlink()
        again = self.runner.invoke(videodl.VideoClientCMD, [*args, '--list-name', 'second'])
        self.assertIn('1 skipped', again.output)
        self.assertEqual(linked.read_bytes(), self.media['/video.mp4'])
        self.assertFalse(self.server.requests)

    def test_playlist_reuse_uses_new_position_and_preserves_name_collisions(self):
        url = 'https://www.youtube.com/watch?v=LIZ78RwhSPc'
        old = Path('videodl_outputs/old')
        (old / '.videodl').mkdir(parents=True)
        original = old / '04-Old-title.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(Path(self.temp.name) / 'video.mp4'),
                        '-i', str(Path(self.temp.name) / 'audio.m4a'), '-c', 'copy', str(original)], check=True)
        entry = videodl.BatchEntry(old, url)
        entry.record('0', original)
        entry.finish(['0'])

        def playlist(client, playlist_id, request_overrides):
            client.playlist_items[url] = ('New title (lesson)', 4)
            return 'New list', [url]

        target = Path('videodl_outputs/New-list')
        target.mkdir()
        occupied = target / '01-New-title.mp4'
        occupied.write_bytes(b'other file')
        with patch.object(videodl.YouTubeVideoClient, 'parse_playlist', playlist), \
                patch('videodl.modules.utils.youtube_subtitles.fetch_english_srt',
                      return_value=('manual', b'English captions')), \
                patch.object(videodl.VideoClient, 'parsefromurl') as parse:
            result = self.runner.invoke(videodl.VideoClientCMD, ['-i', url + '&list=PL123'])
        self.assertEqual(result.exit_code, 0, result.output)
        parse.assert_not_called()
        self.assertEqual(occupied.read_bytes(), b'other file')
        # This older checkpoint has ALAC audio. Upgrade only the new list's copy.
        new = target / '01-New-title-1.mp4'
        self.assertFalse(new.samefile(original))
        for path, codec in [(original, 'alac'), (new, 'aac')]:
            sound = subprocess.check_output(['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                                             '-show_entries', 'stream=codec_name', '-of', 'csv=p=0',
                                             str(path)], text=True)
            self.assertEqual(sound.strip(), codec)
        self.assertEqual((target / '01-New-title-1.srt').read_bytes(), b'English captions')
        self.assertFalse(occupied.with_suffix('.srt').exists())
        self.assertTrue(videodl.BatchEntry(target, url).complete)

    def test_ignore_incomplete_and_changed_sibling_files(self):
        for name in ['partial', 'changed']:
            folder = Path('videodl_outputs') / name
            (folder / '.videodl').mkdir(parents=True)
            source = folder / 'video.mp4'
            source.write_bytes(self.media['/video.mp4'])
            entry = videodl.BatchEntry(folder, self.url)
            entry.record('0', source)
            if name == 'changed':
                entry.finish(['0'])
                source.write_bytes(b'truncated')

        result = self.runner.invoke(videodl.VideoClientCMD, ['-i', json.dumps([self.url])])
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn('1 downloaded, 0 reused', result.output)
        self.assertEqual(self.server.requests, [('/video.mp4', None)])
        downloaded = next(Path('videodl_outputs/batch').glob('*.mp4'))
        self.assertEqual(downloaded.read_bytes(), self.media['/video.mp4'])
