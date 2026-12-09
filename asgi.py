"""ASGI entrypoint so the Flask (WSGI) app can be served by uvicorn.

Local live-reload dev server (restarts on every code save):
    uvicorn asgi:asgi_app --reload --port 5000

Production (Render) also runs uvicorn with this entrypoint, single worker,
because background jobs are tracked in memory.
"""
from a2wsgi import WSGIMiddleware

from app import app

# workers=16: thread pool for the sync Flask views (long LLM calls must not block each other)
asgi_app = WSGIMiddleware(app, workers=16)
