#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Grants the deployed demo agents the roles they need:
# - every agent: Cognitive Services OpenAI User on the Foundry account (model calls)
# - travel-concierge: Foundry Agent Consumer on the project (invoke specialists)
# Existing assignments are left unchanged. Usage: ./grant-agent-roles.sh [environment]
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
demo_dir="$(dirname "$script_dir")"
export AZURE_DEV_USER_AGENT=microsoft_foundry_skill
env_args=()
[[ -n "${1:-}" ]] && env_args=(--environment "$1")

demo_value() {
  azd env get-value "$1" --cwd "$demo_dir" "${env_args[@]}" 2>/dev/null || true
}

# Built-in role definition IDs; names can change, IDs don't.
openai_user="5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"    # Cognitive Services OpenAI User
agent_consumer="eed3b665-ab3a-47b6-8f48-c9382fb1dad6" # Foundry Agent Consumer

grant_role() {
  local principal="$1" role_id="$2" role_name="$3" scope="$4" label="$5"
  if [[ -n "$(az role assignment list --assignee "$principal" --role "$role_id" --scope "$scope" --query '[].id' -o tsv)" ]]; then
    echo "  [exists]  $role_name -> $label"
    return
  fi
  az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
    --role "$role_id" --scope "$scope" --output none
  echo "  [granted] $role_name -> $label"
}

project_id="$(demo_value AZURE_AI_PROJECT_ID)"
[[ -n "$project_id" ]] || { echo "Run init-demo-env and 'azd deploy' first." >&2; exit 1; }
account_id="${project_id%/projects/*}"

for service in travel-city-guide travel-itinerary-planner travel-budget-advisor travel-concierge; do
  key="AGENT_$(echo "$service" | tr '[:lower:]-' '[:upper:]_')_INSTANCE_IDENTITY_PRINCIPAL_ID"
  principal="$(demo_value "$key")"
  if [[ -z "$principal" ]]; then
    echo "WARNING: $service has no agent identity in the azd environment. Deploy it first." >&2
    continue
  fi
  echo "$service ($principal)"
  grant_role "$principal" "$openai_user" "Cognitive Services OpenAI User" "$account_id" "$service"
  if [[ "$service" == "travel-concierge" ]]; then
    grant_role "$principal" "$agent_consumer" "Foundry Agent Consumer" "$project_id" "$service"
  fi
done
