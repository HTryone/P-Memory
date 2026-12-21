package server

func mcpOnboarding(clientID string) map[string]any {
	return map[string]any{
		"version": "1.5",
		"summary": "P-Memory is a shared, auditable, versioned personal long-term memory service. " +
			"This bootstrap payload is the complete self-onboarding guide and the default-loaded global memory.",
		"zero_touch": map[string]any{
			"enabled": true,
			"trigger_phrases": []string{
				"接入 P-Memory", "用 P-Memory", "使用 P-Memory", "使用 P-Memory 记忆库",
			},
			"required_steps": []string{
				"memory_bootstrap",
				"run global_rules_sync.command",
				"memory_register_client",
				"use compact_index and memory_search for task recall",
				"append task_closeout_log before the final reply",
			},
		},
		"first_connect_checklist": []string{
			"1. Read this payload completely: global_instructions, global_rules_sync, read_rules, permissions, vocabulary, compact_index, instruction_docs, onboarding.workflows, tools and enums.",
			"2. Immediately run global_rules_sync.command to update this client's managed global block.",
			"3. On first connection call memory_register_client with client_id, client_version and capabilities.",
			"4. Inspect domain_scope and bind an unbound workspace with memory_bind_workspace before business reads or writes.",
			"5. Use memory_search for task recall and expand only relevant memories with memory_get_detail/source/history.",
			"6. Save durable memories with memory_add_candidate using ACTIVE vocabulary terms.",
			"7. Append a mandatory task_closeout_log candidate before the final reply.",
			"8. Use memory_update/reclassify/merge/restore/maintenance to correct and maintain memories.",
			"9. Use the dedicated encrypted credential tools for secrets; never store plaintext credentials in memories.",
			"10. Read additional database-hosted guides with memory_get_instruction.",
		},
		"workflows": map[string]any{
			"sync_global_rules": []string{
				"Run global_rules_sync.command immediately after memory_bootstrap.",
				"The Go installer is idempotent, replaces only the P-MEMORY:GLOBAL managed block and keeps a .pmemory.bak backup.",
				"Known presets: codex-desktop -> ~/.codex/AGENTS.md, generic-ai -> ~/.dsh/AGENTS.md, claude-desktop -> ~/.claude/CLAUDE.md.",
				"Use --target <global-rules-file> for unknown clients.",
			},
			"write_memory": []string{
				"Search first and reuse an existing memory when the value is unchanged.",
				"Resolve entity and key from vocabulary; key.category must equal the candidate category.",
				"Propose missing entity/key terms with memory_propose_term.",
				"Use FACT/PREFERENCE only for user-confirmed information; INFERENCE for summaries; GOAL for goals and todos.",
				"Never store plaintext API keys, passwords, tokens or private keys in ordinary memories.",
			},
			"closeout_log": []string{
				"Closeout logging is a mandatory system norm, not a user preference.",
				"Before the final reply append one entry with entity=task, category=EVENTS, key=task_closeout_log, type=INFERENCE and tag=日志.",
				"Put a concise result in value and date/status/summary/changes/verification/commits/deployment/pending/next_steps in detail.",
				"Do not create local task, deployment or progress log files.",
			},
			"propose_term": []string{
				"Call memory_propose_term with domain, dimension, canonical_name, category, definition, aliases and reason.",
				"Managers auto-activate terms; other callers create PENDING proposals.",
				"Unbound workspaces must bind a domain with memory_bind_workspace first.",
			},
			"correct_memory": []string{
				"Read memory_get_detail and memory_history before correcting a memory.",
				"Use memory_update for value/detail/tags/confidence/importance/status.",
				"Use memory_reclassify for entity/category/key/domain/type errors.",
				"Use memory_merge for duplicates, memory_restore for rollback, and memory_archive to hide without deleting.",
			},
			"migrate_memories": []string{
				"Batch durable items and create sources for provenance.",
				"Reuse ACTIVE vocabulary and propose missing business terms in batches.",
				"Report CREATED, DUPLICATE_MERGED, AUTO_UPDATED, CONFLICT_CREATED and PENDING_TERM counts.",
			},
			"domain_scope": []string{
				"general is shared across workspaces and holds only cross-business preferences, discipline, environment facts and navigation.",
				"Each business uses its own domain; bound workspaces read and write their domain plus general.",
				"Unbound workspaces can read only general and must call memory_bind_workspace before business access.",
				"Call memory_get_scope or GET /api/scope when attribution is uncertain.",
			},
			"handle_conflict": []string{
				"Same-identity candidates follow the explicit type migration matrix.",
				"Allowed stronger evidence auto-updates and retains history; weaker or conflicting candidates return CONFLICT_CREATED.",
				"Resolve conflicts explicitly via accept or reject with a manage_memory key.",
			},
		},
		"examples": map[string]any{
			"closeout_log_candidate": map[string]any{
				"entity": "task", "category": "EVENTS", "key": "task_closeout_log",
				"type": "INFERENCE", "confidence": 0.95, "tags": []string{"日志"},
				"value": "完成部署并验证通过",
				"detail": map[string]any{
					"date": "YYYY-MM-DD", "status": "completed", "summary": "one-line outcome",
					"changes": []string{}, "verification": []string{}, "commits": []string{},
					"deployment": "local production", "pending": []string{}, "next_steps": []string{},
				},
			},
			"rest_tools": map[string]any{
				"bootstrap":     "GET /api/bootstrap",
				"first_read":    "GET /api/first-read?limit=5",
				"search":        "POST /api/search",
				"add_candidate": "POST /api/memories/candidates",
				"credentials":   "GET/POST /api/credentials",
				"workspaces":    "GET /api/workspaces; POST /api/workspaces/bind",
			},
		},
		"key_management": "Trusted local AI clients share one admin shared-ai key while keeping distinct client_id values for audit. " +
			"Never print, log, commit or expose API keys. Client " + clientID + " receives this bootstrap through the authenticated endpoint.",
	}
}

func mcpCategories() []string {
	return []string{
		"USER_PROFILE", "PREFERENCES", "SKILLS", "DEVICES", "FINANCE", "TECHNICAL",
		"PROJECTS", "PROJECT_STATUS", "ARCHITECTURE", "CONFIGURATION", "DECISIONS",
		"HISTORY", "EPISODES", "EVENTS", "CONVERSATION_SUMMARIES",
		"COMPLETED_TASKS", "PENDING_TASKS",
	}
}

func mcpMemoryTypes() []string {
	return []string{"FACT", "PREFERENCE", "GOAL", "INFERENCE", "UNKNOWN"}
}

func mcpStatuses() []string {
	return []string{"ACTIVE", "SUPERSEDED", "EXPIRED", "ARCHIVED", "DELETED"}
}
