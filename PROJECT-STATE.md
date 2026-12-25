# Project state and handoff notes

Context for anyone (or any Copilot chat) continuing this work. It summarizes
what was built on top of the Azure-Samples `foundry-hosted-agents-on-your-aks`
sample, how it's deployed, and the non-obvious lessons learned. Environment
specifics (subscription, resource names, endpoints) live in the azd
environments, not in this file: run `azd env get-values` in the repo root
(environment for the original sample agent), in `02-travel-multi-agent/`
(environment `travel-demo`), `03-egress-guardrail/` (environment
`egress-test`), `04-agent-governance/` (environment `agent-governance`) and
`05-private-mcp-tool/` (environment `private-mcp`).

The repo is organized as five use cases: the single-agent sample at the
repository root (which provisions the shared Foundry project and AKS
connection), the travel multi-agent flow in `02-travel-multi-agent/`, the
egress guardrail demo in `03-egress-guardrail/`, agent governance + egress in
`04-agent-governance/` and a private MCP tool governed by AGT under an egress allow-list
(with an in-cluster dashboard) in `05-private-mcp-tool/`.

## What's here

| Path | What it is |
|---|---|
| `src/`, root `azure.yaml`, `provision_aks.*` | Use case 1, the original sample: one hosted agent (`agent-framework-agent-basic-responses-byoaks`) on a BYO AKS cluster. Root `azure.yaml` was extended with the hosting identity, storage, workload identity and App Insights IDs |
| `02-travel-multi-agent/agents/travel-concierge/` | Use case 2: one container image deployed as **4 hosted agents**; `DEMO_AGENT_ROLE` picks the persona |
| `02-travel-multi-agent/azure.yaml` | azd project for the 4 agents: `travel-concierge` (orchestrator), `travel-city-guide`, `travel-itinerary-planner`, `travel-budget-advisor` |
| `02-travel-multi-agent/dashboard/` | FastAPI + static web UI (dark mode, Overview / Agents / Cluster / Try it tabs), runs as a pod in AKS |
| `02-travel-multi-agent/k8s/dashboard.yaml` | Namespace `travel-demo`, service account with workload identity, read-only ClusterRole, Deployment, Service |
| `02-travel-multi-agent/scripts/` | `init-demo-env`, `grant-agent-roles`, `deploy-dashboard` (`.ps1` and `.sh`) |
| `02-travel-multi-agent/media/` | Narrated videos (`demo-walkthrough.mp4`, `la-trip-demo.mp4`), screenshots, and the Playwright + Azure Speech pipeline in `capture/` that regenerates them |
| `02-travel-multi-agent/warm-pools/` | Warm-pool (standby pool) guide, scripts, examples and measured results |
| `02-travel-multi-agent/warm-pools/warm-pool-api-guide.md` | Original warm-pool API guide from the AKS hosted-agents product group |
| `tests/test_demo_*.py` | Unit tests for the dashboard parsing and the agent roles (`python -m unittest`) |
| `03-egress-guardrail/` | Use case 3, a separate azd project (environment `egress-test`): the `egress-probe` hosted agent and an RAI policy with egress rules (allow fox.com, deny cnn.com) to test network egress guardrails. See `03-egress-guardrail/README.md`; tests in `tests/test_egress_probe.py` |
| `04-agent-governance/` | Use case 4, a separate azd project (environment `agent-governance`): the `governed-ops` hosted agent governed in-process by the Agent Governance Toolkit (4.1.0, `govern()`), behind the RAI policy `agt-demo-egress`, and a dashboard (`dashboard/`, Python stdlib) that toggles both layers by creating agent versions and runs 8 scenarios. The dashboard runs as a pod in the `agent-governance` namespace (`scripts/deploy-dashboard.ps1`: managed identity `id-governance-dashboard` via workload identity, roles scoped to the project, the RAI policy resource, AKS and App Insights; ClusterIP, port-forward to 8091) or locally with `az login` (`scripts/start-dashboard.ps1`, port 8090). Narrated walkthrough: `media/agent-governance-walkthrough.mp4` (recorder in `media/capture/`, reuses the travel capture tooling). See `04-agent-governance/README.md`; tests in `tests/test_governed_ops.py` and `tests/test_governance_dashboard.py` |
| `05-private-mcp-tool/` | Use case 5, a separate azd project (environment `private-mcp`): the `order-assistant` hosted agent calls an MCP server on Azure Functions Flex Consumption that is reachable only through a private endpoint in `vnet-private-tools` (10.100.0.0/24), peered with the AKS-managed VNet; the agent's egress is an allow-list RAI policy `private-mcp-egress` (default Deny; model path, telemetry and the tool host). `scripts/provision-private-tool.ps1` builds the network, private storage (blob/queue/table private endpoints, identity access) and the function; `set-egress-policy.ps1 -Mode Enforced|Audit|Off -ToolAction Allow|Deny [-NoModelRule]`; `run-mcp-test.ps1 [-Tool get_order_details|list_orders|cancel_order|delete_order] [-UseModel]`. AGT in the agent (env `GOVERNANCE_MODE`, `APPROVAL_MODE`; policy baked into the image): reads allowed, cancel require_approval, delete deny; MCP changes reset after 10 minutes. Dashboard pod: `scripts/deploy-dashboard.ps1` (namespace `private-mcp`, identity `id-mcp-dashboard`, port-forward 8092); video `05-private-mcp-tool/media/private-mcp-walkthrough.mp4`. See `05-private-mcp-tool/README.md`; tests in `tests/test_private_mcp.py` and `tests/test_private_mcp_dashboard.py` |

## How to run the travel demo (use case 2)

1. `az login`, kubectl context for the AKS cluster (`az aks get-credentials`).
2. Check the cluster is running: it's sometimes stopped to save cost
   (`az aks show ... --query powerState.code`; `az aks start` if `Stopped`).
3. Agents: `cd 02-travel-multi-agent; azd deploy` (set `AZURE_DEV_USER_AGENT=microsoft_foundry_skill`
   inline for azd), then `scripts/grant-agent-roles.ps1`.
4. Dashboard: `02-travel-multi-agent/scripts/deploy-dashboard.ps1`, then
   `kubectl -n travel-demo port-forward svc/travel-demo-dashboard 8080:80` and
   open http://localhost:8080.
5. After a demo: `02-travel-multi-agent/warm-pools/scripts/set-warm-pool.ps1 -Size 0 -DeleteSessions -Wait`
   (or **Reset demo sessions** in the dashboard) to get back to 0 sandbox pods.

Full instructions: `02-travel-multi-agent/README.md`. For the egress guardrail
demo (use case 3), follow `03-egress-guardrail/README.md`.

## Key technical facts

- **Foundry data-plane API** (`api-version=v1`, token for `https://ai.azure.com`):
  `GET /agents`, `GET|PATCH /agents/{name}`,
  `GET /agents/{name}/endpoint/sessions`,
  `DELETE /agents/{name}/endpoint/sessions/{id}` (works, 204),
  `POST .../sessions/{id}:stop` (returns 500 here, see below),
  Responses: `POST /agents/{name}/endpoint/protocols/openai/responses`
  (body accepts `agent_session_id`, `previous_response_id`).
- **Sandbox pods**: label `app.kubernetes.io/component=sandbox`; annotation
  `agents.ai.azure.com/labels` (written by Foundry's controller, undocumented)
  holds `agent_name`, `agent_version`, `session_id`. Each pod reserves ~0.5
  vCPU; the single D8 sandbox node holds about 12.
- **Orchestrator calls**: the concierge must forward
  `get_request_context().platform_headers()` (`x-agent-foundry-call-id`) to
  specialists, otherwise they return 200 with `status: failed` ("trusted user
  ID and call ID" error). It doesn't retry `aks_quota_exceeded`; on a failed
  run it retries once in the same session.
- **Model**: `gpt-oss-120b`, 10K TPM. Throttling, not sandbox startup,
  dominates long orchestrator runs.
- **Warm pools**: `PATCH /agents/{name}` with
  `{"agent_endpoint":{"standby_pool":{"size":N}}}`. Measured ~9 s cold vs
  ~2.3 s pooled for a new session. A claimed standby pod keeps its `wp-`
  annotation, so count in-use pods from Foundry's active sessions. Pool 0 only
  removes unclaimed standby pods. Details: `02-travel-multi-agent/warm-pools/README.md`.
- **Debug headers**: `x-ms-debug-latency-session-start-type` (`cold` /
  `pooled`) and `x-ms-debug-latency-*-ms` come from the live service but are
  undocumented.

## Known issues and gotchas

- **Idle sessions don't stop by themselves**: the hosting storage account has
  public network access disabled, so the controller logs
  `InitializeSnapshotStorage Outcome=Degraded` and `:stop` returns 500.
  Delete sessions instead.
- **Capacity**: one sandbox node, no autoscaling. A full node gives
  `aks_quota_exceeded` or `session_creation_failed`, and can leave orphaned
  `sbx-*` deployments with no Foundry session; delete those with kubectl
  after checking the session list.
- An earlier remote invoke of the root sample agent failed with
  `EgressPolicyConflict` (409, shown as 500) in the controller logs; local
  `--local` runs were unaffected.
- **Egress guardrails**: an RAI policy's `egressPolicy` (API `2026-09-01`) is
  enforced by `foundry-egress-proxy` on the sandbox node, and each decision
  lands in App Insights as a `NetworkEgressDecision` dependency
  (`customDimensions.effectiveDecision`: `Allow`, `Deny`, `AuditWouldDeny`).
  `FOUNDRY_*` and `AGENT_*` env var names are reserved for the platform.
- **Egress policy changes apply to new sessions**: a sandbox reads the policy
  when its session starts and keeps it. Changing rules or mode needs only new
  sessions (verified: Enforced -> Audit with no new version); attaching or
  detaching a policy changes the agent definition and needs a new version.
- **Egress allow-lists (default Deny)**: Foundry's built-in rule
  (`foundry-token-injection`) only allows `/api/projects/...` on the account
  host, so allow `/openai/*` on the account host or the model call gets 403
  `egress_policy_denied`. The agent's telemetry exporter also goes through the
  proxy (`*.in.applicationinsights.azure.com`). With no policy attached, the
  sandbox reaches private networks directly, without the proxy. Rules match the
  host name, so a private endpoint's FQDN works like a public one.
- **Subscription storage policy**: an organization-level policy forces new
  storage accounts to public network access Disabled and shared keys off, and
  reverts changes. Functions need VNet integration, storage private endpoints
  and identity-based `AzureWebJobsStorage__accountName` (use case 5 does this).
  For Flex apps, read `properties.defaultHostName` with `az resource show`;
  `az network private-endpoint dns-zone-group show` succeeds even when the
  group doesn't exist (check with `list`).
- **New agent version without a rebuild**: `POST /agents/{name}/versions`
  with `{definition, description, metadata}` copied from `versions.latest`
  (changed env vars or `rai_config`) creates a version in seconds with the same
  image and agent identity. Use case 4's dashboard toggles guardrails this way.
- **Agent Governance Toolkit 4.1.0** (`agent-governance-toolkit[core]`,
  `agentmesh.governance.govern`): `deny_overrides` by default (any matching
  deny wins, order doesn't matter); conditions support `==`, `!=`, `in [...]`
  and `and`, but not `not in` or booleans; `require_approval` goes to an
  `ApprovalHandler`; the audit log is hash-chained. The base package has no
  `govern()`; install the `[core]` extra.
- **Agent Framework middleware short-circuit**: the Responses host runs agents
  with `stream=True`, so agent middleware that answers without the model must
  set `context.result = ResponseStream(updates, finalizer=AgentResponse.from_updates)`.
- **Model content filter**: with AGT off, jailbreak prompts are rejected by the
  `gpt-oss-120b` deployment's `Microsoft.DefaultV2` filter
  (`JailbreakBlockList`), surfacing as a failed run with `content_filter`.
- **Dashboard caching**: assets use content-hash URLs and `no-cache`; the API
  has an 8 s server cache that the Refresh buttons bypass (`?fresh=true`).
  The Agents tab's **Runtime** field is the live pod state; **Deployment**
  (`active`) only means the version is deployed.
- **Scripts**: `.ps1` files have a `#!/usr/bin/env pwsh` shebang so they run
  from Git Bash; the `.sh` versions need `curl` and `jq`.
- **Local tooling** (author's machine): PyPI downloads were blocked, so
  `uv.lock` was edited by hand / `uv lock --offline`. ffmpeg 9 needs
  `-/filter_complex <file>`. Narration uses Azure Speech with Entra auth
  (needs the Cognitive Services Speech User role on the Foundry account; key
  auth is disabled). The recorder uses its own Edge profile in
  `02-travel-multi-agent/media/capture/.edge-profile` (git-ignored, sign in once with
  `login-foundry.js`).

## Local-only files (not in git)

`.azure/`, `02-travel-multi-agent/.azure/`, `03-egress-guardrail/.azure/`,
`04-agent-governance/.azure/` and `05-private-mcp-tool/.azure/` (azd environments), `02-travel-multi-agent/media/capture/node_modules`,
`.edge-profile/` and `.narration/`. Recreate the use-case environments with
`02-travel-multi-agent/scripts/init-demo-env.ps1`,
`03-egress-guardrail/scripts/init-env.ps1`,
`04-agent-governance/scripts/init-env.ps1` and
`05-private-mcp-tool/scripts/init-env.ps1` if they're missing.

## Possible next steps

- Raise model capacity, or add a sandbox node / autoscaler, for a smoother demo.
- Fix snapshot storage networking so idle sessions stop automatically.
- Show warm-pool state (pool size, standby pods) directly in the dashboard.
