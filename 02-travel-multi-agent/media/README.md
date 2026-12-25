<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# Demo media

Recordings and screenshots of the travel concierge demo, captured from live
runs on the BYO AKS cluster.

| Media | What it shows |
|-------|---------------|
| [la-trip-demo.mp4](la-trip-demo.mp4) | **Scenario video** (about 4.5 minutes, dark mode). A real request planned end to end: sandbox pods starting on AKS, the reply, then the same agents, trace and session in the Microsoft Foundry portal. Narrated with an Azure AI Speech HD neural voice. See [LA trip scenario](#la-trip-scenario). |
| [demo-walkthrough.mp4](demo-walkthrough.mp4) | Tab-by-tab tour of the dashboard (light mode), narrated with the Windows text-to-speech voice. See [Dashboard walkthrough](#dashboard-walkthrough). |
| [screenshots-la-trip](screenshots-la-trip) | One screenshot per step of the scenario video. |
| [screenshots](screenshots) | One screenshot per step of the walkthrough. |
| [images](images) | Screenshots taken by hand from a live dashboard session. |

## LA trip scenario

The request, sent to `travel-concierge`:

> Plan for me a visit in LA between 17.2-22.2 that will include must-see
> places, a little bit of shopping, and an LA basketball game (if there is one).

| Step | Screenshot | What happens |
|------|------------|--------------|
| 1 | [Chat](screenshots-la-trip/01-chat-ready.png), [no sandboxes](screenshots-la-trip/02-cluster-no-sandboxes.png) | The dashboard is idle: no agent sandbox pods on the cluster. |
| 2 | [Request sent](screenshots-la-trip/03-request-sent.png) | Foundry creates a session for the concierge. |
| 3 | [Concierge sandbox](screenshots-la-trip/04-concierge-sandbox.png), [four sandboxes](screenshots-la-trip/05-four-sandboxes.png) | Live on the Cluster tab: the concierge's sandbox starts, then one per specialist as the concierge calls them. |
| 4 | [Reply](screenshots-la-trip/06-reply.png), [basketball](screenshots-la-trip/07-reply-basketball.png), [details](screenshots-la-trip/08-reply-details.png) | The combined plan: must-see places, shopping, a day-by-day itinerary with a game night, a cost estimate, and how the request ran. |
| 5 | [Overview](screenshots-la-trip/09-overview-active.png), [Agents](screenshots-la-trip/10-agents.png) | Active sessions and sandboxes per agent. |
| 6 | [Foundry agents](screenshots-la-trip/11-foundry-agents.png), [traces](screenshots-la-trip/12-foundry-traces.png), [trace](screenshots-la-trip/13-foundry-trace.png), [session](screenshots-la-trip/14-foundry-session.png) | The same four hosted agents in the Foundry portal; the request's trace, with the model calls and a tool call to each specialist agent; and its session. |
| 7 | [Sandboxes released](screenshots-la-trip/15-sandboxes-released.png) | Back in the dashboard, **Reset demo sessions** removes the sandboxes. |

The reply text, timings and trace come from the recorded run; a new run
produces a different plan.

## Dashboard walkthrough

A narrated, captioned recording and step-by-step screenshots of the dashboard's
tabs.

- **Video:** [demo-walkthrough.mp4](demo-walkthrough.mp4) (about 4.5 minutes,
  1440×900, H.264 with AAC audio).
- **Screenshots:** [screenshots](screenshots), one per step below.

To present the demo live, follow the same steps in the dashboard.

### 1. Overview

![Overview](screenshots/01-overview.png)

The landing page summarizes the demo:

- **Status cards:** hosted agents in the Foundry project, active sessions,
  agent sandbox pods on AKS, ready nodes and the model deployment. Agents and
  sessions come from the Foundry data plane; pods and nodes come from the
  Kubernetes API. The page refreshes every 15 seconds.
- **Header buttons:** open the project in the Foundry portal, the cluster in
  the Azure portal, or switch to dark mode.

#### What is running

![Architecture](screenshots/02-architecture.png)

The request path from left to right: this dashboard, which runs as a pod in the
cluster with workload identity, calls the **Foundry Agent Service**. Foundry
holds the agent definitions, versions, identities and sessions, and runs each
session in an isolated **sandbox pod** on your AKS sandbox node pool. The agents
call the **gpt-oss-120b** model deployment with their own identities. The chips
show which agents have sessions and how many sandboxes run for each.

#### Architecture

![Architecture diagram on the Overview tab](images/00-architecture.png)

At the bottom, the Overview tab shows the full architecture: the
browser reaches the dashboard pod by port-forward; the dashboard calls Foundry
Agent Service, which runs `travel-concierge` in a Kata VM sandbox pod; the
concierge calls each specialist through Foundry, so each specialist runs in
its own sandbox with its own identity; and every agent calls `gpt-oss-120b`.

#### The agent team

![Agent team](screenshots/03-agent-team.png)

`travel-concierge` is the orchestrator. It calls the **City Guide**,
**Itinerary Planner** and **Budget Advisor** specialist agents as tools and
merges their answers. Each box shows how many sandboxes that agent is running.

### 2. Agents

![Agents tab](screenshots/04-agents.png)

Every hosted agent in the project, with its status, version, CPU and memory,
sessions, sandbox pods and protocol. **Chat** opens the agent in the *Try it*
tab; **Open in Foundry** opens the same agent in the Foundry portal.

![Agent details](screenshots/05-agent-details.png)

Expand **Definition, identity and sessions** to see the container image built
in Azure Container Registry, the agent's own Entra identity, its Responses
endpoint, tags, environment variables and recent sessions. The concierge's
environment names the three specialist agents it calls.

### 3. Cluster, before any requests

![Cluster before](screenshots/06-cluster-before.png)

The *Cluster* tab shows the AKS cluster from Azure Resource Manager: Kubernetes
version, networking, workload identity and the node pools. The `sandbox` pool
runs Azure Linux with Kata VM isolation and is reserved for agent sessions.
Below are the nodes and the agent sandbox pods. No demo sessions exist yet, so
there are no sandbox pods.

**Reset demo sessions** deletes the demo agents' sessions to free their pods.

### 4. Ask the concierge

![Waiting for the reply](screenshots/07-chat-thinking.png)

In *Try it*, pick `travel-concierge` and send:

> Plan a 3-day trip to Tel Aviv for a couple who love food and the beach, on a
> mid-range budget.

This is a cold start. Foundry creates a session and starts a sandbox pod for the
concierge. The concierge asks the model which specialists to consult, then calls
each one through its Foundry endpoint, so each specialist also gets its own
session and sandbox. A cold request takes about 40–60 seconds.

![Combined reply](screenshots/08-chat-reply.png)

The reply merges the specialists' answers. The chips below it show the total
time, a **cold start**, the sandbox setup time, the tokens used and each
specialist the concierge **consulted**.

### 5. One sandbox per agent session

![Cluster after](screenshots/09-cluster-after.png)

Back on the *Cluster* tab, four sandbox pods have appeared, one for the
concierge and one for each specialist. Each row shows the agent and version,
the Foundry session, the pod, the `kata-vm-isolation` runtime and the sandbox
node it runs on.

### 6. Follow-up in the same session

![Follow-up reply](screenshots/10-chat-follow-up.png)

Send a follow-up:

> Make day 3 more relaxed and keep it cheaper.

The dashboard reuses the session, so the reply shows a **warm session** and
comes back in about 12 seconds. The concierge remembers the conversation and
consults only the specialists it needs. Its own specialist sessions stay warm
too.

### 7. Overview with active sessions

![Overview with active sessions](screenshots/11-overview-active.png)

The overview now shows the active sessions and sandbox pods, the running
sandboxes per agent in *What is running*, and the sandbox count on each member
of the agent team.

### 8. Dark mode

![Dark mode](screenshots/12-dark-mode.png)

The moon button in the header switches to dark mode; the sun button switches
back. The dashboard follows the system setting until you choose, then
remembers your choice.

After the demo, use **Reset demo sessions** on the *Cluster* tab to free the
sandbox pods.

## Regenerate the media

The tools in [`capture`](capture) rebuild the videos and screenshots from live
runs. They run on Windows.

| File | Purpose |
|------|---------|
| [`narration-la-trip.json`](capture/narration-la-trip.json), [`narration.json`](capture/narration.json) | Caption text and the spoken narration for each step of the scenario video and the walkthrough. |
| [`synthesize-narration.ps1`](capture/synthesize-narration.ps1) | Speaks each narration into a WAV file, with an Azure AI Speech neural voice (`-Engine azure`, default) or the offline Windows voice (`-Engine windows`). |
| [`login-foundry.js`](capture/login-foundry.js) | Opens Edge with the recorder's own profile so you can sign in to the Foundry portal once. |
| [`record-la-trip.js`](capture/record-la-trip.js) | Records the scenario: dashboard in dark mode, the live request, then Foundry and back. Holds each caption for its narration, logs the caption times and cuts idle waits. |
| [`record-walkthrough.js`](capture/record-walkthrough.js) | Records the dashboard walkthrough. |
| [`build-video.js`](capture/build-video.js) | Places each narration clip at its caption time, applies the cuts, normalizes loudness and encodes an MP4 with ffmpeg. |

Requirements: Windows with Microsoft Edge, Node.js 18 or later, ffmpeg on
`PATH` (for example `winget install Gyan.FFmpeg`), a running AKS cluster and a
deployed dashboard. The Azure voice needs the **Cognitive Services Speech
User** role on the Foundry account for the signed-in Azure CLI user.

Forward the dashboard in one terminal:

```bash
kubectl -n travel-demo port-forward svc/travel-demo-dashboard 8080:80
```

### LA trip scenario

```powershell
cd 02-travel-multi-agent/media/capture
npm install
node login-foundry.js "<foundry-project-url>"   # once; sign in to Foundry
./synthesize-narration.ps1 -Narration narration-la-trip.json -OutDir .narration/la-trip
node record-la-trip.js http://localhost:8080
```

The narration for the reply and trace steps (`reply-scroll`, `reply-game`,
`reply-meta` and `trace-detail`) describes what the run produced, so it's empty
in `narration-la-trip.json` until you write it. After recording, read
`.narration/la-trip/reply.txt` and `trace.txt`, fill in those entries, then:

```powershell
./synthesize-narration.ps1 -Narration narration-la-trip.json -OutDir .narration/la-trip -Only reply-scroll,reply-game,reply-meta,trace-detail
node build-video.js .narration/la-trip ../la-trip-demo.mp4
```

Set `FOUNDRY_PROJECT_URL` and `FOUNDRY_ACCOUNT` to record against another
project or account. The recorder's Edge profile (`capture/.edge-profile`) holds
your Foundry sign-in and is ignored by Git; delete it to sign out.

### Dashboard walkthrough

```powershell
cd 02-travel-multi-agent/media/capture
./synthesize-narration.ps1 -Engine windows
node record-walkthrough.js http://localhost:8080
node build-video.js
```

Working files go to `capture/.narration`, which is ignored by Git. Model
replies vary between runs, so reply text and timings in new media will differ.