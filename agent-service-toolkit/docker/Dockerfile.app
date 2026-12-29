FROM python:3.13.14-slim AS client

WORKDIR /app

ENV UV_PROJECT_ENVIRONMENT="/usr/local/"
ENV UV_COMPILE_BYTECODE=1

COPY pyproject.toml .
COPY uv.lock .
RUN pip install --no-cache-dir --upgrade "pip>=26.2.2" && pip install --no-cache-dir uv==0.13.5

# Install only the dependencies needed for the client application
# --frozen: Use exact versions from the lock file
# --only-group client: Only install dependencies marked as part of the "client" group in pyproject.toml
RUN uv sync --frozen --only-group client

FROM client AS toolkit
COPY src/client/ ./client/
COPY src/schema/ ./schema/
COPY src/voice/ ./voice/
COPY src/toolkit_demo.py .
CMD ["streamlit", "run", "toolkit_demo.py"]

FROM client AS refund
COPY src/refund_assets/ ./refund_assets/
COPY src/refund_portal.py src/streamlit_app.py ./
CMD ["streamlit", "run", "streamlit_app.py", "--server.headless=true", "--browser.gatherUsageStats=false"]
