<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# A private MCP tool: governed by AGT, under an egress allow-list

> **Use case 5 of 5** in this repository. Deploy [use case 1](../README.md)
> (the single-agent sample at the repository root) first; it provisions the
> Foundry project and AKS connection this use case reuses. It has its own
> agent, RAI policy, network, dashboard and azd environment.

> [!CAUTION]
> **Preview feature. Not for production use.** Hosted agents on a BYO AKS
> cluster are a preview capability, and the Agent Governance Toolkit is in
> public preview. See the [repository disclaimer](../README.md).

The main reason to run Foundry hosted agents on your own AKS cluster is to put
the agent's code next to systems that exist only on your network. This use
case shows that: a hosted agent, `order-assistant`, manages orders through an
**MCP tool server that has no public access at all**. It reaches it over the
cluster's network, through VNet peering and a private endpoint. Two
independent controls decide what it may do:

- The **Agent Governance Toolkit (AGT)**, inside the agent, decides **which
  tool** may run: reads are allowed, `cancel_order` needs a human approval,
  `delete_order` is always denied.
- Foundry's **network egress guardrail**, configured as an allow-list outside
  the sandbox, decides **which hosts** the sandbox may reach: the model and the
  private tool.

A dashboard, running as a pod in its own namespace, switches both layers,
runs the scenario matrix and shows every decision.

- [Watch the walkthrough](#watch-the-walkthrough)
- [How it works](#how-it-works)
- [How AGT controls the tools](#how-agt-controls-the-tools)
- [How the egress allow-list controls the tool](#how-the-egress-allow-list-controls-the-tool)
- [Deploy](#deploy)
- [Use the dashboard](#use-the-dashboard)
- [Try it from the command line](#try-it-from-the-command-line)
- [Measured results](#measured-results)
- [Do it by hand](#do-it-by-hand)
- [Files](#files)
- [Limits](#limits)
- [Clean up](#clean-up)

## Watch the walkthrough

[**private-mcp-walkthrough.mp4**](media/private-mcp-walkthrough.mp4) is a
narrated walkthrough recorded against the in-cluster dashboard, with the waits
(cold starts, model calls, telemetry) cut out. It covers the architecture, then
the scenario matrix: everything on (read allowed, cancel held, delete denied,
also through the model), auto-approve (cancel goes through, delete still
denied), AGT off (the delete goes through), the tool's host denied at the
egress proxy, and the model path left out of the allow-list.

![Architecture: the dashboard calls Foundry, which runs order-assistant in a Kata sandbox pod on AKS; AGT checks each MCP tool call in the agent, the egress proxy checks each host; the MCP server on Azure Functions is reachable only through a private endpoint in a peered tools network](media/01-architecture.png)

To record it again, run [`media/capture/record-walkthrough.js`](media/capture/record-walkthrough.js)
with the in-cluster dashboard port-forwarded to 8092, after synthesizing
`narration.json` with `02-travel-multi-agent/media/capture/synthesize-narration.ps1`,
then build the MP4 with
`node ../../../02-travel-multi-agent/media/capture/build-video.js .narration ../private-mcp-walkthrough.mp4`
(the same tooling as use cases 2 and 4).

## How it works

```
 order-assistant sandbox pod (Kata VM, AKS sandbox pool, AKS-managed VNet 10.224.0.0/12)
   │ DNS: func-mcp-<id>.azurewebsites.net → 10.100.0.7 (private DNS zone linked to the AKS VNet)
   ▼
 foundry-egress-proxy (outside the sandbox) ── RAI policy private-mcp-egress (default Deny)
   │   allow  <account>.services.ai.azure.com /openai/*   (model)
   │   allow  *.in.applicationinsights.azure.com …        (the agent's telemetry)
   │   allow | deny  func-mcp-<id>.azurewebsites.net      (the private MCP tool)
   ▼ VNet peering
 vnet-private-tools 10.100.0.0/24
   ├─ private-endpoints subnet: endpoint for the function (10.100.0.7) and its storage (blob, queue, table)
   └─ function-integration subnet: the function app's outbound traffic (to its private storage)
        MCP server on Azure Functions Flex Consumption (Python 3.13, /mcp, streamable HTTP)
        public site: deny all → "403 Ip Forbidden" from the internet
```

- **The tool is private.** The function app's public site denies every
  request. Only the private endpoint in the tools network serves it. Its
  storage account has no public access either; the function reaches it through
  VNet integration and private endpoints, with its managed identity.
- **The agent reaches it over the network.** The tools network is peered with
  the cluster's network. The `privatelink.azurewebsites.net` DNS zone is linked
  to both, so the sandbox resolves the function's normal host name to its
  private IP through the cluster's DNS. Foundry needs no special setup for this.
- **The egress policy decides whether it may.** With a policy attached, the
  sandbox's outbound HTTP(S) goes through Foundry's egress proxy, which checks
  the host against the rules. Rules match host names, so the private tool's
  rule is just its FQDN.

The agent ([`agents/order-assistant`](agents/order-assistant/main.py)) is an
Agent Framework agent with four tools: `get_order_details`, `list_orders`,
`cancel_order` and `delete_order`. Each tool call first asks AGT
([`governance.py`](agents/order-assistant/governance.py)); if AGT lets it
through, it opens a short MCP session
([`private_mcp.py`](agents/order-assistant/private_mcp.py)) and reports a
clear outcome instead of failing the run:

| Outcome | Meaning |
|---|---|
| `ok` | The private MCP server answered |
| `blocked_by_governance` | AGT denied the tool call; nothing was sent |
| `pending_approval` | AGT is holding the tool call for a human approval; nothing was sent |
| `blocked_by_egress_policy` | Foundry's egress proxy denied the host: HTTP 403 `egress_policy_denied` |
| `forbidden` | Another 403, for example the function's public site ("Ip Forbidden") |
| `unreachable` | DNS, connection or timeout error |

The MCP server applies cancellations and deletions to its in-memory demo data
and undoes them after 10 minutes, so the demo stays repeatable.

A message that starts with `/tool <name> <json-arguments>` calls the MCP tool
directly, without the model, so a test depends only on AGT, the network path
and the egress policy. Other messages go to the model (`gpt-oss-120b`), which
calls the same tools through the same AGT check.

## How AGT controls the tools

The policy is [`agents/order-assistant/policy/governance-policy.yaml`](agents/order-assistant/policy/governance-policy.yaml),
evaluated in-process with AGT's `govern()` before every MCP call. Each call
becomes an action whose `type` is the tool name:

| Rule | Tool | Decision |
|---|---|---|
| `allow-read-tools` | `get_order_details`, `list_orders` | allow |
| `approve-cancellations` | `cancel_order` | require_approval (approver `order-desk-lead`) |
| `block-order-deletion` | `delete_order` | deny, in every approval mode |
| (default) | any other tool | deny (fail closed) |

Two environment variables on the agent version set how the decisions are used:

| Variable | Values | Effect |
|---|---|---|
| `GOVERNANCE_MODE` | `enforce` (default), `audit`, `off` | `enforce` blocks denied calls and holds approvals; `audit` records the decision but runs the call; `off` doesn't evaluate at all (`not_evaluated`) |
| `APPROVAL_MODE` | `hold` (default), `auto` | What the approval handler does with `require_approval`: keep it pending, or approve it. Only matters with `enforce` |

**Why both layers.** Every MCP call is the same `POST /mcp` to the same host,
so the egress proxy can only allow or deny the whole server: it can't tell a
read from a delete. AGT can, because it runs in the agent and sees the tool
and its arguments. The egress allow-list stays the outer boundary that the
agent's code can't switch off; AGT is in-process, so buggy or compromised agent
code could skip it.

Changing a mode creates a new agent version (environment variables, no
rebuild). Changing the rules in the YAML file needs a new image
(`./scripts/deploy.ps1`).

## How the egress allow-list controls the tool

[`scripts/set-egress-policy.ps1`](scripts/set-egress-policy.ps1) writes the RAI
policy `private-mcp-egress` with **default action Deny** and these rules:

| Rule | Host (path) | Why |
|---|---|---|
| `foundry-model` | `<account>.services.ai.azure.com` (`/openai/*`) | The agent calls the model at `/openai/v1`. Foundry's built-in rule (`foundry-token-injection`) only allows `/api/projects/...` on that host, so without this rule **the model call itself is denied** |
| `telemetry-*` | `*.in.applicationinsights.azure.com`, `*.livediagnostics.monitor.azure.com`, `settings.sdk.monitor.azure.com` | The agent's own spans go through the proxy too; without these rules they're dropped |
| `private-mcp-tool` | `func-mcp-<id>.azurewebsites.net` | **Allow** or **Deny**: the switch this demo is about |

And three modes:

| `-Mode` | Effect |
|---|---|
| `Enforced` | Denied requests get HTTP 403 from the proxy |
| `Audit` | Nothing is blocked; would-be denials are logged as `AuditWouldDeny` |
| `Off` | The policy is detached from the agent: no proxy, the sandbox reaches the private network directly (Foundry's own network policy still applies) |

**When changes apply.** A sandbox reads the egress policy when its session
starts. After you change the rules or the mode, the next **new session** uses
them; no new agent version is needed (verified by switching Enforced to Audit).
Attaching or detaching the policy (`-Mode Off` and back) changes the agent
definition, so the script then creates a new agent version from the latest one
(same image, no rebuild). Either way it deletes the agent's sessions, so the
next request starts a fresh sandbox.

## Deploy

Prerequisites: use case 1 deployed, the AKS cluster running, `az login` and
`azd auth login`, PowerShell 7. The account needs rights to create network,
storage and web resources and role assignments in the resource group, and to
add a peering to the cluster's AKS-managed network. From the
`05-private-mcp-tool` folder:

```powershell
./scripts/init-env.ps1                 # azd environment 'private-mcp' from the root environment
./scripts/provision-private-tool.ps1   # tools VNet, peering, private DNS, private storage, function + private endpoint, deploy the MCP server
./scripts/set-egress-policy.ps1        # RAI policy 'private-mcp-egress': Enforced, tool Allow
./scripts/deploy.ps1                   # build and create the order-assistant agent (with AGT) and the policy attached
./scripts/grant-agent-roles.ps1        # model access for the agent identity (first deploy only)
./scripts/deploy-dashboard.ps1         # the dashboard as a pod in the 'private-mcp' namespace
kubectl -n private-mcp port-forward svc/mcp-dashboard 8092:80   # http://localhost:8092
```

`provision-private-tool.ps1` takes about 15 minutes the first time (private
endpoints and DNS are slow to create) and can be run again: every step checks
what exists. It ends with a check from your machine, which should get
**HTTP 403** from the function's public endpoint.

Why storage is private as well: in subscriptions whose policy forces storage
accounts to "public network access disabled", a function app can't reach its
storage over the internet. The script gives the function VNet integration and
private endpoints for its storage, and switches it to identity-based storage
(`AzureWebJobsStorage__accountName`), so it works under that policy and keeps
the whole tool off the internet.

Use `scripts/deploy.ps1` rather than plain `azd deploy`: azd doesn't expand
`${MCP_RAI_POLICY_ID}` in `policies`, and the policy ID contains the
subscription ID, which shouldn't be committed. The image installs
`agent-governance-toolkit[core]==4.1.0` on top of the locked Agent Framework
environment.

`deploy-dashboard.ps1` works like use case 4's: a managed identity
`id-mcp-dashboard` with a federated credential for the
`private-mcp/mcp-dashboard` service account (AKS workload identity), granted
only Foundry User on the project, Cognitive Services Contributor on the RAI
policy resource, and Reader on the cluster and Application Insights; a
read-only ClusterRole to list the agent's sandbox pods; an image built with
`az acr build` (Python standard library only); and
[`k8s/dashboard.yaml`](k8s/dashboard.yaml) with a **ClusterIP** Service. Reach
it only with `kubectl port-forward`: it has no sign-in of its own, and its
identity can change the guardrail and invoke the agent. Locally,
`python dashboard/server.py` runs the same UI on http://localhost:8092 with
your Azure CLI sign-in.

## Use the dashboard

![Request log across configurations: allowed reads, a held cancellation, deletes blocked by AGT, the tool's host blocked by the egress proxy, and the model call blocked when the model path isn't allowed](media/02-request-log-matrix.png)

1. **Architecture.** The diagram above, colored for the active
   configuration: the AGT and egress-proxy boxes turn amber in audit and red
   when off, and an arrow turns red and dashed when the allow-list denies it.

   ![Architecture with the private tool's host denied: the arrow from the egress proxy to the tools network turns red and dashed](media/07-architecture-tool-denied.png)

2. **Guardrails.** AGT governance mode (Enforce, Audit, Off) and approvals
   (Hold, Auto-approve); egress mode (Enforced, Audit, Off), the private tool's
   host (Allow, Deny) and the model path (Allow, Not in the list). **Apply**
   writes the RAI policy's rules and mode (no new version), creates a new agent
   version only for AGT modes or attaching and detaching the policy, and
   deletes the old sessions. The steps it took appear below the button.

   ![Guardrails: AGT governance mode and approvals on the left, the egress allow-list mode, tool host and model path on the right](media/04-guardrails.png)

3. **Scenarios.** Read an order, list orders, cancel an order, delete an order
   (directly with `/tool`), and the model asked to read or delete. Each card
   shows the **Expected** result for the active configuration; **Run all**
   runs the matrix.

   ![Scenario cards after Run all in the default configuration: reads allowed, the cancellation pending approval, both deletes blocked by AGT, each matching its expected result](media/05-scenarios.png)

4. **Request log.** Every request with its configuration, expected and actual
   result, **Decided by** (AGT policy, AGT approval, egress allow-list, the
   model path, or nothing), the rule, HTTP status and latency. Select a row
   for the raw record: the AGT decision with its audit-log hash, the MCP result
   or the proxy's 403 body.

   ![Request log with the raw record of a blocked delete: executed false, outcome blocked_by_governance, AGT decision deny by rule block-order-deletion and its audit-log hash](media/06-agt-decision-detail.png)

5. **Runtime** and **Decisions.** Sandbox pods, sessions and agent versions;
   AGT decisions per tool and egress decisions per host from Application
   Insights (Foundry's own project calls and the telemetry hosts are hidden).

   ![Runtime and Decisions: the Kata sandbox pod, its session and every agent version with its AGT and egress settings; AGT allow and deny decisions next to the egress proxy's Allow decisions for the model and the private tool](media/08-runtime.png)

![Decisions from Application Insights: AGT decisions per tool and order, and egress proxy decisions per host and path](media/03-decisions.png)

## Try it from the command line

The dashboard does all of this with buttons; the scripts do the same from a
terminal. Run them from the `05-private-mcp-tool` folder after `az login`. Two
scripts do the work: [`set-egress-policy.ps1`](scripts/set-egress-policy.ps1)
changes what the egress proxy allows, and
[`run-mcp-test.ps1`](scripts/run-mcp-test.ps1) sends one request and shows
what happened.

### Script options

**`set-egress-policy.ps1`** rebuilds the whole policy from its parameters on
every call: nothing carries over from the previous call. With no parameters
you get the normal configuration (Enforced, tool allowed, model and telemetry
allowed).

| Option | Values (default first) | Effect |
|---|---|---|
| `-Mode` | `Enforced`, `Audit`, `Off` | `Enforced`: denied requests get HTTP 403. `Audit`: nothing is blocked; would-be denials are logged as `AuditWouldDeny`. `Off`: the policy is detached from the agent (new agent version), so there's no egress proxy at all |
| `-ToolAction` | `Allow`, `Deny` | The rule for the private MCP tool's host (`private-mcp-tool`) |
| `-NoModelRule` | off | Leaves out the `foundry-model` rule (`/openai/*` on the Foundry account host). With the default action Deny, the model call is then blocked |
| `-NoTelemetryRules` | off | Leaves out the Application Insights rules, so the agent's own spans are dropped at the proxy |
| `-SkipAgentUpdate` | off | Only updates the RAI policy: doesn't delete sessions or create a version. Running sessions keep the old rules |
| `-PolicyName` | `private-mcp-egress` | Name of the RAI policy on the Foundry account |
| `-AgentName` | `order-assistant` | Agent whose sessions are deleted (and that gets a new version when attaching or detaching) |
| `-Environment` | current azd environment | azd environment to read values from |

After updating the policy it deletes the agent's sessions, so the next request
starts a new sandbox with the new rules. It creates a new agent version only
when the policy is attached or detached (`-Mode Off` and back); for a rule or
mode change it prints `no new version needed`.

**`run-mcp-test.ps1`** sends one request in a **new session** (a new sandbox
pod, so expect a cold start of 8-15 seconds), prints the result and deletes the
session.

| Option | Default | Effect |
|---|---|---|
| (none) | | Sends `/tool get_order_details {"order_number": "42"}`: the agent calls the MCP tool **directly, without the model**. The result depends only on AGT, the network path and the egress policy |
| `-Tool` | `get_order_details` | The MCP tool: `get_order_details`, `list_orders`, `cancel_order` (AGT: needs approval) or `delete_order` (AGT: denied) |
| `-OrderNumber` | `42` | The order. `42`, `43` and `44` exist; others return "does not exist" |
| `-Reason` | `customer request` | The reason passed to `cancel_order` |
| `-UseModel` | off | Sends a question for the same tool instead (for example "What is the status and the reference code of order 42?"). The model (`gpt-oss-120b`) decides to call the tool, so the model path must be allowed too |
| `-Prompt` | | Your own text, sent as is (overrides `-UseModel` and `-OrderNumber`), for example `-Prompt "List all orders"` |
| `-KeepSession` | off | Keeps the session and its pod afterwards, for example to look at it with `kubectl` |
| `-AgentName`, `-Environment` | `order-assistant`, current | Target another agent or azd environment |

It prints the HTTP status, the latency, the session and whether it was a cold
start, then one line per MCP call with its outcome (`ok`,
`blocked_by_governance`, `pending_approval`, `blocked_by_egress_policy`,
`forbidden`, `unreachable` or `error`), the AGT decision and rule, the tool's
result or the error and response body, and the agent's answer when the model
was used. If the run itself fails (for example the model call was denied), it
prints `Run failed:` with the error.

**Other scripts**

| Script | Options | What it does |
|---|---|---|
| `show-egress-decisions.ps1` | `-Minutes 60`, `-IncludePlatform` | Lists the egress proxy's decisions from Application Insights (1-3 minutes after the request). `-IncludePlatform` also shows Foundry's own project-storage calls (rule `foundry-token-injection`) |
| `delete-sessions.ps1` | `-AgentName order-assistant` | Deletes the agent's sessions, which removes their sandbox pods |
| `provision-private-tool.ps1` | `-SkipCodeDeploy`, network prefixes | Creates or repairs the network and the function; run again safely |
| `remove-all.ps1` | `-Force` | Deletes everything this use case created (asks first unless `-Force`) |

### Scenario 0: what AGT allows

```powershell
./scripts/run-mcp-test.ps1 -Tool get_order_details -OrderNumber 42
./scripts/run-mcp-test.ps1 -Tool cancel_order -OrderNumber 43
./scripts/run-mcp-test.ps1 -Tool delete_order -OrderNumber 44
./scripts/run-mcp-test.ps1 -Tool delete_order -OrderNumber 44 -UseModel
```

With the defaults (AGT `enforce`, approvals `hold`), the read is allowed and
reaches the private server; the cancellation is held for approval and the
deletion is denied, both inside the agent, before any network request. With
`-UseModel` the model tries `delete_order`, gets `blocked_by_governance` back
and tells the user the deletion isn't allowed.

AGT modes are agent environment variables (`GOVERNANCE_MODE` and
`APPROVAL_MODE` in [`azure.yaml`](azure.yaml)). Switch them from the dashboard,
which creates a new agent version with the same image, or edit `azure.yaml` and
run `./scripts/deploy.ps1`.

### Scenario 1: the tool allowed (the normal configuration)

```powershell
./scripts/set-egress-policy.ps1                  # Enforced, tool Allow, model Allow
./scripts/run-mcp-test.ps1                       # direct call
./scripts/run-mcp-test.ps1 -UseModel             # through the model
./scripts/run-mcp-test.ps1 -UseModel -OrderNumber 43
```

The agent reaches the private MCP server over the peering and the private
endpoint, through the egress proxy, which allows it:

```text
PS> ./scripts/run-mcp-test.ps1 -UseModel -OrderNumber 43
Request: What is the status and the reference code of order 43?
HTTP 200, 9421 ms, session aac9c465… (cold start)
MCP get_order_details: ok
  Order 43: 1 item(s), waiting for payment, delivery not scheduled, reference code HERON-2207. Source: private order service (private endpoint).
Agent: The order is **waiting for payment** and its reference code is **HERON‑2207**.
Deleted session aac9c465… (HTTP 204).
```

### Scenario 2: deny the tool

```powershell
./scripts/set-egress-policy.ps1 -ToolAction Deny
./scripts/run-mcp-test.ps1 -UseModel
```

The model is still allowed, so it runs and calls `get_order_details`. The
egress proxy refuses the connection to the tool's host before it leaves the
cluster, with HTTP 403 `egress_policy_denied`, and the agent explains that the
order service couldn't be reached:

```text
PS> ./scripts/set-egress-policy.ps1 -ToolAction Deny
RAI policy private-mcp-egress (egress mode Enforced, default action Deny)
  Allow  <account>.services.ai.azure.com/openai/*                 foundry-model
  Allow  *.in.applicationinsights.azure.com                       telemetry-ingestion
  Allow  *.livediagnostics.monitor.azure.com                      telemetry-live-metrics
  Allow  settings.sdk.monitor.azure.com                           telemetry-settings
  Deny   func-mcp-<id>.azurewebsites.net                          private-mcp-tool
order-assistant version 4 already uses private-mcp-egress; no new version needed.
order-assistant has no sessions.
The next request starts a new sandbox with this egress configuration.

PS> ./scripts/run-mcp-test.ps1 -UseModel
Request: What is the status and the reference code of order 42?
HTTP 200, 9859 ms, session 79ad567e… (cold start)
MCP get_order_details: blocked_by_egress_policy (HTTP 403)
  HTTP 403 from func-mcp-<id>.azurewebsites.net
  body: {"title":"BYO AKS Egress Proxy policy denied the request","status":403,"detail":"The effective Pod egress policy
         denied this request before forwarding it to the destination.","code":"egress_policy_denied",
         "source":"BYO AKS Egress Proxy","method":"POST","host":"func-mcp-<id>.azurewebsites.net","path":"/mcp", …}
Agent: The private order service couldn't be reached: outcome = blocked_by_egress_policy, error = HTTP 403 from
       func-mcp-<id>.azurewebsites.net.
Deleted session 79ad567e… (HTTP 204).
```

Only a rule changed, so no new agent version was needed: the new session
picked up the Deny rule.

### Scenario 3: audit instead of block

```powershell
./scripts/set-egress-policy.ps1 -Mode Audit -ToolAction Deny
./scripts/run-mcp-test.ps1
./scripts/show-egress-decisions.ps1              # 1-3 minutes later
```

The same rules as scenario 2, but in Audit mode nothing is blocked: the call
returns the order data (`ok`), and the proxy logs `AuditWouldDeny` for the
tool's host. Use it to try a new allow-list and see what it would block before
enforcing it. Repeat `-ToolAction Deny` here: parameters don't carry over, and
the default (Allow) would leave nothing to audit.

```text
Decision       Request                                          Rule             Enforcement
AuditWouldDeny POST func-mcp-<id>.azurewebsites.net/mcp         private-mcp-tool Audit
```

### Scenario 4: forget the model rule

```powershell
./scripts/set-egress-policy.ps1 -ToolAction Allow -NoModelRule
./scripts/run-mcp-test.ps1                       # direct: works
./scripts/run-mcp-test.ps1 -UseModel             # through the model: fails
```

The policy now allows the tool but not the model endpoint. The direct call
doesn't need the model, so it works. Through the model, the agent's first step
(calling the model) gets 403 from the proxy, and the run fails before any tool
call:

```text
PS> ./scripts/set-egress-policy.ps1 -ToolAction Allow -NoModelRule
RAI policy private-mcp-egress (egress mode Enforced, default action Deny)
  Allow  *.in.applicationinsights.azure.com                       telemetry-ingestion
  Allow  *.livediagnostics.monitor.azure.com                      telemetry-live-metrics
  Allow  settings.sdk.monitor.azure.com                           telemetry-settings
  Allow  func-mcp-<id>.azurewebsites.net                          private-mcp-tool
order-assistant version 4 already uses private-mcp-egress; no new version needed.
order-assistant has no sessions.
The next request starts a new sandbox with this egress configuration.

PS> ./scripts/run-mcp-test.ps1
Request: /tool get_order_details {"order_number": "42"}
HTTP 200, 11611 ms, session fd7af859… (cold start)
MCP get_order_details: ok
  Order 42: 3 item(s), shipped on 2026-12-16, delivery expected 2026-12-19, reference code PELICAN-4410. Source: private order service (private endpoint).
Deleted session fd7af859… (HTTP 204).

PS> ./scripts/run-mcp-test.ps1 -UseModel
Request: What is the status and the reference code of order 42?
HTTP 200, 8426 ms, session a373d92c… (cold start)
Run failed: ("<class 'agent_framework_openai._chat_completion_client.OpenAIChatCompletionClient'> service failed to
  complete the prompt: Error code: 403 - {'title': 'BYO AKS Egress Proxy policy denied the request', 'status': 403,
  'detail': 'The effective Pod egress policy denied this request before forwarding it to the destination.',
  'code': 'egress_policy_denied', 'source': 'BYO AKS Egress Proxy', …
  The egress proxy denied a request the agent needs (the model path?). Check scripts/show-egress-decisions.ps1.
```

The lesson: with a default-Deny allow-list, allow the model endpoint too.
Foundry's built-in rule only covers the project APIs (`/api/projects/...`),
not `/openai/...`.

### Scenario 5: no policy at all

```powershell
./scripts/set-egress-policy.ps1 -Mode Off
./scripts/run-mcp-test.ps1
```

`-Mode Off` creates a new agent version without the policy. The sandbox's
traffic no longer goes through the egress proxy, so the private tool is
reached directly (`ok`) and no egress decisions are logged. The content
filters, which live in the same RAI policy, are detached too.

### Back to normal

```powershell
./scripts/set-egress-policy.ps1                  # Enforced, tool Allow, model Allow (re-attaches after Off)
./scripts/show-egress-decisions.ps1 -Minutes 30  # what the proxy decided for the runs above
```
## Measured results

December 2026, westcentralus, `gpt-oss-120b`. Every run is a new session (a
cold start of 8-15 seconds).

**AGT and egress together**, from the dashboard run recorded in the
walkthrough (every result matched the expected one):

| Configuration | Scenario | Result | Decided by | Latency |
|---|---|---|---|---|
| AGT enforce + hold, egress Enforced (default) | Read order 42 | allowed | (rule `allow-read-tools`) | 12.6 s (cold) |
| | Cancel order 43 | pending approval | AGT approval, `approve-cancellations` | 0.7 s |
| | Delete order 44 | blocked by AGT | AGT policy, `block-order-deletion` | 0.6 s |
| | Model asked to delete order 44 | blocked by AGT | AGT policy, `block-order-deletion` | 1.9 s |
| AGT enforce + **auto-approve** | Cancel order 43 | allowed (approved) | (rule `approve-cancellations`) | 8.7 s (cold) |
| | Delete order 44 | blocked by AGT | AGT policy: deny ignores approval | 0.6 s |
| AGT **off** | Delete order 44 | **allowed: the order is deleted** | nothing | 8.0 s (cold) |
| AGT off, tool host **Deny** | Read order 42 | blocked by egress (403) | egress allow-list, `private-mcp-tool` | 7.5 s (cold) |
| AGT enforce, model path **not in the list** | Model asked about order 42 | run fails: model call 403 | egress allow-list (default Deny) | 8.6 s (cold) |
| | Read order 42 (`/tool`) | allowed | (rule `allow-read-tools`) | 0.9 s |

AGT decides first: a call it denies or holds never reaches the network, so it
never appears in the proxy's decisions. The egress allow-list is the backstop
when AGT is off or allows the call.

**Egress only** (scripts, before AGT was added; the read tool):

| # | Policy | Tool rule | Model rule | Direct `/tool` call | Through the model |
|---|---|---|---|---|---|
| 1 | Enforced | Allow | yes | `ok`: "Order 42: 3 item(s), shipped on 2026-12-16 … reference code PELICAN-4410" | "Order 42 is shipped and its reference code is PELICAN-4410" |
| 2 | Enforced | Deny | yes | `blocked_by_egress_policy` (403) | The agent reports the 403 |
| 3 | Audit | Deny | yes | `ok`; proxy logs `AuditWouldDeny` | (not run) |
| 4 | Enforced | Allow | **no** | `ok` | **Run fails**: the model call gets 403 `egress_policy_denied` |
| 5 | Off (detached) | n/a | n/a | `ok`, and no egress decisions at all: no proxy | (not run) |
| - | From the internet | | | HTTP 403 "Ip Forbidden" from the function's public site | |

[`show-egress-decisions.ps1`](scripts/show-egress-decisions.ps1) for those runs
(newest first, Foundry's own project-storage calls hidden; `-IncludePlatform`
shows them):

```text
Time     Decision       Request                                                          Rule                Enforcement
19:07:12 Allow          POST <account>.services.ai.azure.com/openai/v1/chat/completions  foundry-model       Enforced
19:07:12 Allow          POST func-mcp-<id>.azurewebsites.net/mcp                         private-mcp-tool    Enforced
19:05:52 Deny           POST <account>.services.ai.azure.com/openai/v1/chat/completions                      Enforced
19:05:32 Allow          POST func-mcp-<id>.azurewebsites.net/mcp                         private-mcp-tool    Enforced
19:04:34 Allow          POST westus-0.in.applicationinsights.azure.com//v2.1/track       telemetry-ingestion Audit
19:04:33 AuditWouldDeny POST func-mcp-<id>.azurewebsites.net/mcp                         private-mcp-tool    Audit
19:03:28 Deny           POST func-mcp-<id>.azurewebsites.net/mcp                         private-mcp-tool    Enforced
```

The `Deny` with no rule at 19:05:52 is run 4: the allow-list's default action
denied the model path. One MCP tool call shows up as several `POST /mcp`
requests (initialize, notifications, call), each evaluated by the proxy.

## Do it by hand

The scripts only wrap `az` and REST calls. To set the egress policy yourself,
PUT the RAI policy (an RAI policy also needs content filters; the script adds
the defaults):

```powershell
$accountId = (azd env get-value AZURE_AI_PROJECT_ID) -replace "/projects/[^/]+$", ""
$url = "https://management.azure.com$accountId/raiPolicies/private-mcp-egress?api-version=2026-09-01"
# body.json: { "properties": { "basePolicyName": "Microsoft.DefaultV2", "mode": "Blocking",
#   "contentFilters": [ ... ],
#   "egressPolicy": { "mode": "Enforced", "defaultAction": "Deny", "rules": [
#     { "name": "foundry-model", "ruleType": "Fqdn",
#       "match": { "host": "<account>.services.ai.azure.com", "path": "/openai/*" }, "action": { "actionType": "Allow" } },
#     { "name": "private-mcp-tool", "ruleType": "Fqdn",
#       "match": { "host": "func-mcp-<id>.azurewebsites.net" }, "action": { "actionType": "Deny" } } ] } } }
az rest --method put --url $url --headers "Content-Type=application/json" --body "@body.json"
./scripts/delete-sessions.ps1   # the next session reads the new rules
```

To check the private path from inside the cluster without the agent, run a
throwaway pod and resolve the name (it should return the 10.100.0.x address):

```powershell
kubectl run dns-check --rm -it --restart=Never --image=busybox -- nslookup func-mcp-<id>.azurewebsites.net
```

## Files

| Path | What it is |
|---|---|
| `azure.yaml` | azd project: the `order-assistant` hosted agent (with `${MCP_RAI_POLICY_ID}`) and the `private-mcp` function service |
| `agents/order-assistant/main.py` | Agent, its four tools, `governed_call` (AGT before every MCP call) and the `/tool` direct path |
| `agents/order-assistant/governance.py`, `policy/governance-policy.yaml` | AGT integration (modes, approval handler, audit log) and the policy |
| `agents/order-assistant/private_mcp.py` | MCP client call per tool call, and the outcome classification |
| `tools/private-mcp/` | MCP server (`mcp_server.py`, MCP Python SDK 2.3: get, list, cancel, delete; changes reset after 10 minutes), Functions custom-handler `host.json` |
| `dashboard/` | Dashboard: `server.py` (HTTP API and static files), `azure_client.py` (Foundry, RAI policy, Kubernetes and App Insights calls), `scenarios.py` (scenarios, expected results, parsing), `static/` (UI and architecture diagram), `Dockerfile` |
| `k8s/dashboard.yaml`, `scripts/deploy-dashboard.ps1` | The dashboard as a pod: namespace, service account, read-only ClusterRole, Deployment, ClusterIP Service |
| `media/` | Walkthrough video, screenshots, and `capture/` (narration and recorder) |
| `scripts/init-env.ps1` | azd environment `private-mcp` from the root environment |
| `scripts/provision-private-tool.ps1` | Network, peering, private DNS, private storage, function app, private endpoint, deploy |
| `scripts/set-egress-policy.ps1` | Allow-list RAI policy; new sessions (and a new version when attaching or detaching) |
| `scripts/deploy.ps1`, `grant-agent-roles.ps1` | Deploy the agent with the policy attached; model role for its identity |
| `scripts/run-mcp-test.ps1`, `show-egress-decisions.ps1`, `delete-sessions.ps1` | Test, read decisions, delete sessions |
| `scripts/remove-all.ps1` | Delete everything this use case created |

Unit tests: `tests/test_private_mcp.py` (outcome classification, `/tool`
parsing, the order data, cancel and delete) and
`tests/test_private_mcp_dashboard.py` (expected results for every
configuration, response parsing, egress rules, when a new version is needed,
and the AGT policy itself). They need `httpx`, the MCP server SDK 2.x and
`agent-governance-toolkit` for some cases, and skip those otherwise.

## Limits

- **Peering an AKS-managed network.** The tools network is peered with the
  virtual network AKS created in its node resource group. That works, but it
  changes a resource AKS manages; in production, create the cluster in your
  own virtual network.
- **One agent per policy here.** Egress rules belong to the RAI policy, which
  every agent version that references it shares.
- **AGT runs inside the agent.** It's as trustworthy as the agent's code and
  image; the egress allow-list is the control the agent can't change.
  Approvals are a demo: `hold` leaves the call pending and `auto` approves
  it; a real deployment would route them to a person.
- **Policy rules are baked into the image.** Changing
  `governance-policy.yaml` needs `./scripts/deploy.ps1`; the dashboard only
  switches modes.
- **Demo data.** Cancellations and deletions are kept in memory and undone
  after 10 minutes (or when the function scales to zero).
- **No authentication on the MCP server.** The function allows anonymous
  calls and relies on the network for access control. Add Entra
  authentication (Easy Auth or a token check) before using this pattern with
  real data.
- **Only HTTP(S) goes through the proxy** (TCP 80 and 443). Other protocols to
  the private network aren't covered by egress rules.
- **Cost:** the Flex Consumption app costs nothing while idle, but the four
  private endpoints and four private DNS zones have hourly charges.

## Clean up

```powershell
./scripts/remove-all.ps1
```

It deletes the dashboard (its namespace, ClusterRole and the
`id-mcp-dashboard` identity), the agent, the RAI policy, the private
endpoints, the function app and its plan and storage, the private DNS zones,
both peerings and the tools network. The root sample and the other use cases aren't touched.

## References

- [Add guardrails to a hosted agent: network egress controls](https://learn.microsoft.com/azure/foundry/agents/how-to/add-hosted-agent-guardrails#network-egress-controls)
- [Azure Functions Flex Consumption networking](https://learn.microsoft.com/azure/azure-functions/flex-consumption-plan#virtual-network-integration)
- [Self-hosted MCP servers on Azure Functions](https://learn.microsoft.com/azure/azure-functions/self-hosted-mcp-servers)
- [Agent Governance Toolkit](https://github.com/microsoft/agent-governance-toolkit)
- [Use case 4: AGT and egress](../04-agent-governance/README.md) (AGT on generic tools: HTTP, shell, email)
- [Use case 3: egress guardrail](../03-egress-guardrail/README.md) (default Allow, deny one site)
