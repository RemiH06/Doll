# `doll servir` para quien llama al modelo por su cuenta (Wicker). La imagen no trae floppies: entran al volumen
# con `doll importar` (ver compose.yaml).
FROM rust:1.100-slim-trixie AS parser
WORKDIR /parser
COPY parser/Cargo.toml parser/Cargo.lock ./
COPY parser/src src
RUN cargo build --release --locked

FROM python:3.13.17-slim-trixie AS entorno
COPY --from=ghcr.io/astral-sh/uv:0.12.5 /uv /usr/local/bin/uv
# git: `bakers` se instala desde su repo, en el commit que fija uv.lock.
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_PYTHON_DOWNLOADS=never UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY parser/pyproject.toml parser/Cargo.toml parser/
COPY src src
RUN uv sync --frozen --no-dev --no-editable --no-install-package doll-parser
# Junto al intérprete, donde lo busca `doll.parser`.
COPY --from=parser /parser/target/release/doll-parser .venv/bin/

FROM python:3.13.17-slim-trixie
# openssh-client: `doll importar` comprueba la firma con ssh-keygen.
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --no-create-home doll && install -d -o doll -m 700 /datos
COPY --from=entorno /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH DOLL_HOME=/datos PYTHONDONTWRITEBYTECODE=1
USER doll
EXPOSE 8130
ENTRYPOINT ["doll"]
# Escuchar en todas las interfaces solo vale porque el contenedor no publica puertos.
CMD ["servir", "--host", "0.0.0.0"]
