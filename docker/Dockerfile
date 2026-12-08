# =============================================================================
# Multi-stage Dockerfile for the Cloud Release Platform
# =============================================================================
# Build:  docker build -f docker/Dockerfile -t cloud-release-platform .
# Run:    docker run -p 8000:8000 cloud-release-platform
# =============================================================================

# ---------------------------------------------------------------------------
# Stage 1 — Build / dependency installation
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS builder

LABEL stage="builder"

# Prevent Python from writing .pyc files and enable unbuffered stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

# Install build-essential for any C-extension wheels and curl for healthchecks
RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        build-essential \
        curl && \
    rm -rf /var/lib/apt/lists/*

# Copy only requirements first to leverage Docker layer caching
COPY requirements.txt .

# Install Python dependencies into a virtual-env so we can copy it cleanly
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# ---------------------------------------------------------------------------
# Stage 2 — Production image
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS production

LABEL maintainer="devops-team@cloud-release-platform.io" \
      version="1.0.0" \
      description="Cloud Release Platform — Automated Blue-Green Deployment Flask Application"

# Prevent Python from writing .pyc files and enable unbuffered stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install only runtime dependencies (curl for healthcheck)
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

# Copy the virtual-env from the builder stage
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Create a non-root user for security
RUN groupadd --gid 1000 appuser && \
    useradd --uid 1000 --gid appuser --shell /bin/bash --create-home appuser

# Set working directory
WORKDIR /app

# Copy application source
COPY app/ ./app/

# Copy the healthcheck script
COPY docker/docker-healthcheck.sh /usr/local/bin/docker-healthcheck.sh
RUN chmod +x /usr/local/bin/docker-healthcheck.sh

# Ensure the appuser owns the application directory
RUN chown -R appuser:appuser /app

# Default environment variables (can be overridden at runtime)
ENV APP_ENV=blue \
    APP_VERSION=1.0.0 \
    GIT_COMMIT=unknown \
    PORT=8000 \
    LOG_LEVEL=INFO \
    GUNICORN_WORKERS=2 \
    GUNICORN_THREADS=4 \
    GUNICORN_TIMEOUT=120

# Expose the application port
EXPOSE 8000

# Health check — verify the app responds on /health every 30s
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD ["/usr/local/bin/docker-healthcheck.sh"]

# Switch to non-root user
USER appuser

# Launch with Gunicorn
CMD ["gunicorn", \
     "--bind", "0.0.0.0:8000", \
     "--workers", "2", \
     "--threads", "4", \
     "--timeout", "120", \
     "--access-logfile", "-", \
     "--error-logfile", "-", \
     "--log-level", "info", \
     "app.wsgi:app"]
