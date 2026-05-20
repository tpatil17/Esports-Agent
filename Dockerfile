# Use slim Python image to keep the container small
FROM python:3.11-slim

WORKDIR /app

# Install dependencies first (separate layer so Docker caches them)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY liquipedia_tools.py .
COPY server.py .

# Seed cache — copied to /tmp/cache.db at first run if not already present
COPY cache_seed.db /app/cache_seed.db

# Cloud Run injects PORT and passes it to the container
ENV PORT=8080

# Run in SSE mode — Cloud Run will set MCP_API_KEY and LIQUIPEDIA_API_KEY
# via Secret Manager bindings defined in deploy.sh
CMD ["python", "server.py", "--transport", "sse"]
