# Optional: the agent also runs without Docker (pip install -e backend && python -m ticket_agent serve).
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FASTEMBED_CACHE=/srv/backend/.cache/fastembed
WORKDIR /srv/backend
COPY pyproject.toml ./
COPY ticket_agent ./ticket_agent
RUN pip install --no-cache-dir .
# Bake the embedding model into the image so the first request doesn't download it.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5', cache_dir='/srv/backend/.cache/fastembed')"
EXPOSE 8001
CMD ["python", "-m", "ticket_agent", "serve", "--host", "0.0.0.0", "--port", "8001"]
