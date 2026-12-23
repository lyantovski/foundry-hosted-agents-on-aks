#!/usr/bin/env bash
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.
#
# Shared helpers for the warm-pool scripts. Source this file.

API_VERSION="v1"
DEMO_AGENTS=(travel-concierge travel-city-guide travel-itinerary-planner travel-budget-advisor)

_common_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -z "${FOUNDRY_PROJECT_ENDPOINT:-}" ]]; then
  FOUNDRY_PROJECT_ENDPOINT="$(AZURE_DEV_USER_AGENT=microsoft_foundry_skill \
    azd env get-value FOUNDRY_PROJECT_ENDPOINT --cwd "$(dirname "$(dirname "$_common_dir")")" 2>/dev/null || true)"
fi
if [[ -z "$FOUNDRY_PROJECT_ENDPOINT" ]]; then
  echo "No project endpoint. Set FOUNDRY_PROJECT_ENDPOINT or run init-demo-env first." >&2
  exit 1
fi
ENDPOINT="${FOUNDRY_PROJECT_ENDPOINT%/}"
TOKEN="$(az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv)"
KUBE_ARGS=()
[[ -n "${KUBE_CONTEXT:-}" ]] && KUBE_ARGS=(--context "$KUBE_CONTEXT")

foundry() { # foundry <method> <path> [json-body] [content-type]
  local args=(-sS --fail-with-body -X "$1" "$ENDPOINT$2" -H "Authorization: Bearer $TOKEN")
  [[ -n "${3:-}" ]] && args+=(-H "Content-Type: ${4:-application/json}" -d "$3")
  curl "${args[@]}"
}

get_pool_size() {
  foundry GET "/agents/$1?api-version=$API_VERSION" | jq '.agent_endpoint.standby_pool.size // 0'
}

set_pool_size() {
  foundry PATCH "/agents/$1?api-version=$API_VERSION" \
    "{\"agent_endpoint\":{\"standby_pool\":{\"size\":$2}}}" application/merge-patch+json >/dev/null
}

active_sessions() {
  foundry GET "/agents/$1/endpoint/sessions?api-version=$API_VERSION" | jq -r '.data[] | select(.status == "active") | .agent_session_id'
}

delete_session() {
  foundry DELETE "/agents/$1/endpoint/sessions/$2?api-version=$API_VERSION" >/dev/null
}

# JSON array of sandbox pods: {agent, session, standby, phase, pod}
# standby = created as a warm-pool pod (wp- session). Foundry doesn't relabel a claimed
# standby pod, so use agent_pod_summary to tell unclaimed standby pods from in-use ones.
sandbox_pods() {
  kubectl "${KUBE_ARGS[@]}" get pods -A -l app.kubernetes.io/component=sandbox -o json | jq '[.items[] |
    (.metadata.annotations["agents.ai.azure.com/labels"] // "{}" | fromjson) as $l |
    {agent: $l.agent_name, session: $l.session_id, standby: (($l.session_id // "") | startswith("wp-")),
     phase: .status.phase, pod: .metadata.name}]'
}

# agent_pod_summary <agent> <pods-json> -> "standby sessions running total"
# sessions = pods serving an active Foundry session; standby = remaining unclaimed pods.
agent_pod_summary() {
  local active
  active=$(foundry GET "/agents/$1/endpoint/sessions?api-version=$API_VERSION" | jq '[.data[] | select(.status == "active")] | length')
  jq -r --arg a "$1" --argjson active "$active" '
    [.[] | select(.agent == $a)] as $m
    | ($m | length) as $total
    | ([$active, $total] | min) as $sessions
    | "\($total - $sessions) \($sessions) \([$m[] | select(.phase == "Running")] | length) \($total)"' <<<"$2"
}