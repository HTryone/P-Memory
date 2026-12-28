package server

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	memstore "github.com/HTryone/P-Memory/go/internal/store"
	"github.com/HTryone/P-Memory/go/internal/version"
)

type StoreAdapter struct {
	store *memstore.Store
}

func NewStoreAdapter(store *memstore.Store) *StoreAdapter {
	if store == nil {
		return nil
	}
	return &StoreAdapter{store: store}
}

func (adapter *StoreAdapter) NativeStore() *memstore.Store {
	return adapter.store
}

func (adapter *StoreAdapter) Health(context.Context) (map[string]any, error) {
	return adapter.store.Health(), nil
}

func (adapter *StoreAdapter) Search(_ context.Context, query StoreQuery) (map[string]any, error) {
	result, err := adapter.store.SearchMemories(query.Query, toStoreFilter(query))
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"query":                   result.Query,
		"strategy":                result.Strategy,
		"units":                   result.Units,
		"query_expansions":        result.QueryExpansions,
		"query_expansion_sources": result.QueryExpansionSources,
		"ranking_version":         result.RankingVersion,
		"count":                   result.Count,
		"limit":                   result.Limit,
		"has_more":                result.HasMore,
		"next_cursor":             result.NextCursor,
		"results":                 result.Results,
	}, nil
}

func (adapter *StoreAdapter) ListMemories(_ context.Context, query StoreQuery) (map[string]any, error) {
	filter := toStoreFilter(query)
	filter.ExcludeCloseouts = false
	result, err := adapter.store.ListMemories(filter)
	if err != nil {
		return nil, err
	}
	return map[string]any{"count": len(result), "results": result}, nil
}

func (adapter *StoreAdapter) GetMemory(_ context.Context, memoryID string, detail bool) (map[string]any, error) {
	return adapter.store.GetMemory(memoryID, detail)
}

func (adapter *StoreAdapter) ListCloseouts(_ context.Context, query CloseoutQuery) (map[string]any, error) {
	return adapter.store.ListCloseouts(memstore.Filter{
		Domain: query.Domain, Domains: query.Domains, Limit: query.Limit,
	}, query.Before, query.Query)
}

func (adapter *StoreAdapter) ListVocabulary(_ context.Context, query VocabularyQuery) (map[string]any, error) {
	domains := append([]string{}, query.Domains...)
	if len(domains) == 0 && query.Domain != "" {
		domains = append(domains, query.Domain)
	}
	result, err := adapter.store.ListVocabulary(domains, query.Dimension, query.Status, false, 0)
	if err != nil {
		return nil, err
	}
	if query.Category != "" {
		if terms, ok := result["terms"].([]map[string]any); ok {
			filtered := make([]map[string]any, 0, len(terms))
			for _, term := range terms {
				if strings.EqualFold(fmt.Sprint(term["category"]), query.Category) {
					filtered = append(filtered, term)
				}
			}
			result["terms"] = filtered
		}
	}
	return result, nil
}

func (adapter *StoreAdapter) GetInstruction(_ context.Context, docKey string) (map[string]any, error) {
	return adapter.store.GetInstruction(docKey)
}

func (adapter *StoreAdapter) ListInstructions(_ context.Context) (map[string]any, error) {
	docs, err := adapter.store.ListInstructionDocs(false)
	if err != nil {
		return nil, err
	}
	return map[string]any{"count": len(docs), "docs": docs}, nil
}

func (adapter *StoreAdapter) UpdateInstruction(_ context.Context, docKey string, payload map[string]any, identity Identity) (map[string]any, error) {
	return adapter.store.UpdateInstruction(docKey, payload, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) InstructionHistory(_ context.Context, docKey string, includeContent bool) (map[string]any, error) {
	versions, err := adapter.store.InstructionHistory(docKey, includeContent)
	if err != nil {
		return nil, err
	}
	return map[string]any{"doc_key": docKey, "versions": versions}, nil
}

func (adapter *StoreAdapter) ListSources(_ context.Context, limit int, domains []string) ([]map[string]any, error) {
	return adapter.store.ListSources(limit, domains)
}

func (adapter *StoreAdapter) ListConflicts(_ context.Context, status string, limit int, domains []string) ([]map[string]any, error) {
	return adapter.store.ListConflicts(status, limit, domains)
}

func (adapter *StoreAdapter) ListClients(_ context.Context) ([]map[string]any, error) {
	return adapter.store.ListClients()
}

func (adapter *StoreAdapter) ListAudit(_ context.Context, limit int) ([]map[string]any, error) {
	return adapter.store.ListAudit(limit)
}

func (adapter *StoreAdapter) AddCandidate(_ context.Context, request CandidateRequest) (map[string]any, error) {
	return adapter.store.AddCandidate(toStoreCandidate(request))
}

func (adapter *StoreAdapter) UpdateMemory(_ context.Context, memoryID string, update MemoryUpdate) (map[string]any, error) {
	return adapter.store.UpdateMemory(memoryID, toStoreUpdate(update))
}

func (adapter *StoreAdapter) RestoreVersion(_ context.Context, memoryID string, version int, identity Identity) (map[string]any, error) {
	return adapter.store.RestoreVersion(memoryID, version, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) ReclassifyMemory(_ context.Context, memoryID string, entity, category, key, domain, memoryType, reason string, autoRegister bool, identity Identity) (map[string]any, error) {
	return adapter.store.ReclassifyMemory(memoryID, domain, entity, category, key, memoryType, reason, autoRegister, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) DeleteMemory(_ context.Context, memoryID string, hard bool, reason string, identity Identity) (map[string]any, error) {
	return adapter.store.DeleteMemory(memoryID, hard, reason, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) CreateConflict(_ context.Context, request ConflictRequest) (map[string]any, error) {
	return adapter.store.CreateConflict(memstore.ConflictRequest{
		MemoryID: request.MemoryID, ProposedValue: request.ProposedValue,
		ProposedDetail: request.ProposedDetail, ProposedSources: request.ProposedSources,
		Reason: request.Reason, Identity: memstore.WriteIdentity(request.Identity),
	})
}

func (adapter *StoreAdapter) GetConflict(_ context.Context, conflictID string) (map[string]any, error) {
	return adapter.store.GetConflict(conflictID)
}

func (adapter *StoreAdapter) ResolveConflict(_ context.Context, conflictID, resolution string, identity Identity) (map[string]any, error) {
	return adapter.store.ResolveConflict(conflictID, resolution, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) ProposeTerm(_ context.Context, request TermRequest) (map[string]any, error) {
	return adapter.store.ProposeTerm(memstore.TermRequest{
		Domain: request.Domain, Dimension: request.Dimension, CanonicalName: request.CanonicalName,
		Category: request.Category, Definition: request.Definition, Aliases: request.Aliases,
		ValueFormat: request.ValueFormat, EnumValues: request.EnumValues, Examples: request.Examples,
		Reason: request.Reason, DomainName: request.DomainName,
		DomainDescription: request.DomainDescription, AutoApprove: request.AutoApprove,
		Identity: memstore.WriteIdentity(request.Identity),
	})
}

func (adapter *StoreAdapter) ReviewTerm(_ context.Context, termID, action, reason string, identity Identity) (map[string]any, error) {
	return adapter.store.ReviewTerm(termID, action, reason, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) MaintenanceStatus(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.MaintenanceStatus(payload)
}

func (adapter *StoreAdapter) RunMaintenance(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.RunMaintenance(payload)
}

func (adapter *StoreAdapter) Consolidate(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.Consolidate(payload)
}

func (adapter *StoreAdapter) Evolve(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.Evolve(payload)
}

func (adapter *StoreAdapter) RegisterClient(_ context.Context, clientID, version string, capabilities []string) (map[string]any, error) {
	return adapter.store.RegisterClient(clientID, version, capabilities)
}

func (adapter *StoreAdapter) ArchiveMemory(_ context.Context, memoryID, status, reason string, identity Identity) (map[string]any, error) {
	if status == "" {
		status = "ARCHIVED"
	}
	if reason == "" {
		reason = "Administrative archive"
	}
	return adapter.store.UpdateMemory(memoryID, memstore.MemoryUpdate{
		Status: &status, Event: "ARCHIVE", Reason: reason,
		Identity: memstore.WriteIdentity(identity),
	})
}

func (adapter *StoreAdapter) MergeMemories(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.MergeMemories(payload)
}

func (adapter *StoreAdapter) CreateSource(_ context.Context, request SourceRequest) (map[string]any, error) {
	return adapter.store.CreateSource(memstore.SourceRequest{
		Domain: request.Domain, Kind: request.Kind, Title: request.Title, Content: request.Content,
		Metadata: request.Metadata, CapturedAt: request.CapturedAt, Redacted: request.Redacted,
		Identity: memstore.WriteIdentity(request.Identity),
	})
}

func (adapter *StoreAdapter) GetSource(_ context.Context, sourceID string) (map[string]any, error) {
	return adapter.store.GetSource(sourceID)
}

func (adapter *StoreAdapter) History(_ context.Context, memoryID string) ([]map[string]any, error) {
	return adapter.store.History(memoryID)
}

func (adapter *StoreAdapter) CreateDomain(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.CreateDomain(payload)
}

func (adapter *StoreAdapter) BatchUpdate(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.BatchUpdate(payload)
}

func (adapter *StoreAdapter) UpdateTerm(_ context.Context, termID string, changes map[string]any, reason string, identity Identity) (map[string]any, error) {
	return adapter.store.UpdateTerm(termID, changes, reason, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) MergeTerm(_ context.Context, sourceTermID, targetTermID, reason string, identity Identity) (map[string]any, error) {
	return adapter.store.MergeTerm(sourceTermID, targetTermID, reason, memstore.WriteIdentity(identity))
}

func (adapter *StoreAdapter) RebuildIndex(_ context.Context, payload map[string]any) (map[string]any, error) {
	return adapter.store.RebuildIndex(payload)
}

func (adapter *StoreAdapter) Bootstrap(_ context.Context, payload map[string]any) (map[string]any, error) {
	domains := stringSlice(payload["domains"])
	if len(domains) == 0 {
		if domain := stringValue(payload["domain"]); domain != "" {
			domains = []string{domain}
		}
	}
	compactLimit := intValue(payload["compact_limit"])
	if compactLimit <= 0 {
		compactLimit = 100
	}
	if compactLimit > 100 {
		compactLimit = 100
	}
	compactMaxBytes := intValue(payload["compact_max_bytes"])
	if compactMaxBytes <= 0 {
		compactMaxBytes = 8000
	}
	vocabMaxBytes := intValue(payload["vocab_max_bytes"])
	if vocabMaxBytes <= 0 {
		vocabMaxBytes = 16000
	}
	result, err := adapter.store.BootstrapRaw(domains, compactLimit, compactMaxBytes, vocabMaxBytes)
	if err != nil {
		return nil, err
	}
	result["system"] = "P-Memory"
	result["system_version"] = version.Version
	result["memory_protocol_version"] = "1.5"
	result["library_id"] = "library_personal_001"
	result["library_name"] = "Personal Memory Library"
	result["categories"] = mcpCategories()
	result["memory_types"] = mcpMemoryTypes()
	result["statuses"] = mcpStatuses()
	result["default_domain"] = nil
	result["tools"] = mcpToolDefinitions()
	result["read_rules"] = mcpReadRules()
	clientID := stringWithDefault(payload["client_id"], "generic-ai")
	result["onboarding"] = mcpOnboarding(clientID)
	result["generated_at"] = time.Now().UTC().Format(time.RFC3339Nano)
	result["context_budget"] = map[string]any{
		"enforced": true, "compact_index_max_bytes": compactMaxBytes,
		"vocabulary_max_bytes": vocabMaxBytes,
	}
	scope := map[string]any{"state": "unscoped", "scoped": false, "write_policy": "explicit_required"}
	if len(domains) > 0 {
		scope = map[string]any{
			"state": "explicit", "scoped": true, "explicit_domain": domains[0],
			"visible_domains": domains, "default_domain": domains[0],
			"write_policy": "explicit_or_default",
		}
	}
	result["domain_scope"] = scope
	if global, ok := result["global_instructions"].(map[string]any); ok {
		hydrated := hydrateInstructionDoc(global, clientID)
		delete(hydrated, "template")
		result["global_instructions"] = hydrated
		global = hydrated
		version := intValue(global["version"])
		checksum := stringValue(global["checksum"])
		expected := ""
		if len(checksum) >= 12 {
			expected = fmt.Sprintf("instruction_docs/global-memory v%d · sha256:%s", version, checksum[:12])
		}
		installer, _ := os.Executable()
		if supplied := stringValue(payload["installer_path"]); supplied != "" {
			installer = supplied
		}
		installerExists := false
		if installer != "" {
			if info, statErr := os.Stat(installer); statErr == nil && !info.IsDir() {
				installerExists = true
			}
		}
		keyFile := stringValue(payload["client_keys_file"])
		if keyFile == "" {
			keyFile = defaultClientKeysFile("")
		}
		serviceURL := strings.TrimRight(stringValue(payload["service_url"]), "/")
		if serviceURL == "" {
			serviceURL = "http://127.0.0.1:8787"
		}
		safeClient := safeClientID(clientID)
		preset, target := globalRulesTarget(clientID)
		command := fmt.Sprintf(`"%s" install-client --self-update --provision-key --client-id %s --url "%s" --key-file "%s" --target "%s"`,
			installer, safeClient, serviceURL, keyFile, target)
		fallback := fmt.Sprintf(`"%s" install-client --self-update --provision-key --client-id <client-id> --url "%s" --key-file "%s" --target <global-rules-file>`,
			installer, serviceURL, keyFile)
		result["global_rules_sync"] = map[string]any{
			"required": true, "mode": "idempotent_self_update",
			"client_id": clientID, "version": version, "checksum": checksum, "expected_marker": expected,
			"marker_start": "<!-- P-MEMORY:GLOBAL:START -->",
			"marker_end":   "<!-- P-MEMORY:GLOBAL:END -->",
			"installer":    installer, "installer_exists": installerExists,
			"url": serviceURL, "key_file": keyFile, "target": target, "preset": preset,
			"command": command, "fallback_command": fallback,
			"backup_suffix": ".pmemory.bak",
			"known_presets": map[string]any{
				"codex-desktop":  "~/.codex/AGENTS.md",
				"generic-ai":     "~/.dsh/AGENTS.md",
				"claude-desktop": "~/.claude/CLAUDE.md",
			},
			"behavior": []string{
				"Run once immediately after bootstrap; idempotent and safe on every session or restart.",
				"Update only the managed block between marker_start and marker_end.",
				"Preserve unrelated rules and create a .pmemory.bak backup before changing an existing file.",
			},
		}
	}
	result["initialization_state"] = map[string]any{
		"database_ready": true, "compact_index_available": true,
		"compact_index_loaded": true, "compact_index_count": result["compact_index_count"],
		"fts5_keyword_search": true, "vocabulary_ready": true,
		"vocabulary_version":         result["vocabulary_version"],
		"global_instructions_loaded": true,
		"instruction_doc_count":      lenInstructionDocs(result["instruction_docs"]),
		"client":                     clientID,
	}
	result["next_step"] = "Read global_instructions and read_rules, run global_rules_sync.command, register the client once, search before writing, bind an unbound workspace, and append the mandatory task_closeout_log before the final answer."
	return result, nil
}

func safeClientID(clientID string) string {
	cleaned := strings.TrimSpace(clientID)
	if cleaned == "" || len(cleaned) > 64 {
		return "<client-id>"
	}
	for _, character := range cleaned {
		if (character >= 'a' && character <= 'z') || (character >= 'A' && character <= 'Z') ||
			(character >= '0' && character <= '9') || character == '_' || character == '.' || character == '-' {
			continue
		}
		return "<client-id>"
	}
	return cleaned
}

func lenInstructionDocs(value any) int {
	switch typed := value.(type) {
	case []map[string]any:
		return len(typed)
	case []any:
		return len(typed)
	default:
		return 0
	}
}

func defaultClientKeysFile(issuedKeysFile string) string {
	if strings.TrimSpace(issuedKeysFile) == "" {
		if executable, err := os.Executable(); err == nil && executable != "" {
			return filepath.Join(filepath.Dir(executable), ".secrets", "client-keys.txt")
		}
		return filepath.Join(".secrets", "client-keys.txt")
	}
	return filepath.Join(filepath.Dir(issuedKeysFile), "client-keys.txt")
}

func knownGlobalRulesTargets() [][2]string {
	home, _ := os.UserHomeDir()
	codexHome := stringWithDefault(os.Getenv("CODEX_HOME"), filepath.Join(home, ".codex"))
	dshHome := stringWithDefault(os.Getenv("DSH_HOME"), filepath.Join(home, ".dsh"))
	claudeHome := stringWithDefault(os.Getenv("CLAUDE_CONFIG_DIR"), filepath.Join(home, ".claude"))
	return [][2]string{
		{"codex-desktop", filepath.Join(codexHome, "AGENTS.md")},
		{"generic-ai", filepath.Join(dshHome, "AGENTS.md")},
		{"claude-desktop", filepath.Join(claudeHome, "CLAUDE.md")},
	}
}

// globalRulesTarget maps a client ID (including shared identities such as "shared-ai")
// to a concrete global rules file so global_rules_sync.command is executable as returned.
func globalRulesTarget(clientID string) (string, string) {
	cleaned := strings.ToLower(strings.TrimSpace(clientID))
	switch cleaned {
	case "codex", "codex-desktop":
		return knownGlobalRulesTargets()[0][0], knownGlobalRulesTargets()[0][1]
	case "dsh", "generic-ai":
		return knownGlobalRulesTargets()[1][0], knownGlobalRulesTargets()[1][1]
	case "claude", "claude-desktop":
		return knownGlobalRulesTargets()[2][0], knownGlobalRulesTargets()[2][1]
	}
	needle := "--client-id " + cleaned
	fallbackPreset, fallbackTarget := "", ""
	for _, item := range knownGlobalRulesTargets() {
		raw, err := os.ReadFile(item[1])
		if err != nil {
			continue
		}
		if fallbackTarget == "" {
			fallbackPreset, fallbackTarget = item[0], item[1]
		}
		if strings.Contains(strings.ToLower(string(raw)), needle) {
			return item[0], item[1]
		}
	}
	if fallbackTarget != "" {
		return fallbackPreset, fallbackTarget
	}
	return knownGlobalRulesTargets()[1][0], knownGlobalRulesTargets()[1][1]
}

func hydrateInstructionDoc(doc map[string]any, clientID string) map[string]any {
	if strings.TrimSpace(clientID) == "" {
		clientID = "any"
	}
	template := stringValue(doc["content"])
	if template == "" {
		template = stringValue(doc["template"])
	}
	docKey := stringValue(doc["doc_key"])
	return map[string]any{
		"doc_key": docKey, "title": doc["title"], "format": doc["format"],
		"version": doc["version"], "checksum": doc["checksum"], "updated_at": doc["updated_at"],
		"client_id": clientID, "system_version": version.Version,
		"default_loaded": docKey == "global-memory",
		"template":       template,
		"text":           strings.ReplaceAll(template, "{{client_id}}", clientID),
	}
}

// applyBootstrapLite trims full bootstrap payloads for small tasks. Permissions,
// domain scope, global rules sync, read rules, global instructions and a short
// compact index stay intact; full tool schemas and vocabulary terms are fetched
// on demand via tools/list, memory_list_vocabulary or GET /api/mcp-rest-map.
func applyBootstrapLite(result map[string]any) {
	for _, key := range []string{"tools", "onboarding", "categories", "memory_types", "statuses"} {
		delete(result, key)
	}
	if vocab, ok := result["vocabulary"].(map[string]any); ok {
		result["vocabulary"] = map[string]any{
			"version": vocab["version"], "counts": vocab["counts"],
			"default_domain": vocab["default_domain"], "domains": vocab["domains"],
			"terms": []any{}, "terms_count": vocab["terms_count"], "terms_returned": 0,
			"terms_truncated": true, "details_omitted": true,
			"hint": "Call memory_list_vocabulary or GET /api/vocabulary for full terms.",
		}
	}
	result["profile"] = "lite"
	result["full_profile_hint"] = "Omit profile=lite or call GET /api/bootstrap for full tools and vocabulary."
}

func toStoreCandidate(request CandidateRequest) memstore.CandidateRequest {
	return memstore.CandidateRequest{
		Domain: request.Domain, WorkspacePath: request.WorkspacePath, WorkspaceKey: request.WorkspaceKey,
		Entity: request.Entity, Category: request.Category, Key: request.Key, Value: request.Value,
		Type: request.Type, Detail: request.Detail, SourceIDs: request.SourceIDs, Tags: request.Tags,
		Confidence: request.Confidence, Importance: request.Importance, Supersedes: request.Supersedes,
		IdempotencyKey: request.IdempotencyKey, Headline: request.Headline, Summary: request.Summary,
		Reason: request.Reason, AutoRegister: request.AutoRegister,
		Identity: memstore.WriteIdentity(request.Identity),
	}
}

func toStoreUpdate(update MemoryUpdate) memstore.MemoryUpdate {
	return memstore.MemoryUpdate{
		Value: update.Value, Detail: update.Detail, HasDetail: update.HasDetail,
		Status: update.Status, Confidence: update.Confidence, Importance: update.Importance,
		Tags: update.Tags, HasTags: update.HasTags, SourceIDs: update.SourceIDs,
		HasSources: update.HasSources, Event: update.Event, Reason: update.Reason,
		Identity: memstore.WriteIdentity(update.Identity),
	}
}

func toStoreFilter(query StoreQuery) memstore.Filter {
	return memstore.Filter{
		Domain:           query.Domain,
		Domains:          query.Domains,
		Category:         query.Category,
		MemoryType:       query.Type,
		Status:           query.Status,
		Entity:           query.Entity,
		Tag:              query.Tag,
		ValidFrom:        query.ValidFrom,
		ValidUntil:       query.ValidUntil,
		AsOf:             query.AsOf,
		IncludeExpired:   query.IncludeExpired,
		ExcludeCloseouts: !query.IncludeCloseouts,
		Cursor:           query.Cursor,
		Limit:            query.Limit,
		Detail:           query.Detail,
	}
}
