# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# The private MCP tool dashboard as a pod (k8s/dashboard.yaml). Standard library
# only, so there's nothing to install. In the pod it uses AKS workload identity
# and the Kubernetes API instead of the Azure CLI and kubectl.

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DASHBOARD_HOST=0.0.0.0 \
    DASHBOARD_PORT=8090

WORKDIR /app
COPY *.py ./
COPY static ./static

RUN useradd --uid 10001 --no-create-home dashboard
USER 10001

EXPOSE 8090
CMD ["python", "server.py"]
