# Test runner image: all Python tooling runs inside this container, never on the host.
FROM python:3.14-slim

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /work
COPY requirements_test.txt .
RUN pip install --no-cache-dir -r requirements_test.txt

# The repo itself is bind-mounted at /work by docker compose.
CMD ["pytest"]
