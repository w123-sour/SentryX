# 语音模型清单与校验

来源：课堂工程 `D:\2605\14.项目实战\kangban\asr\funasr-runtime-resources\models`。
模型不入库；本文件只登记目录、用途与校验值。

## 1. FunASR 2pass 模型

| 目录/文件 | 用途 | 校验值 |
| --- | --- | --- |
| `damo/speech_fsmn_vad_zh-cn-16k-common-onnx` | VAD | 待 `Get-FileHash` 回填 |
| `damo/speech_paraformer-large-vad-punc_asr_nat-zh-cn-16k-common-vocab8404-onnx` | 离线主模型 | 待回填 |
| `damo/speech_paraformer-large_asr_nat-zh-cn-16k-common-vocab8404-online-onnx` | 在线模型 | 待回填 |
| `damo/punc_ct-transformer_zh-cn-common-vad_realtime-vocab272727-onnx` | 标点 | 待回填 |
| `damo/speech_ngram_lm_zh-cn-ai-wesp-fst` | 语言模型 | 待回填 |
| `thuduj12/fst_itn_zh` | 逆文本归一 | 待回填 |
| `hotwords.txt` | 热词 | 待回填 |

## 2. 声纹与 VAD（课堂语音进程使用，不进 FunASR 镜像层）

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `sherpa-onnx/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx` | 28,281,138 字节 | `f682b514c05d947ee3fa91cd6ec6c5c7543479a128373fa29b1faedccd21fd11` |
| `sherpa-onnx/ten-vad.onnx` | 332,211 字节 | `718cb7eef47e3cf5ddbe7e967a7503f46b8b469c0706872f494dfa921b486206` |

`ten-vad.int8.onnx` 是未使用残留，不录入正式台账。

## 3. 就绪探针音频

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `scripts/fixtures/probe_l3_zh_16k.wav` | 177,572 字节 | `a1bd32dc78493c123f9625a66deee562aed2895f53fbc39f2cca3be7e6f4f20f` |

## 4. 哈希命令

逐目录执行，禁止填估算值：

```powershell
Get-ChildItem deploy\voice\models -Recurse -File |
  Where-Object { $_.Extension -in '.onnx', '.fst', '.txt' } |
  ForEach-Object { "$($_.FullName) $((Get-FileHash $_.FullName -Algorithm SHA256).Hash.ToLower())" }
```
