# Repository notes for coding agents

This repo extends the Azure-Samples `foundry-hosted-agents-on-your-aks` sample
with a multi-agent travel demo in `demo/`. Before working on it, read:

- `demo/PROJECT-STATE.md`: what was built, how it's deployed, key API facts,
  known issues and possible next steps.
- `demo/AGENTS.md`: conventions for the demo agents and dashboard.
- `demo/README.md` and `demo/warm-pools/README.md`: user-facing instructions.
- `egress-test/README.md`: a separate azd project with one hosted agent
  (`egress-probe`) for testing network egress guardrails (RAI policy egress
  rules). Deploy it with `egress-test/scripts/deploy.ps1`, not plain
  `azd deploy`, because azd doesn't expand `${...}` in `policies`.

For Foundry agent work, use the microsoft-foundry skill. Set
`AZURE_DEV_USER_AGENT=microsoft_foundry_skill` inline for azd commands.
Environment values come from `azd env get-values` (root and `demo/`); don't
commit subscription IDs, keys or account emails, because this repository is public.
