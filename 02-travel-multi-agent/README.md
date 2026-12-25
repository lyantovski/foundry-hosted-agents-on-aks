<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# Demo: travel concierge team on BYO AKS

> **Use case 2 of 5** in this repository. Deploy [use case 1](../README.md)
> (the single-agent sample at the repository root) first; it provisions the
> Foundry project and AKS connection this demo reuses. Use case 3 is the
> [egress guardrail demo](../03-egress-guardrail/README.md).

> [!CAUTION]
> **Preview feature. Not for production use.** Hosted agents on a BYO AKS
> cluster are a preview capability, and warm pools and some APIs and headers
> used here are preview or undocumented. They can change without notice. See
> the [repository disclaimer](../README.md).

This demo runs a small multi-agent team as Microsoft Foundry hosted agents on the
customer-managed AKS cluster that the root sample (use case 1) connects to
Foundry. A web
dashboard, running as a pod in the same cluster, shows what's running and lets
you chat with the agents.

| Agent | Role |
|-------|------|
| `travel-concierge` | Orchestrator. Calls the specialists as tools and combines their answers. |
| `travel-city-guide` | Specialist: places, food, culture and neighbourhoods. |
| `travel-itinerary-planner` | Specialist: day-by-day schedules. |
| `travel-budget-advisor` | Specialist: cost estimates and money-saving tips. |

All four agents are built from one image in [`agents/travel-concierge`](agents/travel-concierge);
`DEMO_AGENT_ROLE` selects the persona. The concierge calls each specialist
through its Foundry Responses endpoint with its own agent identity, so every
specialist runs in its own sandbox and appears separately in Foundry. It
forwards the platform's `x-agent-foundry-call-id` header, which Foundry needs
to resolve the caller of an agent-to-agent request, and reuses one specialist
session per conversation to keep follow-up calls warm.

## Architecture

![Architecture: the browser reaches the dashboard pod by port-forward; the dashboard calls Foundry Agent Service, which runs travel-concierge in a Kata sandbox pod; the concierge calls each specialist through Foundry, so each runs in its own sandbox; every agent calls gpt-oss-120b with its own identity](media/images/00-architecture.png)

- **Dashboard pod** (namespace `travel-demo`): reached with `kubectl
  port-forward`. Its workload identity calls the agents' Foundry Responses
  endpoints with Entra ID and reads Azure Resource Manager and the Kubernetes
  API (read-only ClusterRole).
- **Foundry Agent Service** holds the four agents, their versions, agent
  identities and sessions, and schedules one Kata VM **sandbox pod** per
  session on the AKS sandbox node pool.
- **Agent-to-agent:** the concierge's `ask_*` tools call each specialist back
  through Foundry (forwarding `x-agent-foundry-call-id`), so every specialist
  runs in its own sandbox with its own identity.
- **Model:** each agent calls `gpt-oss-120b` with its own identity. Traces go
  to Application Insights.

The dashboard shows the same diagram on its **Overview** tab. In text form:

```text
Browser ──port-forward──► dashboard pod (travel-demo namespace, workload identity)
                               │ Foundry data plane, ARM and Kubernetes API
                               ▼
                 Foundry Agent Service ──► travel-concierge sandbox ──┐
                                                                     │ tool calls via Foundry
              travel-city-guide / itinerary-planner / budget-advisor ◄┘
                 sandboxes (Kata VM isolation, AKS sandbox node pool)
                               │
                               ▼
                   gpt-oss-120b model deployment
```

## What the dashboard shows

- **Overview**: live counts of agents, sessions, sandbox pods and nodes; the
  request path from client to Foundry, AKS and the model; the agent team; and
  the [architecture diagram](#architecture).
- **Agents**: every hosted agent in the project, with version, status, image,
  CPU and memory, agent identity, environment, endpoint, recent sessions and a
  link to the agent in the Foundry portal.
- **Cluster**: AKS version, networking and node pools from Azure Resource
  Manager; nodes; and agent sandbox pods mapped to their agent and session.
  Optionally shows the Foundry system pods.
- **Try it**: chat with any agent. Each reply shows latency, cold or warm
  session start, sandbox setup time, tokens and the specialists consulted.

The header's moon/sun button switches between light and dark mode. The UI
follows the system setting until you choose, then remembers your choice.

For narrated videos of a real scenario and of each dashboard tab, with
screenshots, see the
[demo walkthrough](media/README.md).

The dashboard reads the Foundry data plane with the `Foundry User` role, the AKS
resource with `Reader`, and Kubernetes with a read-only `ClusterRole` for nodes,
pods and namespaces. It has no sign-in of its own, so it's exposed only as a
`ClusterIP` service. Don't expose it publicly.

## Screenshots

These are from a real run: a 6-day Los Angeles trip request sent to the
concierge, which consulted all three specialists.

**Overview.** Four hosted agents, four active sessions and four sandbox pods
on the AKS sandbox node, plus the request path from the client through Foundry
and the cluster to the model:

![Overview tab: agents, sessions, sandbox pods, request path and the agent team](media/images/05-overview-active.png)

**Try it.** The concierge's combined answer, with landmarks, neighbourhoods,
affordable shopping and a day-by-day itinerary built from the specialists'
replies:

![Try it tab: the travel-concierge reply with a day-by-day Los Angeles itinerary](media/images/01-try-it-la-plan.png)

**Cluster.** The AKS node pools (system and the Kata VM sandbox pool), the
nodes, and one sandbox pod per agent session, each mapped to its agent and
session in the Foundry project's namespace:

![Cluster tab: node pools, nodes and four agent sandbox pods running with Kata VM isolation](media/images/02-cluster-sandbox-pods.png)

**Agents.** Each hosted agent's status, version, resources, sessions and
sandbox pods, with its image, agent identity, endpoint and environment:

![Agents tab: concierge, budget advisor and city guide with their definitions and sessions](media/images/03-agents-details.png)

**Foundry trace.** In the Foundry portal (**Traces**), the concierge's run
shows the model calls and one tool call per specialist (`ask_city_guide`,
`ask_itinerary_planner`, `ask_budget_advisor`):

![Foundry trace of the concierge: chat calls to gpt-oss-120b and a tool call to each specialist](media/screenshots-la-trip/13-foundry-trace.png)

More screenshots, step by step, and the narrated videos are in the
[demo walkthrough](media/README.md).

## Prerequisites

- The root sample is provisioned and deployed, so its azd environment contains
  the Foundry project, ACR and `AKS_RESOURCE_ID`. See the [root README](../README.md).
- Azure CLI and azd signed in, with permission to create a managed identity and
  role assignments in the resource group.
- `kubectl` with a context for the cluster:
  `az aks get-credentials -g <resource-group> -n <cluster>`. By default the
  scripts use a context named after the cluster.

## Deploy

The demo is a separate azd project that deploys agents into the existing
Foundry project; it doesn't provision infrastructure.

**PowerShell**

```powershell
cd 02-travel-multi-agent
./scripts/init-demo-env.ps1      # copies the root azd environment into "travel-demo"
azd deploy                       # builds the image in ACR and creates the four agents
./scripts/grant-agent-roles.ps1  # model access for every agent; agent access for the concierge
./scripts/deploy-dashboard.ps1   # identity, image, and the dashboard pod
```

**Bash**

```bash
cd 02-travel-multi-agent
bash ./scripts/init-demo-env.sh
azd deploy
bash ./scripts/grant-agent-roles.sh
bash ./scripts/deploy-dashboard.sh
```

`grant-agent-roles` assigns, per agent identity:

| Agent | Role | Scope |
|-------|------|-------|
| All four | Cognitive Services OpenAI User | Foundry account |
| `travel-concierge` | Foundry Agent Consumer | Foundry project |

Rerun it after deploying a new agent; existing assignments are left unchanged.
New role assignments can take a few minutes to apply.

## Run the demo

```bash
kubectl -n travel-demo port-forward svc/travel-demo-dashboard 8080:80
```

Browse to <http://localhost:8080>. A suggested flow:

1. **Overview**: show the agents in Foundry and the empty sandbox pool.
2. **Try it**: ask `travel-concierge` to *Plan a 3-day trip to Tel Aviv for a
   couple who love food and the beach, on a mid-range budget.* The first call is
   a cold start; the reply lists the specialists consulted.
3. **Cluster**: four new sandbox pods appear, one for the concierge and one per
   specialist, each on the Kata-isolated sandbox node pool.
4. Send a follow-up: the reply shows a warm session.
5. **Agents**: open an agent in the Foundry portal to show the same agent,
   version and sessions there.

You can also invoke the agents from the CLI, for example
`azd ai agent invoke travel-concierge "Two days in Lisbon on a budget"`.

To run the dashboard locally instead, use your Azure CLI sign-in and kubeconfig:

```bash
cd 02-travel-multi-agent/dashboard
cp .env.example .env    # fill in the values from `azd env get-values`
pip install -r requirements.txt
uvicorn main:app --port 8080
```

## Capacity

Each active session holds a sandbox pod, and one concierge conversation uses
four. Foundry rejects new sessions with `aks_quota_exceeded` when the sandbox
pool is full.

- Foundry stops idle sessions automatically only when it can reach the hosting
  storage account to snapshot them. If the controller logs
  `InitializeSnapshotStorage Outcome=Degraded`, check the workload identity's
  Blob permissions and that the storage account is reachable from the cluster.
  Until then, sessions keep their pods and explicit stop requests fail.
- Use **Reset demo sessions** on the Cluster tab to delete the demo agents'
  sessions and free their pods. This removes those conversations.
- Add sandbox nodes for more concurrent conversations.
- A full trip plan makes several model calls. If the model deployment has a low
  tokens-per-minute limit, raise its `capacity` in the root `azure.yaml` and
  run `azd provision`. The concierge retries throttled specialist calls.

## Warm pools

Each new session normally waits ~7 s for its sandbox pod. Setting a warm
pool keeps a started standby session per agent so new conversations start in
about 2 s. See [warm-pools/](warm-pools/README.md) for the how-to, scripts and
measured results; standby pods use sandbox node capacity, so turn them off
after the demo.

## Clean up

**After each demo run**, return the cluster to 0 sandbox pods. Run this from
`02-travel-multi-agent/warm-pools/scripts`:

```powershell
./set-warm-pool.ps1 -Size 0 -DeleteSessions -Wait   # pools off + delete demo sessions
```

```bash
./set-warm-pool.sh --delete-sessions --wait 0
```

Setting the pool to 0 alone removes only unclaimed standby pods. Pods that
already answered a chat stay until their session is deleted. If you never
enabled warm pools, **Reset demo sessions** in the Cluster tab is enough.

To check for leftover sandboxes, list the sandbox deployments:

```bash
kubectl get deploy -n <sandbox-namespace> | grep sbx-
```

Delete only those whose session no longer appears in Foundry; see
[warm-pools/README.md](warm-pools/README.md#lessons-and-caveats).

**To remove the demo completely:**

```bash
kubectl delete namespace travel-demo
kubectl delete clusterrole,clusterrolebinding travel-demo-dashboard-reader
az identity delete -g <resource-group> -n id-travel-demo-dashboard
```

Delete the four agents with `azd ai agent delete <agent-name> --force` from this
folder, or in the Foundry portal.
