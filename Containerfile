FROM ghcr.io/astral-sh/uv:0.8.2 AS uv
FROM python:3.13-slim AS build

COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /build
ENV UV_PROJECT_ENVIRONMENT=/opt/abeval
COPY pyproject.toml uv.lock README.md ./
COPY abevalflow/ abevalflow/
RUN uv sync --locked --no-cache --no-dev --no-editable

FROM python:3.13-slim

COPY --from=build /opt/abeval /opt/abeval
COPY examples/lightspeed/legacy-dataset.json /opt/abeval-datasets/legacy.json
ENV PATH="/opt/abeval/bin:${PATH}" HOME=/tmp PYTHONDONTWRITEBYTECODE=1
USER 1001
ENTRYPOINT ["abeval"]
