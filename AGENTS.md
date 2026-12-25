# Repository notes for coding agents

This repo extends the Azure-Samples `foundry-hosted-agents-on-your-aks` sample
with five use cases on one BYO AKS cluster and Foundry project:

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
   `agt-demo-egress`, plus a stdlib-only dashboard (`dashboard/`) that
   runs as a pod in the `agent-governance` namespace
   (`scripts/deploy-dashboard.ps1`, workload identity, `k8s/dashboard.yaml`)
   or locally (`scripts/start-dashboard.ps1`, az login), and
   toggles both layers by creating agent versions. Deploy with
   `04-agent-governance/scripts/deploy.ps1`; modes are env vars
   (`GOVERNANCE_MODE`, `APPROVAL_MODE`), the policy needs a new image.
5. **Private MCP tool** (`05-private-mcp-tool/`): one hosted agent
   (`order-assistant`) calling an MCP server on Azure Functions Flex that is
   reachable only through a private endpoint in `vnet-private-tools`, peered
   with the AKS-managed VNet; egress is an allow-list RAI policy
   (`private-mcp-egress`, default Deny). AGT (`governance.py`,
   `policy/governance-policy.yaml`) governs the four MCP tools in-process:
   reads allowed, `cancel_order` require_approval, `delete_order` deny. The
   dashboard runs as a pod (`scripts/deploy-dashboard.ps1`, namespace
   `private-mcp`, port 8092). Provision with
   `scripts/provision-private-tool.ps1`, switch with `scripts/set-egress-policy.ps1`,
   deploy with `scripts/deploy.ps1`. Storage must stay private (subscription
   policy): the function uses VNet integration and identity-based storage.

Before working on it, read:

- `PROJECT-STATE.md`: what was built, how it's deployed, key API facts,
  known issues and possible next steps.
- `02-travel-multi-agent/AGENTS.md`: conventions for the travel agents and dashboard.
- `README.md`, `02-travel-multi-agent/README.md`,
  `02-travel-multi-agent/warm-pools/README.md`, `03-egress-guardrail/README.md`,
  `04-agent-governance/README.md` and `05-private-mcp-tool/README.md`:
  user-facing instructions.

Use cases 2 to 5 are separate azd projects. Their `init-*` scripts copy values
from the root azd environment, so keep the root `azure.yaml` and `.azure/` at
the repository root. Tests for all of them live in `tests/`
(`python -m unittest discover -s tests`).

For Foundry agent work, use the microsoft-foundry skill. Set
`AZURE_DEV_USER_AGENT=microsoft_foundry_skill` inline for azd commands.
Environment values come from `azd env get-values` (root, `02-travel-multi-agent/`,
`03-egress-guardrail/`, `04-agent-governance/` and `05-private-mcp-tool/`);
don't commit subscription IDs, keys or account emails, because this
repository is public.
