# Model availability

Agent Core does not hard-code a provider model or reasoning effort in its role files. Each role (`build`, `plan`, `task-orchestrator`, `maintenance-orchestrator`, `architect`, `security-reviewer`, `reviewer`, `investigator`, `general`, `explore`, `scout`, `verifier`) takes its model from the user's global OpenCode agent configuration. A repository-local `model:` or `reasoningEffort:` line would override that configuration and cannot be changed by the consumer, so none is declared.

## Selecting models

- **Default:** the global OpenCode configuration decides the model for each role.
- **Per-role override:** set `OPENCODE_CONFIG` (a file) or `OPENCODE_CONFIG_CONTENT` (inline JSON) to `{"agent": {"<role>": {"model": "<provider>/<model>"}}}`. This works because the role file declares no model. A project `opencode.json` or `.opencode/opencode.json` override does not take effect.
- Check the result with `opencode debug agents`.

## Authority

The effective model for a role stays authoritative. For Work Unit dispatch and provider-failure evidence, the lifecycle (`task_lifecycle.py`) resolves it:

1. a single `model:` line in the role file, if a consumer or an older Agent Core still declares one;
2. otherwise the model reported by `opencode debug agents` for that role.

If the role file declares no model and the `opencode` CLI is unavailable or reports no effective model, the lifecycle fails closed with an error. A provider-failure report whose `provider/model` differs from the effective model is rejected.

Agent Core does not substitute another model, invoke a fallback agent, or retry the same bounded objective under another model when provider execution is unavailable. The affected Task or Work Unit returns `BLOCKED`, preserves relevant evidence, and reports the exact provider/model failure.

This contract preserves role authority; it does not guarantee provider or model availability.
