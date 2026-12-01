FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

# Install only the project runtime dependencies declared by pyproject.toml.
# The gate import path is standard-library-only; the project currently declares
# PyYAML as its sole required runtime dependency. Do not install the host's
# database, credential-store, or encryption integrations into task containers.
COPY pyproject.toml README.md ./
COPY api ./api
COPY automation ./automation
COPY companion ./companion
COPY core ./core
COPY defense ./defense
COPY evaluation ./evaluation
COPY integrations ./integrations
COPY hackback ./hackback
COPY knowledge ./knowledge
COPY providers ./providers
COPY skills ./skills
COPY ui ./ui
COPY voice ./voice
COPY yuki.py yuki_cli.py ./

RUN pip install --no-cache-dir . \
    && useradd --create-home --uid 10001 yuki \
    && mkdir -p /workspace \
    && chown yuki:yuki /workspace \
    && test -x /usr/local/bin/yuki-execution-gate

USER yuki
ENV YUKI_WORKSPACE=/workspace
ENTRYPOINT ["/usr/local/bin/yuki-execution-gate"]
