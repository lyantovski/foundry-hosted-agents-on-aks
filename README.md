<!-- Copyright (c) Microsoft Corporation.
Licensed under the MIT License. -->

# Microsoft Foundry hosted agents on a bring-your-own (BYO) AKS cluster

> [!CAUTION]
> **Preview feature. Not for production use.** Everything in this repository
> runs on Microsoft Foundry hosted agents on a bring-your-own (BYO) AKS
> cluster, which is a **preview** capability. Preview features are provided
> without a service-level agreement, can change or be removed without notice,
> and may have limited regional availability and support. APIs, CLI
> extensions, resource shapes and behaviors shown here (including undocumented
> details observed while building the demos) may change. Use this repository
> for evaluation and learning only, in non-production subscriptions. See the
> [Supplemental Terms of Use for Microsoft Azure Previews](https://azure.microsoft.com/support/legal/preview-supplemental-terms/).

This repository runs Microsoft Foundry hosted agents on a customer-managed
Azure Kubernetes Service (AKS) cluster, across three use cases. The first one
(this page) deploys a Microsoft Agent Framework hosted agent to the cluster,
connected to a new Microsoft Foundry account and project. The agent gives
brief responses and supports multi-turn conversations.

The sample is provided for a preview capability and isn't a production-ready
deployment template. Review the prerequisites and security configuration
before deploying it.

## Use cases

The repository contains five use cases that share one Foundry project and one
AKS cluster. Start with use case 1: it creates the AKS cluster (optional
scripts), provisions the Foundry project and model, and connects the cluster.
Use cases 2 to 5 are separate azd projects that deploy more agents into
that same project and cluster.

| # | Use case | Folder | What it shows |
|---|---|---|---|
| 1 | **Single agent** (this page) | repository root: `azure.yaml`, `src/`, `provision_aks.*` | Prepare the AKS cluster, provision Foundry, deploy and invoke one hosted agent |
| 2 | **Travel multi-agent flow** | [`02-travel-multi-agent/`](02-travel-multi-agent/README.md) | An orchestrator calling three specialist hosted agents, an in-cluster dashboard, narrated walkthrough videos and a warm-pool guide |
| 3 | **Egress guardrail demo** | [`03-egress-guardrail/`](03-egress-guardrail/README.md) | A network egress guardrail (RAI policy) that lets a hosted agent reach fox.com but blocks cnn.com, with traces and screenshots |
| 4 | **Agent governance + egress** | [`04-agent-governance/`](04-agent-governance/README.md) | Agent Governance Toolkit policies on an Agent Framework hosted agent's input and tools (commands, fetches, approvals, prompt injection), layered on an egress guardrail, with a dashboard to switch each layer on and off and watch every request |
| 5 | **Private MCP tool** | [`05-private-mcp-tool/`](05-private-mcp-tool/README.md) | A hosted agent managing orders through an MCP server reachable only through a private endpoint in a peered network: AGT decides which tools may run (delete denied, cancel needs approval), an egress allow-list decides which hosts; in-cluster dashboard and narrated video |

```text
<repo root>                  use case 1: provisions the shared Foundry project + AKS connection
├── azure.yaml, src/         the single agent
├── provision_aks.ps1/.sh    optional AKS cluster and sandbox pool setup
├── 02-travel-multi-agent/   use case 2: own azd project (environment "travel-demo")
├── 03-egress-guardrail/     use case 3: own azd project (environment "egress-test")
├── 04-agent-governance/     use case 4: own azd project (environment "agent-governance") + dashboard pod (namespace "agent-governance")
├── 05-private-mcp-tool/     use case 5: own azd project (environment "private-mcp") + tools VNet and private MCP function
└── tests/                   offline unit tests for all use cases
```

Use cases 2 to 5 copy the project, registry and cluster values from the
root azd environment with their `init-*` scripts, so run them only after `azd
provision` and `azd deploy` have succeeded here.

> [!IMPORTANT]
> Bring-your-own AKS hosting is a preview capability. Your subscription,
> region, cluster, and Foundry extensions must be enabled and supported for
> the preview. Confirm the current requirements with your preview program
> before creating resources. AKS, the model deployment, ACR, and telemetry can
> incur charges.

## Third-party components

No third-party source code is vendored in this repository. The samples download
Python dependencies listed in `src/agent-framework-agent-basic-responses-byoaks/uv.lock`,
`02-travel-multi-agent/agents/travel-concierge/uv.lock`,
`02-travel-multi-agent/dashboard/requirements.txt` and
`03-egress-guardrail/agents/egress-probe/uv.lock`, and use the Python and uv
container images in their Dockerfiles. These components
have their own licenses. The `gpt-oss-120b` model is deployed through Foundry
and isn't included in this repository.

## How it works

`azure.yaml` connects the new Foundry project to `AKS_RESOURCE_ID`, deploys
`gpt-oss-120b`, and builds the agent image remotely in Azure Container Registry
(ACR). Foundry hosts the Responses protocol server; the cluster provides the
agent sandbox nodes.

For deployment names beginning with `gpt-oss-`, the agent uses
`OpenAIChatCompletionClient` against the account's OpenAI v1 chat-completions
endpoint and filters Responses-only options before the model call. Other
deployment names use `FoundryChatClient`. Foundry manages conversation
history; the GPT-OSS path doesn't set a model-side storage option.

The sample derives the account-level OpenAI endpoint from
`FOUNDRY_PROJECT_ENDPOINT` or `AZURE_AI_PROJECT_ENDPOINT`. Set the optional
`AZURE_OPENAI_ENDPOINT` to the account endpoint when an explicit override is
needed. For local development, create a `.env` file from `.env.example` and
set the project endpoint and model deployment name.

## Prerequisites

- An Azure subscription and region approved for the BYO AKS preview, with
  quota for AKS node pools and the `gpt-oss-120b` Global Standard deployment.
- An existing, compatible AKS cluster, or permission to create one with the
  optional scripts below. An existing resource group is required by the
  scripts.
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli) and
  [Azure Developer CLI (`azd`) 1.27.1 or later](https://learn.microsoft.com/azure/developer/azure-developer-cli/install-azd).
  Install the Azure CLI `aks-preview` extension if using the cluster scripts.
- The `microsoft.foundry` azd extension bundle, including versions of
  `azure.ai.agents` and `azure.ai.projects` that support BYO AKS. The standard
  extension bundle may not yet contain a preview capability; obtain a
  compatible build through the preview program if needed.
- [Python 3.13](https://www.python.org/downloads/) and
  [uv 0.11.7](https://docs.astral.sh/uv/getting-started/installation/) for
  local development. `kubectl` and `kubelogin` are useful for checking the
  cluster.
- Permission to create the Foundry account, project, model and registry, and
  project data-plane access for deploying the agent. Subscription Contributor
  alone doesn't grant project data-plane access. See the
  [hosted-agent permissions reference](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions).

Install the extensions and authenticate both CLIs:

```bash
az extension add --name aks-preview --upgrade
azd extension install microsoft.foundry --source azd
az login
azd auth login
```

### AKS requirements

Use an AKS Standard cluster, not AKS Automatic or Arc-enabled Kubernetes. The
preview requirements include a supported Kubernetes version, Azure CNI
Overlay or Pod Subnet, network policy, a managed cluster identity, OIDC issuer
and Workload Identity. The system pool must be in System mode. The dedicated
agent pool must be in User mode, use Azure Linux and `KataVmIsolation`, contain
at least one node, and have the label
`agents.ai.azure.com/sandbox-node=true`.

Kubernetes versions and Kata node images qualified for the preview can change.
Check the current requirements and regional availability with the preview
program, then verify the cluster and pool are provisioned and their nodes are
ready.

## Prepare the AKS cluster

If you already have a compatible cluster, record its Azure resource ID and
continue to [Configure and provision Foundry](#configure-and-provision-foundry).
Otherwise, use the scripts to create a cluster and sandbox pool.

Choose names that aren't already in use, an approved subscription and region,
and a currently qualified AKS version. Create the resource group if necessary,
review the preview, and only then apply it:

**Bash**

```bash
export AZURE_SUBSCRIPTION_ID="<subscription-id>"
export AZURE_LOCATION="<preview-supported-region>"
export RESOURCE_GROUP="<resource-group>"
export AKS_NAME="<new-cluster-name>"
export KUBERNETES_VERSION="<qualified-aks-version>"

az group create --subscription "$AZURE_SUBSCRIPTION_ID" \
  --name "$RESOURCE_GROUP" --location "$AZURE_LOCATION"
bash ./provision_aks.sh
bash ./provision_aks.sh --apply
```

**PowerShell**

```powershell
$env:AZURE_SUBSCRIPTION_ID = "<subscription-id>"
$env:AZURE_LOCATION = "<preview-supported-region>"
$env:RESOURCE_GROUP = "<resource-group>"
$env:AKS_NAME = "<new-cluster-name>"
$env:KUBERNETES_VERSION = "<qualified-aks-version>"

az group create --subscription $env:AZURE_SUBSCRIPTION_ID `
  --name $env:RESOURCE_GROUP --location $env:AZURE_LOCATION
.\provision_aks.ps1
.\provision_aks.ps1 -Apply
```

Both scripts print `AKS_RESOURCE_ID`. When they need to create the cluster or
sandbox pool, they select VM sizes available to the subscription, preferring
`Standard_D4ds_v5` for the system pool and `Standard_D8as_v5` for the sandbox
pool. Automatic selection requires at least 4 vCPUs and 16 GiB for the system
pool and 8 vCPUs and 32 GiB for the sandbox pool. Set `SYSTEM_NODE_VM_SIZE` or
`SANDBOX_NODE_VM_SIZE` to choose an available size explicitly; these settings
are ignored for a cluster or pool that already exists. The SKU query doesn't
prove that a selected size or node image is qualified for the preview or that
quota is available.

> [!WARNING]
> Existing clusters and a pool named `sandbox` are reused without being
> updated or fully validated. The scripts don't create Foundry identities or
> storage, attach a custom subnet, configure ACR or image-admission policy,
> or change network security group rules. They don't complete Foundry
> onboarding or verify all networking and node-image requirements. Review the
> cluster and network configuration before proceeding.

## Configure and provision Foundry

The Foundry hosting configuration requires a hosting managed identity, a
separate workload managed identity, and a dedicated storage account. The
hosting identity needs Reader and Kubernetes Extension Contributor on the
cluster and Managed Identity Federated Identity Credential Contributor on the
workload identity. The workload identity needs Storage Blob Data Contributor
on the storage account. The storage account must be StorageV2 with Hot tier,
HTTPS and TLS 1.2 or later, shared-key and anonymous blob access disabled,
and hierarchical namespace disabled.

If your account has **Owner**, or **Contributor** and **Role Based Access
Control Administrator**, at subscription scope, Foundry provisioning can
create these supporting resources and role assignments. Otherwise, ask an
administrator to prepare them and supply their resource IDs as described
below. You still need permission to provision the Foundry account and project.

Create an azd environment from the repository root:

```bash
azd env new "<environment-name>" --subscription "<subscription-id>" --location "<preview-supported-region>"
azd env set AKS_RESOURCE_ID "<aks-resource-id>"
azd env set AZURE_RESOURCE_GROUP "<foundry-resource-group>"
```

The projects extension creates and connects Application Insights during
provisioning. For this path, don't pre-create it or set
`APPLICATIONINSIGHTS_RESOURCE_ID` or `APPLICATIONINSIGHTS_CONNECTION_STRING`.

### Administrator-prepared supporting resources

If your account cannot create the supporting resources or assign their
required roles, ask your subscription administrator to prepare the resources
and permissions listed below, then provide their resource IDs. Your account
still needs permission to provision the Foundry account and project.
| Resource                                | Required configuration or permissions                                                                                                                                         |
| --------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Hosting user-assigned managed identity  | Reader and Kubernetes Extension Contributor on the AKS cluster; Managed Identity Federated Identity Credential Contributor on the workload identity.                          |
| Workload user-assigned managed identity | A separate identity for session snapshots, with Storage Blob Data Contributor on the storage account.                                                                         |
| Storage account                         | A dedicated `StorageV2` account with Hot tier, HTTPS only, TLS 1.2 or later, shared-key access disabled, anonymous blob access disabled, and hierarchical namespace disabled. |


If you are supplying administrator-prepared resources, add these properties
under `services.ai-project.agentHosting` in `azure.yaml`, keeping
`clusterResourceId` and the rest of the manifest:

```yaml
hostingManagementIdentityResourceId: ${HOSTING_IDENTITY_RESOURCE_ID}
storageAccountResourceId: ${STORAGE_ACCOUNT_RESOURCE_ID}
workloadIdentityResourceId: ${WORKLOAD_IDENTITY_RESOURCE_ID}
```

Set the administrator-provided IDs in the selected azd environment:

```bash
azd env set HOSTING_IDENTITY_RESOURCE_ID "<hosting-identity-resource-id>"
azd env set STORAGE_ACCOUNT_RESOURCE_ID "<storage-account-resource-id>"
azd env set WORKLOAD_IDENTITY_RESOURCE_ID "<workload-identity-resource-id>"
```

### Provision and deploy

Enable the BYO AKS preview flag in the shell that runs `azd provision`:

**Bash**

```bash
export AZD_ALPHA_ENABLE_AGENTS_BYO_AKS=true
azd provision
azd deploy
```

**PowerShell**

```powershell
$env:AZD_ALPHA_ENABLE_AGENTS_BYO_AKS = "true"
azd provision
azd deploy
```

The manifest creates a `gpt-oss-120b` model deployment and uses an ACR remote
build for the agent image. Confirm the agent version is ready with
`azd ai agent show --output json` and `azd ai agent doctor`.

The GPT-OSS path calls the account-level OpenAI endpoint directly. The
deployed agent identity therefore needs account-scope model access, such as
**Cognitive Services OpenAI User**, unless equivalent access is already
granted. Ask an authorized administrator to assign the least-privileged role
if needed; see [account-level access](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agent-permissions#account-level-access).
If `AZURE_OPENAI_ENDPOINT` targets another account, the access is needed on
that account instead. Allow time for role assignments to propagate.

## Invoke and monitor

Start a remote session, then send a follow-up in the same session:

```bash
azd ai agent invoke --new-session "Remember the code word QUARTZ for this conversation. Reply with a brief acknowledgment."
azd ai agent invoke "What code word did I ask you to remember?"
```

The second response should contain `QUARTZ`. You can also use the Foundry
Playground. To inspect the session, substitute the session ID returned by the
first invocation:

```bash
azd ai agent monitor --session-id "<session-id>" --type system --tail 100
azd ai agent monitor --session-id "<session-id>" --type console --tail 100
```

Inspect the project's traces and connected Application Insights resource
separately. A successful response, console log, or root invocation span
doesn't establish that model-call spans, token counts, or prompt content were
captured. The GPT-OSS compatibility path isn't guaranteed to emit model spans;
verify them explicitly. Message-content capture is a separate,
privacy-sensitive configuration choice.

### Telemetry and data collection

The software may collect information about you and your use of the software
and send it to Microsoft. Microsoft may use this information to provide
services and improve our products and services. You may turn off telemetry as
described below. Some features may enable you and Microsoft to collect data
from users of your applications. If you use these features, you must comply
with applicable law, including providing appropriate notices to users of your
applications together with a copy of the
[Microsoft Privacy Statement](https://go.microsoft.com/fwlink/?LinkID=824704).

This sample's provisioning flow connects Application Insights to the Foundry
project. Hosted-agent telemetry can include traces, logs, metrics, and, depending
on configuration, prompts and responses. To stop sending hosted-agent telemetry
to Application Insights, disable project monitoring by disconnecting or
removing the project's Application Insights resource. Previously collected data
remains subject to its retention policy. If you separately configured an OTLP
exporter, remove its general and per-signal endpoint settings and deploy a new
agent version to stop that export as well. These controls don't necessarily
disable telemetry from Azure services or other tools. See
[hosted-agent telemetry](https://learn.microsoft.com/azure/foundry/agents/how-to/configure-hosted-agent-telemetry)
and [Foundry tracing and data handling](https://learn.microsoft.com/azure/foundry/observability/concepts/trace-data).

## Run locally

After provisioning a project and model, copy the example environment file in
`src/agent-framework-agent-basic-responses-byoaks` to `.env` and set the
project endpoint and model deployment name. Don't commit `.env`.

```bash
cd src/agent-framework-agent-basic-responses-byoaks
uv sync --frozen
uv run --frozen python main.py
```

Invoke the local host with an appropriate Responses client, or start it with
`azd ai agent run` from the repository root and invoke it with
`azd ai agent invoke --local "Hello"`. A local model call tests the agent
logic, not AKS placement.

## Run offline tests

The unit tests mock the agent dependencies and use a fake Azure CLI for the
provisioning scripts. They cover all three use cases and do not require Azure
credentials or provision resources:

```bash
python -m unittest discover -s tests -v
```

## Troubleshooting

- **Provisioning doesn't recognize `agentHosting` or the preview flag:** check
  that the preview-enabled projects and agents extensions are installed and
  that the subscription and region are approved.
- **The agent can't pull its image or start:** check the ACR connection and
  permissions, AKS network access, Kata node image, node labels and pool
  readiness.
- **Model calls return authorization errors:** check the invoking identity's
  project permissions and the agent identity's access to the account-level
  OpenAI endpoint.
- **A different model fails:** update both the model deployment in
  `azure.yaml` and the agent's `AZURE_AI_MODEL_DEPLOYMENT_NAME`. GPT-OSS
  deployment names must begin with `gpt-oss-` for the sample to select the
  chat-completions compatibility path.
- **Traces are incomplete:** first verify a successful invocation and the
  Application Insights connection. Check model spans and content capture
  separately from the root trace.

This sample requires a preview-enabled BYO AKS cluster and a GPT-OSS
deployment, so validate the multi-turn contract and cluster placement in an
approved environment.

## More use cases

After this sample is deployed, continue with the other use cases. They deploy
into the same Foundry project and cluster:

- **[Travel multi-agent flow](02-travel-multi-agent/README.md)**: a travel
  concierge orchestrator that calls three specialist hosted agents, plus a web
  dashboard that runs as a pod in the cluster and shows the agents, their
  sessions and their sandbox pods.
- **[Egress guardrail demo](03-egress-guardrail/README.md)**: a hosted agent
  with a network egress guardrail (RAI policy) that allows fox.com and denies
  cnn.com, tested in Audit and Enforced modes, with the decisions shown in
  Application Insights and Foundry traces.
- **[Agent governance + egress](04-agent-governance/README.md)**: an Agent
  Framework hosted agent whose input and tools are governed in-process by the
  Agent Governance Toolkit, behind an egress guardrail, with a dashboard (a pod
  in its own namespace) that switches each layer on and off, runs attack
  scenarios and shows which layer stopped each request, plus a narrated
  walkthrough video.
- **[Private MCP tool](05-private-mcp-tool/README.md)**: a hosted agent that
  calls an MCP server reachable only through a private endpoint in a network
  peered with the cluster's. AGT governs each tool (reads allowed, cancel
  needs approval, delete denied) and an egress allow-list governs the hosts
  (and must allow the model path too), with an in-cluster dashboard that runs
  the scenario matrix and a narrated walkthrough video.

## Next steps

- [Hosted agents overview](https://learn.microsoft.com/azure/foundry/agents/concepts/hosted-agents)
- [Deploy a hosted agent](https://learn.microsoft.com/azure/foundry/agents/how-to/deploy-hosted-agent)

## Trademarks

This project may contain trademarks or logos for projects, products, or
services. Authorized use of Microsoft trademarks or logos is subject to and
must follow [Microsoft's Trademark & Brand Guidelines](https://www.microsoft.com/legal/intellectualproperty/trademarks).
Use of Microsoft trademarks or logos in modified versions of this project must
not cause confusion or imply Microsoft sponsorship. Any use of third-party
trademarks or logos are subject to those third-party's policies.
