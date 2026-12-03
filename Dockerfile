# Deal-Prep Copilot — Streamlit web UI (brief generation only) for Railway.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the package (dependencies come from pyproject.toml; README.md is its declared readme).
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

# Non-secret Streamlit settings.
COPY .streamlit/config.toml ./.streamlit/config.toml

# Run as an unprivileged user.
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8501

# Shell form so Railway's $PORT expands at runtime (defaults to 8501 locally).
CMD streamlit run src/deal_prep/ui/app.py --server.port=${PORT:-8501} --server.address=0.0.0.0 --server.headless=true
