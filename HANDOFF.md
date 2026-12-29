# videodl 交接记录

更新于 2026-12-30。下一步优先处理 **YouTube 要求登录时，命令行无法自动取得英文字幕**。外接盘课程已经整理完成，无需重新下载或批量转码。

## 待解决问题

### 1. 登录验证会中断自动字幕下载

- **复现**　用 [UH 课](https://www.youtube.com/watch?v=2BmkUa4Mv60) 的链接请求英文字幕。此次实测中，浏览器已登录且能导出英文文字稿，命令行的公开请求仍提示需要登录。视频下载成功不能说明字幕也已就绪。
- **目前可用的方式**　用户在浏览器登录后导出带时间戳的 YouTube 英文文字稿。用 `--youtube-transcript` 导入单份，或用 `--transcript-dir` 按视频 ID 匹配多份。导入已验证，浏览器导出步骤仍需单独完成。
- **后续验收**　分别测试公开英文字幕、要求登录、确实没有英文字幕三种情况。需要登录时应明确提示下一步，补齐字幕后重试应保留原有 MP4 和自定义 SRT。用户只需要 YouTube 原生英文字幕，不做翻译或本机语音转写。

### 2. 一节课缺少字幕

[The Word “the”](https://www.youtube.com/watch?v=6qw2cn8yxhU) 的播放器显示 CC 不可用，说明区没有文字稿入口。对应文件为 `phonetic_symbol /The-TH-Consonants/06-The-Word-the-American-Engli.mp4`。目录 `phonetic_symbol ` 末尾有一个空格。若该视频以后提供英文字幕，用原链接对这一个文件执行 `--subs-only`，避免用同名课程替代。

### 3. 投影仪和字幕仍需抽查

用户在飞利浦 248 上验证过 UH 课的 720p 兼容版和同名外挂 SRT。具体型号和 USB 解码上限尚未确认。盘上保留了 54 个 1080p H.264 视频，建议优先抽查一节。出现秒退时先排除 `._` 开头的 4 KB 元数据文件，再记录具体文件、画面、声音和字幕表现。

10 个课程文件使用 YouTube 自动英文字幕，音标、单音可能有误。浏览器文字稿只有整秒起点，部分跟读段落没有逐词字幕。UH 课沿用已调好时间的试播字幕。检查同步时不要覆盖它。

## 外接盘最终状态

以下为整理结束时的核验结果。课程和导出文字稿均保存在外接盘，未纳入 Git。

| 项目 | 结果 |
| --- | --- |
| 课程目录 | `HuangJinwu` 下 15 个课程文件夹，121 个 MP4，对应 109 个不同的 YouTube 视频 ID |
| 视频 | 保留 101 个兼容原片。18 个 AV1、2 个 VP9 已由同名 H.264 Main 720p 文件原位替换。所有视频均为 H.264/AAC |
| 字幕 | 108 份不同的英文文字稿覆盖 120 个课程文件。不同列表中重复出现的课各有同名 SRT |
| 检测 | 121 个原片均通过 FFmpeg 全片解码。20 个兼容版均通过 Mac 原生全片解码，AAC 音轨与原片一致 |
| 清理 | 已移除 20 个被替换的原片、重复的 `H264-720p` 目录及根目录 4 个试播文件。每个课程位置只保留一份视频 |
| 索引 | `课程播放清单.html` 的 241 个本地链接和各目录的 121 条 `.videodl/` 记录均已核对。清单是当次快照 |

后续处理课程时先确认外接盘已挂载。将输出和临时媒体放在盘上，保留各课程目录里的 `.videodl/`。本次使用的文字稿位于课程根目录下的 `.videodl-check-20261229/transcripts/`。该目录旁的旧检查记录描述了替换前的原片，不要据此重跑原位替换。

## 代码和复测

- [命令入口](videodl/videodl.py) 负责单条、列表、续传和补字幕。未指定 `-o` 或 `VIDEODL_OUTPUT_DIR` 时，默认输出到当前目录下的 `videodl_outputs/`。
- [媒体处理](videodl/modules/utils/youtube_media.py) 检查实际音视频轨。新下载默认输出最高 720p、30 fps 的 H.264/AAC MP4，解码验证成功后才发布。已有兼容的 1080p 文件可以保留。`--no-convert` 可关闭检查和转换。
- [英文字幕](videodl/modules/utils/youtube_subtitles.py) 优先人工英文字幕，其次 YouTube 自动英文字幕。普通下载遇到字幕失败会保留视频并提示。`--subs-only` 有失败时返回非零状态，遇到已有非空 SRT 会跳过。
- [续传记录](videodl/modules/utils/resume.py) 支持在 exFAT 上用本地复制代替硬链接。项目说明和文字稿格式见 [播放列表文档](docs/PlaylistDownloads.md)。

以下命令从项目根目录执行。将 `COURSES` 改为已挂载的课程根目录。示例只重试缺字幕的那一节。

```bash
COURSES="/Volumes/MyDrive/HuangJinwu"
VIDEO="$COURSES/phonetic_symbol /The-TH-Consonants/06-The-Word-the-American-Engli.mp4"
.venv/bin/videodl -i "https://www.youtube.com/watch?v=6qw2cn8yxhU" \
  --subs-only "$VIDEO" --transcript-dir "$COURSES/.videodl-check-20261229/transcripts"
```

上次在 exFAT 临时目录下运行 33 项测试，全部通过。测试使用 FFmpeg、ffprobe 和本机回环服务器，覆盖分轨合并、转码失败、续传、重复运行及补字幕。测试没有验证 YouTube 登录后的无人值守下载。

```bash
test -d "$COURSES" && TMPDIR="$COURSES" VIDEODL_LOG_DIR="$COURSES/.videodl" \
  .venv/bin/python -B -m unittest discover -s tests -p 'test_*.py'
```
