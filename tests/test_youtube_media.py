"""Offline tests for projector-friendly downloads and separate English subtitles."""
import errno
import io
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
from yt_dlp.utils import DownloadError

from videodl import videodl
from videodl.modules.utils.youtube_media import codec_rank, compatible_mp4, watch_url
from videodl.modules.utils.youtube_subtitles import _srt, fetch_english_srt


URL = 'https://www.youtube.com/watch?v=2BmkUa4Mv60'
SHORT = 'https://youtu.be/2BmkUa4Mv60?t=3'
CAPTIONS = json.dumps({'events': [
    {'id': 1, 'tStartMs': 0},
    {'tStartMs': 1250, 'dDurationMs': 5000, 'segs': [{'utf8': 'First'}, {'utf8': ' &amp; second.'}]},
    {'tStartMs': 2200, 'dDurationMs': 1, 'segs': [{'utf8': '\n'}]},
    {'tStartMs': 3123, 'dDurationMs': 1300, 'segs': [{'utf8': 'Schwa /ə/'}]},
]}).encode()
SRT = ('1\r\n00:00:01,250 --> 00:00:03,123\r\nFirst & second.\r\n\r\n'
       '2\r\n00:00:03,123 --> 00:00:04,423\r\nSchwa /ə/\r\n\r\n').encode('utf-8-sig')


def track(name):
    return [{'ext': 'json3', 'url': 'https://www.youtube.com/api/timedtext?' + name}]


class CaptionTests(unittest.TestCase):
    def test_canonical_video_url(self):
        self.assertEqual(watch_url(SHORT), URL)
        self.assertEqual(watch_url(URL + '&list=PL123'), URL)
        self.assertEqual(watch_url('https://m.youtube.com/shorts/2BmkUa4Mv60'), URL)
        for other in ['https://notyoutube.com/watch?v=2BmkUa4Mv60', URL + 'x', 'https://example.org/file.mp4']:
            self.assertIsNone(watch_url(other))

    def test_manual_english_precedes_automatic_and_preserves_ipa(self):
        with patch('yt_dlp.YoutubeDL') as factory:
            client = factory.return_value.__enter__.return_value
            client.extract_info.return_value = {
                'subtitles': {'zh': track('lang=zh'), 'en-GB': track('lang=en-GB')},
                'automatic_captions': {'en': track('lang=en')},
            }
            client.urlopen.return_value = io.BytesIO(CAPTIONS)
            self.assertEqual(fetch_english_srt(URL, {'proxies': {'https': 'http://localhost:1234'}}),
                             ('manual', SRT))
            self.assertTrue(factory.call_args.args[0]['skip_download'])
            self.assertEqual(factory.call_args.args[0]['proxy'], 'http://localhost:1234')
            client.extract_info.assert_called_once_with(URL, download=False)
            client.urlopen.assert_called_once_with(track('lang=en-GB')[0]['url'])

    def test_automatic_english_only_and_unavailable(self):
        with patch('yt_dlp.YoutubeDL') as factory:
            client = factory.return_value.__enter__.return_value
            client.extract_info.return_value = {
                'subtitles': {'de': track('lang=de')},
                'automatic_captions': {'en': track('lang=fr&tlang=en'), 'en-orig': track('lang=en')},
            }
            client.urlopen.return_value = io.BytesIO(CAPTIONS)
            self.assertEqual(fetch_english_srt(URL), ('automatic', SRT))
            client.urlopen.assert_called_once_with(track('lang=en')[0]['url'])
            del client.extract_info.return_value['automatic_captions']['en-orig']
            with self.assertRaisesRegex(ValueError, 'No original English'):
                fetch_english_srt(URL)
            client.extract_info.side_effect = DownloadError('Sign in to confirm')
            with self.assertRaisesRegex(ValueError, 'requires sign-in'):
                fetch_english_srt(URL)
            self.assertEqual(client.urlopen.call_count, 1)

    def test_invalid_caption_response_never_becomes_an_empty_srt(self):
        for data in [b'{}', b'<html>error</html>', b'{"events":[{"segs":[]}]}']:
            with self.assertRaises(ValueError):
                _srt(data)

    def test_invalid_manual_response_can_fall_back_to_untranslated_english(self):
        with patch('yt_dlp.YoutubeDL') as factory:
            client = factory.return_value.__enter__.return_value
            client.extract_info.return_value = {
                'subtitles': {'en': track('lang=en')},
                'automatic_captions': {'en': track('lang=fr'), 'en-orig': track('lang=en&kind=asr')},
            }
            client.urlopen.side_effect = [io.BytesIO(b''), io.BytesIO(CAPTIONS)]
            self.assertEqual(fetch_english_srt(URL), ('automatic', SRT))
            self.assertEqual(client.urlopen.call_args.args[0], track('lang=en&kind=asr')[0]['url'])

    def test_long_lines_and_simultaneous_cues(self):
        data = json.dumps({'events': [
            {'tStartMs': 3600100, 'dDurationMs': 3000, 'segs': [{'utf8': 'Here are some words to practice.'}]},
            {'tStartMs': 3600100, 'dDurationMs': 1500, 'segs': [{'utf8': 'Repeat the sounds.'}]},
        ]}).encode()
        text = _srt(data).decode('utf-8-sig')
        self.assertIn('01:00:00,100 --> 01:00:03,100', text)
        self.assertIn('practice. Repeat\r\nthe sounds.', text)

    def test_prefer_codecs_over_container(self):
        self.assertGreater(codec_rank({'mimeType': 'video/mp4; codecs="avc1.640028"'}),
                           codec_rank({'ext': 'mp4'}))
        for codec in ['av01', 'vp09', 'AV1', 'VP9']:
            self.assertGreater(codec_rank({'ext': 'mp4'}), codec_rank({'ext': 'mp4', 'vcodec': codec}))
        self.assertGreater(codec_rank({'codec': 'mp4a.40.2'}, audio=True),
                           codec_rank({'ext': 'mp4', 'acodec': 'opus'}, audio=True))


class SubtitleCommandTests(unittest.TestCase):
    def setUp(self):
        self.runner = CliRunner()
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work.name)
        self.fetch = patch('videodl.modules.utils.youtube_subtitles.fetch_english_srt',
                           return_value=('manual', SRT))
        self.captions = self.fetch.start()
        self.addCleanup(self.fetch.stop)

    def run_cli(self, *args, code=0):
        result = self.runner.invoke(videodl.VideoClientCMD, args)
        self.assertEqual(result.exit_code, code, f'{result.output}\n{result.exception}')
        return result.output

    def test_single_file_no_media_requests_or_overwrites(self):
        video = Path('UH-AV1-to-H264.mp4')
        video.write_bytes(b'original')
        args = ['-i', URL + '&list=PL123', '--subs-only', str(video)]
        with patch.object(videodl.YouTubeVideoClient, 'parse_playlist') as playlist, \
                patch.object(videodl.VideoClient, 'download') as download:
            self.run_cli(*args)
            self.assertEqual(video.with_suffix('.srt').read_bytes(), SRT)
            video.with_suffix('.srt').write_bytes(b'custom subtitles')
            self.assertIn('existing', self.run_cli(*args))
            self.assertEqual(video.with_suffix('.srt').read_bytes(), b'custom subtitles')
            self.captions.assert_called_once_with(URL, None)
            self.assertEqual(video.read_bytes(), b'original')
            playlist.assert_not_called()
            download.assert_not_called()
        self.assertFalse(Path('videodl_outputs').exists())

    def test_copied_batch_uses_checkpoint_and_preserves_metadata(self):
        folder = Path('phonetic_symbol ') / 'The-UH'
        (folder / '.videodl').mkdir(parents=True)
        video = folder / '04-Original-title-1.mp4'
        video.write_bytes(b'original')
        entry = videodl.BatchEntry(folder, URL)
        entry.record('0', video)
        entry.finish(['0'])
        state = entry.state.read_bytes()
        os.utime(video, (1600000000, 1600000000))
        self.assertFalse(entry.complete)
        with patch.object(videodl.YouTubeVideoClient, 'parse_playlist', return_value=('Renamed', [URL])), \
                patch.object(videodl.VideoClient, 'download') as download:
            self.run_cli('-i', URL + '&list=PL123', '--subs-only', str(folder))
            download.assert_not_called()
        self.assertEqual(video.with_suffix('.srt').read_bytes(), SRT)
        self.assertEqual(entry.state.read_bytes(), state)
        self.assertEqual(video.stat().st_mtime, 1600000000)
        self.assertFalse(Path('videodl_outputs').exists())
        video.write_bytes(b'truncated video')
        self.assertIn('No matching', self.run_cli('-i', SHORT, '--subs-only', str(folder), code=1))
        self.assertEqual(self.captions.call_count, 1)

    def test_invalid_inputs_do_not_write_captions(self):
        video = Path('lesson.mp4')
        video.write_bytes(b'original')
        args = ['--subs-only', str(video)]
        self.run_cli(*args, code=2)
        self.run_cli(*args, '-i', URL, '--no-subs', code=2)
        self.run_cli(*args, '-i', URL, '-i', SHORT, code=2)
        self.run_cli(*args, '-i', 'https://example.com/file.mp4', code=1)
        video.with_suffix('.srt').symlink_to('missing')
        self.run_cli(*args, '-i', URL, code=1)
        self.assertFalse(Path('missing').exists())
        self.captions.assert_not_called()

    def test_import_browser_export_offline_clips_last_cue_and_skips_removed_outro(self):
        video = Path('Lesson.mp4')
        video.write_bytes(b'original')
        transcript = Path('youtube.txt')
        transcript.write_text('YouTube transcript\nVideo ID: 2BmkUa4Mv60\nLanguage: en\n'
                              'Captions: authored or unspecified\n\n'
                              '[0:00] Beginning\n[0:02] A word\n[0:02] repeated\n'
                              '[3:09] Final word\n[3:12] Removed outro\n', encoding='utf-8-sig')
        args = ['-i', URL + '&list=PL123', '--subs-only', str(video), '--youtube-transcript', str(transcript)]
        with patch('subprocess.check_output', return_value='191.333000\n'), \
                patch.object(videodl.YouTubeVideoClient, 'parse_playlist') as playlist:
            self.assertIn('1 ready', self.run_cli(*args))
            playlist.assert_not_called()
        data = video.with_suffix('.srt').read_bytes()
        self.assertIn(b'00:00:02,000 --> 00:00:10,000\r\nA word repeated', data)
        self.assertIn(b'00:03:09,000 --> 00:03:11,333\r\nFinal word', data)
        self.assertNotIn(b'Removed outro', data)
        self.assertEqual(video.read_bytes(), b'original')
        self.captions.assert_not_called()

    def test_import_rejects_wrong_lesson_or_language_without_contacting_youtube(self):
        video = Path('Lesson.mp4')
        video.write_bytes(b'original')
        transcript = Path('youtube.txt')
        for video_id, language, reason in [('abcdefghijk', 'en', 'video ID'), ('2BmkUa4Mv60', 'fr', 'English')]:
            transcript.write_text(f'YouTube transcript\nVideo ID: {video_id}\nLanguage: {language}\n\n[0:00] Test\n')
            output = self.run_cli('-i', SHORT, '--subs-only', str(video), '--youtube-transcript', str(transcript), code=1)
            self.assertIn(reason, output)
        self.run_cli('-i', URL, '--youtube-transcript', str(transcript), code=2)
        self.run_cli('-i', URL, '--subs-only', '.', '--youtube-transcript', str(transcript), code=2)
        self.captions.assert_not_called()
        self.assertFalse(video.with_suffix('.srt').exists())

    def test_failed_subtitle_retry_skips_complete_video(self):
        folder = Path('videodl_outputs/lessons')
        (folder / '.videodl').mkdir(parents=True)
        video = folder / 'lesson.mp4'
        video.write_bytes(b'original')
        entry = videodl.BatchEntry(folder, URL)
        entry.record('0', video, projector_ready=True)
        entry.finish(['0'])
        self.captions.side_effect = [OSError('unavailable'), OSError('unavailable'), ('automatic', SRT)]
        args = ['-i', URL, '--list-name', 'lessons']
        with patch.object(videodl.VideoClient, 'download') as download:
            self.run_cli(*args, '--no-subs')
            self.captions.assert_not_called()
            self.assertIn('unavailable', self.run_cli(*args))
            self.run_cli('-i', URL, '--subs-only', str(folder), code=1)
            self.assertFalse(video.with_suffix('.srt').exists())
            self.assertIn('automatic', self.run_cli(*args))
            self.assertIn('existing', self.run_cli(*args))
            self.assertEqual(video.with_suffix('.srt').read_bytes(), SRT)
            self.assertTrue(entry.complete)
            download.assert_not_called()

    def test_no_final_file_when_conversion_fails_and_retry_reuses_checkpoint(self):
        def parse(client, url, request_overrides=None):
            return [videodl.VideoInfo(source=client.source, identifier='2BmkUa4Mv60',
                                       download_url='https://example.org/lesson.mp4',
                                       save_path=str(Path(client.work_dir) / 'Lesson.mp4'))]

        def download(client, video_infos, **kwargs):
            Path(video_infos[0].save_path).write_bytes(b'raw download')
            return video_infos

        with patch.object(videodl.YouTubeVideoClient, 'parsefromurl', parse), \
                patch.object(videodl.YouTubeVideoClient, 'download', autospec=True, side_effect=download) as raw:
            for more in ([], ['--list-name', 'Playlist']):
                folder = Path('out/Playlist' if more else 'out')
                args = ['-i', URL, '-o', 'out', *more]
                with patch.object(videodl, 'compatible_mp4', side_effect=OSError('disk full')):
                    self.assertIn('disk full', self.run_cli(*args, code=1))
                self.assertFalse((folder / 'Lesson.mp4').exists())
                self.assertFalse(videodl.BatchEntry(folder, URL).complete)
                with patch.object(videodl, 'compatible_mp4', side_effect=lambda path: path) as prepare:
                    self.run_cli(*args)
                    self.run_cli(*args)
                    prepare.assert_called_once()
                self.assertTrue(videodl.BatchEntry(folder, URL).complete)
                self.assertEqual((folder / 'Lesson.srt').read_bytes(), SRT)
                self.assertFalse(list(folder.glob('Lesson*1*.mp4')))
            self.assertEqual(raw.call_count, 4)
            self.assertEqual(self.captions.call_count, 2)
            self.assertFalse(Path('videodl_outputs').exists())

    def test_transcript_folder_selects_exact_video_and_falls_back_to_network(self):
        exports = Path('exports')
        exports.mkdir()
        video = Path('Lesson.mp4')
        video.write_bytes(b'video')
        script = exports / 'youtube-2BmkUa4Mv60-abc.txt'
        script.write_text('YouTube transcript\nVideo ID: 2BmkUa4Mv60\nLanguage: en-US\n\n[0:01] Example')
        args = ['-i', URL, '--subs-only', str(video), '--transcript-dir', str(exports)]
        with patch('subprocess.check_output', return_value='12.0'):
            self.run_cli(*args)
        self.assertIn('Example', video.with_suffix('.srt').read_text())
        self.captions.assert_not_called()
        video.with_suffix('.srt').unlink()
        script.rename(exports / 'other.txt')
        self.run_cli(*args)
        self.captions.assert_called_once_with(URL, None)

    def test_no_hardlinks_preserves_name_collisions_and_orphan_subtitles(self):
        out = Path('out')
        out.mkdir()
        src = Path('Video.mp4')
        src.write_bytes(b'new')
        (out / 'Video.mp4').write_bytes(b'old')
        (out / 'Video-1.srt').write_bytes(b'custom')
        with patch.object(Path, 'hardlink_to', side_effect=OSError(errno.ENOTSUP, 'exFAT')):
            video = videodl._publish_video(src, out)
        self.assertEqual(video.name, 'Video-2.mp4')
        self.assertEqual(video.read_bytes(), b'new')
        self.assertEqual((out / 'Video.mp4').read_bytes(), b'old')
        self.assertEqual((out / 'Video-1.srt').read_bytes(), b'custom')

    def test_fresh_single_and_batch_save_next_to_final_video(self):
        def parse(client, url, request_overrides=None):
            self.assertEqual(url, URL)
            return [videodl.VideoInfo(source=client.source, identifier='2BmkUa4Mv60',
                                      download_url='https://example.org/video.mp4',
                                      save_path=str(Path(client.work_dir) / 'My lesson.mp4'))]

        def download(client, video_infos, **kwargs):
            path = Path(video_infos[0].save_path)
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b'video')
            return video_infos

        with patch.object(videodl.YouTubeVideoClient, 'parsefromurl', parse), \
                patch.object(videodl.YouTubeVideoClient, 'download', download), \
                patch.object(videodl, 'compatible_mp4', side_effect=lambda path: path) as prepare:
            self.run_cli('-i', SHORT)
            self.assertEqual(Path('videodl_outputs/My lesson.srt').read_bytes(), SRT)
            prepare.assert_called_once()
            self.run_cli('-i', SHORT, '--list-name', 'lessons', '--no-convert')
            prepare.assert_called_once()
            self.assertEqual(Path('videodl_outputs/lessons/My-lesson.srt').read_bytes(), SRT)
            self.assertEqual(self.captions.call_count, 2)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Requires FFmpeg and ffprobe')
class MediaTests(unittest.TestCase):
    def test_new_high_frame_rate_h264_and_multichannel_audio_are_normalized(self):
        with tempfile.TemporaryDirectory() as work:
            video = Path(work) / 'high.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1600x900:rate=60',
                            '-f', 'lavfi', '-i', 'anullsrc=cl=5.1', '-t', '1', '-c:v', 'libx264',
                            '-preset', 'ultrafast', '-c:a', 'aac', str(video)], check=True)
            self.assertEqual(compatible_mp4(video), video)
            v, a = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams',
                                                       '-of', 'json', str(video)]))['streams']
            self.assertEqual((v['profile'], v['width'], v['height'], v['avg_frame_rate']),
                             ('Main', 1280, 720, '30/1'))
            self.assertEqual((a['codec_name'], a['profile'], a['channels']), ('aac', 'LC', 2))
            self.assertEqual([p.name for p in Path(work).glob('*.mp4') if not p.name.startswith('.')], ['high.mp4'])

    def test_old_playlist_checkpoint_is_upgraded_once_in_place_without_network(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / 'List'
            (folder / '.videodl').mkdir(parents=True)
            video = folder / '01-Existing.mp4'
            subtitle = video.with_suffix('.srt')
            subtitle.write_bytes(SRT)
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=5',
                            '-f', 'lavfi', '-i', 'anullsrc', '-t', '1', '-c:v', 'mpeg4', '-c:a', 'aac',
                            str(video)], check=True)
            entry = videodl.BatchEntry(folder, URL)
            entry.record('0', video)
            entry.finish(['0'])
            with patch.object(videodl.VideoClient, 'parsefromurl') as parse, \
                    patch.object(videodl, 'compatible_mp4', wraps=compatible_mp4) as convert:
                for _ in range(2):
                    result = CliRunner().invoke(videodl.VideoClientCMD, ['-o', work, '-i', URL, '--list-name', 'List'])
                    self.assertEqual(result.exit_code, 0, result.output)
                parse.assert_not_called()
                convert.assert_called_once()
            self.assertEqual(subtitle.read_bytes(), SRT)
            self.assertTrue(videodl.BatchEntry(folder, URL).complete)
            self.assertEqual([p.name for p in folder.glob('*.mp4') if not p.name.startswith('.')], [video.name])
            meta = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams',
                                                       '-of', 'json', str(video)]))
            self.assertEqual(meta['streams'][0]['codec_name'], 'h264')

    def test_manual_vtt_is_used_before_automatic_json3(self):
        with patch('yt_dlp.YoutubeDL') as factory:
            client = factory.return_value.__enter__.return_value
            client.extract_info.return_value = {
                'subtitles': {'en-US': [{'ext': 'vtt', 'url': 'https://www.youtube.com/api/timedtext?lang=en'}]},
                'automatic_captions': {'en': track('lang=en')},
            }
            client.urlopen.return_value = io.BytesIO(b'WEBVTT\n\n00:00:01.250 --> 00:00:03.123\nLesson\n\n')
            kind, body = fetch_english_srt(URL)
            self.assertEqual(kind, 'manual')
            self.assertEqual(body, '1\r\n00:00:01,250 --> 00:00:03,123\r\nLesson\r\n\r\n'.encode('utf-8-sig'))

    def test_failed_conversion_preserves_the_source(self):
        with tempfile.TemporaryDirectory() as work:
            source = Path(work) / 'lesson.webm'
            source.write_bytes(b'original')
            probe = ({'codec_name': 'vp9'}, {'codec_name': 'opus'}, {})
            with patch('videodl.modules.utils.youtube_media._probe', return_value=probe), \
                    patch('subprocess.run', side_effect=subprocess.CalledProcessError(1, 'ffmpeg')):
                with self.assertRaises(subprocess.CalledProcessError):
                    compatible_mp4(source)
            self.assertEqual(source.read_bytes(), b'original')
            self.assertEqual([p for p in Path(work).iterdir() if not p.name.startswith('._')], [source])

    def test_av1_and_vp9_become_playable_mp4(self):
        encoders = subprocess.check_output(['ffmpeg', '-hide_banner', '-encoders'], text=True)
        for ext, encoder, audio in [('mp4', 'libaom-av1', 'aac'), ('webm', 'libvpx-vp9', 'libopus')]:
            with self.subTest(codec=encoder), tempfile.TemporaryDirectory() as work:
                if encoder not in encoders or audio not in encoders:
                    self.skipTest(f'Missing test encoder {encoder} or {audio}')
                source = Path(work) / f'lesson.{ext}'
                subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=5',
                                '-f', 'lavfi', '-i', 'anullsrc', '-t', '1', '-c:v', encoder,
                                '-threads', '2', '-cpu-used', '8', '-c:a', audio, str(source)], check=True)
                video = compatible_mp4(source)
                self.assertEqual(video, source.with_suffix('.mp4'))
                probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(video)])
                picture, sound = json.loads(probe)['streams']
                self.assertEqual((picture['codec_name'], picture['width'], picture['height'], sound['codec_name']),
                                 ('h264', 320, 180, 'aac'))
                subprocess.run(['ffmpeg', '-v', 'error', '-xerror', '-i', str(video), '-f', 'null', '-'], check=True)

    def test_subtitle_http_response_is_readable_by_ffmpeg(self):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header('Content-Length', str(len(CAPTIONS)))
                self.end_headers()
                self.wfile.write(CAPTIONS)

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as work:
            video = Path(work) / 'Lesson.mp4'
            video.write_bytes(b'unchanged')
            link = f'http://127.0.0.1:{server.server_port}/captions'
            data = {'subtitles': {'en': [{'ext': 'json3', 'url': link}]}}
            with patch.object(YoutubeDL, 'extract_info', return_value=data):
                result = CliRunner().invoke(videodl.VideoClientCMD, ['-i', URL, '--subs-only', str(video)])
            self.assertEqual(result.exit_code, 0, result.output)
            self.assertEqual(requests, ['/captions'])
            srt = video.with_suffix('.srt')
            self.assertEqual(srt.read_bytes(), SRT)
            probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_packets', '-of', 'json', str(srt)])
            self.assertEqual([p['pts'] for p in json.loads(probe)['packets']], [1250, 3123])

    def test_conversion_preserves_linked_source_and_does_not_reencode_twice(self):
        with tempfile.TemporaryDirectory() as work:
            video = Path(work) / 'lesson.mp4'
            original = Path(work) / 'original.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=1600x900:rate=5',
                            '-f', 'lavfi', '-i', 'anullsrc', '-t', '1', '-c:v', 'mpeg4', '-c:a', 'aac',
                            str(video)], check=True)
            videodl.link_or_copy(video, original)
            before = original.read_bytes()
            self.assertEqual(compatible_mp4(video), video)
            self.assertEqual(original.read_bytes(), before)
            probe = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(video)])
            picture, sound = json.loads(probe)['streams']
            self.assertEqual((picture['codec_name'], picture['profile'], picture['pix_fmt'], picture['height'],
                              sound['codec_name']), ('h264', 'Main', 'yuv420p', 720, 'aac'))
            stat = video.stat()
            self.assertEqual(compatible_mp4(video), video)
            self.assertEqual(video.stat().st_mtime_ns, stat.st_mtime_ns)
            self.assertTrue(videodl.valid_media(video, audio=True, duration=1))
