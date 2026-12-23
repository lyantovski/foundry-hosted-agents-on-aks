# Travel concierge demo

This project was built with the microsoft-foundry skill. Before working on or answering questions about Foundry agents, read the microsoft-foundry skill first.

- `azure.yaml` deploys four hosted agents from one image in `agents/travel-concierge`; `DEMO_AGENT_ROLE` selects the persona.
- The concierge calls specialists through their Foundry Responses endpoints and must forward the platform `x-agent-foundry-call-id` header (see `specialists.py`).
- The dashboard in `dashboard/` runs in AKS from `k8s/dashboard.yaml`; deploy it with `scripts/deploy-dashboard.ps1` or `.sh`.
- Tests live in the repository's `tests/test_demo_*.py`.
