#!/usr/bin/env python3
"""공개 웹(GitHub Pages)에 올릴 데이터를 비밀번호로 암호화한다. publish_pages.sh 가 호출.

  encrypt_data.py SRC_DATA_DIR DST_DATA_DIR      (비밀번호는 환경변수 KPEC_WEB_PASSWORD)

  DST/meta.json              {"v":1, "iter":…, "salt":…}  — 공개(키 유도 정보만)
  DST/index.json.enc         index.json 암호문
  DST/days/날짜.json.gz.enc   날짜별 데이터 암호문
암호문 = IV(12바이트) + AES-256-GCM(평문+태그). 키 = PBKDF2-SHA256(비밀번호, salt, iter).
salt 는 data/.web_salt.json 에 두고 비밀번호가 바뀔 때만 새로 만든다(그래야 브라우저에 기억된 키가 매일 무효가 되지 않음).
페이지(index.html)는 WebCrypto 로 같은 방식으로 푼다.
"""
import base64
import hashlib
import json
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ITER = 600_000
ROOT = Path(__file__).resolve().parent.parent
SALT_FILE = ROOT / "data" / ".web_salt.json"


def get_salt(pw):
    if SALT_FILE.exists():
        j = json.loads(SALT_FILE.read_text())
        salt = base64.b64decode(j["salt"])
        if j.get("fp") == hashlib.sha256(salt + pw.encode()).hexdigest():
            return salt
    salt = os.urandom(16)  # 처음이거나 비밀번호가 바뀜
    SALT_FILE.parent.mkdir(parents=True, exist_ok=True)
    SALT_FILE.write_text(json.dumps({"salt": base64.b64encode(salt).decode(),
                                     "fp": hashlib.sha256(salt + pw.encode()).hexdigest()}))
    print("encrypt_data: 새 salt 생성(비밀번호 최초 설정 또는 변경)")
    return salt


def main():
    src, dst = Path(sys.argv[1]), Path(sys.argv[2])
    pw = os.environ.get("KPEC_WEB_PASSWORD", "")
    if len(pw) < 8:
        sys.exit("encrypt_data: KPEC_WEB_PASSWORD 가 없거나 8자 미만 — 암호화 없이 올리지 않는다")
    salt = get_salt(pw)
    key = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, ITER, dklen=32)
    aes = AESGCM(key)

    def enc(data: bytes) -> bytes:
        iv = os.urandom(12)
        return iv + aes.encrypt(iv, data, None)

    (dst / "days").mkdir(parents=True, exist_ok=True)
    (dst / "meta.json").write_text(json.dumps({"v": 1, "iter": ITER, "salt": base64.b64encode(salt).decode()}))
    (dst / "index.json.enc").write_bytes(enc((src / "index.json").read_bytes()))
    n = 0
    for f in sorted((src / "days").glob("*.json.gz")):
        (dst / "days" / (f.name + ".enc")).write_bytes(enc(f.read_bytes()))
        n += 1
    print(f"encrypt_data: index + {n}일 암호화")


if __name__ == "__main__":
    main()
