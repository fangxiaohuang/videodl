# Downloading and verifying YouTube playlists

Set `PLAYLIST` to a YouTube playlist or watch URL containing `list=`. For example, this is the playlist used below.

```bash
PLAYLIST="https://www.youtube.com/watch?v=xKxV8XfigaE&list=PLrqHrGoMJdTTjL6mvFo-v18U7FUgj8JGu"
videodl -i "$PLAYLIST"
```

Run the command again from the same directory to resume. Keep the list folder's hidden `.videodl/` directory alongside the videos. If only the audio transfer stopped, the downloader can reuse the completed video track.

## English subtitles and playback compatibility

Install the current project requirements, including [yt-dlp](https://github.com/yt-dlp/yt-dlp#subtitle-options). Keep Node.js, FFmpeg and ffprobe on your PATH.

Use `-o "/Volumes/MyDrive/Courses"` for an external drive. You can also set `VIDEODL_OUTPUT_DIR` for future runs. The command-line option takes precedence over a configured `work_dir`. Without a custom path the default is `videodl_outputs/`. Use `VIDEODL_LOG_DIR` to choose a separate log location.

For new YouTube downloads, videodl prefers H.264 and AAC streams. It checks the actual codecs with ffprobe because MP4 files can contain AV1 or VP9. FFmpeg copies compatible tracks and converts other video tracks to H.264 Main, 8-bit 4:2:0 at up to 1280 × 720 and 30 fps without upscaling. Compatible Baseline streams also work. Audio is mono or stereo AAC-LC. The app decodes the result before publishing one MP4 at the final path. It removes temporary tracks on success. Failed checks report a media error and can leave resumable tracks in the hidden `.videodl/` directory.

On a repeat run, the downloader checks older YouTube records once. It keeps existing compatible H.264/AAC MP4s up to 1080p, including High profile. If an older file needs conversion, the replacement is verified before the original is removed. The same-stem SRT and the list position stay in place. Use `--no-convert` to skip conversion and compatibility checks or `--subs-only` to leave all video files untouched.

The downloader requests one English caption track, preferring manual captions in any English locale over automatic English captions. It skips machine translations. Each SRT uses the final video filename, including its number and any collision suffix, with UTF-8 BOM and CRLF line endings. Copy the pair together and open the video on the player. Use `--no-subs` to skip subtitle requests.

### Add subtitles to existing videos

Use the original watch link and the local file for one lesson, even if the file has been renamed or converted. For a whole list, point to the actual list folder containing `.videodl/`.

```bash
videodl -i "https://www.youtube.com/watch?v=2BmkUa4Mv60" --subs-only "/path/to/Lesson.mp4"
videodl -i "$PLAYLIST" --subs-only "/path/to/The-EH-and-AA-Vowels"
```

Folder mode matches the URL against the list's completed records, including the recorded filename and size. This mode tolerates changed timestamps on a copied disk. It never guesses by playlist position. If a record is missing or its size changed, pass the matching watch URL and file explicitly. Keep the original links because older checkpoints store only a URL hash.

This command leaves videos, checkpoints and existing SRTs untouched. A nonempty SRT counts as existing, including a test subtitle. Move it aside before requesting a replacement. The command exits with status 1 if any subtitle is missing or fails. A normal media download still succeeds if YouTube has no English captions or requires sign-in. Retry with `--subs-only` once the captions are accessible. Rerunning a batch also retries missing captions on skipped or reused videos.

### When YouTube requests sign-in

Signing in to YouTube in a browser leaves the command-line downloader signed out. If you have a timestamped English transcript exported from the signed-in watch page, use the following command to import it offline. This step needs ffprobe and one local video. It reads no browser credentials.

```bash
videodl -i "https://www.youtube.com/watch?v=2BmkUa4Mv60" \
  --subs-only "/path/to/Lesson.mp4" --youtube-transcript "/path/to/english.txt"
```

For multiple saved exports, pass `--transcript-dir PATH` or set `VIDEODL_TRANSCRIPT_DIR`. The downloader matches `VIDEO_ID.txt` or `youtube-VIDEO_ID-*.txt` and checks the video ID and English language inside each file. A matching transcript is used before any caption request. Missing files fall back to the public YouTube captions request. You can use this option with single downloads, playlists or `--subs-only`.

The UTF-8 text file must have the following header and one timestamped entry per line. If copying from YouTube's **Show transcript** panel, select English and keep timestamps visible. Use the actual video ID from the watch URL.

```text
YouTube transcript
Video ID: 2BmkUa4Mv60
Language: en

[0:00] First caption
[0:04] Second caption
```

The importer checks the ID and language, skips entries past the local video's duration, and estimates end times from the next timestamp with an eight-second limit. Check pauses and long practice drills because the export has whole-second start times only.

## Check for duplicates before downloading

When an entry is missing, videodl checks the other list folders under the same output directory for a completed record with the same watch URL. It checks the recorded file sizes and modification times. With `ffprobe` installed, it also checks the audio and video tracks and the available playlist duration. A missing or changed file cannot serve as a completed copy.

The new list gets its own position, title and completion record. On volumes that support hard links, compatible copies can share the same data. Editing a linked video in place changes every linked copy. Conversion replaces the staged file, leaving other lists untouched. On exFAT the downloader makes a local copy and checks its size before publishing it.

In the original manual run, item 9 of `The EH and AA Vowels` matched item 4 of `The AH and AW Vowel Sounds`. Both records referred to `https://www.youtube.com/watch?v=LIZ78RwhSPc`. A hard link gave the video its new number without transferring the media again. The other eight items were downloaded individually with `yt-dlp`. All nine passed the duration and full decoding checks. The batch command now handles the overlapping item automatically and reports it as `reused`. A second run reports it as `skipped`.

## Recover a missing entry

The following manual procedure uses the current repository checkout, Python with `videodl`, and `ffmpeg` and `ffprobe` on your PATH. For the optional download, install `yt-dlp` with its default dependencies in the same Python environment and make Node.js available. When using a proxy, set `https_proxy` in the shell before running the example.

Run this from the project root with the default `videodl_outputs/` directory after the batch stops. Set `NUMBER` to the one-based position of the failed item in the list returned by `videodl`. The example checks the target record and tries the same cross-list lookup as the batch before using `yt-dlp` for that one video.

```bash
NUMBER=9
python - "$PLAYLIST" "$NUMBER" <<'PY'
import subprocess
import sys
from pathlib import Path

from videodl import videodl
from videodl.modules.utils.io import FileLock
from videodl.modules.utils.resume import BatchEntry, valid_media

client = videodl.YouTubeVideoClient()
playlist_id = client.playlist_id(sys.argv[1])
if not playlist_id:
    raise SystemExit("Expected a YouTube playlist URL")
name, urls = client.parse_playlist(playlist_id)
position = int(sys.argv[2])
if not 1 <= position <= len(urls):
    raise SystemExit("Position outside the playlist")
url = urls[position - 1]
title, duration = client.playlist_items[url]
if not title or not duration:
    raise SystemExit("Check the title and duration before importing")

root = Path("videodl_outputs")
folder = root / videodl._batch_folder_name(name)
if folder.is_symlink() or (folder / ".videodl").is_symlink():
    raise SystemExit("Use a regular list folder")
folder.mkdir(parents=True, exist_ok=True)
prefix = f"{position:0{max(2, len(str(len(urls))))}d}-"
with FileLock(folder / ".videodl" / "batch.lock"):
    entry = BatchEntry(folder, url)
    if entry.complete and "0" in entry.files:
        print("Already complete", folder / entry.files["0"]["name"])
        sys.exit(0)
    if any(folder.glob(prefix + "*")):
        raise SystemExit("Check the existing file at this position first")

    if videodl._reuse_batch_url(entry, prefix, (title, duration)):
        print("Reused", folder / entry.files["0"]["name"])
        sys.exit(0)

    staging = root / ".videodl" / "external"
    staging.mkdir(parents=True, exist_ok=True)
    source = staging / (url.split("v=")[-1] + ".mp4")
    if not source.exists():
        subprocess.run([
            sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist",
            "--js-runtimes", "node", "--retries", "2", "--fragment-retries", "2",
            "--no-overwrites", "-f", "bv[height<=1080]+ba[ext=m4a]/b[ext=mp4]",
            "--merge-output-format", "mp4", "-o", "%(id)s.%(ext)s", url,
        ], cwd=staging, check=True)

    if not valid_media(source, audio=True, duration=duration):
        raise SystemExit("Check the tracks and duration before retrying")
    source = videodl.compatible_mp4(source)
    destination = videodl._publish_video(source, folder, prefix, name=Path(title + ".mp4"))
    entry.record("0", destination, projector_ready=True)
    entry.finish(["0"])
    source.unlink()
    print("Saved", destination, "complete", entry.complete)
PY
```

The script uses internal helpers from this checkout. It checks for a previously staged MP4 before any new media request and supports both hard links and exFAT copies.

## Verify the result

For an external download, the example checks for both audio and video. The duration check allows up to three seconds of difference from the playlist. The final FFmpeg command decodes both tracks to the end. This catches errors that can surface after a successful merge.

Only after these checks does the example register the external file in `.videodl/`. Completing an entry removes its unfinished tracks. If a staged MP4 fails validation, move that file out of `videodl_outputs/.videodl/external/` before retrying. After all entries are complete, rerun `videodl -i "$PLAYLIST"` in the same directory. The summary should show zero downloads, zero reuses, one skip per entry and zero failures.
