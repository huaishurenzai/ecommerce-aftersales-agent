"""Run a single refund API worker with private local storage."""
import os
from pathlib import Path

import uvicorn

if __name__ == "__main__":
    if not os.environ.get("REFUND_ACCOUNTS"):
        raise SystemExit("Configure REFUND_ACCOUNTS before starting the refund API")
    path = Path(os.environ["SQLITE_DB_PATH"]).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.environ["LANGSMITH_TRACING"] = os.environ["LANGCHAIN_TRACING_V2"] = "false"
    uvicorn.run("refund_api:create_app", factory=True, host=os.getenv("REFUND_HOST", "127.0.0.1"),
                port=int(os.getenv("REFUND_PORT", "8091")), workers=1, access_log=False)
