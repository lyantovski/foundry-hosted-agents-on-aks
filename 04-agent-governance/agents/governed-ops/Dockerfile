# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

FROM ghcr.io/astral-sh/uv:0.11.7 AS uv
FROM python:3.13-slim

ENV PYTHONNOUSERSITE=1

# curl lets run_command demonstrate network commands (and the exfiltration scenario).
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /uvx /bin/

WORKDIR /app/user_agent
COPY pyproject.toml uv.lock uv.toml requirements-governance.txt ./
RUN uv sync --frozen --no-dev --no-install-project
# The Agent Governance Toolkit is installed on top of the locked Agent Framework
# environment, pinned to the version this sample was tested with.
RUN uv pip install --python .venv/bin/python -r requirements-governance.txt

COPY . .

EXPOSE 8088

RUN PYTHONDONTWRITEBYTECODE= .venv/bin/python -m compileall -q $(.venv/bin/python -c "import sysconfig as s; print(s.get_paths()['stdlib'], s.get_paths()['purelib'])") || true; \
    PYTHONDONTWRITEBYTECODE= .venv/bin/python -m compileall -q -x '[.]venv' .

CMD ["/app/user_agent/.venv/bin/python", "main.py"]
