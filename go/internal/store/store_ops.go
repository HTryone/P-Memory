package store

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

func (s *Store) CreateSource(request SourceRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	kind := strings.ToLower(strings.TrimSpace(request.Kind))
	if kind == "" {
		kind = "message"
	}
	switch kind {
	case "conversation", "message", "document", "manual", "import":
	default:
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported source kind"}
	}
	if strings.TrimSpace(request.Content) == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "source content must not be empty"}
	}
	request.Kind = kind
	request.Title = strings.TrimSpace(request.Title)
	if request.Title == "" {
		request.Title = "Untitled source"
	}
	if request.CapturedAt != "" {
		if _, err := time.Parse(time.RFC3339Nano, request.CapturedAt); err != nil {
			if _, dateErr := time.Parse(time.RFC3339, request.CapturedAt); dateErr != nil {
				return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "captured_at must be an ISO timestamp"}
			}
		}
	}
	sourceID, err := s.createSource(request)
	if err != nil {
		return nil, err
	}
	s.audit(request.Identity, "source.create", "source", sourceID, 201, map[string]any{})
	return s.GetSource(sourceID)
}

func (s *Store) GetSource(sourceID string) (map[string]any, error) {
	var id, kind, title, clientID, actorID, capturedAt, content, contentSHA, metadata string
	var domain sql.NullString
	var redacted int
	err := s.db.QueryRow(`SELECT source_id, domain, kind, title, client_id, actor_id, captured_at,
		redacted, content, content_sha256, metadata FROM sources WHERE source_id = ?`, sourceID).
		Scan(&id, &domain, &kind, &title, &clientID, &actorID, &capturedAt, &redacted,
			&content, &contentSHA, &metadata)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	return map[string]any{
		"source_id": id, "domain": nullableString(domain), "kind": kind, "title": title,
		"client_id": clientID, "actor_id": actorID, "captured_at": capturedAt,
		"redacted": redacted == 1, "content": content, "content_sha256": contentSHA,
		"metadata": loadJSON(sql.NullString{String: metadata, Valid: true}, map[string]any{}),
	}, nil
}

func (s *Store) SourceVisibilityDomains(sourceID string) ([]string, bool, error) {
	var domain sql.NullString
	err := s.db.QueryRow(`SELECT domain FROM sources WHERE source_id = ?`, sourceID).Scan(&domain)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, false, nil
	}
	if err != nil {
		return nil, false, err
	}
	if domain.Valid && strings.TrimSpace(domain.String) != "" {
		return []string{strings.TrimSpace(domain.String)}, true, nil
	}
	rows, err := s.db.Query(`SELECT DISTINCT domain FROM memories
		WHERE EXISTS (SELECT 1 FROM json_each(memories.source_ids) j WHERE j.value = ?)
		ORDER BY domain`, sourceID)
	if err != nil {
		return nil, true, err
	}
	defer rows.Close()
	result := make([]string, 0)
	for rows.Next() {
		var item string
		if err := rows.Scan(&item); err != nil {
			return nil, true, err
		}
		result = append(result, item)
	}
	return result, true, rows.Err()
}

func (s *Store) TermDomain(termID string) (string, error) {
	var domain string
	err := s.db.QueryRow(`SELECT domain_id FROM vocab_terms WHERE term_id = ?`, termID).Scan(&domain)
	if errors.Is(err, sql.ErrNoRows) {
		return "", ErrNotFound
	}
	return domain, err
}

func (s *Store) History(memoryID string) ([]map[string]any, error) {
	if _, err := s.GetMemory(memoryID, false); err != nil {
		return nil, err
	}
	rows, err := s.db.Query(`SELECT version_id, version, event, reason, snapshot, snapshot_sha256,
		created_at, actor_id, client_id FROM versions WHERE memory_id = ? ORDER BY version ASC`, memoryID)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		var versionID, event, reason, snapshot, snapshotSHA, createdAt, actorID, clientID string
		var version int
		if err := rows.Scan(&versionID, &version, &event, &reason, &snapshot, &snapshotSHA,
			&createdAt, &actorID, &clientID); err != nil {
			return nil, err
		}
		var snapshotPayload map[string]any
		if err := json.Unmarshal([]byte(snapshot), &snapshotPayload); err != nil {
			snapshotPayload = map[string]any{}
		}
		result = append(result, map[string]any{
			"version_id": versionID, "version": version, "event": event, "reason": reason,
			"snapshot": snapshotPayload, "snapshot_sha256": snapshotSHA,
			"created_at": createdAt, "actor_id": actorID, "client_id": clientID,
		})
	}
	return result, rows.Err()
}

func (s *Store) CreateDomain(args map[string]any) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	rawDomain := stringWithDefault(args["domain"], stringFromAny(args["domain_id"]))
	if strings.TrimSpace(rawDomain) == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "domain is required"}
	}
	domain, err := normalizeDomain(rawDomain)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	identity := maintenanceIdentity(args)
	var existing map[string]any
	var name, description, status, createdAt, updatedAt string
	err = s.db.QueryRow(`SELECT name, description, status, created_at, updated_at
		FROM vocab_domains WHERE domain_id = ?`, domain).Scan(&name, &description, &status, &createdAt, &updatedAt)
	if err == nil {
		existing = map[string]any{
			"domain": domain, "name": name, "description": description, "status": status,
			"created_at": createdAt, "updated_at": updatedAt, "already_exists": true,
		}
		return existing, nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	name = stringWithDefault(args["name"], domain)
	description = stringWithDefault(args["description"], "")
	timestamp := nowISO()
	if _, err := s.db.Exec(`INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
		VALUES (?, ?, ?, 'ACTIVE', ?, ?)`, domain, name, description, timestamp, timestamp); err != nil {
		return nil, err
	}
	if err := s.seedCoreCloseoutTerms(domain, identity); err != nil {
		return nil, err
	}
	s.bumpVocabulary()
	s.audit(identity, "vocab.domain.create", "vocab_domain", domain, 201, map[string]any{
		"name": name, "description": description,
	})
	return map[string]any{
		"domain": domain, "name": name, "description": description, "status": "ACTIVE",
		"created_at": timestamp, "updated_at": timestamp, "already_exists": false,
	}, nil
}

func (s *Store) seedCoreCloseoutTerms(domain string, identity WriteIdentity) error {
	if _, err := s.resolveTerm(domain, "entity", "task", "", true, identity); err != nil {
		return err
	}
	if _, err := s.resolveTerm(domain, "key", "task_closeout_log", "EVENTS", true, identity); err != nil {
		return err
	}
	if _, err := s.resolveTerm(domain, "tag", "日志", "", true, identity); err != nil {
		return err
	}
	return nil
}

func (s *Store) BatchUpdate(args map[string]any) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	ids := stringValueSlice(args["memory_ids"])
	if len(ids) == 0 {
		ids = stringValueSlice(args["ids"])
	}
	ids = uniqueStrings(ids)
	if len(ids) == 0 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "memory_ids must not be empty"}
	}
	if len(ids) > 200 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "a batch may contain at most 200 memories"}
	}
	patch := mapFromAny(args["patch"])
	if len(patch) == 0 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "patch must not be empty"}
	}
	allowed := map[string]struct{}{
		"value": {}, "detail": {}, "status": {}, "confidence": {}, "importance": {}, "tags": {},
	}
	for field := range patch {
		if _, ok := allowed[field]; !ok {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported batch patch field: " + field}
		}
	}
	reason := stringWithDefault(args["reason"], "Administrative batch update")
	identity := maintenanceIdentity(args)
	updated := make([]map[string]any, 0, len(ids))
	failures := make([]map[string]any, 0)
	for _, memoryID := range ids {
		update := MemoryUpdate{Event: "BATCH_UPDATE", Reason: reason, Identity: identity}
		if value, ok := patch["value"].(string); ok {
			update.Value = &value
		}
		if detail, ok := patch["detail"].(map[string]any); ok {
			update.Detail = detail
			update.HasDetail = true
		}
		if status, ok := patch["status"].(string); ok {
			update.Status = &status
		}
		update.Confidence = optionalFloatValue(patch["confidence"])
		update.Importance = optionalFloatValue(patch["importance"])
		if _, ok := patch["tags"]; ok {
			update.Tags = stringValueSlice(patch["tags"])
			update.HasTags = true
		}
		result, err := s.UpdateMemory(memoryID, update)
		if err != nil {
			code, message := storeErrorSummary(err)
			failures = append(failures, map[string]any{
				"memory_id": memoryID, "code": code, "message": message,
			})
			continue
		}
		updated = append(updated, result)
	}
	return map[string]any{
		"updated_count": len(updated), "error_count": len(failures),
		"updated": updated, "errors": failures,
	}, nil
}

func optionalFloatValue(value any) *float64 {
	switch typed := value.(type) {
	case float64:
		return &typed
	case float32:
		converted := float64(typed)
		return &converted
	case int:
		converted := float64(typed)
		return &converted
	case int64:
		converted := float64(typed)
		return &converted
	default:
		return nil
	}
}

func storeErrorSummary(err error) (string, string) {
	var storeErr *StoreError
	if errors.As(err, &storeErr) {
		return storeErr.Code, storeErr.Message
	}
	if errors.Is(err, ErrNotFound) {
		return "NOT_FOUND", "resource not found"
	}
	return "STORE_ERROR", err.Error()
}

func coreCloseoutTerm(term termRow) bool {
	if term.Dimension == "entity" {
		return term.CanonicalName == "task"
	}
	if term.Dimension == "key" {
		return term.CanonicalName == "task_closeout_log"
	}
	if term.Dimension == "tag" {
		return term.CanonicalName == "日志"
	}
	return false
}

func (s *Store) termAliasConflict(domain, dimension, alias string, allowedIDs ...string) (termRow, bool, error) {
	normalized, err := normalizeTermName(dimension, alias)
	if err != nil {
		return termRow{}, false, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	row, err := s.termByAlias(domain, dimension, normalized)
	if errors.Is(err, sql.ErrNoRows) {
		return termRow{}, false, nil
	}
	if err != nil {
		return termRow{}, false, err
	}
	for _, allowed := range allowedIDs {
		if row.TermID == allowed {
			return row, false, nil
		}
	}
	return row, true, nil
}

func (s *Store) UpdateTerm(termID string, changes map[string]any, reason string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	current, err := s.termByID(termID)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	if current.Status == "REJECTED" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "rejected terms cannot be edited"}
	}
	canonical := current.CanonicalName
	if value, ok := changes["canonical_name"]; ok && stringFromAny(value) != "" {
		canonical = stringFromAny(value)
	} else if value, ok := changes["new_name"]; ok && stringFromAny(value) != "" {
		canonical = stringFromAny(value)
	}
	normalized, err := normalizeTermName(current.Dimension, canonical)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	if coreCloseoutTerm(current) && normalized != current.NormalizedName {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "core closeout vocabulary terms cannot be renamed"}
	}
	if normalized != current.NormalizedName {
		if _, conflict, err := s.termAliasConflict(current.DomainID, current.Dimension, normalized, termID); err != nil {
			return nil, err
		} else if conflict {
			return nil, &StoreError{Code: "VOCABULARY_ALIAS_CONFLICT", Status: 409,
				Message: fmt.Sprintf("term name '%s' already exists", normalized)}
		}
	}
	aliases := append([]string{}, current.Aliases...)
	if rawAliases, ok := changes["aliases"]; ok {
		aliases = stringValueSlice(rawAliases)
	}
	if normalized != current.NormalizedName && !containsString(aliases, current.NormalizedName) {
		aliases = append(aliases, current.NormalizedName)
	}
	cleanedAliases := make([]string, 0, len(aliases))
	for _, alias := range aliases {
		aliasNorm, aliasErr := normalizeTermName(current.Dimension, alias)
		if aliasErr != nil {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: aliasErr.Error()}
		}
		if aliasNorm == normalized || containsString(cleanedAliases, aliasNorm) {
			continue
		}
		cleanedAliases = append(cleanedAliases, aliasNorm)
	}
	category := current.Category
	if current.Dimension == "key" {
		if rawCategory, ok := changes["category"]; ok && stringFromAny(rawCategory) != "" {
			category = strings.ToUpper(stringFromAny(rawCategory))
			if _, ok := categories[category]; !ok {
				return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported category for key term"}
			}
			if coreCloseoutTerm(current) && category != "EVENTS" {
				return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "the core closeout key must remain bound to EVENTS"}
			}
		}
	}
	definition := current.Definition
	if value, ok := changes["definition"]; ok {
		definition = stringFromAny(value)
	}
	format := current.ValueFormat
	if value, ok := changes["value_format"]; ok && stringFromAny(value) != "" {
		format = strings.ToLower(stringFromAny(value))
		if _, ok := valueFormats[format]; !ok {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported value_format"}
		}
		if coreCloseoutTerm(current) && format != "text" {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "the core closeout key value_format must remain text"}
		}
	}
	enumValues := current.EnumValues
	if raw, ok := changes["enum_values"]; ok {
		enumValues = stringValueSlice(raw)
	}
	examples := current.Examples
	if raw, ok := changes["examples"]; ok {
		examples = stringValueSlice(raw)
	}
	for _, alias := range cleanedAliases {
		if _, conflict, err := s.termAliasConflict(current.DomainID, current.Dimension, alias, termID); err != nil {
			return nil, err
		} else if conflict {
			return nil, &StoreError{Code: "VOCABULARY_ALIAS_CONFLICT", Status: 409,
				Message: fmt.Sprintf("alias '%s' belongs to another term", alias)}
		}
	}
	timestamp := nowISO()
	_, err = s.db.Exec(`UPDATE vocab_terms SET canonical_name=?, normalized_name=?, aliases=?, category=?,
		definition=?, value_format=?, enum_values=?, examples=?, version=version+1, updated_at=? WHERE term_id=?`,
		canonical, normalized, canonicalJSON(cleanedAliases), category, definition, format,
		canonicalJSON(enumValues), canonicalJSON(examples), timestamp, termID)
	if err != nil {
		return nil, err
	}
	if err := s.replaceTermAliases(current.DomainID, current.Dimension, termID, normalized, cleanedAliases); err != nil {
		return nil, err
	}
	s.bumpVocabulary()
	s.audit(identity, "vocab.term.update", "vocab_term", termID, 200, map[string]any{
		"old_canonical_name": current.CanonicalName, "new_canonical_name": canonical, "reason": reason,
	})
	if current.Status == "ACTIVE" && normalized != current.NormalizedName {
		if err := s.rewriteMemoriesForTerm(current.DomainID, current.Dimension, current.CanonicalName, normalized, reason, identity); err != nil {
			return nil, err
		}
	}
	updated, err := s.termByID(termID)
	if err != nil {
		return nil, err
	}
	return termPayload(updated), nil
}

func (s *Store) MergeTerm(sourceTermID, targetTermID, reason string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	if sourceTermID == "" || targetTermID == "" || sourceTermID == targetTermID {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "source and target terms must differ"}
	}
	source, err := s.termByID(sourceTermID)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	target, err := s.termByID(targetTermID)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	if err != nil {
		return nil, err
	}
	if coreCloseoutTerm(source) {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "core closeout vocabulary terms cannot be merged away"}
	}
	if source.DomainID != target.DomainID || source.Dimension != target.Dimension {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "terms can only be merged within the same domain and dimension"}
	}
	if target.Status != "ACTIVE" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "target term must be ACTIVE"}
	}
	if source.Status == "DEPRECATED" && source.MergedInto.Valid && source.MergedInto.String == targetTermID {
		payload := termPayload(source)
		payload["already_merged"] = true
		payload["target"] = termPayload(target)
		return payload, nil
	}
	aliases := append([]string{}, target.Aliases...)
	for _, value := range append([]string{source.CanonicalName}, source.Aliases...) {
		normalized, err := normalizeTermName(source.Dimension, value)
		if err != nil {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
		}
		if normalized != target.NormalizedName && !containsString(aliases, normalized) {
			aliases = append(aliases, normalized)
		}
	}
	for _, alias := range aliases {
		if _, conflict, err := s.termAliasConflict(source.DomainID, source.Dimension, alias, sourceTermID, targetTermID); err != nil {
			return nil, err
		} else if conflict {
			return nil, &StoreError{Code: "VOCABULARY_ALIAS_CONFLICT", Status: 409,
				Message: fmt.Sprintf("alias '%s' belongs to another term", alias)}
		}
	}
	timestamp := nowISO()
	_, err = s.db.Exec(`UPDATE vocab_terms SET status='DEPRECATED', merged_into=?, version=version+1, updated_at=? WHERE term_id=?`,
		targetTermID, timestamp, sourceTermID)
	if err != nil {
		return nil, err
	}
	_, err = s.db.Exec(`UPDATE vocab_terms SET aliases=?, version=version+1, updated_at=? WHERE term_id=?`,
		canonicalJSON(aliases), timestamp, targetTermID)
	if err != nil {
		return nil, err
	}
	if _, err := s.db.Exec(`DELETE FROM vocab_term_aliases WHERE term_id IN (?, ?)`, sourceTermID, targetTermID); err != nil {
		return nil, err
	}
	if err := s.insertTermAliases(source.DomainID, source.Dimension, targetTermID, target.NormalizedName, aliases); err != nil {
		return nil, err
	}
	s.bumpVocabulary()
	s.audit(identity, "vocab.term.merge", "vocab_term", sourceTermID, 200, map[string]any{
		"target_term_id": targetTermID, "reason": reason,
	})
	if err := s.rewriteMemoriesForTerm(source.DomainID, source.Dimension, source.CanonicalName,
		target.NormalizedName, reason, identity); err != nil {
		return nil, err
	}
	updatedSource, err := s.termByID(sourceTermID)
	if err != nil {
		return nil, err
	}
	updatedTarget, err := s.termByID(targetTermID)
	if err != nil {
		return nil, err
	}
	payload := termPayload(updatedSource)
	payload["target"] = termPayload(updatedTarget)
	return payload, nil
}

func (s *Store) replaceTermAliases(domain, dimension, termID, canonical string, aliases []string) error {
	if _, err := s.db.Exec(`DELETE FROM vocab_term_aliases WHERE term_id = ?`, termID); err != nil {
		return err
	}
	return s.insertTermAliases(domain, dimension, termID, canonical, aliases)
}

func (s *Store) insertTermAliases(domain, dimension, termID, canonical string, aliases []string) error {
	values := append([]string{canonical}, aliases...)
	for _, alias := range uniqueStrings(values) {
		if _, err := s.db.Exec(`INSERT OR IGNORE INTO vocab_term_aliases(domain_id, dimension, alias, alias_norm, term_id)
			VALUES (?, ?, ?, ?, ?)`, domain, dimension, alias, alias, termID); err != nil {
			return err
		}
	}
	return nil
}

func containsString(values []string, wanted string) bool {
	for _, value := range values {
		if value == wanted {
			return true
		}
	}
	return false
}

func (s *Store) rewriteMemoriesForTerm(domain, dimension, oldName, newName, reason string, identity WriteIdentity) error {
	oldNorm := textindex.NormalizeValue(oldName)
	if dimension == "entity" || dimension == "key" {
		column := "entity"
		if dimension == "key" {
			column = "key"
		}
		rows, err := s.db.Query(`SELECT memory_id, entity, category, key, type FROM memories
			WHERE domain=? AND lower(`+column+`)=? ORDER BY updated_at ASC`, domain, oldNorm)
		if err != nil {
			return err
		}
		type target struct {
			id, entity, category, key, memoryType string
		}
		targets := make([]target, 0)
		for rows.Next() {
			var item target
			if err := rows.Scan(&item.id, &item.entity, &item.category, &item.key, &item.memoryType); err != nil {
				rows.Close()
				return err
			}
			if dimension == "entity" {
				item.entity = newName
			} else {
				item.key = newName
			}
			targets = append(targets, item)
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			return err
		}
		rows.Close()
		for _, item := range targets {
			if _, err := s.ReclassifyMemory(item.id, domain, item.entity, item.category, item.key,
				item.memoryType, reason, true, identity); err != nil {
				var storeErr *StoreError
				if !errors.As(err, &storeErr) || storeErr.Code != "IDENTITY_CONFLICT" {
					return err
				}
				details := mapFromAny(storeErr.Details)
				existingID := stringFromAny(details["existing_memory_id"])
				if existingID == "" {
					return err
				}
				if _, mergeErr := s.MergeMemories(map[string]any{
					"primary_id": existingID, "duplicate_id": item.id,
					"reason":   reasonOr(reason, "Vocabulary term merged"),
					"actor_id": identity.ActorID, "client_id": identity.ClientID,
				}); mergeErr != nil {
					return mergeErr
				}
				if _, reclassifyErr := s.ReclassifyMemory(item.id, domain, item.entity, item.category, item.key,
					item.memoryType, reason, true, identity); reclassifyErr != nil {
					return reclassifyErr
				}
			}
		}
		return nil
	}
	if dimension == "tag" {
		rows, err := s.db.Query(`SELECT DISTINCT m.memory_id
			FROM memories m, json_each(m.tags) j
			WHERE m.domain=? AND j.value=? ORDER BY m.updated_at ASC`, domain, oldName)
		if err != nil {
			return err
		}
		ids := make([]string, 0)
		for rows.Next() {
			var id string
			if err := rows.Scan(&id); err != nil {
				rows.Close()
				return err
			}
			ids = append(ids, id)
		}
		if err := rows.Err(); err != nil {
			rows.Close()
			return err
		}
		rows.Close()
		for _, memoryID := range ids {
			current, err := s.GetMemory(memoryID, true)
			if err != nil {
				return err
			}
			tags := stringValueSlice(current["tags"])
			next := make([]string, 0, len(tags))
			for _, tag := range tags {
				if tag == oldName {
					tag = newName
				}
				next = append(next, tag)
			}
			if _, err := s.UpdateMemory(memoryID, MemoryUpdate{
				Tags: uniqueStrings(next), HasTags: true, Event: "TERM_RENAME",
				Reason: reason, Identity: identity,
			}); err != nil {
				return err
			}
		}
	}
	return nil
}

func (s *Store) RebuildIndex(args map[string]any) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	if _, err := s.db.Exec(`INSERT INTO memory_fts(memory_fts) VALUES('rebuild')`); err != nil {
		return nil, err
	}
	identity := maintenanceIdentity(args)
	s.audit(identity, "index.rebuild", "index", "memory_fts", 200, map[string]any{})
	return s.Health(), nil
}
