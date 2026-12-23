#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Creates the demo azd environment from the root sample's environment.
# Usage: ./init-demo-env.sh [root-environment] [demo-environment]
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
demo_dir="$(dirname "$script_dir")"
root_dir="$(dirname "$demo_dir")"
export AZURE_DEV_USER_AGENT=microsoft_foundry_skill

root_env="${1:-}"
demo_env="${2:-travel-demo}"
if [[ -z "$root_env" ]]; then
  config="$root_dir/.azure/config.json"
  [[ -f "$config" ]] || { echo "No azd environment in $root_dir. Provision the root sample first." >&2; exit 1; }
  root_env="$(sed -n 's/.*"defaultEnvironment"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$config")"
fi

root_value() {
  azd env get-value "$1" --cwd "$root_dir" --environment "$root_env" 2>/dev/null || true
}

required=(AZURE_SUBSCRIPTION_ID AZURE_LOCATION AZURE_TENANT_ID AZURE_RESOURCE_GROUP
  AZURE_AI_ACCOUNT_NAME AZURE_AI_PROJECT_NAME AZURE_AI_PROJECT_ID FOUNDRY_PROJECT_ENDPOINT
  AZURE_AI_MODEL_DEPLOYMENT_NAME AZURE_CONTAINER_REGISTRY_ENDPOINT
  AZURE_CONTAINER_REGISTRY_RESOURCE_ID AKS_RESOURCE_ID)
optional=(AZURE_AI_PROJECT_ACR_CONNECTION_NAME AZURE_OPENAI_ENDPOINT ENABLE_HOSTED_AGENTS)

for name in "${required[@]}"; do
  if [[ -z "$(root_value "$name")" ]]; then
    echo "The root environment '$root_env' has no $name. Run 'azd provision' and 'azd deploy' for the root sample first." >&2
    exit 1
  fi
done

cd "$demo_dir"
if azd env list --output json | grep -q "\"$demo_env\""; then
  azd env select "$demo_env" >/dev/null
else
  azd env new "$demo_env" --subscription "$(root_value AZURE_SUBSCRIPTION_ID)" \
    --location "$(root_value AZURE_LOCATION)" --no-prompt >/dev/null
fi
for name in "${required[@]}" "${optional[@]}"; do
  value="$(root_value "$name")"
  [[ -n "$value" ]] && azd env set "$name" "$value" --environment "$demo_env" >/dev/null
done
endpoint="$(root_value FOUNDRY_PROJECT_ENDPOINT)"
aks_id="$(root_value AKS_RESOURCE_ID)"
azd env set AZURE_AI_PROJECT_ENDPOINT "$endpoint" --environment "$demo_env" >/dev/null

echo "Demo environment '$demo_env' now targets project $(root_value AZURE_AI_PROJECT_NAME) and cluster ${aks_id##*/}."
echo "Next: cd 02-travel-multi-agent && azd deploy && ./scripts/grant-agent-roles.sh"
