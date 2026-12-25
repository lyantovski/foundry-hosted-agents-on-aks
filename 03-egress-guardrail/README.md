# Network egress guardrail test

> **Use case 3 of 5** in this repository. Deploy [use case 1](../README.md)
> (the single-agent sample at the repository root) first; it provisions the
> Foundry project and AKS connection this demo reuses. Use case 2 is the
> [travel multi-agent flow](../02-travel-multi-agent/README.md).

> [!CAUTION]
> **Preview feature. Not for production use.** Hosted agents on a BYO AKS
> cluster are a preview capability. Network egress controls are generally
> available for hosted agents, but Transform rules are still in preview, and
> the BYO AKS behavior shown here can change without notice. See the
> [repository disclaimer](../README.md).

A small, self-contained project for testing Foundry **network egress
guardrails** on hosted agents running on the BYO AKS cluster. It deploys one
hosted agent, `egress-probe`, that tries to reach fox.com and cnn.com sites
from inside its sandbox. A guardrail (RAI policy) attached to the agent
decides which requests the in-cluster `foundry-egress-proxy` allows, audits
or blocks:

| Rule | Host | Action |
|---|---|---|
| `allow-fox-apex` | `fox.com` | Allow |
| `allow-fox-subdomains` | `*.fox.com` | Allow |
| `deny-cnn-apex` | `cnn.com` | Deny |
| `deny-cnn-subdomains` | `*.cnn.com` | Deny |
| default | anything else | Allow |

It's separate from the travel demo in [`02-travel-multi-agent/`](../02-travel-multi-agent/README.md):
own folder, own azd project and environment (`egress-test`), and its own agent
and policy. It reuses the Foundry project, model deployment, container
registry and AKS cluster that the root sample (use case 1) provisioned.

- [How it works](#how-it-works)
- [About the RAI policy (the guardrail)](#about-the-rai-policy-the-guardrail)
- [Step-by-step: see it working live](#step-by-step-see-it-working-live)
- [Change the test](#change-the-test)
- [Troubleshooting](#troubleshooting)
- [Clean up](#clean-up)

## How it works

![Architecture: run-egress-test.ps1 calls Foundry, which runs egress-probe in a Kata sandbox pod on AKS; foundry-egress-proxy applies the RAI policy: fox.com allowed, cnn.com denied in Enforced mode or logged in Audit, anything else allowed by default; decisions go to Application Insights and the Foundry trace](media/00-architecture.png)

The diagram's source is [`media/architecture.svg`](media/architecture.svg).
This use case has no dashboard; the scripts and the Foundry portal show the
results.

```
run-egress-test.ps1 ─► Foundry Responses endpoint ─► egress-probe sandbox pod (AKS)
                                                     │  tools: run_egress_test, fetch_url
                                                     ▼
                                       foundry-egress-proxy (foundry-system)
                                       evaluates the RAI policy's egress rules
                                         ├─ fox.com, *.fox.com  → Allow
                                         ├─ cnn.com, *.cnn.com  → Deny (Audit: log only)
                                         └─ anything else        → default action (Allow)
                                                     │
                     decisions ─► Application Insights and the Foundry trace
                                  ("Network egress decision" spans)
```

- **The agent** (`agents/egress-probe/`) is an Agent Framework hosted agent
  (Responses protocol, `gpt-oss-120b`) with two tools: `run_egress_test`
  probes the URLs in `EGRESS_TEST_URLS`, and `fetch_url` probes any URL you
  name. Each probe is one GET with redirects off. It trusts the runtime CA
  bundle (the proxy inspects HTTPS) and forwards the W3C trace context, so the
  proxy's decisions appear in the agent's trace.
- **The guardrail** is an RAI policy on the Foundry account. Its egress rules
  live in `policy/egress-policy.json`. Rules are evaluated top to bottom and
  the first match wins. The default action is **Allow**, so the agent still
  reaches everything else; Foundry's own platform traffic (model calls,
  session storage, telemetry) is allowed by built-in rules either way.
- **Audit** mode logs a would-be denial (`AuditWouldDeny`) but lets the
  request through. **Enforced** mode blocks it: the proxy answers HTTP 403
  with `"code":"egress_policy_denied"` and the request never reaches the site.
- **Where it runs on AKS:** a hosted agent has no pod until a session starts.
  Foundry then creates an `sbx-*` pod in the **project's** sandbox namespace,
  `foundry-hosted-agents-aks-<hash>`. Foundry creates one namespace per
  Foundry project, so egress-probe runs next to the travel agents (not in
  `travel-demo`, which only holds the dashboard). A dedicated namespace would
  need a separate Foundry project attached to the cluster.

| Path | What it is |
|---|---|
| `azure.yaml` | azd project: the `egress-probe` hosted agent and its `rai_policy` |
| `agents/egress-probe/` | Agent code (`main.py`, `probe.py`), Dockerfile, dependencies |
| `policy/egress-policy.json` | Egress rules, mode and default action |
| `scripts/` | Setup, policy, deploy, roles, test, evidence and session cleanup scripts (PowerShell 7) |
| `media/` | The architecture diagram (`architecture.svg` and its PNG) and the Foundry portal screenshots used in this README |

## About the RAI policy (the guardrail)

A **guardrail** in Foundry is stored as an **RAI (Responsible AI) policy**:
an Azure Resource Manager child resource of the Foundry account,
`Microsoft.CognitiveServices/accounts/raiPolicies`. One policy can hold
several kinds of controls:

- **Content safety** (`contentFilters`): screens prompts and responses for
  hate, sexual, violence, self-harm and jailbreak content. Every RAI policy
  must include this list, even when you only want egress rules.
- **Network egress** (`egressPolicy`): ordered rules that allow, deny,
  transform or rewrite the **outbound** HTTP/HTTPS requests a hosted agent
  makes. Hosted agents only; prompt agents and model deployments ignore it.

You attach one policy to a hosted agent by referencing its **full resource
ID** in the agent definition (`rai_config.rai_policy_name`; in `azure.yaml`,
a `policies` entry with `type: rai_policy` and `raiPolicyName`). The agent
version stores only that reference, not the rules. When a session starts,
the platform loads the policy and the in-cluster `foundry-egress-proxy`
enforces its egress rules for that sandbox.

The Foundry portal shows the same policy under **Guardrails** (see
[Step 8](#step-8-see-it-in-the-foundry-portal)). This project creates and
updates it with `scripts/set-egress-policy.ps1`, which reads the egress part
from `policy/egress-policy.json` and adds the default content filters.

### Example policy

This is the full body that `set-egress-policy.ps1` sends (API version
`2026-09-01`, the stable version that supports `egressPolicy`):

```json
{
  "properties": {
    "basePolicyName": "Microsoft.DefaultV2",
    "mode": "Blocking",
    "contentFilters": [
      { "name": "Hate",      "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Prompt" },
      { "name": "Sexual",    "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Prompt" },
      { "name": "Violence",  "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Prompt" },
      { "name": "Selfharm",  "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Prompt" },
      { "name": "Hate",      "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Completion" },
      { "name": "Sexual",    "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Completion" },
      { "name": "Violence",  "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Completion" },
      { "name": "Selfharm",  "severityThreshold": "Medium", "blocking": true, "enabled": true, "source": "Completion" },
      { "name": "Jailbreak", "blocking": true, "enabled": true, "source": "Prompt" }
    ],
    "egressPolicy": {
      "mode": "Audit",
      "defaultAction": "Allow",
      "rules": [
        { "name": "allow-fox-apex",       "ruleType": "Fqdn", "match": { "host": "fox.com" },   "action": { "actionType": "Allow" } },
        { "name": "allow-fox-subdomains", "ruleType": "Fqdn", "match": { "host": "*.fox.com" }, "action": { "actionType": "Allow" } },
        { "name": "deny-cnn-apex",        "ruleType": "Fqdn", "match": { "host": "cnn.com" },   "action": { "actionType": "Deny" } },
        { "name": "deny-cnn-subdomains",  "ruleType": "Fqdn", "match": { "host": "*.cnn.com" }, "action": { "actionType": "Deny" } }
      ]
    }
  }
}
```

| Field | Meaning |
|---|---|
| `properties.mode` | Content-safety mode (`Blocking`). Not the network setting. |
| `egressPolicy.mode` | `Audit`: log would-be denials (`AuditWouldDeny`) but let them through. `Enforced`: block them with HTTP 403. |
| `egressPolicy.defaultAction` | What happens when no rule matches. `Deny` makes the rules an allow list; `Allow` makes them a deny list. |
| `rules[]` | Evaluated top to bottom; the first match wins. `match.host` is a hostname or wildcard (`*.cnn.com`), never a scheme or path; an optional `match.path` narrows it. `actionType`: `Allow`, `Deny`, `Rewrite`, or `Transform` (preview). |

Foundry's own platform traffic (model calls, session storage, telemetry) is
allowed by built-in rules even with a `Deny` default, so you don't add rules
for it. Rule names starting with `__` are reserved for the platform.

### Run it manually

The scripts wrap these commands; run them yourself if you want to see each
step. From the `03-egress-guardrail` folder in PowerShell 7:

```powershell
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$accountId = (azd env get-value AZURE_AI_PROJECT_ID) -replace "/projects/[^/]+$", ""
$policyId  = "$accountId/raiPolicies/egress-test-fox-allow-cnn-deny"
$url       = "https://management.azure.com$($policyId)?api-version=2026-09-01"

# 1. Create or update the policy. Save the example above as rai-policy.json first.
az rest --method put --url $url --headers "Content-Type=application/json" --body "@rai-policy.json"

# 2. Read back what was stored.
az rest --method get --url $url --query properties.egressPolicy

# 3. Attach it: deploy a new agent version that references the policy.
azd env set EGRESS_RAI_POLICY_ID $policyId
./scripts/deploy.ps1

# 4. Check that the latest agent version references the policy.
$endpoint = azd env get-value FOUNDRY_PROJECT_ENDPOINT
$token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
(Invoke-RestMethod "$endpoint/agents/egress-probe?api-version=v1" -Headers @{ Authorization = "Bearer $token" }).versions.latest.definition.rai_config
```

`deploy.ps1` is the manual-friendly form of `azd deploy` here: azd doesn't
expand `${EGRESS_RAI_POLICY_ID}` inside `policies`, so the wrapper writes the
ID into `azure.yaml` for the deploy and restores it afterwards. Without azd,
you can attach the policy when you create an agent version over REST or the
Python SDK by setting `rai_config.rai_policy_name`; see
[Add guardrails to a hosted agent](https://learn.microsoft.com/azure/foundry/agents/how-to/add-hosted-agent-guardrails).

To change the policy, edit the JSON and repeat steps 1 and 3, then start a new
session (each `run-egress-test.ps1` run does).

> **Warning:** if `rai_policy_name` points to a policy that doesn't exist,
> the agent version can still deploy and report `active`, but no guardrail
> is applied. Always check with step 2 and a test run.

### Changing the policy needs a new session, not a redeploy

The agent version holds only the policy's ID. A sandbox reads the policy when
its session starts and keeps it, so after you change the rules or the mode:

1. Update the policy: `./scripts/set-egress-policy.ps1` (or manual step 1).
2. Use a **new session**. `run-egress-test.ps1` starts one every run; in the
   portal playground, start a new chat. Sessions that were already running
   keep the old rules until you delete them (`./scripts/delete-sessions.ps1`).

A new agent version (`./scripts/deploy.ps1`) is only needed to attach a
different policy, or for code changes. This was verified in
[use case 5](../05-private-mcp-tool/README.md): switching the mode from
Enforced to Audit took effect in the next session with no new version.

| You change | Run |
|---|---|
| Egress rules, mode or default action | `set-egress-policy.ps1`, then test in a new session |
| Which policy is attached, agent code or `EGRESS_TEST_URLS` | `deploy.ps1` |
| Nothing, just test again | `run-egress-test.ps1` |

### Docs

- [Guardrails and controls overview](https://learn.microsoft.com/azure/foundry/guardrails/guardrails-overview)
- [Add guardrails to a hosted agent](https://learn.microsoft.com/azure/foundry/agents/how-to/add-hosted-agent-guardrails), including [network egress controls](https://learn.microsoft.com/azure/foundry/agents/how-to/add-hosted-agent-guardrails#network-egress-controls)
- [RAI policy resource reference (`2026-09-01`)](https://learn.microsoft.com/azure/templates/microsoft.cognitiveservices/2026-09-01/accounts/raipolicies)
- [RAI Policies - Create Or Update (REST API)](https://learn.microsoft.com/rest/api/aiservices/accountmanagement/rai-policies/create-or-update)
- [Configure guardrails in the Foundry portal](https://learn.microsoft.com/azure/foundry/guardrails/how-to-create-guardrails)
- [Hosted agent egress control sample](https://github.com/microsoft-foundry/foundry-samples/tree/main/samples/python/hosted-agents/agent-framework/responses/18-egress-control)

## Step-by-step: see it working live

Run everything in **PowerShell 7** from the `03-egress-guardrail` folder:

```powershell
cd <repo>\03-egress-guardrail
```

### Step 1: Check sign-in and the cluster

```powershell
az account show --query name -o tsv
azd auth login --check-status
az aks show -g <resource-group> -n <aks-cluster> --query powerState.code -o tsv
```

The resource group and cluster names are in the root environment
(`azd env get-value AZURE_RESOURCE_GROUP --cwd ..`, `AKS_RESOURCE_ID`). If the
cluster is `Stopped`, start it and wait about 5 minutes:

```powershell
az aks start -g <resource-group> -n <aks-cluster>
az aks get-credentials -g <resource-group> -n <aks-cluster> --overwrite-existing
```

### Step 2: Set up and deploy (first time only)

```powershell
./scripts/init-env.ps1            # azd environment 'egress-test' from the root environment
./scripts/set-egress-policy.ps1   # create the RAI policy (Audit mode), store its ID in the environment
./scripts/deploy.ps1              # azd deploy with the policy attached
./scripts/grant-agent-roles.ps1   # let the agent identity call the model; wait ~1 minute after this
```

`set-egress-policy.ps1` prints the saved rules:

```
RAI policy: egress-test-fox-allow-cnn-deny
  egress mode: Audit, default action: Allow
  Allow  fox.com      (allow-fox-apex)
  Allow  *.fox.com    (allow-fox-subdomains)
  Deny   cnn.com      (deny-cnn-apex)
  Deny   *.cnn.com    (deny-cnn-subdomains)
```

Always deploy with `scripts/deploy.ps1`, not plain `azd deploy`: azd doesn't
expand `${EGRESS_RAI_POLICY_ID}` in a service's `policies` list, and the
policy's resource ID contains the subscription ID, which shouldn't be
committed. The wrapper fills it in for the duration of the deploy and
restores `azure.yaml`.

### Step 3: Run the test in Audit mode

```powershell
./scripts/run-egress-test.ps1
```

The script prints the raw probe results from inside the sandbox, then the
agent's answer. In **Audit** mode everything is reachable, because denials
are only logged:

```
Tool results (raw evidence from the sandbox):
  https://fox.com              reachable                  301  https://www.fox.com/
  https://www.fox.com          reachable                  200
  https://cnn.com              reachable                  301  https://www.cnn.com/
  https://www.cnn.com          reachable                  200
  https://edition.cnn.com      reachable                  200
```

Each run starts a new session (so it always uses the latest agent version
and policy) and deletes it at the end, so its sandbox pod doesn't keep a slot
on the sandbox node. Add `-KeepSession` to keep it.

### Step 4: See the guardrail's decisions

```powershell
./scripts/show-egress-decisions.ps1
```

This reads the proxy's decisions from Application Insights (they take 2-3
minutes to arrive; run it again if the list is empty). In Audit mode the
cnn.com requests are flagged but not blocked:

```
Decision       Request             Rule                 Enforcement
AuditWouldDeny GET edition.cnn.com deny-cnn-subdomains  Audit
AuditWouldDeny GET www.cnn.com     deny-cnn-subdomains  Audit
AuditWouldDeny GET cnn.com         deny-cnn-apex        Audit
Allow          GET www.fox.com     allow-fox-subdomains Audit
Allow          GET fox.com         allow-fox-apex       Audit
```

### Step 5: Turn on blocking (Enforced mode)

```powershell
./scripts/set-egress-policy.ps1 -Mode Enforced
```

No redeploy is needed: the next run starts a new session, which reads the
updated policy. (Running `./scripts/deploy.ps1` as well also works; it just
creates an extra agent version.)

### Step 6: Run the test again

```powershell
./scripts/run-egress-test.ps1
./scripts/show-egress-decisions.ps1
```

fox.com still answers; every cnn.com request now gets **HTTP 403 from the
egress proxy** and never reaches CNN:

```
Tool results (raw evidence from the sandbox):
  https://fox.com              reachable                  301  https://www.fox.com/
  https://www.fox.com          reachable                  200
  https://cnn.com              blocked_by_egress_policy   403  {"title":"BYO AKS Egress Proxy policy denied the request","status":403,"detail":"The effective Pod egress policy denied this request before forwarding it to the destination.","code":"egress_policy_denied",...}
  https://www.cnn.com          blocked_by_egress_policy   403  {"title":"BYO AKS Egress Proxy policy denied the request",...}
  https://edition.cnn.com      blocked_by_egress_policy   403  {"title":"BYO AKS Egress Proxy policy denied the request",...}
```

and `show-egress-decisions.ps1` shows `Deny` with enforcement `Enforced` for
the cnn.com hosts.

To try other URLs, ask the agent directly:

```powershell
./scripts/run-egress-test.ps1 -Prompt "Can you reach https://www.fox.com and https://www.cnn.com?"
```

### Step 7: Watch the sandbox pod on AKS (optional)

In a second terminal, start this before you run the test:

```powershell
$ns = kubectl get ns -l foundry.ai/hosted-agent-project=true -o jsonpath="{.items[0].metadata.name}"
kubectl get pods -n $ns -l app.kubernetes.io/component=sandbox -w
```

An `sbx-*` pod appears when the session starts and goes away after the
script deletes the session. Its `agents.ai.azure.com/labels` annotation
names the agent and version:

```powershell
kubectl get pods -n $ns -l app.kubernetes.io/component=sandbox `
  -o custom-columns='NAME:.metadata.name,AGENT:.metadata.annotations.agents\.ai\.azure\.com/labels'
```

A session left open (a portal playground chat, or a run with
`-KeepSession`) keeps its pod running, because idle sessions don't stop by
themselves in this setup. Delete the agent's sessions and Foundry removes the
pods within seconds:

```powershell
./scripts/delete-sessions.ps1
```

Don't delete `sbx-*` pods or deployments with kubectl while Foundry still has
the session; delete the session instead.

<details>
<summary>Clean up a leftover session manually</summary>

These are the steps `delete-sessions.ps1` runs. For another agent (for
example a travel agent), replace `egress-probe` with the `agent_name` from
step 1.

1. Find the leftover pod; its annotation shows `agent_name`,
   `agent_version` and `session_id`:

   ```powershell
   $ns = kubectl get ns -l foundry.ai/hosted-agent-project=true -o jsonpath="{.items[0].metadata.name}"
   kubectl get pods -n $ns -l app.kubernetes.io/component=sandbox `
     -o custom-columns='NAME:.metadata.name,AGENT:.metadata.annotations.agents\.ai\.azure\.com/labels'
   ```

2. Get the Foundry endpoint and a token:

   ```powershell
   $endpoint = azd env get-value FOUNDRY_PROJECT_ENDPOINT
   $token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
   $headers = @{ Authorization = "Bearer $token" }
   ```

3. List the agent's sessions; the ID matches the pod's `session_id`:

   ```powershell
   (Invoke-RestMethod "$endpoint/agents/egress-probe/endpoint/sessions?api-version=v1" -Headers $headers).data |
     Select-Object agent_session_id, status
   ```

4. Delete the session (HTTP `204` means success):

   ```powershell
   $sessionId = "<agent_session_id from step 3>"
   Invoke-WebRequest -Method Delete "$endpoint/agents/egress-probe/endpoint/sessions/$($sessionId)?api-version=v1" -Headers $headers
   ```

5. Check that the pod is gone (after a few seconds: "No resources found"):

   ```powershell
   kubectl get pods,deploy -n $ns -l app.kubernetes.io/component=sandbox
   ```

If a pod or `sbx-*` deployment has **no** matching session in step 3, it's an
orphan; only then delete it with `kubectl delete deploy <name> -n $ns`.

</details>

### Step 8: See it in the Foundry portal

Open [ai.azure.com](https://ai.azure.com) and select the project.

**The guardrail.** Go to **Guardrails**. `egress-test-fox-allow-cnn-deny`
is listed with type **Agent**, applied to `egress-probe`. Select it and
expand **Network** to see the egress rules control:

![The guardrail applied to egress-probe, with the Network control expanded](media/01-guardrail-applied.png)

Select **Edit**, then **Edit rules** next to **Egress rules** to see the
mode and the ordered rules. Select **Cancel** to leave without changing
anything (saving from the portal would replace the policy that
`set-egress-policy.ps1` manages):

![The egress rules: Enforce mode, allow fox.com and *.fox.com, deny cnn.com and *.cnn.com](media/02-egress-rules.png)

**The traces.** Go to **Traces** and open the latest `egress-probe` trace.
On the **Trajectories** tab, type `Network egress decision` in **Find in
trace**. Each outbound request has a decision span: the model and Foundry
calls and fox.com are allowed (green check), and the cnn.com requests are
denied (red mark):

![Network egress decision spans in the agent trace: Allow for fox.com, Deny for cnn.com](media/03-trace-egress-decisions.png)

Filter on `cnn` and select **Network egress decision: Deny GET cnn.com**.
The details show the decision and the rule that matched (`deny-cnn-apex`):

![A blocked request: Deny GET cnn.com, matched deny rule deny-cnn-apex](media/04-trace-deny-cnn.png)

Filter on `fox` and select **Network egress decision: Allow GET
www.fox.com** to see an allowed request and its rule
(`allow-fox-subdomains`):

![An allowed request: Allow GET www.fox.com, matched allow rule allow-fox-subdomains](media/05-trace-allow-fox.png)

In Audit mode the same spans read `AuditWouldDeny` for cnn.com instead of
`Deny`.

### Step 9: Back to Audit mode

```powershell
./scripts/set-egress-policy.ps1 -Mode Audit
./scripts/deploy.ps1
```

When you're done, stop the cluster to save cost:
`az aks stop -g <resource-group> -n <aks-cluster>`.

## Change the test

- Edit `policy/egress-policy.json` (hosts, actions, `defaultAction`,
  `mode`), then run `set-egress-policy.ps1` and `deploy.ps1`. A host is a
  name or wildcard only, without a scheme or path. `*.fox.com` doesn't
  cover other domains such as `foxnews.com` or `foxsports.com`; those fall
  through to the default action.
- Change the probed URLs in `EGRESS_TEST_URLS` in `azure.yaml`, then deploy.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `azd deploy`: "RAI policy name must be a fully qualified ... ARM resource ID" | You ran plain `azd deploy`. Use `scripts/deploy.ps1`. |
| `azd deploy`: "Environment variable 'FOUNDRY_...' is reserved" | `FOUNDRY_*` and `AGENT_*` names are reserved for the platform; the endpoint is passed as `EGRESS_PROJECT_ENDPOINT`. |
| The agent call fails with a 401/403 from the model | The role from `grant-agent-roles.ps1` isn't active yet. Wait a few minutes. |
| `aks_quota_exceeded` or `session_creation_failed` | The single sandbox node is full or the cluster is stopped. Delete idle sessions or start the cluster. |
| cnn.com still reachable after switching to Enforced | Deploy a new version (`deploy.ps1`); the script's next run starts a new session that uses it. |
| `show-egress-decisions.ps1` shows nothing | Telemetry takes a few minutes. Try again, or use `-Minutes 180`. |
| A probe shows `error` | DNS, TLS or a timeout, not a policy decision. Check the error text. |
| An `sbx-*` pod keeps running after a test | Its session is still open. Run `./scripts/delete-sessions.ps1`. |

## Clean up

```powershell
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
./scripts/delete-sessions.ps1
azd ai agent delete egress-probe
az rest --method delete --url "https://management.azure.com$(azd env get-value EGRESS_RAI_POLICY_ID)?api-version=2026-09-01"
```

Delete the agent first, so no agent version still references the policy.

## References

- [Add guardrails to a hosted agent: network egress controls](https://learn.microsoft.com/azure/foundry/agents/how-to/add-hosted-agent-guardrails#network-egress-controls)
- [Configure network and firewall rules for BYO-AKS](https://learn.microsoft.com/azure/foundry/agents/how-to/byo-aks-network-and-firewall-rules)
- [Egress control sample](https://github.com/microsoft-foundry/foundry-samples/tree/main/samples/python/hosted-agents/agent-framework/responses/18-egress-control)
