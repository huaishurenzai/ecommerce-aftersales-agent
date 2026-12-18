"""第 13 天共享辅助函数：真实 MySQL 重置/快照查询与无代理 HTTP 调用。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

REPO_ROOT = Path(__file__).resolve().parent.parent
LOCAL_DIR = REPO_ROOT / ".local"

_NO_PROXY_OPENER = build_opener(ProxyHandler({}))


def _read_secret(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8").strip()


def run_mysql_sql(sql: str, *, use_admin: bool = True) -> list[list[str]]:
    """通过本机 mysql CLI 执行 SQL 并返回按行/列拆分的结果。"""
    host = os.getenv("AFTERSALES_MYSQL_HOST", "127.0.0.1")
    port = os.getenv("AFTERSALES_MYSQL_PORT", "3307")
    database = os.getenv("AFTERSALES_MYSQL_DB", "aftersales")

    if use_admin:
        user = os.getenv("AFTERSALES_MYSQL_ADMIN_USER", "root")
        password = os.getenv("AFTERSALES_MYSQL_ADMIN_PASSWORD") or _read_secret(
            LOCAL_DIR / "mysql-admin-password.txt"
        )
    else:
        user = os.getenv("AFTERSALES_MYSQL_USER", "aftersales")
        password = os.getenv("AFTERSALES_MYSQL_PASSWORD") or _read_secret(
            LOCAL_DIR / "mysql-password.txt"
        )

    env = os.environ.copy()
    if password:
        env["MYSQL_PWD"] = password

    cmd = [
        "mysql",
        f"--host={host}",
        f"--port={port}",
        f"--user={user}",
        "--default-character-set=utf8mb4",
        "--batch",
        "--skip-column-names",
        "--raw",
        database,
        "-e",
        sql,
    ]
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"mysql command failed (code={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )
    rows: list[list[str]] = []
    for line in proc.stdout.splitlines():
        if line.strip():
            rows.append(line.split("\t"))
    return rows


def reset_demo_order(order_id: str = "ORD-20261201-001") -> None:
    """重置指定演示订单的工单与预占/已退额度，并将签收时间设为 2 天前以防时效窗口漂移。"""
    if order_id != "ORD-20261201-001":
        raise ValueError(f"Unsupported demo order_id for reset: {order_id}")

    sql = """
    DELETE FROM aftersales_tickets WHERE order_id = 'ORD-20261201-001';
    UPDATE orders
       SET status = 'DELIVERED',
           delivered_at = NOW() - INTERVAL 2 DAY,
           paid_amount_cents = 21500,
           refunded_amount_cents = 0,
           reserved_amount_cents = 0
     WHERE order_id = 'ORD-20261201-001';
    UPDATE order_items
       SET refunded_quantity = 0,
           reserved_quantity = 0,
           refunded_amount_cents = 0,
           reserved_amount_cents = 0
     WHERE order_id = 'ORD-20261201-001';
    """
    run_mysql_sql(sql, use_admin=True)


def fetch_order_db_snapshot(
    order_id: str = "ORD-20261201-001",
    order_item_id: str | None = None,
) -> dict[str, Any]:
    """直查真实 MySQL，返回工单列表与订单/明细额度快照。"""
    ticket_rows = run_mysql_sql(
        f"""
        SELECT ticket_id, request_id, order_item_id, quantity, refund_amount_cents, status, trace_id
          FROM aftersales_tickets
         WHERE order_id = '{order_id}'
         ORDER BY created_at, ticket_id;
        """,
        use_admin=False,
    )
    tickets = [
        {
            "ticket_id": r[0],
            "request_id": r[1],
            "order_item_id": r[2],
            "quantity": int(r[3]),
            "refund_amount_cents": int(r[4]),
            "status": r[5],
            "trace_id": r[6],
        }
        for r in ticket_rows
    ]

    order_rows = run_mysql_sql(
        f"""
        SELECT paid_amount_cents, refunded_amount_cents, reserved_amount_cents
          FROM orders
         WHERE order_id = '{order_id}';
        """,
        use_admin=False,
    )
    assert len(order_rows) == 1, f"Expected 1 order row for {order_id}, got {order_rows}"
    order_snapshot = {
        "paid_amount_cents": int(order_rows[0][0]),
        "refunded_amount_cents": int(order_rows[0][1]),
        "reserved_amount_cents": int(order_rows[0][2]),
    }

    item_snapshot: dict[str, int] | None = None
    if order_item_id:
        item_rows = run_mysql_sql(
            f"""
            SELECT quantity, refunded_quantity, reserved_quantity,
                   paid_amount_cents, refunded_amount_cents, reserved_amount_cents
              FROM order_items
             WHERE order_item_id = '{order_item_id}';
            """,
            use_admin=False,
        )
        assert len(item_rows) == 1, f"Expected 1 item row for {order_item_id}, got {item_rows}"
        item_snapshot = {
            "quantity": int(item_rows[0][0]),
            "refunded_quantity": int(item_rows[0][1]),
            "reserved_quantity": int(item_rows[0][2]),
            "paid_amount_cents": int(item_rows[0][3]),
            "refunded_amount_cents": int(item_rows[0][4]),
            "reserved_amount_cents": int(item_rows[0][5]),
        }

    return {
        "tickets": tickets,
        "order": order_snapshot,
        "item": item_snapshot,
    }


def post_ticket(
    base_url: str,
    payload: dict[str, Any],
    *,
    trace_id: str,
    timeout: float = 10.0,
) -> tuple[int, dict[str, Any], float]:
    """向 Java 服务发送 POST /api/tickets（禁用系统代理），返回 (status, json_body, elapsed_ms)。"""
    url = f"{base_url.rstrip('/')}/api/tickets"
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        url,
        data=raw,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "X-Trace-Id": trace_id,
        },
        method="POST",
    )
    t0 = time.perf_counter()
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            body_text = resp.read().decode("utf-8", errors="replace")
            elapsed_ms = (time.perf_counter() - t0) * 1000
            return resp.status, json.loads(body_text), elapsed_ms
    except HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        elapsed_ms = (time.perf_counter() - t0) * 1000
        try:
            parsed = json.loads(body_text)
        except ValueError:
            parsed = {"raw": body_text}
        return exc.code, parsed, elapsed_ms
    except URLError as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000
        return 0, {"error": str(exc)}, elapsed_ms
