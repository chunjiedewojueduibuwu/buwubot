# 语音识别

这个声明式能力包提供 `audio.transcribe` v1。主机通过独立的 Python 环境运行本地 Whisper。纯文字聊天无需安装此插件或语音依赖。

1. 在项目根目录运行 `.\.venv\Scripts\python.exe scripts\package_skills.py`，在管理页「工具与能力」安装 `dist/capabilities/asr-1.0.0.zip`。
2. 如尚未准备语音环境，在项目根目录运行以下命令。脚本会创建 `runtime\video-asr` 独立环境、安装 `faster-whisper==1.2.1` 并下载 `Systran/faster-whisper-tiny`。

   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\Prepare-VideoAudio.ps1
   ```

3. 在「语音识别」设置中，将输出的 Python 可执行文件路径填入「解释器路径」，将含 `model.bin` 的目录填入「语音模型目录」，保存并启用。已有环境可直接复用原路径。

运行时只加载本地权重，`model.bin` 最大为 100 MB。每次接收不超过 30 秒的单声道 16 kHz、16 位 PCM WAV，返回相对音频起点的时间段、转写文本和语种信息。未检出语音不代表静音。

声明此能力的技能可在启用期间取得这两项路径。B 站视频读取 1.3.0 还需要打开「语音转写」并提供 FFmpeg 和 FFprobe。停用或卸载语音识别后，视频仍可独立读取公开字幕和已启用的画面。
