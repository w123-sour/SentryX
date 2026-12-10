# 语音模型清单与校验

来源：课程提供的模型资源目录（一次性获取，不入库；课堂工程仅作参考）。
本文件只登记目录、用途与校验值。

## 1. FunASR ASR 模型（路线 A：镜像只读层）

分发方式已按成员 1 的路线 A 调整：ASR 模型（`damo/` + `thuduj12/` + `hotwords.txt`）在构建期
COPY 进 FunASR 镜像只读层 `/workspace/models`，运行时不再挂载模型目录；新人只需 `docker load`
镜像后 `compose up`，不需要模型源文件。声纹/VAD 模型仍随外部语音服务目录分发，见第 2 节。

| 容器内路径（`/workspace/models/…`） | 用途 | 大小（字节） | SHA256 |
| --- | --- | --- | --- |
| `hotwords.txt` | 热词（空文件，服务接受） | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |
| `damo/speech_fsmn_vad_zh-cn-16k-common-onnx/model_quant.onnx` | VAD | 506,744 | `5289eb2aa3c9af2d7a4284bcfa7c3ceb81d360814ed4203239b6c5d0569da8a1` |
| `damo/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online-onnx/model_quant.onnx` | 在线识别 | 166,350,528 | `dd4121cf45102018c26f9256f0b862df416edfcd06b0863ef4ce378a63c7d5e2` |
| `damo/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online-onnx/decoder_quant.onnx` | 在线解码 | 71,867,274 | `873d21ee80c7345bfc27944b843699fe16bba021fd020747d38aef2dfc103681` |
| `damo/speech_paraformer-large-vad-punc_asr_nat-zh-cn-16k-common-vocab8404-onnx/model_quant.onnx` | 离线整段重解码 | 258,356,009 | `80fa5c8a87f5ae77ea2dc233ad220b9415343c8681d538e59f019f2acc837694` |
| `damo/punc_ct-transformer_zh-cn-common-vad_realtime-vocab272727-onnx/model_quant.onnx` | 标点 | 281,877,652 | `a167b716ac5ade229b45c0e5c8fafc935cf65abda8b37597c781332ec2970a89` |
| `damo/speech_ngram_lm_zh-cn-ai-wesp-fst/TLG.fst` | 语言模型 | 959,628,794 | `f937e86872f4ddbf264feba7a7720b30331b189a0ae1749665520f04a08421b9` |
| `damo/speech_ngram_lm_zh-cn-ai-wesp-fst/lexicon.txt` | 语言模型词表 | 8,376,198 | `f31ff443907bbbe4b96914375b9be133dca6e384207ce84cd3ebe7e2830fdaee` |
| `thuduj12/fst_itn_zh/zh_itn_tagger.fst` | 逆文本归一 | 678,782 | `b6e7f892c1fd1b313ea94215d529160c237b2d575b2b98969ed5ca0c10ff7300` |
| `thuduj12/fst_itn_zh/zh_itn_verbalizer.fst` | 逆文本归一 | 209,890 | `de9d39002de8d73e97e3740d98d037c4aa8f421881a62baa3f0e022add994a34` |

## 2. 声纹与 VAD（外部语音服务进程使用，不进 FunASR 镜像层）

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `sherpa-onnx/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` | 28,281,139 字节 | `e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25` |
| `sherpa-onnx/ten-vad.onnx` | 332,211 字节 | `718cb7eef47e3cf5ddbe7e967a7503f46b8b469c0706872f494dfa921b486206` |

CAMPPlus 一行只认这一份口径（用户拍板、成员 4 已把 `docs/voice-version-manifest.md` 改成同一份）：

- 来源是 GitHub `k2-fsa/sherpa-onnx` 的 `speaker-recongition-models` release 同名资产；
- 课堂缓存那版是 28,281,138 字节 / `f682b514c05d947ee3fa91cd6ec6c5c7543479a128373fa29b1faedccd21fd11`，**不采用**；
- 两份台账（本表与 `voice-version-manifest.md`）只保留这一个值，不允许各写一份；
- 下载脚本 `scripts/fetch_speech_models.py` 里的 `EXPECTED` 也写死这个哈希，三处必须同步改。

`ten-vad.int8.onnx` 是未使用残留，不录入正式台账。

**离线分发（GitHub 下载失败时）**：把同名文件手工放到
`.cache/audio-models/campplus/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx`，
或把 `.env` 的 `VOICEPRINT_MODEL_PATH` 指向已有文件，然后执行
`uv run python scripts/fetch_speech_models.py --what speaker --check` 校验；
哈希不符会直接报错退出，不会静默覆盖。找不到权重时 8766 回落 fixed 后端：
链路能验、不能识人，双人间保持 generic，ASR/TTS 主链路不受影响。

## 3. 就绪探针音频

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `scripts/fixtures/probe_l3_zh_16k.wav` | 177,572 字节 | `a1bd32dc78493c123f9625a66deee562aed2895f53fbc39f2cca3be7e6f4f20f` |

## 4. 哈希命令

在模型源目录（成员 1 构建镜像时的构建上下文）逐文件执行，禁止填估算值：

```powershell
$src = '<模型源目录>'
Get-ChildItem $src -Recurse -File |
  Where-Object { $_.Extension -in '.onnx', '.fst', '.txt' -and $_.FullName -notmatch 'sherpa-onnx' } |
  ForEach-Object { "$($_.FullName.Substring($src.Length + 1)) $($_.Length) $((Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower())" }
```
