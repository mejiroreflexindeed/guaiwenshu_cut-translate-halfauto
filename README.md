# guaiwenshu_cut-translate-halfauto

面向 Windows 的日语视频字幕工作台。粘贴 YouTube 链接或选择本地视频，指定输出文件夹，程序会识别日语语音和画面文字、翻译字幕，并由 FFmpeg 输出中文字幕视频。每个任务同时保存可单独编辑的日文和中文 SRT。

支持画面、语音和融合三种时间边界，处理连续语音跨字幕换屏；保留原文、时间依据与复核报告，提供任务队列、阶段恢复、字典和剪映导入包。

默认使用本机 Whisper、MagiaTimeline 和 Sakura。画面识别和翻译可以分别切换为 DeepSeek。明显的译文串行、提示词泄漏或日文照抄经重试仍存在时，任务先交付字幕，在校对页确认后再导出成片。高级窗口保留旧任务与剪映相关操作。

## 目录

```text
app/
  tools/       桌面程序、流水线、字幕处理和外部工具适配器
  config/      通用示例配置、翻译要求与字典 seed
tests/         22 个独立测试脚本与合成素材冒烟测试
scripts/       启动、测试、Windows 打包入口
build/         PyInstaller 构建说明文件
docs/          安装使用、代码结构、验证范围、变更与来源说明
```

## 快速开始

使用 Windows 和带 Tkinter 的 Python。可用 Python 3.10 运行工作台。在仓库目录安装核心依赖并启动：

```powershell
python -m pip install -r requirements-core.txt
python app/tools/quick_roast.py
```

以后可以直接双击仓库里的 `Start-Quick-Roast.cmd`。首次打开默认在用户文档下创建 `AutoRoastData`。已有 v2 项目可用 `python app/tools/quick_roast.py --data-root "已有任务目录的完整路径"` 打开原来的任务、词典和设置。

1. 首次使用时，在「工具 → 本机工具与模型」选好本机文件。FFmpeg 和 ffprobe 用于处理视频，日语听写使用 whisper-cli、Whisper 模型和 VAD 模型。本机画面识别还需要 MagiaTimeline，本机翻译需要 llama-server 和 Sakura 模型。将程序保留在各自完整的运行目录中。
2. 在「任务」页粘贴链接，或点「选择本地视频…」，选好输出文件夹后点「加入并开始」。
3. 完成后点「打开文件夹」。`字幕` 中的 `source.ja.srt` 和 `machine.zh.srt` 按相同的序号和时间对照，`视频` 中是成片。遇到「字幕已保存，校对后压制」时点「开始校对」，可以逐行修订和导出。

桌面快捷版右上角、完整版「新版项目与校对」页均有「API 设置」。填写 DeepSeek API Key，点「测试密钥」，再分别选择画面 OCR 和字幕翻译的服务，点「保存设置」。新任务使用所选服务，继续旧任务沿用提交时选定的识别与翻译引擎。选择云端 OCR 后，每 0.5 秒取一帧，相同 JPEG 在同一任务内复用结果。DeepSeek 按成功识别的页数计费。上传后断开连接，服务端仍可能完成这一批并计费。日语语音时间轴由本机 Whisper 生成。[DeepSeek OCR 文档](https://api-docs.deepseek.com/zh-cn/guides/ocr/)

视频链接可在同一设置窗口指定下载代理。Windows 数据目录中的 `runtime/yt-dlp.exe` 优先于 Python 包，Python 3.10 用户可在此放置官方 Windows 独立版，更新下载器时无需更换主程序。下载代理修改后，已失败的下载也可以直接点「继续」。[yt-dlp 官方下载](https://github.com/yt-dlp/yt-dlp/releases)

使用旧版完整界面时，安装 `requirements.txt` 并运行 `python scripts/run_gui.py`。旧流水线的配置可从 `app/config/roast_pipeline.example.json` 复制为 `roast_pipeline.local.json` 后填写。[旧版配置与运行](docs/getting-started.md)

```powershell
# 回归测试（合成素材，不调用真实识别/翻译模型）
python scripts/run_tests.py

# Windows 打包
python -m pip install -r requirements-build.txt
python scripts/build_windows.py
```

打包结果在 `dist/`；保留 EXE、tools 和 config 整个目录。测试结果在 `test-results/`，均不提交。

## 进一步阅读

- [配置、运行和产物](docs/getting-started.md)
- [模块与调用关系](docs/architecture.md)
- [验证范围与已知问题](docs/verification.md)
- [全部功能变化与保留限制](docs/changes-and-constraints.md)
- [源码整理范围与对应清单](docs/publication.md)
- [外部工具与许可边界](docs/third-party.md)

原视频、真实任务字幕、草稿、模型、第三方安装文件、运行日志、本机路径配置和旧构建不在源码仓库内。
