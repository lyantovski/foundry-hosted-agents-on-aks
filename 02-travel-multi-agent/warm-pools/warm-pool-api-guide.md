# Hosted Agents Warm Pool - API Guide

Warm pools prepare spare sessions in advance to help reduce cold-start latency for new sessions. When an eligible request claims a prepared session, the service is designed to replenish the pool in the background.

### 1. Create a hosted agent with a warm pool

```http
POST https://<account>.services.ai.azure.com/api/projects/<project>/agents?api-version=<api-version>
Authorization: Bearer <access-token>
Content-Type: application/json

{
  "name": "<agent-name>",
  "definition": {
    "kind": "hosted",
    "container_configuration": {
      "image": "<container-image-reference>"
    },
    "protocol_versions": [
      {
        "protocol": "invocations",
        "version": "1.0.0"
      }
    ],
    "cpu": "1",
    "memory": "2Gi",
    "session_configuration": {
      "idle_timeout_seconds": 900
    }
  },
  "agent_endpoint": {
    "standby_pool": {
      "size": 1
    },
    "authorization_schemes": [
      {
        "type": "Entra",
        "isolation_key_source": {
          "kind": "Entra"
        }
      }
    ]
  }
}
```

### 2. Update the warm-pool target for an existing agent

```http
PATCH https://<account>.services.ai.azure.com/api/projects/<project>/agents/<agent-name>?api-version=<api-version>
Authorization: Bearer <access-token>
Content-Type: application/json

{
  "agent_endpoint": {
    "standby_pool": {
      "size": 1
    }
  }
}
```

### Warm-pool parameters

| Parameter | Description |
|---|---|
| `agent_endpoint.standby_pool.size` | Integer target for unclaimed standby sessions; current range **0-50**, subject to a potentially lower service limit and available capacity. |
| `size: 1` | Request one spare session. |
| `size: 0` | Stop replenishing the pool. |
| Omitted or `null` size in PATCH | Preserve the existing target.|

### Hosted Agent API documentation

- [Create an agent - REST API](https://learn.microsoft.com/en-us/azure/foundry/reference/rest/agents-create-agent-agents-create-agent-from-code)
- [Update an agent endpoint - REST API](https://learn.microsoft.com/en-us/azure/foundry/reference/rest/agents-patch-agent-object)