# Repository notes for coding agents

This repo extends the Azure-Samples `foundry-hosted-agents-on-your-aks` sample
with three use cases on one BYO AKS cluster and Foundry project:

1. **Single agent** (repository root: `azure.yaml`, `src/`, `provision_aks.*`):
   the original sample. It provisions the shared Foundry project, model and AKS
   connection that the other use cases reuse, so it must be deployed first.
2. **Travel multi-agent flow** (`02-travel-multi-agent/`): an orchestrator and
   three specialist hosted agents, plus an in-cluster dashboard.
3. **Egress guardrail** (`03-egress-guardrail/`): one hosted agent
   (`egress-probe`) for testing network egress guardrails (RAI policy egress
   rules). Deploy it with `03-egress-guardrail/scripts/deploy.ps1`, not plain
   `azd deploy`, because azd doesn't expand `${...}` in `policies`.

Before working on it, read:

- `PROJECT-STATE.md`: what was built, how it's deployed, key API facts,
  known issues and possible next steps.
- `02-travel-multi-agent/AGENTS.md`: conventions for the travel agents and dashboard.
- `README.md`, `02-travel-multi-agent/README.md`,
  `02-travel-multi-agent/warm-pools/README.md` and `03-egress-guardrail/README.md`:
  user-facing instructions.

Use cases 2 and 3 are separate azd projects. Their `init-*` scripts copy values
from the root azd environment, so keep the root `azure.yaml` and `.azure/` at
the repository root. Tests for all three live in `tests/`
(`python -m unittest discover -s tests`).

For Foundry agent work, use the microsoft-foundry skill. Set
`AZURE_DEV_USER_AGENT=microsoft_foundry_skill` inline for azd commands.
Environment values come from `azd env get-values` (root, `02-travel-multi-agent/`
and `03-egress-guardrail/`); don't commit subscription IDs, keys or account
emails, because this repository is public.
