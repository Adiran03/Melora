"""Optional operator tool. Run with an independent, secret MELORA_BACKUP_KEY.
Install cryptography>=46.0.5 separately on the backup host only.
The key is 32 random bytes in standard base64, kept apart from the archive.
Run python encrypted_backup.py backup.enc, or add --verify to check integrity.
Only the optional login database is included. Never copy session credentials.
"""
import argparse
import base64
import json
import os
from pathlib import Path
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import community

MAGIC = b"Melora-statistics-v1\0"


def backup(path, key):
    if len(key)!=32:
        raise ValueError("A 32-byte key is required")
    with community.connection() as run:
        rows=run("SELECT uid,handle,joined,last_login,seconds,count_likes,songs,synced FROM listeners").fetchall()
    raw=json.dumps(rows,ensure_ascii=False).encode()
    nonce=os.urandom(12)
    encrypted=AESGCM(key).encrypt(nonce,raw,MAGIC)
    with path.open("xb") as file:
        file.write(MAGIC+nonce+encrypted)


def read(path,key):
    data=path.read_bytes()
    if not data.startswith(MAGIC) or len(key)!=32:
        raise ValueError("Invalid archive or key")
    data=data[len(MAGIC):]
    return json.loads(AESGCM(key).decrypt(data[:12],data[12:],MAGIC))


if __name__=="__main__":
    cli=argparse.ArgumentParser()
    cli.add_argument("path",type=Path)
    cli.add_argument("--verify",action="store_true")
    args=cli.parse_args()
    secret=base64.b64decode(os.environ["MELORA_BACKUP_KEY"],validate=True)
    if not args.verify:
        backup(args.path,secret)
    read(args.path,secret)
    print("Encrypted backup verified")
