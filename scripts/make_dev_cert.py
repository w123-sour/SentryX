"""生成 Day05 HTTPS 本地自签证书（仅开发测试用，禁止用于生产）。

用法：uv run python scripts/make_dev_cert.py
产物：deploy/dev-tls/cert.pem + key.pem，已被 .gitignore 忽略。

配套启动：
    SIGNALING_ORIGINS="http://127.0.0.1:8000,https://127.0.0.1:8000" \
    TLS_CERTFILE=deploy/dev-tls/cert.pem TLS_KEYFILE=deploy/dev-tls/key.pem \
    uv run python -m companion.main
浏览器首次访问会提示证书不受信任（自签正常）；设备端需安装该 CA 或忽略警告。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "deploy" / "dev-tls"
CERT = OUT_DIR / "cert.pem"
KEY = OUT_DIR / "key.pem"
DAYS = 365


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SentryX Dev Only"),
            x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1"),
        ]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=DAYS))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1")),
                ]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    KEY.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    CERT.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    print(f"证书已生成：{CERT}\n私钥已生成：{KEY}\n有效期：{DAYS} 天（仅本地开发测试）")


if __name__ == "__main__":
    main()
