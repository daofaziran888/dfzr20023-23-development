"""整改闭环领域的基础能力：真实签名/验签、证据清单（manifest）与演示照片。

签名采用 HMAC-SHA256：验收端、离线复核终端与本服务共享同一把预置密钥
（可用环境变量 REMEDIATION_SIGNING_KEY 覆盖）。所有“验签通过”都必须由
verify_signature 重新计算并比对得到，业务状态字段不能替代验签结果。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import zlib
from datetime import datetime
from typing import Any

SIGNING_KEY = os.environ.get(
    "REMEDIATION_SIGNING_KEY", "e5-remediation-shared-key-2026-12"
).encode("utf-8")

SIGN_ALGORITHM = "HMAC-SHA256"


def now_text(value: datetime | None = None) -> str:
    return (value or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def today_compact(value: datetime | None = None) -> str:
    return (value or datetime.now()).strftime("%Y%m%d")


def canonical_json(payload: dict[str, Any]) -> str:
    """稳定序列化：键排序、紧凑分隔、保留中文，作为待签名原文。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sign_text(manifest: str, key: bytes | None = None) -> str:
    return hmac.new(key or SIGNING_KEY, manifest.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_signature(manifest: str, signature: str | None, key: bytes | None = None) -> bool:
    """以恒定时间比较重算签名，签名缺失或不一致均为 False。"""
    if not signature or not isinstance(signature, str):
        return False
    expected = sign_text(manifest, key)
    return hmac.compare_digest(expected, signature.strip().lower())


def sha256_bytes(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def decode_photo(content_base64: str | None = None, content_text: str | None = None,
                 data_url: str | None = None) -> tuple[bytes, str]:
    """把请求里的照片内容还原为字节；返回 (bytes, content_type_hint)。"""
    if data_url and "," in data_url:
        header, encoded = data_url.split(",", 1)
        content_type = "image/png"
        if ";base64" in header:
            if "image/" in header:
                content_type = header.split(";")[0].replace("data:", "") or "image/png"
            return base64.b64decode(encoded), content_type
        return encoded.encode("utf-8"), "text/plain"
    if content_base64:
        raw = content_base64.strip()
        if raw.startswith("data:") and "," in raw:
            return decode_photo(data_url=raw)
        return base64.b64decode(raw), "image/png"
    if content_text is not None:
        return content_text.encode("utf-8"), "text/plain"
    raise ValueError("缺少照片内容（content_base64 / content_text / data_url 至少提供一项）")


def encode_photo(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    chunk = tag + payload
    return struct.pack(">I", len(payload)) + chunk + struct.pack(
        ">I", zlib.crc32(chunk) & 0xFFFFFFFF
    )


def make_demo_png(width: int = 64, height: int = 48, *, scene: str = "p1") -> bytes:
    """生成一张可被 <img> 直接显示的最小真实 PNG（无第三方依赖）。

    scene=p1 画“排口格栅”场景，scene=p2 画“出水渠挡板”场景，
    两张图内容不同，用于验证“内容相似也不能跨点位顶替”。
    """
    sky = (190, 222, 245)
    water = (58, 132, 196)
    ground = (86, 158, 96)
    metal = (70, 78, 90)
    highlight = (210, 220, 230)

    rows: list[bytes] = []
    for y in range(height):
        row = bytearray()
        for x in range(width):
            if y < height * 0.45:
                color = sky
            elif y < height * 0.62:
                color = ground
            else:
                color = water
            # 现场整改设施：竖向格栅 / 沉淀挡板
            if scene == "p1":
                in_grate = (
                    int(width * 0.28) <= x <= int(width * 0.72)
                    and int(height * 0.30) <= y <= int(height * 0.86)
                )
                if in_grate:
                    color = metal if x % 5 not in (0, 1) else highlight
                if int(width * 0.47) <= x <= int(width * 0.53) and int(height * 0.30) <= y <= int(height * 0.86):
                    color = (40, 46, 56)
            else:
                in_baffle = (
                    int(width * 0.20) <= x <= int(width * 0.80)
                    and int(height * 0.42) <= y <= int(height * 0.60)
                )
                if in_baffle:
                    color = (120, 92, 60) if (x // 6) % 2 == 0 else (150, 120, 82)
                if int(width * 0.18) <= x <= int(width * 0.82) and int(height * 0.66) <= y <= int(height * 0.72):
                    color = (60, 72, 88)
            # 右上角时间戳色块（模拟照片水印区域）
            if x >= width - 22 and y <= 6:
                color = (20, 24, 32)
            row.extend(bytes(color))
        rows.append(b"\x00" + bytes(row))

    raw = b"".join(rows)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(raw, 9))
        + _png_chunk(b"IEND", b"")
    )


def evidence_manifest(case_code: str, assessment_code: str, ev: dict[str, Any]) -> dict[str, Any]:
    """点位证据的签名原文要素：评估、点位、证据号、内容哈希、首次受理时间全部绑定。"""
    return {
        "kind": "point_evidence",
        "case_code": case_code,
        "assessment_code": assessment_code or case_code,
        "point_code": ev["point_code"],
        "evidence_no": ev["evidence_no"],
        "content_hash": ev["content_hash"],
        "file_name": ev.get("file_name", ""),
        "size": int(ev.get("size", 0) or 0),
        "first_accepted_at": ev["first_accepted_at"],
    }


def receipt_manifest(receipt: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "remediation_closed_receipt",
        "receipt_no": receipt["receipt_no"],
        "case_code": receipt["case_code"],
        "assessment_code": receipt.get("assessment_code", receipt["case_code"]),
        "audit_check_id": receipt.get("audit_check_id"),
        "issued_at": receipt["issued_at"],
        "issuer": receipt.get("issuer", ""),
        "proofs": [
            {
                "point_code": p["point_code"],
                "evidence_no": p["evidence_no"],
                "verification_id": p["verification_id"],
                "signature": p["signature"],
            }
            for p in receipt.get("point_proofs", [])
        ],
    }
