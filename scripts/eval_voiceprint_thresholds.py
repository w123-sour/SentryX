"""E27 声纹三档阈值评测：CAMPPlus 误识/拒识表（Day08）。

用法（audio extra）：
    uv run --extra audio python scripts/eval_voiceprint_thresholds.py \
        --audio-dir "D:/桌面/3D数字人社区项目/声纹评测录音"

输入：注册/验证分两轮录制的短句音频（m4a/wav 均可，PyAV 解码，无需 ffmpeg）。
命名兼容两种：
    成员一第一轮1.m4a / 成员一第二轮1.m4a（台本命名）
    m1_enroll_01.wav / m1_verify_01.wav（标准命名）

口径：每人注册句建底库（归一向量平均）；验证句对本人底库 = 本人比对，
对其他每人底库 = 冒充比对；三档阈值各算 FAR（误识）/FRR（拒识）。

隐私：音频只读不复制、不进 git；报告只出聚合数字与「成员N」标签，
不含姓名/原文；评测完成后音频按 72h 口径删除。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MODEL_VERSION = "campplus-zh-cn-16k"
DEFAULT_MODEL = Path(
    ".cache/audio-models/campplus/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)
DEFAULT_THRESHOLDS = (0.80, 0.85, 0.90)
SAMPLE_RATE = 16000

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}
_CN_RE = re.compile(r"^成员([一二三四五六])第([一二])轮(\d+)\.(m4a|wav|mp3|ogg|flac)$")
_STD_RE = re.compile(r"^m(\d+)_(enroll|verify)_(\d+)\.(m4a|wav|mp3|ogg|flac)$")


@dataclass(frozen=True)
class Clip:
    member: int
    kind: str  # enroll | verify
    index: int
    path: Path


def parse_filename(name: str) -> tuple[int, str, int] | None:
    """解析 (成员号, enroll/verify, 序号)；无法识别返回 None。"""
    m = _CN_RE.match(name)
    if m:
        kind = "enroll" if m.group(2) == "一" else "verify"
        return _CN_NUM[m.group(1)], kind, int(m.group(3))
    m = _STD_RE.match(name)
    if m:
        return int(m.group(1)), m.group(2), int(m.group(3))
    return None


def collect_clips(audio_dir: Path) -> tuple[list[Clip], list[str]]:
    """递归扫描（支持按成员分子文件夹）；无法识别的文件记入 skipped。"""
    clips: list[Clip] = []
    skipped: list[str] = []
    for path in sorted(audio_dir.rglob("*")):
        if not path.is_file():
            continue
        parsed = parse_filename(path.name)
        if parsed is None:
            skipped.append(str(path.relative_to(audio_dir)))
            continue
        member, kind, index = parsed
        clips.append(Clip(member=member, kind=kind, index=index, path=path))
    return clips, skipped


def decode_pcm16k(path: Path) -> bytes:
    """PyAV 解码任意音频 → 16k 单声道 s16le PCM。"""
    import av

    chunks: list[bytes] = []
    with av.open(str(path)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(bytes(out.planes[0]))
        for out in resampler.resample(None):  # flush 残留样本
            chunks.append(bytes(out.planes[0]))
    return b"".join(chunks)


class CampPlus:
    """与 voiceprint_service.CampPlusBackend 同一套 sherpa 调用。"""

    def __init__(self, model_path: Path) -> None:
        import importlib

        sherpa = importlib.import_module("sherpa_onnx")
        config = sherpa.SpeakerEmbeddingExtractorConfig(model=str(model_path), num_threads=1)
        self._extractor = sherpa.SpeakerEmbeddingExtractor(config)

    def embed(self, pcm: bytes) -> list[float]:
        import importlib

        numpy = importlib.import_module("numpy")
        samples = numpy.frombuffer(pcm, dtype="<i2").astype("float32") / 32768.0
        stream = self._extractor.create_stream()
        stream.accept_waveform(SAMPLE_RATE, samples)
        stream.input_finished()
        return [float(value) for value in self._extractor.compute(stream)]


def normalize(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def build_profile(embeddings: list[list[float]]) -> list[float]:
    """归一向量平均后再归一：底库与单句同口径。"""
    normalized = [normalize(v) for v in embeddings]
    mean = [sum(values) / len(values) for values in zip(*normalized, strict=True)]
    return normalize(mean)


@dataclass(frozen=True)
class Trial:
    member: int  # 验证句所属成员
    target: int  # 底库成员
    score: float
    genuine: bool


def run_trials(
    profiles: dict[int, list[float]], verify: dict[int, list[list[float]]]
) -> list[Trial]:
    trials: list[Trial] = []
    for member, embeddings in sorted(verify.items()):
        for emb in embeddings:
            for target, profile in sorted(profiles.items()):
                trials.append(
                    Trial(
                        member=member,
                        target=target,
                        score=cosine(normalize(emb), profile),
                        genuine=(member == target),
                    )
                )
    return trials


def metrics_at(trials: list[Trial], threshold: float) -> dict[str, Any]:
    genuine = [t for t in trials if t.genuine]
    impostor = [t for t in trials if not t.genuine]
    far_n = sum(1 for t in impostor if t.score >= threshold)
    frr_n = sum(1 for t in genuine if t.score < threshold)
    return {
        "threshold": threshold,
        "far": far_n / len(impostor) if impostor else 0.0,
        "frr": frr_n / len(genuine) if genuine else 0.0,
        "far_n": far_n,
        "impostor_n": len(impostor),
        "frr_n": frr_n,
        "genuine_n": len(genuine),
    }


def recommend(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """双人间场景优先压 FAR：先选 FAR 最低，再选 FRR 最低，再选阈值最高。"""
    return min(rows, key=lambda r: (r["far"], r["frr"], -r["threshold"]))


def _stats(scores: list[float]) -> str:
    if not scores:
        return "-"
    return f"min {min(scores):.3f} / mean {sum(scores) / len(scores):.3f} / max {max(scores):.3f}"


def consistency(
    embeddings: dict[Path, list[float]], clips: list[Clip]
) -> dict[int, dict[str, float]]:
    """分人一致性：注册内部 / 注册×验证 / 验证内部（归一向量两两余弦均值）。

    注册×验证显著低于注册内部 → 两轮录音条件漂移（设备/距离/环境），
    是 FRR 偏高的常见原因，供报告诊断用。
    """
    result: dict[int, dict[str, float]] = {}
    for m in sorted({c.member for c in clips}):
        enroll = [
            normalize(embeddings[c.path]) for c in clips if c.member == m and c.kind == "enroll"
        ]
        verify = [
            normalize(embeddings[c.path]) for c in clips if c.member == m and c.kind == "verify"
        ]

        def mean_pair(a: list[list[float]], b: list[list[float]], same: bool) -> float:
            vals = [
                cosine(x, y)
                for i, x in enumerate(a)
                for j, y in enumerate(b)
                if not (same and i == j)
            ]
            return sum(vals) / len(vals) if vals else float("nan")

        result[m] = {
            "enroll_internal": mean_pair(enroll, enroll, True),
            "enroll_verify": mean_pair(enroll, verify, False),
            "verify_internal": mean_pair(verify, verify, True),
        }
    return result


def render_report(
    *,
    clips: list[Clip],
    skipped: list[str],
    trials: list[Trial],
    rows: list[dict[str, Any]],
    model_path: Path,
    audio_dir: Path,
    diag: dict[int, dict[str, float]] | None = None,
) -> str:
    members = sorted({c.member for c in clips})
    enroll_n = sum(1 for c in clips if c.kind == "enroll")
    verify_n = sum(1 for c in clips if c.kind == "verify")
    genuine = [t.score for t in trials if t.genuine]
    impostor = [t.score for t in trials if not t.genuine]
    best = recommend(rows)
    sha = hashlib.sha256(model_path.read_bytes()).hexdigest()[:16]
    lines = [
        "# E27 声纹三档阈值评测（Day08）",
        "",
        f"- 日期：{datetime.now(UTC).astimezone().strftime('%Y-%m-%d %H:%M %z')}",
        f"- 模型：{MODEL_VERSION}（{model_path.name}，sha256 前 16 位 `{sha}`）",
        f"- 音频目录：`{audio_dir}`（只读，不进 git；评测后按 72h 口径删除）",
        f"- 样本：{len(members)} 人，注册 {enroll_n} 句 / 验证 {verify_n} 句"
        f"（注册与验证分两轮录制）；跳过无法识别文件 {len(skipped)} 个",
        f"- 比对：本人 {len(genuine)} 对 / 冒充 {len(impostor)} 对",
        "",
        "## 分数分布（余弦相似度）",
        "",
        f"- 本人比对：{_stats(genuine)}",
        f"- 冒充比对：{_stats(impostor)}",
        "",
        "## 三档阈值表",
        "",
        "| 阈值 | FAR 误识 | FRR 拒识 |",
        "| --- | --- | --- |",
    ]
    for r in rows:
        lines.append(
            f"| {r['threshold']:.2f} | {r['far']:.1%}（{r['far_n']}/{r['impostor_n']}）"
            f" | {r['frr']:.1%}（{r['frr_n']}/{r['genuine_n']}） |"
        )
    lines += [
        "",
        "## 分人明细（本人比对均值 / 对该人冒充均值）",
        "",
        "| 成员 | 注册句 | 验证句 | 本人均值 | 冒充其均值 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for m in members:
        g = [t.score for t in trials if t.genuine and t.member == m]
        i = [t.score for t in trials if not t.genuine and t.target == m]
        e_n = sum(1 for c in clips if c.member == m and c.kind == "enroll")
        v_n = sum(1 for c in clips if c.member == m and c.kind == "verify")
        g_mean = f"{sum(g) / len(g):.3f}" if g else "-"
        i_mean = f"{sum(i) / len(i):.3f}" if i else "-"
        lines.append(f"| 成员{m} | {e_n} | {v_n} | {g_mean} | {i_mean} |")
    lines += [
        "",
        "## 选档建议",
        "",
        f"推荐 **{best['threshold']:.2f}**：FAR {best['far']:.1%} / FRR {best['frr']:.1%}。",
        "理由：双人间场景误识（把别人当本人）会串个人记忆与用药，危害大于拒识"
        "（拒识走主动确认兜底，不丢功能），故先压 FAR 再看 FRR。",
    ]
    if best["frr"] > 0.3:
        lines += [
            "",
            f"**注意**：推荐档 FRR 达 {best['frr']:.1%}，意味着多数本人语句声纹不锁定、"
            "身份流程会频繁走「主动确认」兜底（功能不丢，但演示里声纹直接锁定的场面少）。"
            "若演示需要声纹直接锁定，正确做法是**改善录音条件后重测**（见诊断节），"
            "而不是降阈值——降阈值会把高冒充对放进来，双人间隐私风险不可接受。",
        ]
    if diag:
        lines += [
            "",
            "## 诊断（FRR 偏高归因）",
            "",
            "| 成员 | 注册内部 | 注册×验证 | 验证内部 |",
            "| --- | --- | --- | --- |",
        ]
        shift_members: list[int] = []
        for m, d in diag.items():
            lines.append(
                f"| 成员{m} | {d['enroll_internal']:.3f} | {d['enroll_verify']:.3f}"
                f" | {d['verify_internal']:.3f} |"
            )
            if d["enroll_verify"] < d["enroll_internal"] - 0.10:
                shift_members.append(m)
        top_impostor = sorted((t for t in trials if not t.genuine), key=lambda t: -t.score)[:3]
        lines += ["", "最高冒充对："]
        for t in top_impostor:
            lines.append(f"- 成员{t.member} 验证句 → 成员{t.target} 底库：{t.score:.3f}")
        if shift_members:
            names = "、".join(f"成员{m}" for m in shift_members)
            lines += [
                "",
                f"- **录音条件漂移**：{names} 的注册×验证一致性显著低于注册内部，"
                "两轮录音的设备/距离/环境不一致。建议用与注册相同的设备、距离（30~50cm）、"
                "安静环境重录验证轮后重测。",
            ]
        if top_impostor and top_impostor[0].score >= 0.80:
            lines += [
                f"- **天然易混对**：最高冒充分 {top_impostor[0].score:.3f}"
                f"（成员{top_impostor[0].member} ↔ 成员{top_impostor[0].target}），"
                "两人音色接近，是 FAR 的主要来源；演示双人间场景建议避开这对组合作为室友。",
            ]
    lines += [
        "",
        "## 口径与局限",
        "",
        "- 样本量为课堂演示口径（人数与句数有限），数值只用于选演示档，不外推生产指标；",
        "- 注册/验证分两轮录制，避免同批录音虚高；",
        "- 模型缺失或初始化失败时脚本直接报错退出，**不静默回落 fixed 后端**"
        "（fixed 是开发桩，出的表无意义）；",
        "- 报告只含聚合数字与「成员N」标签，不含姓名、原文或音频。",
    ]
    if skipped:
        lines += ["", "## 跳过的文件", ""] + [f"- {name}" for name in skipped]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E27 声纹三档阈值评测")
    parser.add_argument("--audio-dir", required=True, type=Path)
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument(
        "--report", type=Path, default=Path("docs/acceptance/day08-e27-voiceprint.md")
    )
    parser.add_argument("--thresholds", default="0.80,0.85,0.90")
    parser.add_argument("--json", type=Path, default=None, help="可选：原始分数 JSON 输出路径")
    args = parser.parse_args(argv)

    if not args.audio_dir.is_dir():
        print(f"音频目录不存在：{args.audio_dir}", file=sys.stderr)
        return 2
    if not args.model.is_file():
        print(
            f"声纹模型不存在：{args.model}（E27 必须用真实 CAMPPlus，不回落 fixed）",
            file=sys.stderr,
        )
        return 2
    thresholds = tuple(float(x) for x in args.thresholds.split(","))

    clips, skipped = collect_clips(args.audio_dir)
    if not clips:
        print("没有可识别的录音文件", file=sys.stderr)
        return 2
    members = sorted({c.member for c in clips})
    for m in members:
        e = sum(1 for c in clips if c.member == m and c.kind == "enroll")
        v = sum(1 for c in clips if c.member == m and c.kind == "verify")
        if e == 0 or v == 0:
            print(f"成员{m} 缺注册或验证录音（enroll={e}, verify={v}）", file=sys.stderr)
            return 2

    backend = CampPlus(args.model)
    embeddings: dict[Path, list[float]] = {}
    for clip in clips:
        pcm = decode_pcm16k(clip.path)
        if len(pcm) < SAMPLE_RATE * 2 * 1:  # 少于 1 秒的音频不可靠
            print(f"音频过短（<1s）：{clip.path.name}", file=sys.stderr)
            return 2
        embeddings[clip.path] = backend.embed(pcm)
        print(f"已提向量：{clip.path.name}（{len(pcm) / 2 / SAMPLE_RATE:.1f}s）")

    profiles = {
        m: build_profile(
            [embeddings[c.path] for c in clips if c.member == m and c.kind == "enroll"]
        )
        for m in members
    }
    verify = {
        m: [embeddings[c.path] for c in clips if c.member == m and c.kind == "verify"]
        for m in members
    }
    trials = run_trials(profiles, verify)
    rows = [metrics_at(trials, th) for th in thresholds]

    print("\n阈值   FAR        FRR")
    for r in rows:
        print(
            f"{r['threshold']:.2f}   {r['far']:.1%} ({r['far_n']}/{r['impostor_n']})   "
            f"{r['frr']:.1%} ({r['frr_n']}/{r['genuine_n']})"
        )

    report = render_report(
        clips=clips,
        skipped=skipped,
        trials=trials,
        rows=rows,
        model_path=args.model,
        audio_dir=args.audio_dir,
        diag=consistency(embeddings, clips),
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report, encoding="utf-8")
    print(f"\n报告已写入：{args.report}")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps([t.__dict__ for t in trials], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
