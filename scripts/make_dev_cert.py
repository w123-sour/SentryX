"""生成 Day05 局域网 HTTPS 证书（开发测试用，禁止用于生产）。

与早期自签不同：这里签发"本地 CA + 服务器证书"，平板只需安装一次 ca.pem，
即可消除证书告警并获得安全上下文（麦克风、crypto.randomUUID 才可用）。

用法：
    uv run python scripts/make_dev_cert.py                     # 自动带上本机局域网 IPv4
    uv run python scripts/make_dev_cert.py --ip 10.55.50.146   # 指定地址（可多次）

产物（已被 .gitignore 忽略）：
    deploy/dev-tls/ca.pem      ← 给平板安装的根证书
    deploy/dev-tls/cert.pem    ← 服务器证书（含 IP SAN）
    deploy/dev-tls/key.pem     ← 服务器私钥

配套启动：
    TLS_CERTFILE=deploy/dev-tls/cert.pem TLS_KEYFILE=deploy/dev-tls/key.pem \
    uv run python -m uvicorn companion.main:app --host 0.0.0.0 --port 8000 \
        --ssl-certfile deploy/dev-tls/cert.pem --ssl-keyfile deploy/dev-tls/key.pem
"""

from __future__ import annotations

import argparse
import ipaddress
import socket
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "deploy" / "dev-tls"
CA_CERT = OUT_DIR / "ca.pem"
CA_KEY = OUT_DIR / "ca-key.pem"
CERT = OUT_DIR / "cert.pem"
KEY = OUT_DIR / "key.pem"
DAYS = 365


def local_ipv4() -> list[str]:
    """枚举本机非回环 IPv4，让平板用哪个网卡地址都能对上 SAN。"""
    addresses: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(info[4][0])
    except OSError:
        pass
    return sorted(a for a in addresses if not a.startswith("127."))


def build_ca() -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SentryX Dev Only"),
            x509.NameAttribute(NameOID.COMMON_NAME, "SentryX Dev CA"),
        ]
    )
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=DAYS * 5))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .sign(key, hashes.SHA256())
    )
    return cert, key


def build_leaf(
    ca_cert: x509.Certificate, ca_key: rsa.RSAPrivateKey, ips: list[str]
) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(UTC)
    san: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    for raw in ips:
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(raw)))
        except ValueError:
            san.append(x509.DNSName(raw))
    cert = (
        x509.CertificateBuilder()
        .subject_name(
            x509.Name(
                [
                    x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
                    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "SentryX Dev Only"),
                    x509.NameAttribute(NameOID.COMMON_NAME, ips[0] if ips else "localhost"),
                ]
            )
        )
        .issuer_name(ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=DAYS))
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    return cert, key


def write(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    print(f"写入 {path.relative_to(ROOT)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="生成本地 CA 与局域网 HTTPS 服务器证书")
    parser.add_argument("--ip", action="append", help="额外 SAN（IP 或域名），可多次")
    args = parser.parse_args()

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ips = list(dict.fromkeys((args.ip or []) + local_ipv4()))
    if not ips:
        ips = ["127.0.0.1"]

    ca_cert, ca_key = build_ca()
    leaf_cert, leaf_key = build_leaf(ca_cert, ca_key, ips)

    write(CA_CERT, ca_cert.public_bytes(serialization.Encoding.PEM))
    write(
        CA_KEY,
        ca_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ),
    )
    write(CERT, leaf_cert.public_bytes(serialization.Encoding.PEM))
    write(
        KEY,
        leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ),
    )
    print("SAN:", ", ".join(ips))
    print("平板安装 deploy/dev-tls/ca.pem 后访问 https://<上面的IP>:8000/")


main()
