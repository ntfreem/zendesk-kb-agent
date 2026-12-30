# Optional: the agent also runs without Docker (pip install -e backend && python -m ticket_agent serve).
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FASTEMBED_CACHE=/srv/backend/.cache/fastembed
WORKDIR /srv/backend
COPY pyproject.toml ./
COPY ticket_agent ./ticket_agent
RUN pip install --no-cache-dir .
# Bake the embedding model into the image so the first request doesn't download it.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/srv/backend/.cache/fastembed')" \
 && chmod -R a+rX /srv/backend/.cache
# Run as an unprivileged user; the code and model stay root-owned and read-only to it.
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin agent
USER 10001
EXPOSE 8001
# Up when the server answers at all: without a key /api/health is 401, so the check holds no key.
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 CMD ["python", "-c", "import urllib.request as u, urllib.error as e\ntry:\n    u.urlopen('http://127.0.0.1:8001/api/health', timeout=4)\nexcept e.HTTPError:\n    pass"]
CMD ["python", "-m", "ticket_agent", "serve", "--host", "0.0.0.0", "--port", "8001"]
