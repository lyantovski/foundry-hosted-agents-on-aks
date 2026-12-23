# Warm pools for hosted agents

## The concept

Every conversation with a hosted agent runs in its own **session**. On BYO AKS
a session is a **sandbox pod** on your sandbox node pool. When a request
starts a new session, Foundry has to schedule that pod and boot its Kata VM
before the agent code can run. That **cold start** costs about 6.5–8 s, every
time a new conversation begins.

A **warm pool** (API name `standby_pool`) tells Foundry to keep N spare
sessions already started for an agent. A new conversation **claims** one of
them instead of waiting for a pod, and Foundry starts a replacement in the
background.

```text
Cold (pool = 0)                          Warm (pool = 1)
request ──► schedule pod ──► boot VM     standby pod already Running (session wp-…)
            ~6.5 s setup                 request ──► claim it ──► agent runs
        ──► agent runs ──► reply                      ~0 s setup     ──► reply
```

**What we test here:** does a warm pool remove the startup delay for a new
session, by how much, and what does it cost in cluster capacity?

**How we tell which path a request took:** every Responses call returns the
header `x-ms-debug-latency-session-start-type` set to `cold` or `pooled`.
Standby pods are sandbox pods whose session ID starts with `wp-`.

> The `x-ms-debug-latency-*` headers come from the live Foundry service, but
> they aren't in the public API reference or the product-group guide. The
> `x-ms-debug` prefix suggests diagnostics that could change without notice.
> If a header disappears, the scripts leave that column empty; `total_s` and
> the `wp-` pods still show the effect.
>
> The same applies to the pod annotation `agents.ai.azure.com/labels`. Foundry's
> controller (`foundry-controller` in `foundry-system`) writes it on every
> sandbox pod, with `agent_name`, `agent_version` and `session_id`; standby
> sessions get a `wp-` prefix. It isn't documented. The dashboard and scripts
> only read it.

**Answer, measured on the demo cluster:** a new `travel-city-guide` session
took **~9 s cold versus ~2.3 s pooled**, about 7 s saved per new
conversation. Each standby session holds a real pod (~0.5 vCPU reserved), so
the pool competes with live sessions for node capacity.

## What's in this folder

| Path | Purpose |
|---|---|
| `scripts/set-warm-pool.ps1` / `.sh` | Show or change an agent's pool size and see its pods |
| `scripts/measure-cold-start.ps1` / `.sh` | Run a cold-vs-pooled experiment on one agent and save the timings |
| `scripts/common.ps1` / `.sh` | Shared helpers (not run directly) |
| `examples/warm-pool.http` | The raw REST calls, runnable with the VS Code REST Client |
| `examples/*.json` | PATCH bodies (enable, disable) and a create-agent body with a pool |
| `results/` | JSON output of every measurement run |

> The `.ps1` scripts start with a `#!/usr/bin/env pwsh` line, so in Bash
> (including Git Bash) `./set-warm-pool.ps1 ...` runs them with PowerShell 7
> (`pwsh`), which must be installed. On Linux or macOS make them executable
> first with `chmod +x *.ps1 *.sh`. Without `pwsh`, use the `.sh` scripts.

## Prerequisites

- The travel demo is deployed (`02-travel-multi-agent/README.md`). The scripts read
  `FOUNDRY_PROJECT_ENDPOINT` from the `travel-demo` azd environment in
  `02-travel-multi-agent/`.
- `az login` with access to the Foundry project.
- `kubectl` pointing at the AKS cluster (or pass the context explicitly).
- Bash scripts only: `curl` and `jq`.

## Simulate it step by step

The commands are for PowerShell; the Bash equivalents are in the
[script reference](#script-reference). Allow about 5 minutes.

### 1. Check the starting point

```powershell
cd 02-travel-multi-agent/warm-pools/scripts
./set-warm-pool.ps1
```

```text
Agent                    PoolSize StandbyPods SessionPods RunningPods
-----                    -------- ----------- ----------- -----------
travel-concierge                0           0           0           0
travel-city-guide               0           0           0           0
travel-itinerary-planner        0           0           0           0
travel-budget-advisor           0           0           0           0
```

`PoolSize` is the configured target. `StandbyPods` are warm pods waiting to be
claimed. `SessionPods` are pods held by real conversations: one per active
Foundry session. `RunningPods` counts both.

> **Why the scripts don't just count `wp-` pods:** when a request claims a
> standby pod, Foundry gives the session a new ID but doesn't change the pod's
> annotation, so the claimed pod still says `wp-…`. Counting `wp-` pods would
> show 2 standby and 0 session pods right after a warm reply (the claimed pod
> plus its replacement). The scripts and the dashboard instead take
> `SessionPods` from the agent's active sessions in Foundry and treat the
> remaining pods as standby.

### 2. Measure one cold start and one pooled start (automatic)

```powershell
./measure-cold-start.ps1 -Agent travel-city-guide -Rounds 3
```

Each round does the following:

1. Sets the pool to 0, deletes the agent's sessions and waits until its pods are gone.
2. Sends a prompt: a **cold** start.
3. Sets the pool to 1, waits for the standby pod to be Running, then 15 s more.
4. Sends the same prompt in a new session: a **pooled** start.
5. Deletes both probe sessions.

At the end it restores the original pool size. Real output from our run:

```text
Round 1/3 - cold: pool 0, waiting for travel-city-guide pods to drain...
Round 1/3 - pooled: pool 1, waiting for a standby pod...
...
Restored travel-city-guide standby_pool.size=0

mode   total_s session_start_type infra_setup_ms container_readiness_ms container_response_ms status
----   ------- ------------------ -------------- ---------------------- --------------------- ------
cold      9.60 cold                         6580                     15                  1827 completed
pooled    2.20 pooled                                                                    1268 completed
cold      9.00 cold                         6532                     13                  1403 completed
pooled    2.40 pooled                                                                    1447 completed
cold      9.50 cold                         6517                     13                  1887 completed
pooled    2.40 pooled                                                                    1270 completed

Saved ...\results\20261220-220038-travel-city-guide.json
```

How to read the columns:

| Column | Meaning |
|---|---|
| `total_s` | Client-measured time for the whole request |
| `session_start_type` | `cold` = new pod was created; `pooled` = standby session claimed |
| `infra_setup_ms` | Time to schedule and boot the sandbox (empty when pooled: nothing to set up) |
| `container_readiness_ms` | Time for the agent container to report ready after setup |
| `container_response_ms` | Time the agent itself took to answer, the same in both modes |
| `status` / `error` | `completed`, or `error` with the error code if the request failed |

The difference between the cold and pooled rows is almost exactly
`infra_setup_ms`: that's what the warm pool removes.

### 3. Watch it live (manual)

Run this in a second terminal to watch the pods:

```powershell
kubectl get pods -A -l app.kubernetes.io/component=sandbox -w
```

In the first terminal:

```powershell
./set-warm-pool.ps1 -Size 1 -Agents travel-city-guide -Wait
```

```text
  [set] travel-city-guide standby_pool.size=1
Waiting for the cluster to match (timeout 300s)...

Agent             PoolSize StandbyPods SessionPods RunningPods
-----             -------- ----------- ----------- -----------
travel-city-guide        1           1           0           1
```

A new `sbx-…` pod appears in the watch window. Wait about 15 s, then open the
dashboard, pick **travel-city-guide**, start a **new conversation** and ask
something. Two things happen:

- The answer arrives in about 2 s. The standby pod now serves your session
  (it keeps its `wp-` pod annotation; Foundry lists the session under a new ID).
- Within about 20 s a fresh standby pod starts, because the pool refills.

`./set-warm-pool.ps1 -Agents travel-city-guide` now shows `StandbyPods 1,
SessionPods 1`.

**Example: a warm session in the dashboard.** The city guide answered a full
3-day Tel Aviv plan in **3.2 s** (an itinerary-length answer; a cold start adds
~6.5 s of sandbox setup on top). The Session box shows the claimed
`wp-3d82cb8d…` standby session, and the reply is tagged **warm session**:

![Warm session in the Try it tab: 3.2 s reply, session wp-3d82cb8d…](images/warm-session-chat.png)

On the **Agents** tab, the **Runtime** field now shows the live state from the
sandbox pods: `running` (session pods), `warm` (only standby pods), or `idle`
(no pods). The **Deployment** field keeps the Foundry version status (`active`
means deployed, not running). **Refresh** bypasses the dashboard's 8 s cache.

### 4. Try the whole team (optional)

Warm the three specialists, then measure the orchestrator. Its specialist
sessions are cleaned up after each probe so pods don't pile up:

```powershell
$specialists = 'travel-city-guide','travel-itinerary-planner','travel-budget-advisor'
./set-warm-pool.ps1 -Size 1 -Agents $specialists -Wait
./measure-cold-start.ps1 -Agent travel-concierge -Rounds 2 `
  -Prompt "Plan a 1-day LA trip: one must-see, one shopping spot, rough budget. Keep it short." `
  -CleanupAgents $specialists -Label specialists-warm
```

### 5. Clean up

The pool size only controls **unclaimed** standby pods. A pod that already
answered a chat belongs to that conversation's session, so `-Size 0` leaves it
running (`SessionPods 1`). It goes away only when the session ends: when you
delete it, or when Foundry stops it after the idle timeout. Idle stop doesn't
work on this cluster; see the Capacity section of `02-travel-multi-agent/README.md`. To reach 0
pods in one step:

```powershell
./set-warm-pool.ps1 -Size 0 -DeleteSessions -Wait   # pool off + end all demo conversations
```

`-DeleteSessions` deletes the agents' active sessions, which ends those
conversations. **Reset demo sessions** in the dashboard's Cluster tab does the
same for the sessions without touching the pool size.

## Script reference

### `set-warm-pool.ps1` (PowerShell)

Shows status; with `-Size`, sets `agent_endpoint.standby_pool.size` on each
agent first.

| Parameter | Default | Description |
|---|---|---|
| `-Size <0-50>` | none (status only) | Pool target per agent. `0` turns the pool off and removes standby pods |
| `-Agents <names>` | the 4 demo agents | Agents to read or change, comma-separated |
| `-Wait` | off | After setting, wait until each agent has `Size` Running standby pods (or none, for 0) |
| `-DeleteSessions` | off | Also delete the agents' active sessions (ends their conversations), so in-use pods go away too |
| `-TimeoutSeconds <n>` | `300` | Maximum time for `-Wait`; prints a warning on timeout |
| `-KubeContext <name>` | current kubectl context | Cluster to read pods from |
| `-ProjectEndpoint <url>` | from env / azd | Foundry project endpoint |

```powershell
./set-warm-pool.ps1                                   # status of all 4 agents
./set-warm-pool.ps1 -Size 1 -Wait                     # warm all 4 agents
./set-warm-pool.ps1 -Size 1 -Agents travel-concierge  # one agent, don't wait
./set-warm-pool.ps1 -Size 0 -Wait -KubeContext aks-hosted-agents
./set-warm-pool.ps1 -Size 0 -DeleteSessions -Wait     # everything to 0 pods
```

### `set-warm-pool.sh` (Bash)

```text
./set-warm-pool.sh [--wait] [--delete-sessions] [size] [agent ...]
```

| Argument / variable | Default | Description |
|---|---|---|
| `size` | none (status only) | Pool target, 0–50 |
| `agent ...` | the 4 demo agents | Agents to read or change |
| `--wait` | off | Wait until the pods match the size |
| `--delete-sessions` | off | Also delete the agents' active sessions (ends conversations) |
| `TIMEOUT_SECONDS` | `300` | Maximum time for `--wait` |
| `KUBE_CONTEXT` | current context | Cluster to read pods from |
| `FOUNDRY_PROJECT_ENDPOINT` | from azd | Foundry project endpoint |

```bash
./set-warm-pool.sh                          # status
./set-warm-pool.sh --wait 1                 # warm all 4 agents
./set-warm-pool.sh 1 travel-city-guide      # one agent
KUBE_CONTEXT=aks-hosted-agents ./set-warm-pool.sh --wait 0
./set-warm-pool.sh --delete-sessions --wait 0   # everything to 0 pods
```

### `measure-cold-start.ps1` (PowerShell)

Runs the cold-vs-pooled experiment from step 2. **It deletes the target
agent's existing sessions**, so don't run it while someone is chatting with
that agent.

| Parameter | Default | Description |
|---|---|---|
| `-Agent <name>` | `travel-city-guide` | Agent to measure |
| `-Prompt <text>` | short LA landmark question | Prompt sent in both modes. Keep it short to isolate startup time |
| `-Rounds <1-10>` | `1` | Number of cold + pooled pairs |
| `-SettleSeconds <n>` | `15` | Pause after the standby pod is Running, before claiming it |
| `-CleanupAgents <names>` | none | Other agents whose active sessions are deleted after each probe. Use the specialists when measuring the concierge |
| `-Label <text>` | none | Added to the result file name, for example `specialists-warm` |
| `-TimeoutSeconds <n>` | `300` | Maximum wait for pods to drain or start |
| `-KubeContext`, `-ProjectEndpoint` | as above | As in `set-warm-pool.ps1` |

```powershell
./measure-cold-start.ps1                                   # 1 round on the city guide
./measure-cold-start.ps1 -Agent travel-budget-advisor -Rounds 3
./measure-cold-start.ps1 -Agent travel-city-guide -SettleSeconds 0   # see the "too early" effect
```

### `measure-cold-start.sh` (Bash)

One cold + pooled pair; prints the JSON result and saves it to `results/`.

```text
./measure-cold-start.sh [agent] [prompt]
```

| Argument / variable | Default | Description |
|---|---|---|
| `agent` | `travel-city-guide` | Agent to measure |
| `prompt` | short LA landmark question | Prompt sent in both modes |
| `SETTLE_SECONDS` | `15` | Pause after the standby pod is Running |
| `TIMEOUT_SECONDS` | `300` | Maximum wait for pods |
| `KUBE_CONTEXT`, `FOUNDRY_PROJECT_ENDPOINT` | as above | |

```bash
KUBE_CONTEXT=aks-hosted-agents ./measure-cold-start.sh travel-city-guide
```

```json
{
  "agent": "travel-city-guide",
  "samples": [
    { "mode": "cold",   "total_s": 8.5, "session_start_type": "cold",   "infra_setup_ms": 6526, "container_response_ms": 1048 },
    { "mode": "pooled", "total_s": 2.3, "session_start_type": "pooled", "infra_setup_ms": null, "container_response_ms": 1199 }
  ]
}
```

## The API behind the scripts

The pool belongs to the agent endpoint, so it's set once per agent, not per
version. The existing azd-deployed agents accept it with no redeploy. Use a
token for `https://ai.azure.com`:

```http
PATCH {project-endpoint}/agents/{agent-name}?api-version=v1
Authorization: Bearer {token}
Content-Type: application/merge-patch+json

{ "agent_endpoint": { "standby_pool": { "size": 1 } } }
```

| `standby_pool.size` | Effect |
|---|---|
| `1` … `50` | Target number of unclaimed standby sessions (service limits and node capacity can cap it lower) |
| `0` | Stop refilling; unclaimed standby pods are removed asynchronously (50 s to a few minutes on our cluster). Pods already serving a conversation stay until that session is deleted |
| omitted or `null` | Keep the current target |

`GET {project-endpoint}/agents/{agent-name}?api-version=v1` shows the current
value under `agent_endpoint.standby_pool`; the property is missing if the
pool was never set. To create an agent with a pool, POST
[examples/create-agent-with-pool.json](examples/create-agent-with-pool.json)
to `/agents`. All requests are in [examples/warm-pool.http](examples/warm-pool.http),
and the original product-group guide is
[warm-pool-api-guide.md](warm-pool-api-guide.md).

## Measured results

Cluster: one `Standard_D8ads_v6` sandbox node (Kata VM isolation), West
Central US, `gpt-oss-120b` at 10K TPM. Raw data is in [results/](results/).

### Single agent: `travel-city-guide`

| Run | Cold total | Cold infra setup | Pooled total |
|---|---|---|---|
| PowerShell, rounds 1–3 | 9.6 / 9.0 / 9.5 s | ~6,550 ms | 2.2 / 2.4 / 2.4 s |
| Bash | 8.5 s | 6,526 ms | 2.3 s |
| First manual test | 12.5 s | 8,012 ms | 2.6 s |

About 4x faster, saving ~7 s per new session. The agent's own response time
(1.0–1.9 s) is the same in both modes.

### Orchestrator: `travel-concierge` (calls up to 3 specialists)

| Concierge | Specialists | Total |
|---|---|---|
| cold | cold | 23.0 s, 31.3 s |
| cold | pooled | 21.8 s, 18.4 s |
| pooled | pooled | 10.0 s, 24.6 s |

The concierge's own setup is ~6.5 s cold and zero pooled. The total is
dominated by four model calls against a 10K TPM deployment, which vary from
9 s to almost 4 minutes when throttled. The warm pool shortens the start; it
can't fix model throughput.

## Lessons and caveats

1. **Running isn't claimable yet.** A request sent the moment the standby pod
   turned Running still started `cold` (`results/*-no-settle.json`). Wait
   about 15 s, or enable the pool a minute before a demo.
2. **Standby pods use real capacity.** Our single D8 node fits about 12
   sandbox pods. 4 standby pods plus a concierge conversation (4 session
   pods) plus leftover sessions pushed it to 99% CPU, and the next request
   failed with `session_creation_failed`. Plan capacity for *standby + peak
   sessions*; pool size 2 on all 4 agents is already 8 pods.
3. **Clean up sessions.** Each orchestrator request creates specialist
   sessions that keep their pods until deleted. Use **Reset demo sessions**
   or `-CleanupAgents`.
4. **Orphaned sandboxes.** After that capacity failure, four `sbx-*`
   deployments stayed behind with no Foundry session. List them with
   `kubectl get deploy -n <sandbox-namespace> | grep sbx-` and delete only
   those whose session no longer appears in `GET .../endpoint/sessions`.

## Using it in the demo

- **Before you present:** `./set-warm-pool.ps1 -Size 1 -Wait`, then wait a minute.
- **As a storyline:** follow steps 1–3 above. Ask the city guide with the pool
  at 0 (~9 s, `cold`), turn the pool on, show the new pod in the dashboard's
  Cluster tab (its session ID starts with `wp-`), then ask in a new
  conversation (~2 s).
- **Afterwards:** bring the cluster back to 0 sandbox pods:

  ```powershell
  ./set-warm-pool.ps1 -Size 0 -DeleteSessions -Wait     # PowerShell
  ```

  ```bash
  ./set-warm-pool.sh --delete-sessions --wait 0         # Bash
  ```

  This turns the pools off and ends the demo conversations, removing their
  pods as well. To keep the pools on and only end conversations, use **Reset
  demo sessions** in the dashboard instead.
