package server

import (
	"encoding/json"
	"io"
	"net/http"
	"strings"

	memstore "github.com/HTryone/P-Memory/go/internal/store"
	"github.com/HTryone/P-Memory/go/internal/version"
)

const (
	mcpProtocolVersion       = "2025-06-18"
	mcpServerName            = "pmemory"
	mcpNotificationAccepted  = "notifications/initialized"
	mcpJSONRPCMethodNotFound = -32601
)

var mcpServiceVersion = version.Version

type mcpToolSpec struct {
	Name        string
	Permission  string
	Description string
	Schema      map[string]any
}

var mcpSupportedProtocols = map[string]struct{}{
	"2025-06-18": {}, "2025-03-26": {}, "2024-11-05": {},
}

func mcpToolSpecs() []mcpToolSpec {
	workspaceProperty := map[string]any{
		"type":        "string",
		"description": "Optional absolute workspace path for scoped clients.",
	}
	withWorkspace := func(properties map[string]any) map[string]any {
		properties["workspace"] = workspaceProperty
		return properties
	}
	return []mcpToolSpec{
		{
			Name: "memory_bootstrap", Permission: "read",
			Description: "FIRST CALL: returns P-Memory permissions, DB-hosted global instructions, compact index, vocabulary and tools.",
			Schema: map[string]any{
				"type": "object", "properties": withWorkspace(map[string]any{
					"domain":        map[string]any{"type": "string"},
					"profile":       map[string]any{"type": "string", "enum": []string{"lite", "full"}},
					"lite":          map[string]any{"type": "boolean"},
					"compact_limit": map[string]any{"type": "integer", "minimum": 1, "maximum": 100},
				}),
				"additionalProperties": false,
			},
		},
		{
			Name: "memory_register_client", Permission: "read",
			Description: "Register client identity, version and capabilities.",
			Schema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"client_id":      map[string]any{"type": "string"},
					"client_version": map[string]any{"type": "string"},
					"capabilities":   map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
				},
				"required": []string{"client_id"},
			},
		},
		{
			Name: "memory_bind_workspace", Permission: "manage_vocabulary",
			Description: "Bind the current absolute workspace path to an existing business domain, or create and bind a new domain.",
			Schema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"workspace":          map[string]any{"type": "string"},
					"domain":             map[string]any{"type": "string"},
					"domain_name":        map[string]any{"type": "string"},
					"domain_description": map[string]any{"type": "string"},
					"force":              map[string]any{"type": "boolean"},
					"reason":             map[string]any{"type": "string"},
				},
				"required": []string{"domain"},
			},
		},
		{
			Name: "memory_get_scope", Permission: "read",
			Description: "Resolve current workspace binding, visible domains, default write domain and explicit-domain requirement before writing.",
			Schema:      map[string]any{"type": "object", "properties": map[string]any{"workspace": map[string]any{"type": "string"}}},
		},
		{
			Name: "memory_search", Permission: "read",
			Description: "Search memories with Chinese/English terms and domain/category/type/tag/entity filters.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"query":             map[string]any{"type": "string"},
					"domain":            map[string]any{"type": "string"},
					"category":          map[string]any{"type": "string"},
					"type":              map[string]any{"type": "string"},
					"status":            map[string]any{"type": "string"},
					"entity":            map[string]any{"type": "string"},
					"tag":               map[string]any{"type": "string"},
					"valid_from":        map[string]any{"type": "string"},
					"valid_until":       map[string]any{"type": "string"},
					"as_of":             map[string]any{"type": "string"},
					"include_expired":   map[string]any{"type": "boolean"},
					"include_closeouts": map[string]any{"type": "boolean"},
					"cursor":            map[string]any{"type": "string"},
					"limit":             map[string]any{"type": "integer", "minimum": 1, "maximum": 100},
					"detail":            map[string]any{"type": "boolean"},
				}),
				"required": []string{"query"},
			},
		},
		{
			Name: "memory_get", Permission: "read", Description: "Read one compact memory.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"memory_id": map[string]any{"type": "string"}}),
				"required":   []string{"memory_id"},
			},
		},
		{
			Name: "memory_get_detail", Permission: "read", Description: "Read full structured details of one memory.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"memory_id": map[string]any{"type": "string"}}),
				"required":   []string{"memory_id"},
			},
		},
		{
			Name: "memory_get_source", Permission: "read", Description: "Read archived source evidence.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"source_id": map[string]any{"type": "string"}}),
				"required":   []string{"source_id"},
			},
		},
		{
			Name: "memory_get_recent", Permission: "read", Description: "Read recent memories with optional domain/category/tag filters.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"domain": map[string]any{"type": "string"}, "category": map[string]any{"type": "string"},
					"tag": map[string]any{"type": "string"}, "limit": map[string]any{"type": "integer", "minimum": 1, "maximum": 200},
				}),
			},
		},
		{
			Name: "memory_history", Permission: "read", Description: "List immutable version history for one memory.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"memory_id": map[string]any{"type": "string"}}),
				"required":   []string{"memory_id"},
			},
		},
		{
			Name: "memory_closeout_timeline", Permission: "read",
			Description: "Read independent closeout entries with domain, memory_id, entry_id, time and detail.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"scope":  map[string]any{"type": "string", "enum": []string{"visible", "all"}},
					"domain": map[string]any{"type": "string"},
					"limit":  map[string]any{"type": "integer", "minimum": 1, "maximum": 200},
					"before": map[string]any{"type": "string"},
					"query":  map[string]any{"type": "string"},
				}),
			},
		},
		{
			Name: "memory_health", Permission: "read", Description: "Check service, index and vocabulary health.",
			Schema: map[string]any{"type": "object", "properties": map[string]any{}, "additionalProperties": false},
		},
		{
			Name: "memory_list_vocabulary", Permission: "read", Description: "List vocabulary domains and terms.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"domain": map[string]any{"type": "string"}, "dimension": map[string]any{"type": "string"},
					"category": map[string]any{"type": "string"}, "status": map[string]any{"type": "string"},
				}),
			},
		},
		{
			Name: "memory_get_instruction", Permission: "read", Description: "Read a DB-hosted instruction document.",
			Schema: map[string]any{
				"type":       "object",
				"properties": map[string]any{"doc_key": map[string]any{"type": "string"}},
				"required":   []string{"doc_key"},
			},
		},
		{
			Name: "memory_create_credential", Permission: "manage_secrets",
			Description: "Store a credential in the dedicated encrypted credential table and return redacted metadata only.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"domain": map[string]any{"type": "string"}, "entity": map[string]any{"type": "string"},
					"key": map[string]any{"type": "string"}, "value": map[string]any{"type": "string"},
					"label": map[string]any{"type": "string"},
				}),
				"required": []string{"entity", "key", "value"},
			},
		},
		{
			Name: "memory_list_credentials", Permission: "read_secrets",
			Description: "List redacted credential metadata within the current visible domains.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"domain": map[string]any{"type": "string"}}),
			},
		},
		{
			Name: "memory_get_credential", Permission: "read_secrets",
			Description: "Read redacted metadata for one credential without revealing the secret.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"secret_id": map[string]any{"type": "string"}}),
				"required":   []string{"secret_id"},
			},
		},
		{
			Name: "memory_reveal_credential", Permission: "read_secrets",
			Description: "Explicitly reveal one credential value; audited and requires read_secrets.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"secret_id": map[string]any{"type": "string"}}),
				"required":   []string{"secret_id"},
			},
		},
		{
			Name: "memory_rotate_credential", Permission: "manage_secrets",
			Description: "Replace the stored secret for an existing credential reference.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"secret_id": map[string]any{"type": "string"}, "value": map[string]any{"type": "string"},
				}),
				"required": []string{"secret_id", "value"},
			},
		},
		{
			Name: "memory_forget_credential", Permission: "manage_secrets",
			Description: "Securely forget a credential and scrub plaintext remnants.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"secret_id": map[string]any{"type": "string"}}),
				"required":   []string{"secret_id"},
			},
		},
		{
			Name: "memory_scan_credentials", Permission: "manage_secrets",
			Description: "Dry-run scan for plaintext credential patterns; returns redacted counts and references only.",
			Schema: map[string]any{
				"type":       "object",
				"properties": withWorkspace(map[string]any{"domain": map[string]any{"type": "string"}}),
			},
		},
		{
			Name: "memory_migrate_credentials", Permission: "manage_secrets",
			Description: "Migrate scanned plaintext credentials into encrypted storage; defaults to dry-run.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"domain": map[string]any{"type": "string"}, "dry_run": map[string]any{"type": "boolean"},
					"confirm": map[string]any{"type": "string"},
				}),
			},
		},
		{
			Name: "memory_add_candidate", Permission: "write_candidate",
			Description: "Submit a durable candidate memory or mandatory task closeout log.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"domain": map[string]any{"type": "string"}, "entity": map[string]any{"type": "string"},
					"category": map[string]any{"type": "string"}, "key": map[string]any{"type": "string"},
					"value": map[string]any{"type": "string"}, "type": map[string]any{"type": "string"},
					"detail":     map[string]any{"type": "object"},
					"source_ids": map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"tags":       map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"confidence": map[string]any{"type": "number", "minimum": 0, "maximum": 1},
					"importance": map[string]any{"type": "number", "minimum": 0, "maximum": 1},
					"supersedes": map[string]any{"type": "string"}, "reason": map[string]any{"type": "string"},
					"idempotency_key": map[string]any{"type": "string"},
					"headline":        map[string]any{"type": "string"},
					"summary":         map[string]any{"type": "string"},
				}),
				"required": []string{"entity", "category", "key", "value"},
			},
		},
		{
			Name: "memory_propose_term", Permission: "propose_term",
			Description: "Propose or extend vocabulary terms in the current visible domain.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"domain": map[string]any{"type": "string"}, "domain_name": map[string]any{"type": "string"},
					"domain_description": map[string]any{"type": "string"},
					"dimension":          map[string]any{"type": "string", "enum": []string{"entity", "key", "tag"}},
					"category":           map[string]any{"type": "string"}, "canonical_name": map[string]any{"type": "string"},
					"definition":   map[string]any{"type": "string"},
					"aliases":      map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"value_format": map[string]any{"type": "string"},
					"enum_values":  map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"examples":     map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"reason":       map[string]any{"type": "string"},
				}),
				"required": []string{"dimension", "canonical_name"},
			},
		},
		{
			Name: "memory_update", Permission: "manage_memory",
			Description: "Update value/detail/tags/confidence/importance/status while preserving a version snapshot.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"memory_id": map[string]any{"type": "string"}, "value": map[string]any{"type": "string"},
					"detail": map[string]any{"type": "object"}, "reason": map[string]any{"type": "string"},
					"status": map[string]any{"type": "string"}, "confidence": map[string]any{"type": "number"},
					"importance": map[string]any{"type": "number"},
					"tags":       map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
				}),
				"required": []string{"memory_id", "reason"},
			},
		},
		{
			Name: "memory_reclassify", Permission: "manage_memory",
			Description: "Change entity/category/key/domain/type of an existing memory.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"memory_id": map[string]any{"type": "string"}, "domain": map[string]any{"type": "string"},
					"entity": map[string]any{"type": "string"}, "category": map[string]any{"type": "string"},
					"key": map[string]any{"type": "string"}, "type": map[string]any{"type": "string"},
					"reason": map[string]any{"type": "string"},
				}),
				"required": []string{"memory_id", "reason"},
			},
		},
		{
			Name: "memory_merge", Permission: "manage_memory", Description: "Merge two memories while preserving histories.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"primary_id": map[string]any{"type": "string"}, "duplicate_id": map[string]any{"type": "string"},
					"reason": map[string]any{"type": "string"},
				}),
				"required": []string{"primary_id", "duplicate_id"},
			},
		},
		{
			Name: "memory_maintenance", Permission: "manage_memory",
			Description: "Inspect or run consolidated evolution: status, consolidate, evolve or run.",
			Schema: map[string]any{
				"type": "object",
				"properties": map[string]any{
					"action":  map[string]any{"type": "string", "enum": []string{"status", "consolidate", "evolve", "run"}},
					"dry_run": map[string]any{"type": "boolean"}, "threshold": map[string]any{"type": "number"},
				},
				"required": []string{"action"},
			},
		},
		{
			Name: "memory_archive", Permission: "manage_memory", Description: "Mark a memory archived or expired.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"memory_id": map[string]any{"type": "string"}, "status": map[string]any{"type": "string"},
					"reason": map[string]any{"type": "string"},
				}),
				"required": []string{"memory_id"},
			},
		},
		{
			Name: "memory_restore", Permission: "manage_memory", Description: "Restore a specific historical version of a memory.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"memory_id": map[string]any{"type": "string"}, "version": map[string]any{"type": "integer"},
				}),
				"required": []string{"memory_id", "version"},
			},
		},
		{
			Name: "memory_review_term", Permission: "manage_vocabulary",
			Description: "Review vocabulary terms: approve, reject, update, deprecate or merge.",
			Schema: map[string]any{
				"type": "object",
				"properties": withWorkspace(map[string]any{
					"term_id": map[string]any{"type": "string"},
					"action":  map[string]any{"type": "string", "enum": []string{"approve", "reject", "update", "deprecate", "merge"}},
					"reason":  map[string]any{"type": "string"}, "new_name": map[string]any{"type": "string"},
					"target_term_id": map[string]any{"type": "string"}, "definition": map[string]any{"type": "string"},
					"aliases":  map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"category": map[string]any{"type": "string"}, "value_format": map[string]any{"type": "string"},
					"enum_values": map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
					"examples":    map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
				}),
				"required": []string{"term_id", "action"},
			},
		},
	}
}

func mcpToolDefinitions() []map[string]any {
	specs := mcpToolSpecs()
	definitions := make([]map[string]any, 0, len(specs))
	for _, spec := range specs {
		rest := mcpRESTEndpoints[spec.Name]
		definitions = append(definitions, map[string]any{
			"name": spec.Name, "description": spec.Description,
			"inputSchema": spec.Schema,
			"rest":        rest,
			"annotations": map[string]any{
				"readOnlyHint": spec.Permission == "read", "destructiveHint": false,
				"idempotentHint": spec.Permission == "read", "openWorldHint": false,
				"rest_endpoint":  rest,
			},
		})
	}
	return definitions
}

// mcpRESTEndpoints is the single source of truth for MCP tool <-> REST endpoint
// correspondence, exposed in bootstrap.tools, tools/list and GET /api/mcp-rest-map.
var mcpRESTEndpoints = map[string]string{
	"memory_bootstrap":           "GET /api/bootstrap",
	"memory_register_client":     "POST /api/clients/register",
	"memory_bind_workspace":      "POST /api/workspaces/bind",
	"memory_get_scope":           "GET /api/scope",
	"memory_search":              "GET|POST /api/search",
	"memory_get":                 "GET /api/memories/{memory_id}",
	"memory_get_detail":          "GET /api/memories/{memory_id}/detail",
	"memory_get_source":          "GET /api/sources/{source_id}",
	"memory_get_recent":          "GET /api/memories",
	"memory_history":             "GET /api/memories/{memory_id}/history",
	"memory_closeout_timeline":   "GET /api/closeouts",
	"memory_health":              "GET /api/health",
	"memory_list_vocabulary":     "GET /api/vocabulary",
	"memory_get_instruction":     "GET /api/instructions/{doc_key}",
	"memory_create_credential":   "POST /api/credentials",
	"memory_list_credentials":    "GET /api/credentials",
	"memory_get_credential":      "GET /api/credentials/{secret_id}",
	"memory_reveal_credential":   "POST /api/credentials/{secret_id}/reveal",
	"memory_rotate_credential":   "POST /api/credentials/{secret_id}/rotate",
	"memory_forget_credential":   "DELETE /api/credentials/{secret_id}",
	"memory_scan_credentials":    "POST /api/credentials/scan",
	"memory_migrate_credentials": "POST /api/credentials/migrate",
	"memory_add_candidate":       "POST /api/memories/candidates",
	"memory_propose_term":        "POST /api/vocabulary/proposals",
	"memory_update":              "PUT /api/memories/{memory_id}",
	"memory_reclassify":          "POST /api/memories/{memory_id}/reclassify",
	"memory_merge":               "POST /api/memories/merge",
	"memory_maintenance":         "GET /api/maintenance/status; POST /api/maintenance/{action}",
	"memory_archive":             "POST /api/memories/{memory_id}/archive",
	"memory_restore":             "POST /api/memories/{memory_id}/restore",
	"memory_review_term":         "POST /api/vocabulary/terms/{term_id}/{action}",
}

func mcpReadRules() []string {
	return []string{
		"FIRST CONNECT: call memory_bootstrap once before anything else and read the returned permissions, vocabulary, global instructions and tools.",
		"GLOBAL RULE SELF-UPDATE: follow bootstrap.global_rules_sync and update the client's managed global block idempotently.",
		"Submit durable memory and mandatory task closeout logs with memory_add_candidate using ACTIVE vocabulary terms.",
		"CLOSEOUT LOG (MANDATORY SYSTEM NORM): before the final reply after task completion, deployment, a milestone, a blocker or a context switch, call memory_add_candidate with entity=task, category=EVENTS, key=task_closeout_log, type=INFERENCE and tag=日志.",
		"Closeout detail contains date, status, summary, changes, verification, commits, deployment, pending and next_steps. Do not create local task, deployment or progress log files.",
		"Never store or output API keys, passwords, tokens or other secrets.",
		"Respect domain scope and never write outside the visible business domain or general.",
		"Use memory_get_scope or GET /api/scope when the target domain is uncertain; bind an unbound workspace with memory_bind_workspace.",
	}
}

func mcpToolSpecByName(name string) (mcpToolSpec, bool) {
	for _, spec := range mcpToolSpecs() {
		if spec.Name == name {
			return spec, true
		}
	}
	return mcpToolSpec{}, false
}

func (handler *Handler) handleMCP(writer http.ResponseWriter, request *http.Request) bool {
	if handler.store == nil || (request.URL.Path != "/mcp" && request.URL.Path != "/mcp/messages") {
		return false
	}
	if request.Method == http.MethodGet && request.URL.Path == "/mcp" {
		writeJSON(writer, http.StatusOK, map[string]any{
			"name": mcpServerName, "version": mcpServiceVersion, "protocol_version": "1.5",
			"mcp_protocol_version": mcpProtocolVersion,
			"transports":           []string{"streamable-http"},
			"endpoints":            []string{"/mcp", "/mcp/messages"},
			"native":               true,
		})
		return true
	}
	if request.Method != http.MethodPost {
		return false
	}
	raw, err := io.ReadAll(request.Body)
	if err != nil {
		writeJSON(writer, http.StatusBadRequest, jsonRPCError(nil, -32700, "Parse error"))
		return true
	}
	var message map[string]any
	if err := json.Unmarshal(raw, &message); err != nil {
		writeJSON(writer, http.StatusBadRequest, jsonRPCError(nil, -32700, "Parse error"))
		return true
	}
	response, status := handler.mcpMessage(request, message)
	if response == nil {
		writeJSON(writer, status, map[string]any{})
		return true
	}
	writeJSON(writer, status, response)
	return true
}

func (handler *Handler) mcpMessage(request *http.Request, message map[string]any) (map[string]any, int) {
	requestID, hasID := message["id"]
	method, _ := message["method"].(string)
	if method == mcpNotificationAccepted {
		return nil, http.StatusAccepted
	}
	switch method {
	case "initialize":
		params := mapValue(message["params"])
		requested := stringValue(params["protocolVersion"])
		selected := mcpProtocolVersion
		if _, ok := mcpSupportedProtocols[requested]; ok {
			selected = requested
		}
		instructions := ""
		if doc, err := handler.store.GetInstruction(request.Context(), "global-memory"); err == nil {
			hydrated := hydrateInstructionDoc(doc, request.Header.Get("X-Client-Id"))
			instructions = stringValue(hydrated["text"])
		}
		return jsonRPCResult(requestID, map[string]any{
			"protocolVersion": selected,
			"capabilities":    map[string]any{"tools": map[string]any{"listChanged": false}},
			"serverInfo":      map[string]any{"name": mcpServerName, "version": mcpServiceVersion, "title": "P-Memory"},
			"instructions":    instructions,
		}), http.StatusOK
	case "ping":
		if !hasID || requestID == nil {
			return nil, http.StatusAccepted
		}
		return jsonRPCResult(requestID, map[string]any{}), http.StatusOK
	case "tools/list":
		return jsonRPCResult(requestID, map[string]any{"tools": mcpToolDefinitions()}), http.StatusOK
	case "tools/call":
		params := mapValue(message["params"])
		name := stringValue(params["name"])
		spec, ok := mcpToolSpecByName(name)
		if !ok {
			return jsonRPCToolError(requestID, "UNKNOWN_TOOL", "Unknown tool: "+name, nil), http.StatusOK
		}
		principal, authCode := handler.mcpPrincipal(request, spec.Permission)
		if authCode != "" {
			return jsonRPCToolError(requestID, authCode, "A valid API key with the required scope is required.", nil), http.StatusOK
		}
		result, err := handler.callMCPTool(request, principal, name, mapValue(params["arguments"]))
		if err != nil {
			shape := asStoreError(err)
			return jsonRPCToolError(requestID, shape.Code, shape.Message, shape.Details), http.StatusOK
		}
		return jsonRPCToolResult(requestID, result), http.StatusOK
	default:
		if !hasID || requestID == nil {
			return nil, http.StatusAccepted
		}
		return jsonRPCError(requestID, mcpJSONRPCMethodNotFound, "Method not found"), http.StatusOK
	}
}

func (handler *Handler) mcpPrincipal(request *http.Request, scope string) (Principal, string) {
	key := apiKey(request)
	if key == "" {
		return Principal{}, "UNAUTHORIZED"
	}
	principal, allowed, err := handler.authorize(key, scope)
	if err != nil || principal.KeyID == "" {
		return Principal{}, "UNAUTHORIZED"
	}
	if !allowed {
		return Principal{}, "FORBIDDEN"
	}
	return principal, ""
}

func (handler *Handler) callMCPTool(request *http.Request, principal Principal, name string, arguments map[string]any) (any, error) {
	arguments = cloneMap(arguments)
	arguments["actor_id"] = principal.KeyID
	arguments["client_id"] = firstNonEmpty(stringValue(request.Header.Get("X-Client-Id")), principal.ClientID)
	if principalHasScope(principal, "manage_vocabulary") {
		arguments["auto_register_terms"] = true
		arguments["auto_approve"] = true
	}
	ctx := request.Context()
	scope, scopeErr := handler.resolveScope(request, principal, stringValue(arguments["workspace"]))
	if scopeErr != nil {
		return nil, scopeErr
	}
	switch name {
	case "memory_bootstrap":
		arguments["client_id"] = firstNonEmpty(stringValue(arguments["client_id"]), stringValue(request.Header.Get("X-Client-Id")), principal.ClientID)
		arguments["service_url"] = requestBaseURL(request)
		arguments["domains"] = scope.VisibleDomains
		arguments["client_keys_file"] = defaultClientKeysFile(handler.settings.IssuedKeysFile)
		lite := strings.EqualFold(stringValue(arguments["profile"]), "lite") || boolValue(arguments["lite"])
		if lite {
			arguments["compact_limit"] = 5
			arguments["compact_max_bytes"] = 2000
			arguments["vocab_max_bytes"] = 1
		}
		result, err := handler.store.Bootstrap(ctx, arguments)
		if err != nil {
			return nil, err
		}
		result["permissions"] = mcpPermissions(principal)
		result["client_id"] = arguments["client_id"]
		result["domain_scope"] = scope.snapshot()
		if lite {
			applyBootstrapLite(result)
		}
		if permissions, ok := result["permissions"].(map[string]any); ok {
			permissions["client_id"] = arguments["client_id"]
		}
		return result, nil
	case "memory_get_scope":
		return scope.snapshot(), nil
	case "memory_bind_workspace":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "workspace bindings require the native store"}
		}
		if scope.WorkspacePath == "" {
			return nil, &storeErrorShape{
				Code: "WORKSPACE_REQUIRED", Status: http.StatusConflict,
				Message: "memory_bind_workspace requires the current absolute workspace path.",
				Details: map[string]any{"workspace": "Pass workspace=<absolute cwd> or use the MCP bridge/workspace header."},
			}
		}
		requestedDomain := stringValue(arguments["domain"])
		if requestedDomain == "" {
			return nil, &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: "domain is required"}
		}
		normalizedDomain, err := memstore.NormalizeDomain(requestedDomain)
		if err != nil {
			return nil, &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: err.Error()}
		}
		if scope.ExplicitDomain != "" && scope.ExplicitDomain != normalizedDomain {
			return nil, &storeErrorShape{
				Code: "WORKSPACE_DOMAIN_MISMATCH", Status: http.StatusConflict,
				Message: "Explicit domain '" + scope.ExplicitDomain + "' conflicts with requested binding '" + normalizedDomain + "'.",
			}
		}
		result, err := native.BindWorkspace(memstore.WorkspaceBindRequest{
			WorkspacePath: scope.WorkspacePath, Domain: normalizedDomain,
			DomainName: stringValue(arguments["domain_name"]), DomainDescription: stringValue(arguments["domain_description"]),
			Force: boolValue(arguments["force"]), Reason: stringWithDefault(arguments["reason"], "Bound through MCP"),
			Identity: memstore.WriteIdentity{ActorID: principal.KeyID, ClientID: stringValue(arguments["client_id"])},
		})
		return result, err
	case "memory_register_client":
		clientID := firstNonEmpty(stringValue(arguments["client_id"]), stringValue(request.Header.Get("X-Client-Id")), principal.ClientID)
		return handler.store.RegisterClient(ctx, clientID, stringValue(arguments["client_version"]), stringSlice(arguments["capabilities"]))
	case "memory_search":
		domain, domains, err := scope.readFilter(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		limit := intValue(arguments["limit"])
		if limit <= 0 {
			limit = 20
		}
		if limit > 100 {
			limit = 100
		}
		return handler.store.Search(ctx, StoreQuery{
			Query: stringValue(arguments["query"]), Domain: domain, Domains: domains,
			Category: stringValue(arguments["category"]), Type: stringValue(arguments["type"]),
			Status: stringWithDefault(arguments["status"], "ACTIVE"), Entity: stringValue(arguments["entity"]),
			Tag:       stringValue(arguments["tag"]),
			ValidFrom: stringValue(arguments["valid_from"]), ValidUntil: stringValue(arguments["valid_until"]),
			AsOf: stringValue(arguments["as_of"]), IncludeExpired: boolValue(arguments["include_expired"]),
			IncludeCloseouts: boolValue(arguments["include_closeouts"]), Cursor: stringValue(arguments["cursor"]),
			Limit: limit, Detail: boolValue(arguments["detail"]),
		})
	case "memory_get":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		return handler.store.GetMemory(ctx, stringValue(arguments["memory_id"]), false)
	case "memory_get_detail":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		return handler.store.GetMemory(ctx, stringValue(arguments["memory_id"]), true)
	case "memory_get_source":
		if err := handler.sourceVisible(ctx, scope, stringValue(arguments["source_id"])); err != nil {
			return nil, err
		}
		return handler.store.GetSource(ctx, stringValue(arguments["source_id"]))
	case "memory_create_credential":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		domain, err := scope.writeDomain(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		return native.CreateCredential(memstore.CredentialCreateRequest{
			Domain: domain, Entity: stringValue(arguments["entity"]), Key: stringValue(arguments["key"]),
			Value: rawString(arguments["value"]), Label: stringValue(arguments["label"]),
			Identity: memstore.WriteIdentity{ActorID: principal.KeyID, ClientID: stringValue(arguments["client_id"])},
		})
	case "memory_list_credentials":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		domain, domains, err := scope.readFilter(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		return native.ListCredentials(domain, domains, false)
	case "memory_get_credential":
		return handler.credentialVisible(scope, stringValue(arguments["secret_id"]))
	case "memory_reveal_credential":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		if _, err := handler.credentialVisible(scope, stringValue(arguments["secret_id"])); err != nil {
			return nil, err
		}
		return native.RevealCredential(stringValue(arguments["secret_id"]), memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: stringValue(arguments["client_id"]),
		})
	case "memory_rotate_credential":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		if _, err := handler.credentialVisible(scope, stringValue(arguments["secret_id"])); err != nil {
			return nil, err
		}
		return native.RotateCredential(stringValue(arguments["secret_id"]), rawString(arguments["value"]), memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: stringValue(arguments["client_id"]),
		})
	case "memory_forget_credential":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		if _, err := handler.credentialVisible(scope, stringValue(arguments["secret_id"])); err != nil {
			return nil, err
		}
		return native.ForgetCredential(stringValue(arguments["secret_id"]), memstore.WriteIdentity{
			ActorID: principal.KeyID, ClientID: stringValue(arguments["client_id"]),
		})
	case "memory_scan_credentials":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		domain, domains, err := scope.readFilter(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		return native.ScanCredentials(domain, domains)
	case "memory_migrate_credentials":
		native := handler.nativeStore()
		if native == nil {
			return nil, &storeErrorShape{Code: "NOT_IMPLEMENTED", Status: http.StatusNotImplemented, Message: "credentials require the native store"}
		}
		domain, domains, err := scope.readFilter(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		dryRun := true
		if value, exists := arguments["dry_run"]; exists {
			dryRun = boolValue(value)
		}
		return native.MigrateCredentials(memstore.CredentialMigrationRequest{
			Domain: domain, Domains: domains, DryRun: dryRun, Confirm: stringValue(arguments["confirm"]),
			Identity: memstore.WriteIdentity{ActorID: principal.KeyID, ClientID: stringValue(arguments["client_id"])},
		})
	case "memory_get_recent":
		domain, domains, err := scope.readFilter(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		limit := intValue(arguments["limit"])
		if limit <= 0 {
			limit = 100
		}
		if limit > 200 {
			limit = 200
		}
		return handler.store.ListMemories(ctx, StoreQuery{
			Status: "ACTIVE", Domain: domain, Domains: domains,
			Category: stringValue(arguments["category"]), Tag: stringValue(arguments["tag"]), Limit: limit,
		})
	case "memory_history":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		return handler.store.History(ctx, stringValue(arguments["memory_id"]))
	case "memory_closeout_timeline":
		mode := stringWithDefault(arguments["scope"], "visible")
		if mode == "all" && !principalHasScope(principal, "admin") {
			return nil, &storeErrorShape{Code: "FORBIDDEN", Status: http.StatusForbidden, Message: "Cross-domain closeout timeline requires admin scope."}
		}
		if mode != "visible" && mode != "all" {
			return nil, &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: "scope must be visible or all."}
		}
		var domain string
		var domains []string
		if mode == "all" {
			domain = stringValue(arguments["domain"])
		} else {
			var err error
			domain, domains, err = scope.readFilter(stringValue(arguments["domain"]))
			if err != nil {
				return nil, err
			}
		}
		limit := intValue(arguments["limit"])
		if limit <= 0 {
			limit = 20
		}
		if limit > 200 {
			limit = 200
		}
		result, err := handler.store.ListCloseouts(ctx, CloseoutQuery{
			Domain: domain, Domains: domains, Limit: limit,
			Before: stringValue(arguments["before"]), Query: stringValue(arguments["query"]),
		})
		if result != nil {
			result["scope_mode"] = mode
			result["read_only"] = true
			result["workspace_scope"] = scope.snapshot()
		}
		return result, err
	case "memory_health":
		return handler.store.Health(ctx)
	case "memory_list_vocabulary":
		domain, domains, err := scope.readFilter(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		return handler.store.ListVocabulary(ctx, VocabularyQuery{
			Domain: domain, Domains: domains, Dimension: stringValue(arguments["dimension"]),
			Category: stringValue(arguments["category"]), Status: stringWithDefault(arguments["status"], "ACTIVE"),
		})
	case "memory_get_instruction":
		doc, err := handler.store.GetInstruction(ctx, stringWithDefault(arguments["doc_key"], "global-memory"))
		if err != nil {
			return nil, err
		}
		return hydrateInstructionDoc(doc, firstNonEmpty(stringValue(request.Header.Get("X-Client-Id")), principal.ClientID)), nil
	case "memory_add_candidate":
		for _, sourceID := range stringSlice(arguments["source_ids"]) {
			if err := handler.sourceVisible(ctx, scope, sourceID); err != nil {
				return nil, err
			}
		}
		if supersedes := stringValue(arguments["supersedes"]); supersedes != "" {
			if _, err := handler.memoryVisible(ctx, scope, supersedes); err != nil {
				return nil, err
			}
		}
		domain, err := scope.writeDomain(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		arguments["domain"] = domain
		if scope.WorkspacePath != "" {
			arguments["workspace"] = scope.WorkspacePath
			arguments["workspace_key"] = scope.WorkspaceKey
		}
		result, err := handler.store.AddCandidate(ctx, decodeCandidate(arguments))
		if err != nil {
			return nil, err
		}
		result["scope"] = scope.snapshot()
		return result, nil
	case "memory_propose_term":
		domain, err := scope.proposeDomain(stringValue(arguments["domain"]))
		if err != nil {
			return nil, err
		}
		arguments["domain"] = domain
		return handler.store.ProposeTerm(ctx, decodeTerm(arguments))
	case "memory_update":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		arguments["id"] = stringValue(arguments["memory_id"])
		if stringValue(arguments["reason"]) == "" {
			arguments["reason"] = "MCP update"
		}
		return handler.store.UpdateMemory(ctx, stringValue(arguments["memory_id"]), decodeMemoryUpdate(arguments))
	case "memory_reclassify":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		if stringValue(arguments["domain"]) != "" {
			domain, err := scope.writeDomain(stringValue(arguments["domain"]))
			if err != nil {
				return nil, err
			}
			arguments["domain"] = domain
		}
		return handler.store.ReclassifyMemory(ctx, stringValue(arguments["memory_id"]),
			stringValue(arguments["entity"]), stringValue(arguments["category"]), stringValue(arguments["key"]),
			stringValue(arguments["domain"]), stringValue(arguments["type"]),
			stringWithDefault(arguments["reason"], "MCP reclassify"), boolValue(arguments["auto_register_terms"]),
			decodeIdentity(arguments))
	case "memory_merge":
		for _, field := range []string{"primary_id", "duplicate_id"} {
			if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments[field])); err != nil {
				return nil, err
			}
		}
		return handler.store.MergeMemories(ctx, arguments)
	case "memory_maintenance":
		arguments["domains"] = scope.VisibleDomains
		action := stringWithDefault(arguments["action"], "status")
		switch action {
		case "status":
			return handler.store.MaintenanceStatus(ctx, arguments)
		case "consolidate":
			if _, ok := arguments["dry_run"]; !ok {
				arguments["dry_run"] = true
			}
			return handler.store.Consolidate(ctx, arguments)
		case "evolve":
			if _, ok := arguments["dry_run"]; !ok {
				arguments["dry_run"] = true
			}
			return handler.store.Evolve(ctx, arguments)
		case "run":
			if _, ok := arguments["dry_run"]; !ok {
				arguments["dry_run"] = true
			}
			return handler.store.RunMaintenance(ctx, arguments)
		default:
			return nil, &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: "action must be status, consolidate, evolve or run."}
		}
	case "memory_archive":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		return handler.store.ArchiveMemory(ctx, stringValue(arguments["memory_id"]),
			stringWithDefault(arguments["status"], "ARCHIVED"),
			stringWithDefault(arguments["reason"], "MCP archive"), decodeIdentity(arguments))
	case "memory_restore":
		if _, err := handler.memoryVisible(ctx, scope, stringValue(arguments["memory_id"])); err != nil {
			return nil, err
		}
		return handler.store.RestoreVersion(ctx, stringValue(arguments["memory_id"]), intValue(arguments["version"]), decodeIdentity(arguments))
	case "memory_review_term":
		termID := stringValue(arguments["term_id"])
		if err := handler.termVisible(scope, termID); err != nil {
			return nil, err
		}
		action := stringWithDefault(arguments["action"], "")
		reason := stringValue(arguments["reason"])
		switch action {
		case "approve", "reject", "deprecate":
			return handler.store.ReviewTerm(ctx, termID, action, reason, decodeIdentity(arguments))
		case "update":
			return handler.store.UpdateTerm(ctx, termID, decodeTermChanges(arguments), reason, decodeIdentity(arguments))
		case "merge":
			if err := handler.termVisible(scope, stringValue(arguments["target_term_id"])); err != nil {
				return nil, err
			}
			return handler.store.MergeTerm(ctx, termID, stringValue(arguments["target_term_id"]), reason, decodeIdentity(arguments))
		default:
			return nil, &storeErrorShape{Code: "VALIDATION_ERROR", Status: http.StatusUnprocessableEntity, Message: "action must be approve, reject, update, deprecate or merge."}
		}
	default:
		return nil, &storeErrorShape{Code: "UNKNOWN_TOOL", Status: http.StatusNotFound, Message: "Unknown tool: " + name}
	}
}

func mcpPermissions(principal Principal) map[string]any {
	can := map[string]bool{
		"read": false, "write_candidate": false, "propose_term": false,
		"manage_memory": false, "manage_vocabulary": false,
		"read_secrets": false, "manage_secrets": false, "admin": false,
	}
	for _, scope := range principal.Scopes {
		if _, ok := can[scope]; ok {
			can[scope] = true
		}
	}
	return map[string]any{
		"client_id": firstNonEmpty(principal.ClientID, "go-client"), "key_id": principal.KeyID,
		"label":  principal.Label,
		"scopes": principal.Scopes, "effective_scopes": principal.Scopes, "can": can,
	}
}

func jsonRPCResult(requestID any, result any) map[string]any {
	return map[string]any{"jsonrpc": "2.0", "id": requestID, "result": result}
}

func jsonRPCError(requestID any, code int, message string) map[string]any {
	return map[string]any{"jsonrpc": "2.0", "id": requestID, "error": map[string]any{"code": code, "message": message}}
}

func jsonRPCToolResult(requestID any, payload any) map[string]any {
	raw, _ := json.MarshalIndent(payload, "", "  ")
	return jsonRPCResult(requestID, map[string]any{
		"content": []map[string]any{{"type": "text", "text": string(raw)}},
		"isError": false,
	})
}

func jsonRPCToolError(requestID any, code, message string, details any) map[string]any {
	errorPayload := map[string]any{"code": code, "message": message}
	if details != nil {
		errorPayload["details"] = details
	}
	raw, _ := json.MarshalIndent(map[string]any{"error": errorPayload}, "", "  ")
	return jsonRPCResult(requestID, map[string]any{
		"content": []map[string]any{{"type": "text", "text": string(raw)}},
		"isError": true,
	})
}

func cloneMap(input map[string]any) map[string]any {
	output := make(map[string]any, len(input))
	for key, value := range input {
		output[key] = value
	}
	return output
}

func firstNonEmpty(values ...string) string {
	for _, value := range values {
		if strings.TrimSpace(value) != "" {
			return strings.TrimSpace(value)
		}
	}
	return ""
}
