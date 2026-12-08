"""
Gunicorn production configuration for the Cloud Release Platform.
"""

import os

# Server socket
bind = "0.0.0.0:" + os.environ.get("PORT", "8000")

# Worker processes
workers = int(os.environ.get("GUNICORN_WORKERS", "4"))
worker_class = "sync"
timeout = 120

# Logging
accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info").lower()

# Process naming
proc_name = "cloud-release-platform"

# Restart workers after this many requests (guards against memory leaks)
max_requests = 1000
max_requests_jitter = 50
