# Downloading and verifying YouTube playlists

Set `PLAYLIST` to a YouTube playlist or watch URL containing `list=`. For example, this is the playlist used below.

```bash
PLAYLIST="https://www.youtube.com/watch?v=xKxV8XfigaE&list=PLrqHrGoMJdTTjL6mvFo-v18U7FUgj8JGu"
videodl -i "$PLAYLIST"
```

Run the command again from the same directory to resume. Keep the list folder's hidden `.videodl/` directory alongside the videos. If only the audio transfer stopped, the downloader can reuse the completed video track.

## Check for duplicates before downloading

When an entry is missing, videodl checks the other list folders under the same output directory for a completed record with the same watch URL. It checks the recorded file sizes and modification times. With `ffprobe` installed, it also checks the audio and video tracks and the available playlist duration. A missing or changed file cannot serve as a completed copy.

The new list gets a hard link with its own position and title and a separate completion record. Both filenames point to the same data. Deleting one link leaves the other usable. Editing a file in place changes every linked copy. If videodl cannot link a matching file, it tries another folder or downloads the video.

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
    subprocess.run([
        "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-",
    ], check=True)
    destination = folder / videodl._batch_video_name(Path(title + ".mp4"), prefix)
    destination.hardlink_to(source)
    entry.record("0", destination)
    entry.finish(["0"])
    print("Saved", destination, "complete", entry.complete)
PY
```

The script uses internal helpers from this checkout. It checks for a previously staged MP4 before any new media request and expects a filesystem that supports hard links.

## Verify the result

For an external download, the example checks for both audio and video. The duration check allows up to three seconds of difference from the playlist. The final FFmpeg command decodes both tracks to the end. This catches errors that can surface after a successful merge.

Only after these checks does the example register the external file in `.videodl/`. Completing an entry removes its unfinished tracks. If a staged MP4 fails validation, move that file out of `videodl_outputs/.videodl/external/` before retrying. After all entries are complete, rerun `videodl -i "$PLAYLIST"` in the same directory. The summary should show zero downloads, zero reuses, one skip per entry and zero failures.
