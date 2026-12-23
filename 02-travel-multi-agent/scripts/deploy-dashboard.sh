#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Builds the demo dashboard image in ACR and runs it as a pod in the BYO AKS
# cluster with workload identity. See deploy-dashboard.ps1 for details.
# Usage: ./deploy-dashboard.sh [environment]
# Optional variables: IDENTITY_NAME, KUBE_CONTEXT, IMAGE_TAG.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
demo_dir="$(dirname "$script_dir")"
export AZURE_DEV_USER_AGENT=microsoft_foundry_skill
env_args=()
[[ -n "${1:-}" ]] && env_args=(--environment "$1")
identity_name="${IDENTITY_NAME:-id-travel-demo-dashboard}"
image_tag="${IMAGE_TAG:-$(date +%Y%m%d%H%M%S)}"
namespace=travel-demo
service_account=travel-demo-dashboard

demo_value() {
  local value
  value="$(azd env get-value "$1" --cwd "$demo_dir" "${env_args[@]}" 2>/dev/null || true)"
  [[ -n "$value" ]] || { echo "The demo azd environment has no $1. Run init-demo-env first." >&2; exit 1; }
  printf '%s' "$value"
}

grant_role() {
  local principal="$1" role_id="$2" role_name="$3" scope="$4"
  if [[ -n "$(az role assignment list --assignee "$principal" --role "$role_id" --scope "$scope" --query '[].id' -o tsv)" ]]; then
    echo "  [exists]  $role_name"
    return
  fi
  az role assignment create --assignee-object-id "$principal" --assignee-principal-type ServicePrincipal \
    --role "$role_id" --scope "$scope" --output none
  echo "  [granted] $role_name"
}

subscription="$(demo_value AZURE_SUBSCRIPTION_ID)"
tenant="$(demo_value AZURE_TENANT_ID)"
resource_group="$(demo_value AZURE_RESOURCE_GROUP)"
location="$(demo_value AZURE_LOCATION)"
project_id="$(demo_value AZURE_AI_PROJECT_ID)"
aks_id="$(demo_value AKS_RESOURCE_ID)"
registry_id="$(demo_value AZURE_CONTAINER_REGISTRY_RESOURCE_ID)"
registry_endpoint="$(demo_value AZURE_CONTAINER_REGISTRY_ENDPOINT)"
aks_name="${aks_id##*/}"
aks_group="$(cut -d/ -f5 <<<"$aks_id")"
registry_name="${registry_id##*/}"
kube_context="${KUBE_CONTEXT:-$aks_name}"

echo "Workload identity"
read -r principal_id client_id < <(az identity create --subscription "$subscription" --resource-group "$resource_group" \
  --name "$identity_name" --location "$location" --query "[principalId, clientId]" -o tsv | tr '\n' ' ')
issuer="$(az aks show --subscription "$subscription" --resource-group "$aks_group" --name "$aks_name" \
  --query oidcIssuerProfile.issuerUrl -o tsv)"
subject="system:serviceaccount:${namespace}:${service_account}"
existing="$(az identity federated-credential list --subscription "$subscription" --resource-group "$resource_group" \
  --identity-name "$identity_name" --query "[?issuer=='$issuer' && subject=='$subject'].name" -o tsv)"
if [[ -z "$existing" ]]; then
  az identity federated-credential create --subscription "$subscription" --resource-group "$resource_group" \
    --identity-name "$identity_name" --name "aks-$namespace-dashboard" --issuer "$issuer" --subject "$subject" \
    --audiences api://AzureADTokenExchange --output none
  echo "  [created] federated credential for $subject"
else
  echo "  [exists]  federated credential for $subject"
fi

echo "Role assignments for $identity_name"
grant_role "$principal_id" "53ca6127-db72-4b80-b1b0-d745d6d5456d" "Foundry User (project)" "$project_id"
grant_role "$principal_id" "acdd72a7-3385-48ef-bd42-f606fba81ae7" "Reader (AKS cluster)" "$aks_id"

echo "Building image in $registry_name"
image="$registry_endpoint/travel-demo-dashboard:$image_tag"
az acr build --subscription "$subscription" --registry "$registry_name" --image "travel-demo-dashboard:$image_tag" \
  --file "$demo_dir/dashboard/Dockerfile" "$demo_dir/dashboard" --no-logs --output none
echo "  [built]   $image"

echo "Deploying to $aks_name"
escape() { printf '%s' "$1" | sed -e 's/[\/&|]/\\&/g'; }
sed -e "s|__CLIENT_ID__|$(escape "$client_id")|g" \
    -e "s|__TENANT_ID__|$(escape "$tenant")|g" \
    -e "s|__IMAGE__|$(escape "$image")|g" \
    -e "s|__FOUNDRY_PROJECT_ENDPOINT__|$(escape "$(demo_value FOUNDRY_PROJECT_ENDPOINT)")|g" \
    -e "s|__AZURE_SUBSCRIPTION_ID__|$(escape "$subscription")|g" \
    -e "s|__AZURE_RESOURCE_GROUP__|$(escape "$resource_group")|g" \
    -e "s|__AZURE_AI_ACCOUNT_NAME__|$(escape "$(demo_value AZURE_AI_ACCOUNT_NAME)")|g" \
    -e "s|__AZURE_AI_PROJECT_NAME__|$(escape "$(demo_value AZURE_AI_PROJECT_NAME)")|g" \
    -e "s|__AZURE_LOCATION__|$(escape "$location")|g" \
    -e "s|__AKS_RESOURCE_ID__|$(escape "$aks_id")|g" \
    "$demo_dir/k8s/dashboard.yaml" | kubectl --context "$kube_context" apply -f -
kubectl --context "$kube_context" -n "$namespace" rollout status deployment/travel-demo-dashboard --timeout=180s

echo
echo "Dashboard is running. Open it with:"
echo "  kubectl --context $kube_context -n $namespace port-forward svc/travel-demo-dashboard 8080:80"
echo "  then browse to http://localhost:8080"
echo "New role assignments can take a few minutes to apply; the dashboard shows an error banner until then."
