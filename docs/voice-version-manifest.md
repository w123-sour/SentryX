# 语音资源与版本登记（成员 4）

更新规则：只在 Day02 实测后把“待实测”改为实际值；不得凭文档推断端口、路径或镜像标签。
模型与镜像缓存不提交 Git；本文件只登记来源、版本与校验值。

| 组件 | 版本 / 标识 | 来源 | 校验值 | 许可 / 条款 | 状态 | 责任人 |
| --- | --- | --- | --- | --- | --- | --- |
| 课堂 asr 工程 | `5184adb`（2026-11-06，`feat: 3d数字人接入`） | 课程提供 `asr.zip` | `git rev-parse HEAD` | 课程教学使用 | 已解压；**工作区含 4 个修改 + 8 个未跟踪**，实际运行以本机副本为准 | 成员 4 |
| FunASR 镜像 | `funasr-runtime-sdk-online-cpu-0.1.13` | 阿里云公开镜像 | digest 待 `docker inspect` | FunASR 开源许可 | 待拉取（本机尚无该镜像） | 成员 4 |
| Edge-TTS | 云端服务 | 课堂工程默认 | 不适用 | 回复文本出网，需登记范围 | 待确认 | 成员 4 |
| CAMPPlus ONNX | `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` | 课堂工程本地缓存 | 待本机 `Get-FileHash` | 仅课程评估使用 | 已解压待复核 | 成员 4 |
| Python 运行时 | 3.13（具体补丁号待 Day02 起进程时记录） | 课堂工程独立环境 | 不适用 | 与 companion 3.12 隔离 | 已确认，补丁号待填 | 成员 4 |
| 音频参数 | 16 kHz / 单声道 / PCM16 | 冻结契约 | 不适用 | 不适用 | 已冻结 | 成员 4 |
| 就绪探针音频 | `scripts/fixtures/probe_l3_zh_16k.wav`（177572 字节） | 课堂 `examples/asr_example_zh.wav` | `a1bd32dc78493c123f9625a66deee562aed2895f53fbc39f2cca3be7e6f4f20f` | 达摩院公开示例音频 | 已入库，待真实 L3 验证 | 成员 4 |
| ten-vad ONNX | `ten-vad.onnx` | 课堂工程本地缓存 | 待本机 `Get-FileHash` | 仅课程评估使用 | 已解压待复核 | 成员 4 |

出网文本范围（Edge-TTS）：仅普通对话与固定提示；健康数值、药品剂量、身份凭证不得进入合成文本，
健康与用药话术优先使用预生成固定音频。
