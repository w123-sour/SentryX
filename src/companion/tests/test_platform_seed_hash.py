"""N-6 红测：PBKDF2 stored 串轮数钳制——越界拒绝，不拖死 CPU。"""

import hashlib

import pytest

from companion.platform.seed import (
    _MAX_ITERATIONS,
    _MIN_ITERATIONS,
    hash_password,
    verify_hash,
)


def test_hash_password_roundtrip() -> None:
    """正常往返：自己产出的串能验过，错口令 False。"""
    stored = hash_password("correct-horse")
    assert stored.startswith("pbkdf2_sha256$")
    assert verify_hash("correct-horse", stored) is True
    assert verify_hash("wrong-horse", stored) is False


@pytest.mark.parametrize("rounds", [1, 1000, _MAX_ITERATIONS + 1, 10_000_000])
def test_verify_hash_rejects_out_of_range_rounds(
    rounds: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """越界轮数直接 False，且底层 PBKDF2 根本没被调用——不是 clamp 后照算。"""
    called: list[bool] = []

    def boom(*args: object, **kwargs: object) -> str:
        called.append(True)  # ★ 一旦被调用就证伪"拒绝而非重算"
        raise AssertionError("PBKDF2 must not run for out-of-range rounds")

    monkeypatch.setattr(hashlib, "pbkdf2_hmac", boom)
    stored = f"pbkdf2_sha256${rounds}$salt$deadbeef"
    assert verify_hash("anything", stored) is False
    assert called == []


def test_verify_hash_rejects_malformed() -> None:
    """格式损坏一律 False 不抛：非数字轮数、未知算法、缺段。"""
    assert verify_hash("x", "pbkdf2_sha256$abc$salt$deadbeef") is False
    assert verify_hash("x", "plain$60000$salt$deadbeef") is False
    assert verify_hash("x", "garbage") is False


def test_verify_hash_accepts_boundary_min() -> None:
    """下界是合法轮数：构造对应 digest 能验过，确认钳制没误杀正常值。"""
    digest = hashlib.pbkdf2_hmac("sha256", b"pw", b"salt", _MIN_ITERATIONS).hex()
    assert verify_hash("pw", f"pbkdf2_sha256${_MIN_ITERATIONS}$salt${digest}") is True
