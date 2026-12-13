# 烤肉工作台

一个桌面工作台：导入视频 → 自动识别语音 → 自动翻译成字幕 → 在同一个界面里检查、修改、预览 → 导出成片。

这个分支（`studio/rewrite`）是从产品设计到技术架构的完整重做。重构之前的程序（tkinter 工作台和 v2 流水线）
原样移到了 [`legacy/`](legacy/)，可以照旧使用；重构前的最后一个版本打了标签 `legacy-tk-final`。

- 架构和设计取舍：[docs/架构说明.md](docs/架构说明.md)
- 用真实视频做的验收、已知问题和没验证的部分：[docs/验收记录.md](docs/验收记录.md)

## 使用

1. 双击 `启动烤肉工作台.bat`。第一次会准备运行环境（需要已安装 Python 3.10–3.12 并联网，几分钟），之后直接打开窗口。
2. 第一次打开时，程序会自己在常见位置找 FFmpeg、识别模型和翻译模型；找不到的会列出来，可以点“手动指定”。
3. 把视频拖进窗口（或点“选择视频”、粘贴视频地址）。默认会自动识别并翻译，过程中就可以开始看和改。
4. 在“术语”里给列出来的人名、专有词定好译名（一次定好，包含它的句子可以一键重译）。
5. 在“需要看看”里逐条处理可疑的地方，改完点右上角“导出”。

画面里本来就有字幕的视频：在“样式”里把“离底边”调高让译文显示在它上方，或者用“遮住底部”盖住原来的字幕。

需要自己准备的东西（不随程序分发）：

| 用途 | 需要什么 |
| --- | --- |
| 视频处理 | FFmpeg 和 ffprobe（带 libass 的版本才能压制硬字幕） |
| 语音识别 | 一个 faster-whisper 模型文件夹（如 large-v3）；有 NVIDIA 显卡时自动用显卡 |
| 本机翻译 | llama.cpp 的 llama-server + 一个 Sakura GGUF 模型 |
| 在线翻译 / AI 复查（可选） | 任何 OpenAI 兼容接口的地址和密钥，在设置里自己填写 |

常用快捷键（窗口里按 `?` 可以看全部）：空格 播放/暂停，Enter 编辑译文，`S` 在播放位置拆分，`M` 合并，
`Ctrl+Z / Ctrl+Y` 撤销/重做，`F8` 下一条需要看看的字幕。

## 结构

```text
studio/        本机服务（Python）：项目数据、媒体处理、识别、翻译、检查、导出、任务调度
  server.py      HTTP + WebSocket 接口（只监听 127.0.0.1），并提供界面文件
  api_project.py 项目相关的接口：建立/打开项目、编辑字幕、撤销重做、术语、开始任务
  store.py       项目 = 一个文件夹 + project.db（SQLite）；每次修改即时落盘，可跨重启撤销
  media.py       FFmpeg/ffprobe：探测、统一时间基准（首个画面帧 = 0）、识别音频、波形、预览、编码器
  asr_worker.py  识别子进程（faster-whisper），asr.py 负责启动/取消/释放显存
  segment.py     识别结果 → 字幕：文字来自识别，时间按波形对齐到真实发声
  translate.py   翻译与 AI 复查：本机 Sakura（llama-server）或任何 OpenAI 兼容接口
  llm.py         本机模型服务的启动/释放、按空闲显存决定放多少层到显卡
  qc.py          自动检查规则（“需要看看”列表）
  jobs.py        后台任务、一键流程、断点续做、空闲时释放模型
  export.py      导出：硬字幕 MP4、软字幕 MKV、字幕文件（预览和压制用同一份 ASS）
  subs.py        SRT/VTT/ASS 读写与统一的 ASS 生成
  glossary.py    术语与识别纠错（首次运行时导入旧版词典）
  settings.py    设置、自动查找工具和模型、API 密钥（Windows DPAPI 加密）
  procs.py       子进程随主程序一起结束（Windows 作业对象）
  shell.py       桌面窗口（pywebview / WebView2）
web/           界面（React + TypeScript + Vite），构建结果输出到 studio/static
tests/         自动化测试（pytest）
tools/         打包脚本
docs/          架构说明、验收记录
legacy/        重构前的程序，未改动
```

## 开发

```powershell
py -3.10 -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest
cd web; npm install; npm run build; cd ..
.venv\Scripts\python -m studio            # 打开桌面窗口
.venv\Scripts\python -m studio --server   # 只运行本机服务，打印地址
.venv\Scripts\python -m pytest tests      # 自动化测试（需要本机有 FFmpeg 的那部分会自动跳过或运行）
.venv\Scripts\python tools\package.py     # 生成可以发给别人的 zip（dist/）
```
