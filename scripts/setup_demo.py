"""Create a private Compose configuration for the seeded buyer."""

import json
import os
from pathlib import Path
import secrets

ROOT = Path(__file__).resolve().parents[1]


def create_config(root: Path) -> None:
    template = (root / ".env.example").read_text(encoding="utf-8").splitlines()
    account = json.dumps({"U-1001": secrets.token_urlsafe(32)}, separators=(",", ":"))
    values = {
        "MYSQL_ROOT_PASSWORD": secrets.token_hex(24),
        "AFTERSALES_DB_PASSWORD": secrets.token_hex(24),
        "REFUND_MQ_PASSWORD": secrets.token_hex(24),
        "REFUND_ACCOUNTS": f"'{account}'",
        "REFUND_APPROVAL_USERS": "U-1001:" + secrets.token_urlsafe(32),
    }
    lines = []
    for line in template:
        key, separator, _ = line.partition("=")
        if separator and key in values:
            line = f"{key}={values.pop(key)}"
        lines.append(line)
    if values:
        raise ValueError("模板缺少配置项 " + ", ".join(values))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    with os.fdopen(os.open(root / ".env", flags, 0o600), "w", encoding="utf-8", newline="\n") as file:
        file.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    try:
        create_config(ROOT)
    except FileExistsError:
        raise SystemExit("已存在 .env，请直接编辑该文件。") from None
    print("已为演示账号 U-1001 生成 .env。请检查模型配置，并妥善保管文件中的密钥。")
