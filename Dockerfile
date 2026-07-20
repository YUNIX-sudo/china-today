# China Today — app image. Same image for every role (collector/l1/l2/publisher/all);
# the role is selected at runtime via the CT_ROLE env var (see main.py).
FROM python:3.11-slim

WORKDIR /app

# System deps: libmagic/gcc are occasionally needed by trafilatura/telethon transitive
# deps; kept minimal for the MVP (telegram + core pipeline only).
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml ./
COPY src ./src

RUN pip install --no-cache-dir .[rss,twitter,admin]

# Role comes from CT_ROLE (set per-service in docker-compose); --role falls back to it.
CMD ["python", "-m", "china_today.main"]
