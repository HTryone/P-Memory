package store

import (
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

var instructionDocKeyRE = regexp.MustCompile(`^[a-z][a-z0-9_-]{1,63}$`)

func validationError(message string) error {
	return &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: message}
}

func normalizeTimeValue(value, fieldName string) (string, error) {
	raw := strings.TrimSpace(value)
	if raw == "" {
		return "", validationError(fieldName + " must be a timezone-aware ISO-8601 string.")
	}
	parsed, err := time.Parse(time.RFC3339Nano, raw)
	if err != nil {
		return "", validationError(fieldName + " must be a timezone-aware ISO-8601 string.")
	}
	return parsed.UTC().Format("2006-01-02T15:04:05.000Z"), nil
}

func toFloat(value any) float64 {
	switch typed := value.(type) {
	case float64:
		return typed
	case float32:
		return float64(typed)
	case int:
		return float64(typed)
	case int64:
		return float64(typed)
	default:
		return 0
	}
}

func tagMatches(value any, normalizedQuery string) bool {
	switch typed := value.(type) {
	case []any:
		for _, item := range typed {
			if textindex.NormalizeValue(fmt.Sprint(item)) == normalizedQuery {
				return true
			}
		}
	case []string:
		for _, item := range typed {
			if textindex.NormalizeValue(item) == normalizedQuery {
				return true
			}
		}
	}
	return false
}

func nonEmptyOr(value sql.NullString, fallback string) string {
	if value.Valid && strings.TrimSpace(value.String) != "" {
		return value.String
	}
	return fallback
}

func searchFieldsFromRow(payload map[string]any, searchKey, searchEntity, searchTags,
	searchValueHeadline, searchValue, searchDetail sql.NullString) map[string]string {
	fallback := textindex.BuildSearchFields(
		fmt.Sprint(payload["key"]), fmt.Sprint(payload["entity"]), fmt.Sprint(payload["value"]),
		fmt.Sprint(payload["headline"]), nil, nil,
	)
	return map[string]string{
		"key":            nonEmptyOr(searchKey, fallback["key"]),
		"entity":         nonEmptyOr(searchEntity, fallback["entity"]),
		"tags":           nonEmptyOr(searchTags, fallback["tags"]),
		"value_headline": nonEmptyOr(searchValueHeadline, fallback["value_headline"]),
		"value":          nonEmptyOr(searchValue, fallback["value"]),
		"detail":         nonEmptyOr(searchDetail, fallback["detail"]),
	}
}

func encodeSearchCursor(score, coverage, importance float64, memoryID string) string {
	payload := map[string]any{
		"v": 3, "score": round6(score), "coverage": round6(coverage),
		"importance": round6(importance), "memory_id": memoryID,
	}
	raw, _ := json.Marshal(payload)
	return base64.URLEncoding.EncodeToString(raw)
}

func decodeSearchCursor(cursor string) (float64, float64, float64, string, error) {
	clean := strings.TrimSpace(cursor)
	invalid := validationError("Invalid search cursor.")
	decoded, err := base64.URLEncoding.DecodeString(clean)
	if err != nil {
		if raw, rawErr := base64.RawURLEncoding.DecodeString(clean); rawErr == nil {
			decoded = raw
		} else if std, stdErr := base64.StdEncoding.DecodeString(clean); stdErr == nil {
			decoded = std
		} else {
			return 0, 0, 0, "", invalid
		}
	}
	text := strings.TrimSpace(string(decoded))
	if strings.HasPrefix(text, "{") {
		var payload map[string]any
		if err := json.Unmarshal([]byte(text), &payload); err != nil {
			return 0, 0, 0, "", invalid
		}
		memoryID := fmt.Sprint(payload["memory_id"])
		if memoryID == "" || memoryID == "<nil>" {
			return 0, 0, 0, "", invalid
		}
		return toFloat(payload["score"]), toFloat(payload["coverage"]), toFloat(payload["importance"]), memoryID, nil
	}
	parts := strings.SplitN(text, "|", 2)
	if len(parts) != 2 || parts[1] == "" {
		return 0, 0, 0, "", invalid
	}
	var score float64
	if _, err := fmt.Sscan(parts[0], &score); err != nil {
		return 0, 0, 0, "", invalid
	}
	return score, 0, 0, parts[1], nil
}

func (s *Store) queryExpansionDetails(query, domain string, domains []string) ([]map[string]any, error) {
	normalized := textindex.NormalizeValue(query)
	if normalized == "" {
		return []map[string]any{}, nil
	}
	normalizedDomains, err := normalizeDomains(domains)
	if err != nil {
		return nil, err
	}
	clauses := []string{"status = 'ACTIVE'"}
	params := make([]any, 0)
	if len(normalizedDomains) > 0 {
		clauses = append(clauses, "domain_id IN ("+placeholders(len(normalizedDomains))+")")
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
	} else if strings.TrimSpace(domain) != "" {
		normalizedDomain, domainErr := normalizeDomain(domain)
		if domainErr != nil {
			return nil, domainErr
		}
		clauses = append(clauses, "domain_id = ?")
		params = append(params, normalizedDomain)
	}
	rows, err := s.db.Query(`SELECT term_id, domain_id, dimension, canonical_name, aliases
		FROM vocab_terms WHERE `+strings.Join(clauses, " AND ")+`
		ORDER BY domain_id ASC, dimension ASC, canonical_name ASC`, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	details := make([]map[string]any, 0)
	seen := map[string]struct{}{}
	for rows.Next() {
		var termID, domainID, dimension, canonicalName, aliasesJSON string
		if err := rows.Scan(&termID, &domainID, &dimension, &canonicalName, &aliasesJSON); err != nil {
			return nil, err
		}
		if strings.Contains(normalized, textindex.NormalizeValue(canonicalName)) {
			continue
		}
		var aliases []any
		if raw := strings.TrimSpace(aliasesJSON); raw != "" {
			_ = json.Unmarshal([]byte(raw), &aliases)
		}
		for _, aliasItem := range aliases {
			aliasText := strings.TrimSpace(fmt.Sprint(aliasItem))
			if aliasText == "" {
				continue
			}
			if !strings.Contains(normalized, textindex.NormalizeValue(aliasText)) {
				continue
			}
			key := termID + "\x00" + aliasText
			if _, ok := seen[key]; ok {
				continue
			}
			seen[key] = struct{}{}
			details = append(details, map[string]any{
				"alias": aliasText, "canonical": canonicalName, "domain": domainID,
				"dimension": dimension, "term_id": termID,
			})
			if len(details) >= 16 {
				return details, nil
			}
		}
	}
	return details, rows.Err()
}

func (s *Store) ListSources(limit int, domains []string) ([]map[string]any, error) {
	if limit <= 0 {
		limit = 100
	}
	if limit > 500 {
		limit = 500
	}
	normalizedDomains, err := normalizeDomains(domains)
	if err != nil {
		return nil, err
	}
	results := make([]map[string]any, 0)
	if len(normalizedDomains) > 0 {
		placeholdersSQL := placeholders(len(normalizedDomains))
		params := make([]any, 0, len(normalizedDomains)*2+1)
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
		params = append(params, limit)
		rows, err := s.db.Query(`SELECT s.source_id, s.domain, s.kind, s.title, s.client_id, s.captured_at,
				s.content_sha256, s.redacted
			FROM sources s
			WHERE s.domain IN (`+placeholdersSQL+`)
			   OR (
				   s.domain IS NULL AND EXISTS (
					   SELECT 1 FROM memories m
					   WHERE m.domain IN (`+placeholdersSQL+`)
						 AND EXISTS (
							 SELECT 1 FROM json_each(m.source_ids) j
							 WHERE j.value = s.source_id
						 )
				   )
			   )
			ORDER BY s.captured_at DESC LIMIT ?`, params...)
		if err != nil {
			return nil, err
		}
		defer rows.Close()
		for rows.Next() {
			var sourceID, kind, title, clientID, capturedAt, contentSHA string
			var domain sql.NullString
			var redacted int
			if err := rows.Scan(&sourceID, &domain, &kind, &title, &clientID, &capturedAt, &contentSHA, &redacted); err != nil {
				return nil, err
			}
			results = append(results, map[string]any{
				"source_id": sourceID, "domain": nullableString(domain), "kind": kind,
				"title": title, "client_id": clientID, "captured_at": capturedAt,
				"content_sha256": contentSHA, "redacted": redacted == 1,
			})
		}
		return results, rows.Err()
	}
	rows, err := s.db.Query(`SELECT source_id, domain, kind, title, client_id, captured_at,
			content_sha256, redacted
		FROM sources ORDER BY captured_at DESC LIMIT ?`, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	for rows.Next() {
		var sourceID, kind, title, clientID, capturedAt, contentSHA string
		var domain sql.NullString
		var redacted int
		if err := rows.Scan(&sourceID, &domain, &kind, &title, &clientID, &capturedAt, &contentSHA, &redacted); err != nil {
			return nil, err
		}
		results = append(results, map[string]any{
			"source_id": sourceID, "domain": nullableString(domain), "kind": kind,
			"title": title, "client_id": clientID, "captured_at": capturedAt,
			"content_sha256": contentSHA, "redacted": redacted == 1,
		})
	}
	return results, rows.Err()
}

func (s *Store) ListConflicts(status string, limit int, domains []string) ([]map[string]any, error) {
	if limit <= 0 {
		limit = 100
	}
	normalizedDomains, err := normalizeDomains(domains)
	if err != nil {
		return nil, err
	}
	var rows *sql.Rows
	if len(normalizedDomains) > 0 {
		params := make([]any, 0, len(normalizedDomains)+2)
		params = append(params, status)
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
		params = append(params, limit)
		rows, err = s.db.Query(`SELECT c.conflict_id
			FROM conflicts c JOIN memories m ON m.memory_id = c.memory_id
			WHERE c.status = ? AND m.domain IN (`+placeholders(len(normalizedDomains))+`)
			ORDER BY c.created_at DESC LIMIT ?`, params...)
	} else {
		rows, err = s.db.Query(`SELECT conflict_id FROM conflicts WHERE status = ?
			ORDER BY created_at DESC LIMIT ?`, status, limit)
	}
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0)
	for rows.Next() {
		var conflictID string
		if err := rows.Scan(&conflictID); err != nil {
			rows.Close()
			return nil, err
		}
		ids = append(ids, conflictID)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
	}
	rows.Close()
	result := make([]map[string]any, 0, len(ids))
	for _, conflictID := range ids {
		item, err := s.GetConflict(conflictID)
		if err != nil {
			return nil, err
		}
		result = append(result, item)
	}
	return result, nil
}

func (s *Store) ListClients() ([]map[string]any, error) {
	rows, err := s.db.Query(`SELECT client_id FROM clients ORDER BY last_seen_at DESC`)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0)
	for rows.Next() {
		var clientID string
		if err := rows.Scan(&clientID); err != nil {
			rows.Close()
			return nil, err
		}
		ids = append(ids, clientID)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, err
	}
	rows.Close()
	result := make([]map[string]any, 0, len(ids))
	for _, clientID := range ids {
		item, err := s.GetClient(clientID)
		if err != nil {
			return nil, err
		}
		result = append(result, item)
	}
	return result, nil
}

func (s *Store) ListAudit(limit int) ([]map[string]any, error) {
	if limit <= 0 {
		limit = 200
	}
	if limit > 1000 {
		limit = 1000
	}
	rows, err := s.db.Query(`SELECT created_at, actor_id, client_id, action, resource_type,
			resource_id, result, status_code, detail
		FROM audit_log ORDER BY audit_id DESC LIMIT ?`, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		var createdAt, actorID, clientID, action, resourceType, resourceID, auditResult, detailJSON string
		var statusCode int
		if err := rows.Scan(&createdAt, &actorID, &clientID, &action, &resourceType,
			&resourceID, &auditResult, &statusCode, &detailJSON); err != nil {
			return nil, err
		}
		result = append(result, map[string]any{
			"created_at": createdAt, "actor_id": actorID, "client_id": clientID,
			"action": action, "resource_type": resourceType, "resource_id": resourceID,
			"result": auditResult, "status_code": statusCode,
			"detail": loadJSON(sql.NullString{String: detailJSON, Valid: true}, map[string]any{}),
		})
	}
	return result, rows.Err()
}

func instructionDocPayload(row scanner, includeContent bool) (map[string]any, error) {
	var docKey, title, format, content, checksum, createdAt, updatedAt, updatedBy, updatedClient string
	var version int
	if err := row.Scan(&docKey, &title, &format, &content, &version, &checksum,
		&createdAt, &updatedAt, &updatedBy, &updatedClient); err != nil {
		return nil, err
	}
	payload := map[string]any{
		"doc_key": docKey, "title": title, "format": format, "version": version,
		"checksum": checksum, "created_at": createdAt, "updated_at": updatedAt,
		"updated_by": updatedBy, "updated_client": updatedClient,
	}
	if includeContent {
		payload["content"] = content
	}
	return payload, nil
}

func (s *Store) ListInstructionDocs(includeContent bool) ([]map[string]any, error) {
	rows, err := s.db.Query(`SELECT doc_key, title, format, content, version, checksum,
			created_at, updated_at, updated_by, updated_client
		FROM instruction_docs ORDER BY doc_key`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		item, err := instructionDocPayload(rows, includeContent)
		if err != nil {
			return nil, err
		}
		result = append(result, item)
	}
	return result, rows.Err()
}

func instructionNotFound(docKey string) error {
	return &StoreError{Code: "NOT_FOUND", Status: 404,
		Message: "Instruction document not found: " + docKey}
}

func (s *Store) UpdateInstruction(docKey string, payload map[string]any, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	key := strings.TrimSpace(docKey)
	if !instructionDocKeyRE.MatchString(key) {
		return nil, validationError("doc_key must be 2-64 characters: lowercase letters, digits, '_' or '-', starting with a letter.")
	}
	cleanContent := ""
	hasContent := false
	if raw, ok := payload["content"]; ok && raw != nil {
		hasContent = true
		cleanContent = fmt.Sprint(raw)
		if strings.TrimSpace(cleanContent) == "" {
			return nil, validationError("Instruction content must not be empty.")
		}
		if len([]rune(cleanContent)) > 200000 {
			return nil, validationError("Instruction content is too large (max 200000 characters).")
		}
	}
	cleanFormat := ""
	hasFormat := false
	if raw, ok := payload["format"]; ok && raw != nil {
		hasFormat = true
		cleanFormat = strings.ToLower(strings.TrimSpace(fmt.Sprint(raw)))
		if cleanFormat != "markdown" && cleanFormat != "text" {
			return nil, validationError("format must be one of: markdown, text")
		}
	}
	titleValue := ""
	hasTitle := false
	if raw, ok := payload["title"]; ok && raw != nil {
		hasTitle = true
		titleValue = strings.TrimSpace(fmt.Sprint(raw))
	}
	reason := ""
	if raw, ok := payload["reason"]; ok && raw != nil {
		reason = fmt.Sprint(raw)
	}
	tx, err := s.db.Begin()
	if err != nil {
		return nil, err
	}
	defer func() { _ = tx.Rollback() }()
	var existingTitle, existingFormat, existingContent, existingChecksum string
	var existingVersion int
	var existingCreatedAt, existingUpdatedAt, existingUpdatedBy, existingUpdatedClient string
	row := tx.QueryRow(`SELECT doc_key, title, format, content, version, checksum,
			created_at, updated_at, updated_by, updated_client
		FROM instruction_docs WHERE doc_key = ?`, key)
	var existingKey string
	scanErr := row.Scan(&existingKey, &existingTitle, &existingFormat, &existingContent, &existingVersion,
		&existingChecksum, &existingCreatedAt, &existingUpdatedAt, &existingUpdatedBy, &existingUpdatedClient)
	timestamp := nowISO()
	if errors.Is(scanErr, sql.ErrNoRows) {
		if !hasContent {
			return nil, validationError("content is required when creating a new instruction document.")
		}
		newTitle := key
		if hasTitle && titleValue != "" {
			newTitle = titleValue
		}
		newFormat := "markdown"
		if hasFormat {
			newFormat = cleanFormat
		}
		sum := sha256.Sum256([]byte(cleanContent))
		checksum := hex.EncodeToString(sum[:])
		if _, err := tx.Exec(`INSERT INTO instruction_docs
			(doc_key, title, format, content, version, checksum, created_at, updated_at, updated_by, updated_client)
			VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)`,
			key, newTitle, newFormat, cleanContent, checksum, timestamp, timestamp, identity.ActorID, identity.ClientID); err != nil {
			return nil, err
		}
		versionReason := reason
		if strings.TrimSpace(versionReason) == "" {
			versionReason = "Created instruction document"
		}
		if _, err := tx.Exec(`INSERT INTO instruction_doc_versions
			(doc_key, version, title, format, content, checksum, reason, created_at, actor_id, client_id)
			VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)`,
			key, newTitle, newFormat, cleanContent, checksum, versionReason, timestamp, identity.ActorID, identity.ClientID); err != nil {
			return nil, err
		}
		detail, _ := json.Marshal(map[string]any{"version": 1, "checksum": checksum, "reason": reason})
		if _, err := tx.Exec(`INSERT INTO audit_log
			(created_at, actor_id, client_id, action, resource_type, resource_id, result, status_code, detail)
			VALUES (?, ?, ?, 'instruction.create', 'instruction_doc', ?, 'success', 201, ?)`,
			timestamp, identity.ActorID, identity.ClientID, key, string(detail)); err != nil {
			return nil, err
		}
		created, err := instructionDocPayload(tx.QueryRow(`SELECT doc_key, title, format, content, version,
			checksum, created_at, updated_at, updated_by, updated_client FROM instruction_docs WHERE doc_key = ?`, key), true)
		if err != nil {
			return nil, err
		}
		if err := tx.Commit(); err != nil {
			return nil, err
		}
		created["changed"] = true
		created["created"] = true
		return created, nil
	}
	if scanErr != nil {
		return nil, scanErr
	}
	newTitle := existingTitle
	if hasTitle {
		newTitle = titleValue
		if newTitle == "" {
			newTitle = key
		}
	}
	newContent := existingContent
	if hasContent {
		newContent = cleanContent
	}
	newFormat := existingFormat
	if hasFormat {
		newFormat = cleanFormat
	}
	if newTitle == existingTitle && newContent == existingContent && newFormat == existingFormat {
		current, err := instructionDocPayload(tx.QueryRow(`SELECT doc_key, title, format, content, version,
			checksum, created_at, updated_at, updated_by, updated_client FROM instruction_docs WHERE doc_key = ?`, key), true)
		if err != nil {
			return nil, err
		}
		current["changed"] = false
		current["created"] = false
		return current, nil
	}
	version := existingVersion + 1
	sum := sha256.Sum256([]byte(newContent))
	checksum := hex.EncodeToString(sum[:])
	if _, err := tx.Exec(`UPDATE instruction_docs
		SET title = ?, format = ?, content = ?, version = ?, checksum = ?,
		    updated_at = ?, updated_by = ?, updated_client = ?
		WHERE doc_key = ?`,
		newTitle, newFormat, newContent, version, checksum,
		timestamp, identity.ActorID, identity.ClientID, key); err != nil {
		return nil, err
	}
	versionReason := reason
	if strings.TrimSpace(versionReason) == "" {
		versionReason = "Updated instruction document"
	}
	if _, err := tx.Exec(`INSERT INTO instruction_doc_versions
		(doc_key, version, title, format, content, checksum, reason, created_at, actor_id, client_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		key, version, newTitle, newFormat, newContent, checksum, versionReason, timestamp, identity.ActorID, identity.ClientID); err != nil {
		return nil, err
	}
	detail, _ := json.Marshal(map[string]any{"version": version, "checksum": checksum, "reason": reason})
	if _, err := tx.Exec(`INSERT INTO audit_log
		(created_at, actor_id, client_id, action, resource_type, resource_id, result, status_code, detail)
		VALUES (?, ?, ?, 'instruction.update', 'instruction_doc', ?, 'success', 200, ?)`,
		timestamp, identity.ActorID, identity.ClientID, key, string(detail)); err != nil {
		return nil, err
	}
	updated, err := instructionDocPayload(tx.QueryRow(`SELECT doc_key, title, format, content, version,
		checksum, created_at, updated_at, updated_by, updated_client FROM instruction_docs WHERE doc_key = ?`, key), true)
	if err != nil {
		return nil, err
	}
	if err := tx.Commit(); err != nil {
		return nil, err
	}
	updated["changed"] = true
	updated["created"] = false
	return updated, nil
}

func (s *Store) InstructionHistory(docKey string, includeContent bool) ([]map[string]any, error) {
	key := strings.TrimSpace(docKey)
	var found string
	err := s.db.QueryRow(`SELECT doc_key FROM instruction_docs WHERE doc_key = ?`, key).Scan(&found)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, instructionNotFound(key)
	}
	if err != nil {
		return nil, err
	}
	rows, err := s.db.Query(`SELECT doc_key, version, title, format, content, checksum, reason,
			created_at, actor_id, client_id
		FROM instruction_doc_versions WHERE doc_key = ? ORDER BY version DESC`, key)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		var docKeyOut, title, format, content, checksum, reason, createdAt, actorID, clientID string
		var version int
		if err := rows.Scan(&docKeyOut, &version, &title, &format, &content, &checksum, &reason,
			&createdAt, &actorID, &clientID); err != nil {
			return nil, err
		}
		item := map[string]any{
			"doc_key": docKeyOut, "version": version, "title": title, "format": format,
			"checksum": checksum, "reason": reason, "created_at": createdAt,
			"actor_id": actorID, "client_id": clientID,
		}
		if includeContent {
			item["content"] = content
		}
		result = append(result, item)
	}
	return result, rows.Err()
}
