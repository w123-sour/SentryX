# 语音资源与版本登记（成员 4）

更新规则：只在 Day02 实测后把“待实测”改为实际值；不得凭文档推断端口、路径或镜像标签。
模型与镜像缓存不提交 Git；本文件只登记来源、版本与校验值。

| 组件 | 版本 / 标识 | 来源 | 校验值 | 许可 / 条款 | 状态 | 责任人 |
| --- | --- | --- | --- | --- | --- | --- |
| 课堂 asr 工程 | `5184adb`（2026-11-06，`feat: 3d数字人接入`） | 课程提供 `asr.zip` | `git rev-parse HEAD` | 课程教学使用 | 已解压；**工作区含 4 个修改 + 8 个未跟踪**，实际运行以本机副本为准 | 成员 4 |
| FunASR 镜像 | `funasr-runtime-sdk-online-cpu-0.1.13`（路线 A：含 ASR 模型只读层） | 课堂离线包 `docker_images/funasr.tar` | `sha256:2a54c20f6b9e2fd253b24abd5c083545751485bcc26e038ed12eab3380c86d51`（本机导入后复核一致） | FunASR 开源许可 | 本机已导入，容器 healthy；L3 PASS 6142 ms | 成员 4 |
| ASR 模型层 | 10 个文件（`damo/` 7 + `thuduj12/` 2 + `hotwords.txt` 1） | 成员 1 构建期烤入镜像 `/workspace/models` | 文件级 SHA256 见 `docs/voice-models.md` | FunASR 开源许可 | 已本机 `Get-FileHash` 复核 | 成员 4 |
| Edge-TTS | 云端服务 | 课堂工程默认 | 不适用 | 回复文本出网，需登记范围 | 待确认 | 成员 4 |
| CAMPPlus ONNX | `3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`（28,281,139 字节） | GitHub `k2-fsa/sherpa-onnx` `speaker-recongition-models` release（用户确认以此为准；课堂缓存 28,281,138 / `f682b514…` 不采用） | `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25` | 仅课程评估使用 | 本机实跑：2 位真人录音，同人 6 s 0.700/0.779，异人 0.528/0.674 | 成员 4 |
| KWS 唤醒模型 | `sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01`（Apache-2.0） | GitHub `k2-fsa/sherpa-onnx` `kws-models` release，由 `scripts/fetch_speech_models.py --what kws` 拉取 | encoder `859cd6decc23f35e6ddb3a6ddb7172a57f6de7b54288728c2433ab94b7635c59`；decoder `fb581d6734511676e246e0dff2fea01b31b0913176cb3ca64576dbab0a177774`；joiner `fcf43a2edf687e2e1bc8a2b2cf53129d3b0d693d90dcc4202e2d53b43db6c43c` | Apache-2.0 | 本机实跑：TTS「小伴小伴」命中 47 ms，「今天天气不错…」不命中 | 成员 4 |
| Python 运行时 | **3.12.8**（本仓库 `pyproject.toml` 锁定） | 项目规定 | 不适用 | 课堂 asr 的 3.13 仅作参考，不由我们执行 | 已确认 | 成员 4 |
| 自建信令服务 | `0.1`，`ws://127.0.0.1:8765` | 本仓库 `scripts/voice_signaling_service.py` | 协议见 `docs/proposals/voice-signaling-service.md` | 项目自研 | 真实 WebRTC → FunASR 全链路 PASS | 成员 4 |
| 音频参数 | 16 kHz / 单声道 / PCM16 | 冻结契约 | 不适用 | 不适用 | 已冻结 | 成员 4 |
| 就绪探针音频 | `scripts/fixtures/probe_l3_zh_16k.wav`（177572 字节） | 课堂 `examples/asr_example_zh.wav` | `a1bd32dc78493c123f9625a66deee562aed2895f53fbc39f2cca3be7e6f4f20f` | 达摩院公开示例音频 | 已入库；本机 L3 PASS（6142 ms） | 成员 4 |
| ten-vad ONNX | `ten-vad.onnx`（332,211 字节；`ten-vad.int8.onnx` 为未使用残留，不录入） | 课堂工程本地缓存 | `718cb7eef47e3cf5ddbe7e967a7503f46b8b469c0706872f494dfa921b486206` | 仅课程评估使用 | 已本机 `Get-FileHash` 复核 | 成员 4 |

出网文本范围（Edge-TTS）：仅普通对话与固定提示；健康数值、药品剂量、身份凭证不得进入合成文本，
健康与用药话术优先使用预生成固定音频。
