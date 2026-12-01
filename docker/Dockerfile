FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
WORKDIR /app

# Install the project as a package so pyproject.toml creates the reviewed
# yuki-execution-gate console entrypoint in /usr/local/bin.
COPY requirements.txt pyproject.toml README.md ./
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

RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir --no-deps . \
    && useradd --create-home --uid 10001 yuki \
    && mkdir -p /workspace \
    && chown yuki:yuki /workspace \
    && test -x /usr/local/bin/yuki-execution-gate

USER yuki
ENV YUKI_WORKSPACE=/workspace
ENTRYPOINT ["/usr/local/bin/yuki-execution-gate"]
