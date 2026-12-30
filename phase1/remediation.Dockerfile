FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY phase1/requirements.txt phase1/
RUN uv sync --locked --no-dev --no-install-project && \
    uv pip install --require-hashes -r phase1/requirements.txt
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 \
    DBT_SEND_ANONYMOUS_USAGE_STATS=false DBT_DISABLE_VERSION_CHECK=true \
    LANGGRAPH_STRICT_MSGPACK=true
# Resolve dbt's native driver at build time with a constant model only.
COPY dbt_project/profiles.yml dbt_project/dbt_project.yml /tmp/bootstrap/
RUN mkdir -p /tmp/bootstrap/models && echo 'select 1 as n' > /tmp/bootstrap/models/probe.sql && \
    cd /tmp/bootstrap && DII_DUCKDB_PATH=/tmp/probe.duckdb dbt run --profiles-dir . --no-version-check && \
    driver="$(find /root/.cache/com.getdbt/adbc -type f -name 'libadbc_driver_duckdb-*.so' | head -n 1)" && \
    test -s "$driver" && \
    cp "$driver" /usr/local/lib/libduckdb.so && \
    ln -sf /usr/local/lib/libduckdb.so /usr/local/lib/duckdb.so && \
    ldconfig && \
    rm -rf /tmp/bootstrap /tmp/probe.duckdb
COPY demo/case_004/ demo/case_004/
COPY dbt_project/ dbt_project/
COPY phase1/*.py phase1/
COPY phase1/dii_v1_1_kit/*.py phase1/dii_v1_1_kit/
COPY phase1/projects/ phase1/projects/
ENV HOME=/tmp
USER 65534:65534
ENTRYPOINT ["/app/.venv/bin/python", "-B", "phase1/remediation.py"]
