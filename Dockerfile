FROM node:24-slim@sha256:ba849c60be29959425b8734d57b8b4b7d56f98edd9504c9af091d5281095a71e AS frontend-build

WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
COPY frontend/public ./public
COPY frontend/scripts ./scripts
COPY src /src
RUN npm run build

FROM python:3.12-slim@sha256:1e86da614d5e02d492a29b1f897d52896be42d33cf42f76cfa9b4299379697e0 AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_CONFIG_FILE=/dev/null

STOPSIGNAL SIGTERM

RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --create-home app \
    && install -d -m 0700 -o app -g app /var/lib/ecommerce/images /var/lib/ecommerce/checkpoints

WORKDIR /app

COPY pyproject.toml README.md ./
COPY requirements/build.txt requirements/runtime.txt ./requirements/
COPY alembic.ini ./
RUN python -m pip --isolated install --index-url https://pypi.org/simple \
    --no-cache-dir --only-binary=:all: --require-hashes \
    -r requirements/build.txt -r requirements/runtime.txt

COPY src ./src
COPY migrations ./migrations
RUN python -m pip --isolated install --no-deps --no-build-isolation --no-index . \
    && python -m pip check

USER app

EXPOSE 8000

CMD ["uvicorn", "ecommerce_agent.entrypoints.development:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM runtime AS demo

COPY --from=frontend-build /frontend/dist /app/frontend/dist
COPY scripts/seed_demo_data.py /app/scripts/seed_demo_data.py

CMD ["uvicorn", "ecommerce_agent.entrypoints.demo:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM demo AS portfolio-demo

USER root
RUN install -d -m 0700 -o app -g app /var/lib/ecommerce/portfolio-images
USER app
# Validate the installed wheel, including all checked-in normalized Demo assets.
RUN python -c "import asyncio; from ecommerce_agent.portfolio.catalog_seed import PRODUCTS, verified_image; assert len(PRODUCTS) == 15; assert sum(product.has_image for product in PRODUCTS) == 15; [asyncio.run(verified_image(product)) for product in PRODUCTS if product.has_image]"

COPY scripts/seed_portfolio_demo.py /app/scripts/seed_portfolio_demo.py

CMD ["uvicorn", "ecommerce_agent.entrypoints.portfolio_demo:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM runtime AS commerce-web

COPY --from=frontend-build /frontend/dist /app/frontend/dist
CMD ["uvicorn", "ecommerce_agent.entrypoints.commerce:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

FROM postgres:16-bookworm@sha256:bb3e1a57e5407e0a5280b4211980a5e537f4abd234a87014ac979849a78dd825 AS postgres-client

FROM runtime AS commerce-ops

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 liblz4-1 libzstd1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=postgres-client /usr/lib/postgresql/16/bin/pg_dump /usr/local/bin/pg_dump
COPY --from=postgres-client /usr/lib/postgresql/16/bin/pg_restore /usr/local/bin/pg_restore
USER app
ENTRYPOINT ["python", "-m", "ecommerce_agent.operations.deployment.cli"]
CMD ["--help"]

# Keep the default API image independent of the optional UI build.
FROM runtime AS final
