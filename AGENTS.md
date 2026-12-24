# Repository notes for coding agents

This repo extends the Azure-Samples `foundry-hosted-agents-on-your-aks` sample
with four use cases on one BYO AKS cluster and Foundry project:

1. **Single agent** (repository root: `azure.yaml`, `src/`, `provision_aks.*`):
   the original sample. It provisions the shared Foundry project, model and AKS
   connection that the other use cases reuse, so it must be deployed first.
2. **Travel multi-agent flow** (`02-travel-multi-agent/`): an orchestrator and
   three specialist hosted agents, plus an in-cluster dashboard.
3. **Egress guardrail** (`03-egress-guardrail/`): one hosted agent
   (`egress-probe`) for testing network egress guardrails (RAI policy egress
   rules). Deploy it with `03-egress-guardrail/scripts/deploy.ps1`, not plain
   `azd deploy`, because azd doesn't expand `${...}` in `policies`.
4. **Agent governance + egress** (`04-agent-governance/`): one hosted agent
   (`governed-ops`) whose input and tools are governed in-process by the
   Agent Governance Toolkit (`govern()`, policy in
   `agents/governed-ops/policy/governance-policy.yaml`), behind the RAI policy
   `agt-demo-egress`, plus a local stdlib-only dashboard (`dashboard/`) that
   toggles both layers by creating agent versions. Deploy with
   `04-agent-governance/scripts/deploy.ps1`; modes are env vars
   (`GOVERNANCE_MODE`, `APPROVAL_MODE`), the policy needs a new image.

Before working on it, read:

- `PROJECT-STATE.md`: what was built, how it's deployed, key API facts,
  known issues and possible next steps.
- `02-travel-multi-agent/AGENTS.md`: conventions for the travel agents and dashboard.
- `README.md`, `02-travel-multi-agent/README.md`,
  `02-travel-multi-agent/warm-pools/README.md`, `03-egress-guardrail/README.md`
  and `04-agent-governance/README.md`: user-facing instructions.

Use cases 2, 3 and 4 are separate azd projects. Their `init-*` scripts copy values
from the root azd environment, so keep the root `azure.yaml` and `.azure/` at
the repository root. Tests for all of them live in `tests/`
(`python -m unittest discover -s tests`).

For Foundry agent work, use the microsoft-foundry skill. Set
`AZURE_DEV_USER_AGENT=microsoft_foundry_skill` inline for azd commands.
Environment values come from `azd env get-values` (root, `02-travel-multi-agent/`,
`03-egress-guardrail/` and `04-agent-governance/`); don't commit subscription
IDs, keys or account emails, because this repository is public.
