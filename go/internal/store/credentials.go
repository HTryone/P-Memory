package store

import (
	"crypto/hmac"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/HTryone/P-Memory/go/internal/fernet"
)

type CredentialCreateRequest struct {
	Domain   string
	Entity   string
	Key      string
	Value    string
	Label    string
	Identity WriteIdentity
}

type CredentialMigrationRequest struct {
	Domain   string
	Domains  []string
	DryRun   bool
	Confirm  string
	Identity WriteIdentity
}

var (
	secretKeyRE         = regexp.MustCompile(`(?i)(?:^|[_-])(?:password|passwd|pwd|api[_-]?key|secret[_-]?key|access[_-]?token|refresh[_-]?token|private[_-]?key)(?:$|[_-])`)
	secretValuePatterns = []*regexp.Regexp{
		regexp.MustCompile(`\bpm_[A-Za-z0-9_-]{20,}\b`),
		regexp.MustCompile(`\bsk-[A-Za-z0-9_-]{20,}\b`),
		regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{20,}\b`),
		regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----`),
		regexp.MustCompile(`(?i)\b(password|passwd|token|api[_-]?key)\s*[:=]\s*\S+`),
	}
)

func looksLikeSecretKey(value string) bool {
	return secretKeyRE.MatchString(strings.TrimSpace(value))
}

func looksLikeSecretValue(value, key string) bool {
	if looksLikeSecretKey(key) && strings.TrimSpace(value) != "" {
		return true
	}
	for _, pattern := range secretValuePatterns {
		if pattern.MatchString(value) {
			return true
		}
	}
	return false
}

func isCredentialPlaceholder(value any) bool {
	text := strings.TrimSpace(fmt.Sprint(value))
	return strings.HasPrefix(text, "credential_ref:") ||
		strings.HasPrefix(text, "[REDACTED]") ||
		strings.HasPrefix(text, "[FORGOTTEN]")
}

func (s *Store) credentialKey() ([]byte, *fernet.Key, error) {
	_, _, _, _, keyFile := s.runtimeConfig()
	if strings.TrimSpace(keyFile) == "" {
		keyFile = filepath.Join(s.dataDir, "..", ".secrets", "credentials.key")
	}
	keyFile = filepath.Clean(keyFile)
	if err := os.MkdirAll(filepath.Dir(keyFile), 0o700); err != nil {
		return nil, nil, err
	}
	raw, err := os.ReadFile(keyFile)
	if errors.Is(err, os.ErrNotExist) {
		if s.readOnly {
			return nil, nil, &StoreError{Code: "CREDENTIAL_KEY_MISSING", Status: 500, Message: "credential key file is missing"}
		}
		raw, err = fernet.GenerateKey()
		if err != nil {
			return nil, nil, err
		}
		if err := os.WriteFile(keyFile, raw, 0o600); err != nil {
			return nil, nil, err
		}
	} else if err != nil {
		return nil, nil, err
	}
	parsed, err := fernet.ParseKey(raw)
	if err != nil {
		return nil, nil, &StoreError{Code: "CREDENTIAL_KEY_INVALID", Status: 500, Message: "credential key file is invalid"}
	}
	return raw, parsed, nil
}

func (s *Store) credentialFingerprint(rawKey []byte, value string) (string, error) {
	material := sha256.Sum256(rawKey)
	mac := hmac.New(sha256.New, material[:])
	_, _ = mac.Write([]byte(value))
	return hex.EncodeToString(mac.Sum(nil)), nil
}

func (s *Store) encryptCredential(value string) ([]byte, string, error) {
	raw, key, err := s.credentialKey()
	if err != nil {
		return nil, "", err
	}
	ciphertext, err := key.Encrypt([]byte(value))
	if err != nil {
		return nil, "", err
	}
	fingerprint, err := s.credentialFingerprint(raw, value)
	return ciphertext, fingerprint, err
}

func (s *Store) decryptCredential(ciphertext []byte) (string, error) {
	_, key, err := s.credentialKey()
	if err != nil {
		return "", err
	}
	plaintext, err := key.Decrypt(ciphertext)
	if err != nil {
		return "", &StoreError{Code: "CREDENTIAL_DECRYPT_FAILED", Status: 500,
			Message: "Credential ciphertext cannot be decrypted with the current key."}
	}
	return string(plaintext), nil
}

type credentialRow struct {
	SecretID, Domain, Entity, Key, Label, Fingerprint, Status string
	Ciphertext                                                []byte
	CreatedAt, UpdatedAt, CreatedBy, UpdatedBy                string
	RotatedAt, DeletedAt                                      *string
}

func scanCredential(row scanner) (credentialRow, error) {
	var item credentialRow
	var rotatedAt, deletedAt sql.NullString
	err := row.Scan(&item.SecretID, &item.Domain, &item.Entity, &item.Key, &item.Label,
		&item.Fingerprint, &item.Ciphertext, &item.Status, &item.CreatedAt, &item.UpdatedAt,
		&rotatedAt, &deletedAt, &item.CreatedBy, &item.UpdatedBy)
	if rotatedAt.Valid {
		value := rotatedAt.String
		item.RotatedAt = &value
	}
	if deletedAt.Valid {
		value := deletedAt.String
		item.DeletedAt = &value
	}
	return item, err
}

func redactedCredentialMetadata(row credentialRow) map[string]any {
	return map[string]any{
		"secret_id": row.SecretID, "domain": row.Domain, "entity": row.Entity,
		"key": row.Key, "label": row.Label, "fingerprint": row.Fingerprint,
		"status": row.Status, "created_at": row.CreatedAt, "updated_at": row.UpdatedAt,
		"rotated_at": row.RotatedAt, "deleted_at": row.DeletedAt,
		"created_by": row.CreatedBy, "updated_by": row.UpdatedBy,
	}
}

const credentialColumns = `secret_id, domain, entity, key, label, fingerprint, ciphertext,
status, created_at, updated_at, rotated_at, deleted_at, created_by, updated_by`

func (s *Store) CreateCredential(request CredentialCreateRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	domain, err := normalizeDomain(request.Domain)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	entity := strings.TrimSpace(request.Entity)
	key := strings.TrimSpace(request.Key)
	if entity == "" || key == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "entity and key are required for credentials"}
	}
	if len(request.Value) < 4 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "Credential value must be at least 4 characters"}
	}
	ciphertext, fingerprint, err := s.encryptCredential(request.Value)
	if err != nil {
		return nil, err
	}
	secretID := newID("sec_")
	timestamp := nowISO()
	_, err = s.db.Exec(`INSERT INTO credentials
		(secret_id, domain, entity, key, label, fingerprint, ciphertext, status,
		 created_at, updated_at, created_by, updated_by)
		VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?, ?, ?)`,
		secretID, domain, entity, key, strings.TrimSpace(request.Label), fingerprint, ciphertext,
		timestamp, timestamp, request.Identity.ActorID, request.Identity.ActorID)
	if err != nil {
		return nil, err
	}
	s.audit(request.Identity, "credential.create", "credential", secretID, 201, map[string]any{
		"domain": domain, "key": key,
	})
	return s.GetCredentialMetadata(secretID)
}

func credentialDomainClause(domain string, domains []string) (string, []any, error) {
	normalized, err := normalizeDomains(domains)
	if err != nil {
		return "", nil, err
	}
	if len(normalized) > 0 {
		params := make([]any, 0, len(normalized))
		for _, item := range normalized {
			params = append(params, item)
		}
		return " AND domain IN (" + placeholders(len(normalized)) + ")", params, nil
	}
	if strings.TrimSpace(domain) != "" {
		item, err := normalizeDomain(domain)
		if err != nil {
			return "", nil, err
		}
		return " AND domain = ?", []any{item}, nil
	}
	return "", nil, nil
}

func (s *Store) ListCredentials(domain string, domains []string, includeDeleted bool) ([]map[string]any, error) {
	clause, params, err := credentialDomainClause(domain, domains)
	if err != nil {
		return nil, err
	}
	query := `SELECT ` + credentialColumns + ` FROM credentials WHERE 1=1` + clause
	if !includeDeleted {
		query += ` AND status = 'ACTIVE'`
	}
	query += ` ORDER BY updated_at DESC`
	rows, err := s.db.Query(query, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		item, err := scanCredential(rows)
		if err != nil {
			return nil, err
		}
		result = append(result, redactedCredentialMetadata(item))
	}
	return result, rows.Err()
}

func (s *Store) credentialRow(secretID string) (credentialRow, error) {
	item, err := scanCredential(s.db.QueryRow(`SELECT `+credentialColumns+`
		FROM credentials WHERE secret_id = ?`, secretID))
	if errors.Is(err, sql.ErrNoRows) {
		return credentialRow{}, &StoreError{Code: "NOT_FOUND", Status: 404, Message: "Credential not found."}
	}
	return item, err
}

func (s *Store) GetCredentialMetadata(secretID string) (map[string]any, error) {
	row, err := s.credentialRow(secretID)
	if err != nil {
		return nil, err
	}
	return redactedCredentialMetadata(row), nil
}

func (s *Store) RevealCredential(secretID string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	row, err := s.credentialRow(secretID)
	if err != nil {
		return nil, err
	}
	if row.Status != "ACTIVE" {
		return nil, &StoreError{Code: "NOT_FOUND", Status: 404, Message: "Credential not found."}
	}
	value, err := s.decryptCredential(row.Ciphertext)
	if err != nil {
		return nil, err
	}
	s.audit(identity, "credential.read", "credential", secretID, 200, map[string]any{
		"fingerprint": row.Fingerprint,
	})
	return map[string]any{
		"secret_id": secretID, "value": value, "fingerprint": row.Fingerprint,
		"metadata": redactedCredentialMetadata(row),
	}, nil
}

func (s *Store) RotateCredential(secretID, value string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	if len(value) < 4 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "Credential value must be at least 4 characters"}
	}
	if _, err := s.credentialRow(secretID); err != nil {
		return nil, err
	}
	ciphertext, fingerprint, err := s.encryptCredential(value)
	if err != nil {
		return nil, err
	}
	timestamp := nowISO()
	_, err = s.db.Exec(`UPDATE credentials SET ciphertext=?, fingerprint=?, status='ACTIVE',
		rotated_at=?, updated_at=?, updated_by=?, deleted_at=NULL WHERE secret_id=?`,
		ciphertext, fingerprint, timestamp, timestamp, identity.ActorID, secretID)
	if err != nil {
		return nil, err
	}
	s.audit(identity, "credential.rotate", "credential", secretID, 200, map[string]any{
		"fingerprint": fingerprint,
	})
	return s.GetCredentialMetadata(secretID)
}

func plaintextVariants(plaintext string) []string {
	values := []string{plaintext}
	escaped, _ := json.Marshal(plaintext)
	if len(escaped) >= 2 {
		body := string(escaped[1 : len(escaped)-1])
		if body != "" && body != plaintext {
			values = append(values, body)
		}
	}
	encoded := strings.ReplaceAll(url.QueryEscape(plaintext), "+", "%20")
	if encoded != "" && encoded != plaintext {
		values = append(values, encoded)
	}
	return uniqueStrings(values)
}

func tableColumns(tx *sql.Tx, table string) (map[string]struct{}, error) {
	rows, err := tx.Query(`PRAGMA table_info(` + table + `)`)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	columns := map[string]struct{}{}
	for rows.Next() {
		var cid, notNull, pk int
		var name, columnType string
		var defaultValue any
		if err := rows.Scan(&cid, &name, &columnType, &notNull, &defaultValue, &pk); err != nil {
			return nil, err
		}
		columns[name] = struct{}{}
	}
	return columns, rows.Err()
}

func scrubPlaintextTx(tx *sql.Tx, plaintext string) (map[string]int, error) {
	variants := plaintextVariants(plaintext)
	targets := []struct {
		table   string
		key     string
		columns []string
	}{
		{"memories", "memories", []string{"value", "value_norm", "detail_json", "detail_ref", "headline", "summary",
			"compact_text", "search_text", "search_key", "search_entity", "search_tags",
			"search_value_headline", "search_value", "search_detail"}},
		{"versions", "versions", []string{"snapshot", "reason"}},
		{"sources", "sources", []string{"content", "title", "metadata"}},
		{"conflicts", "conflicts", []string{"proposed_value", "proposed_detail", "reason"}},
		{"closeout_entries", "closeouts", []string{"value", "detail_json", "search_text"}},
		{"audit_log", "audit_log", []string{"detail"}},
		{"instruction_docs", "instruction_docs", []string{"content", "title"}},
		{"instruction_doc_versions", "instruction_doc_versions", []string{"content", "title", "reason"}},
		{"vocab_terms", "vocab_terms", []string{"definition", "examples", "aliases"}},
		{"meta", "meta", []string{"value"}},
	}
	scrubbed := map[string]int{}
	for _, target := range targets {
		columns, err := tableColumns(tx, target.table)
		if err != nil {
			return nil, err
		}
		active := make([]string, 0, len(target.columns))
		for _, column := range target.columns {
			if _, ok := columns[column]; ok {
				active = append(active, column)
			}
		}
		if len(active) == 0 {
			scrubbed[target.key] = 0
			continue
		}
		affected := map[int64]struct{}{}
		for _, column := range active {
			for _, variant := range variants {
				rows, err := tx.Query(`SELECT rowid FROM `+target.table+` WHERE instr(`+column+`, ?) > 0`, variant)
				if err != nil {
					return nil, err
				}
				for rows.Next() {
					var rowid int64
					if err := rows.Scan(&rowid); err != nil {
						rows.Close()
						return nil, err
					}
					affected[rowid] = struct{}{}
				}
				if err := rows.Err(); err != nil {
					rows.Close()
					return nil, err
				}
				rows.Close()
			}
		}
		if len(affected) > 0 {
			for _, column := range active {
				for _, variant := range variants {
					if _, err := tx.Exec(`UPDATE `+target.table+` SET `+column+` = REPLACE(`+column+`, ?, '[REDACTED]')
						WHERE instr(`+column+`, ?) > 0`, variant, variant); err != nil {
						return nil, err
					}
				}
			}
		}
		scrubbed[target.key] = len(affected)
	}
	return scrubbed, nil
}

func (s *Store) rebuildSearchIndexes() {
	_, _ = s.db.Exec(`INSERT INTO memory_fts(memory_fts) VALUES('rebuild')`)
	_, _ = s.db.Exec(`DELETE FROM closeout_entries_fts`)
	_, _ = s.db.Exec(`INSERT INTO closeout_entries_fts(entry_id, search_text)
		SELECT entry_id, value || ' ' || detail_json FROM closeout_entries`)
	_, _ = s.db.Exec(`PRAGMA secure_delete=ON`)
	_, _ = s.db.Exec(`PRAGMA wal_checkpoint(TRUNCATE)`)
	_, _ = s.db.Exec(`VACUUM`)
	_, _ = s.db.Exec(`PRAGMA wal_checkpoint(TRUNCATE)`)
}

func (s *Store) rawPlaintextPresent(variants []string) bool {
	for _, suffix := range []string{"", "-wal", "-shm"} {
		data, err := os.ReadFile(s.dbPath + suffix)
		if err != nil {
			continue
		}
		for _, variant := range variants {
			if variant != "" && strings.Contains(string(data), variant) {
				return true
			}
		}
	}
	return false
}

func (s *Store) appendForgottenTombstone(tombstone map[string]any) {
	_, unused, _, _, _ := s.runtimeConfig()
	_ = unused
	var metaTombstones []map[string]any
	if raw := s.GetMeta("credential_forgotten_tombstones"); strings.TrimSpace(raw) != "" {
		_ = json.Unmarshal([]byte(raw), &metaTombstones)
	}
	found := false
	for _, item := range metaTombstones {
		if fmt.Sprint(item["secret_id"]) == fmt.Sprint(tombstone["secret_id"]) {
			found = true
			break
		}
	}
	if !found {
		metaTombstones = append(metaTombstones, tombstone)
		_, _ = s.db.Exec(`INSERT INTO meta(key,value) VALUES('credential_forgotten_tombstones',?)
			ON CONFLICT(key) DO UPDATE SET value=excluded.value`, canonicalJSON(metaTombstones))
	}
	dataDir := s.dataDir
	if dataDir == "" {
		dataDir = filepath.Dir(s.dbPath)
	}
	path := filepath.Join(dataDir, "credential-tombstones.json")
	var fileTombstones []map[string]any
	if raw, err := os.ReadFile(path); err == nil {
		_ = json.Unmarshal(raw, &fileTombstones)
	}
	found = false
	for _, item := range fileTombstones {
		if fmt.Sprint(item["secret_id"]) == fmt.Sprint(tombstone["secret_id"]) {
			found = true
			break
		}
	}
	if !found {
		fileTombstones = append(fileTombstones, tombstone)
	}
	encoded, _ := json.MarshalIndent(fileTombstones, "", "  ")
	_ = os.MkdirAll(filepath.Dir(path), 0o700)
	_ = os.WriteFile(path, encoded, 0o600)
}

func (s *Store) ForgetCredential(secretID string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	row, err := s.credentialRow(secretID)
	if err != nil {
		return nil, err
	}
	plaintext, err := s.decryptCredential(row.Ciphertext)
	if err != nil {
		return nil, err
	}
	tombstone := map[string]any{
		"secret_id": secretID, "fingerprint": row.Fingerprint, "domain": row.Domain,
		"entity": row.Entity, "key": row.Key, "forgotten_at": nowISO(),
	}
	tx, err := s.db.Begin()
	if err != nil {
		return nil, err
	}
	scrubbed, err := func() (map[string]int, error) {
		if _, err := tx.Exec(`DELETE FROM credentials WHERE secret_id = ?`, secretID); err != nil {
			return nil, err
		}
		result, err := scrubPlaintextTx(tx, plaintext)
		if err != nil {
			return nil, err
		}
		for _, target := range []struct {
			table   string
			columns []string
		}{
			{"memories", []string{"value", "value_norm", "detail_json", "detail_ref", "headline", "summary",
				"compact_text", "search_text", "search_key", "search_entity", "search_tags",
				"search_value_headline", "search_value", "search_detail"}},
			{"versions", []string{"snapshot", "reason"}},
			{"sources", []string{"content", "title", "metadata"}},
			{"conflicts", []string{"proposed_value", "proposed_detail", "reason"}},
			{"closeout_entries", []string{"value", "detail_json", "search_text"}},
			{"audit_log", []string{"detail"}},
		} {
			for _, column := range target.columns {
				if _, err := tx.Exec(`UPDATE `+target.table+` SET `+column+` = REPLACE(`+column+`, ?, '[FORGOTTEN]')
					WHERE instr(`+column+`, ?) > 0`, secretID, secretID); err != nil {
					return nil, err
				}
			}
		}
		return result, nil
	}()
	if err != nil {
		_ = tx.Rollback()
		return nil, err
	}
	if err := tx.Commit(); err != nil {
		return nil, err
	}
	s.audit(identity, "credential.forget", "credential", secretID, 200, map[string]any{
		"scrubbed": scrubbed, "secure_delete": true,
	})
	s.appendForgottenTombstone(tombstone)
	s.rebuildSearchIndexes()
	variants := plaintextVariants(plaintext)
	return map[string]any{
		"secret_id": secretID, "forgotten": true, "scrubbed": scrubbed,
		"secure_delete": true, "plaintext_absent": !s.rawPlaintextPresent(variants),
	}, nil
}

func (s *Store) ScanCredentials(domain string, domains []string) (map[string]any, error) {
	domainClause, domainParams, err := credentialDomainClause(domain, domains)
	if err != nil {
		return nil, err
	}
	memoryClause := ""
	if domainClause != "" {
		memoryClause = " WHERE 1=1" + strings.ReplaceAll(domainClause, "domain", "m.domain")
	}
	summary := map[string]int{"memories": 0, "sources": 0, "versions": 0, "conflicts": 0, "closeouts": 0}
	matches := make([]map[string]any, 0)
	rows, err := s.db.Query(`SELECT m.memory_id, m.domain, m.entity, m.key, m.value, m.detail_json
		FROM memories m`+memoryClause, domainParams...)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var memoryID, memoryDomain, entity, key, value, detailJSON string
		if err := rows.Scan(&memoryID, &memoryDomain, &entity, &key, &value, &detailJSON); err != nil {
			rows.Close()
			return nil, err
		}
		placeholder := isCredentialPlaceholder(value)
		valueSecret := looksLikeSecretValue(value, "")
		if !placeholder {
			valueSecret = looksLikeSecretValue(value, key)
		}
		detailSecret := looksLikeSecretValue(detailJSON, "")
		if !placeholder {
			detailSecret = looksLikeSecretValue(detailJSON, key)
		}
		if valueSecret || detailSecret {
			summary["memories"]++
			reason := "detail_pattern"
			if valueSecret {
				reason = "sensitive_key"
			}
			matches = append(matches, map[string]any{
				"kind": "memory", "memory_id": memoryID, "domain": memoryDomain,
				"entity": entity, "key": key, "reason": reason,
			})
		}
	}
	rows.Close()

	sourceClause := ""
	if domainClause != "" {
		sourceClause = " WHERE 1=1" + strings.ReplaceAll(domainClause, "domain", "s.domain")
	}
	rows, err = s.db.Query(`SELECT source_id, domain, kind, title, content, metadata FROM sources s`+sourceClause, domainParams...)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var sourceID, kind, title, content, metadata string
		var sourceDomain *string
		if err := rows.Scan(&sourceID, &sourceDomain, &kind, &title, &content, &metadata); err != nil {
			rows.Close()
			return nil, err
		}
		if looksLikeSecretValue(content, "") || looksLikeSecretValue(title, "") || looksLikeSecretValue(metadata, "") {
			summary["sources"]++
			titleSum := sha256.Sum256([]byte(title))
			var domainValue any
			if sourceDomain != nil {
				domainValue = *sourceDomain
			}
			matches = append(matches, map[string]any{
				"kind": "source", "source_id": sourceID, "domain": domainValue,
				"source_kind": kind, "title_sha256": hex.EncodeToString(titleSum[:]),
				"reason": "secret_pattern",
			})
		}
	}
	rows.Close()

	rows, err = s.db.Query(`SELECT v.version_id, v.memory_id, v.event, v.snapshot, m.domain
		FROM versions v JOIN memories m ON m.memory_id = v.memory_id`+
		strings.ReplaceAll(memoryClause, "m.value", "m.value"), domainParams...)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var versionID, memoryID, event, snapshot, memoryDomain string
		if err := rows.Scan(&versionID, &memoryID, &event, &snapshot, &memoryDomain); err != nil {
			rows.Close()
			return nil, err
		}
		var payload map[string]any
		if json.Unmarshal([]byte(snapshot), &payload) != nil {
			continue
		}
		value := fmt.Sprint(payload["value"])
		key := fmt.Sprint(payload["key"])
		detail := canonicalJSON(mapFromAny(payload["detail"]))
		placeholder := isCredentialPlaceholder(value)
		valueSecret := looksLikeSecretValue(value, "")
		if !placeholder {
			valueSecret = looksLikeSecretValue(value, key)
		}
		if valueSecret || looksLikeSecretValue(detail, "") {
			summary["versions"]++
			matches = append(matches, map[string]any{
				"kind": "version", "version_id": versionID, "memory_id": memoryID,
				"domain": memoryDomain, "event": event, "reason": "secret_pattern",
			})
		}
	}
	rows.Close()

	rows, err = s.db.Query(`SELECT c.conflict_id, c.memory_id, c.proposed_value, c.proposed_detail, m.domain
		FROM conflicts c JOIN memories m ON m.memory_id = c.memory_id`+
		strings.ReplaceAll(memoryClause, "m.value", "m.value"), domainParams...)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var conflictID, memoryID, proposedValue, proposedDetail, memoryDomain string
		if err := rows.Scan(&conflictID, &memoryID, &proposedValue, &proposedDetail, &memoryDomain); err != nil {
			rows.Close()
			return nil, err
		}
		if looksLikeSecretValue(proposedValue, "") || looksLikeSecretValue(proposedDetail, "") {
			summary["conflicts"]++
			matches = append(matches, map[string]any{
				"kind": "conflict", "conflict_id": conflictID, "memory_id": memoryID,
				"domain": memoryDomain, "reason": "secret_pattern",
			})
		}
	}
	rows.Close()

	closeoutClause := ""
	if domainClause != "" {
		closeoutClause = " WHERE 1=1" + strings.ReplaceAll(domainClause, "domain", "ce.domain")
	}
	rows, err = s.db.Query(`SELECT entry_id, memory_id, value, detail_json, domain FROM closeout_entries ce`+closeoutClause, domainParams...)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var entryID, memoryID, value, detailJSON, closeoutDomain string
		if err := rows.Scan(&entryID, &memoryID, &value, &detailJSON, &closeoutDomain); err != nil {
			rows.Close()
			return nil, err
		}
		if looksLikeSecretValue(value, "") || looksLikeSecretValue(detailJSON, "") {
			summary["closeouts"]++
			matches = append(matches, map[string]any{
				"kind": "closeout", "entry_id": entryID, "memory_id": memoryID,
				"domain": closeoutDomain, "reason": "secret_pattern",
			})
		}
	}
	rows.Close()
	limited := matches
	if len(limited) > 200 {
		limited = limited[:200]
	}
	return map[string]any{
		"dry_run": true, "matches_count": len(matches), "summary": summary,
		"matches": limited,
		"note":    "No credential values are returned. Review matches before any migration.",
	}, nil
}

func (s *Store) MigrateCredentials(request CredentialMigrationRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	scan, err := s.ScanCredentials(request.Domain, request.Domains)
	if err != nil {
		return nil, err
	}
	matches, _ := scan["matches"].([]map[string]any)
	memoryCandidates := make([]map[string]any, 0)
	blocked := 0
	for _, item := range matches {
		switch fmt.Sprint(item["kind"]) {
		case "memory":
			memoryCandidates = append(memoryCandidates, item)
		case "version":
		default:
			blocked++
		}
	}
	if request.DryRun {
		scan["eligible_memories"] = len(memoryCandidates)
		scan["blocked_non_memory_matches"] = blocked
		scan["requires_confirmation"] = "MIGRATE_CREDENTIALS"
		return scan, nil
	}
	if request.Confirm != "MIGRATE_CREDENTIALS" {
		return nil, &StoreError{Code: "CONFIRMATION_REQUIRED", Status: 422,
			Message: "Credential migration requires confirm='MIGRATE_CREDENTIALS'."}
	}
	migrated := make([]map[string]any, 0)
	skipped := 0
	blockedDetailOnly := 0
	var tombstones []map[string]any
	if raw := s.GetMeta("credential_forgotten_tombstones"); strings.TrimSpace(raw) != "" {
		_ = json.Unmarshal([]byte(raw), &tombstones)
	}
	for _, item := range memoryCandidates {
		memoryID := fmt.Sprint(item["memory_id"])
		memory, err := s.GetMemory(memoryID, true)
		if err != nil {
			return nil, err
		}
		value := fmt.Sprint(memory["value"])
		if len(value) < 4 || isCredentialPlaceholder(value) {
			skipped++
			continue
		}
		detailText := canonicalJSON(mapFromAny(memory["detail"]))
		detailSecret := looksLikeSecretValue(detailText, "")
		if !looksLikeSecretValue(value, fmt.Sprint(memory["key"])) {
			if detailSecret {
				blockedDetailOnly++
			} else {
				skipped++
			}
			continue
		}
		created, err := s.CreateCredential(CredentialCreateRequest{
			Domain: fmt.Sprint(memory["domain"]), Entity: fmt.Sprint(memory["entity"]),
			Key: fmt.Sprint(memory["key"]), Value: value,
			Label: "migrated from " + memoryID, Identity: request.Identity,
		})
		if err != nil {
			return nil, err
		}
		secretID := fmt.Sprint(created["secret_id"])
		detail := mapFromAny(memory["detail"])
		detail["credential_ref"] = secretID
		detail["credential_fingerprint"] = created["fingerprint"]
		detail["credential_purpose"] = memory["key"]
		detail["credential_updated_at"] = created["updated_at"]
		detail["secret_migrated"] = true
		replacement := "credential_ref:" + secretID
		updated, err := s.UpdateMemory(memoryID, MemoryUpdate{
			Value: &replacement, Detail: detail, HasDetail: true,
			Reason: "Migrated plaintext credential into the dedicated encrypted credential store",
			Event:  "CREDENTIAL_MIGRATE", Identity: request.Identity,
		})
		if err != nil {
			return nil, err
		}
		tx, err := s.db.Begin()
		if err != nil {
			return nil, err
		}
		if _, err := scrubPlaintextTx(tx, value); err != nil {
			_ = tx.Rollback()
			return nil, err
		}
		if err := tx.Commit(); err != nil {
			return nil, err
		}
		tombstone := map[string]any{
			"secret_id": secretID, "memory_id": memoryID, "domain": memory["domain"],
			"entity": memory["entity"], "key": memory["key"], "fingerprint": created["fingerprint"],
			"migrated_at": nowISO(), "old_backup_policy": "isolated_until_retention_expiry",
		}
		tombstones = append(tombstones, tombstone)
		migrated = append(migrated, map[string]any{
			"secret_id": secretID, "memory_id": memoryID, "version": updated["version"],
			"domain": memory["domain"], "fingerprint": created["fingerprint"],
		})
	}
	if len(migrated) > 0 {
		_, _ = s.db.Exec(`INSERT INTO meta(key,value) VALUES('credential_forgotten_tombstones',?)
			ON CONFLICT(key) DO UPDATE SET value=excluded.value`, canonicalJSON(tombstones))
		s.audit(request.Identity, "credential.migrate", "credential", "migration", 200, map[string]any{
			"migrated": len(migrated), "skipped": skipped, "blocked_detail_only": blockedDetailOnly,
			"blocked_non_memory_matches": blocked, "tombstone_count": len(tombstones),
		})
		s.rebuildSearchIndexes()
	}
	remaining, _ := s.ScanCredentials(request.Domain, request.Domains)
	remainingSummary := map[string]any{}
	if remaining != nil {
		if summary, ok := remaining["summary"]; ok {
			switch typed := summary.(type) {
			case map[string]int:
				for key, value := range typed {
					remainingSummary[key] = value
				}
			case map[string]any:
				remainingSummary = typed
			}
		}
	}
	return map[string]any{
		"dry_run": false, "migrated_count": len(migrated), "skipped_count": skipped,
		"blocked_detail_only": blockedDetailOnly, "blocked_non_memory_matches": blocked,
		"tombstone_count": len(tombstones), "migrated": migrated, "remaining_scan": remainingSummary,
	}, nil
}

func (s *Store) ReencryptCredentials(newKeyFile string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	rows, err := s.db.Query(`SELECT secret_id, ciphertext FROM credentials`)
	if err != nil {
		return nil, err
	}
	type rowValue struct {
		id         string
		ciphertext []byte
	}
	values := make([]rowValue, 0)
	for rows.Next() {
		var item rowValue
		if err := rows.Scan(&item.id, &item.ciphertext); err != nil {
			rows.Close()
			return nil, err
		}
		values = append(values, item)
	}
	rows.Close()
	newRaw, err := os.ReadFile(newKeyFile)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "cannot read new credential key file"}
	}
	newKey, err := fernet.ParseKey(newRaw)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "new credential key file is invalid"}
	}
	updated := 0
	for _, item := range values {
		plaintext, err := s.decryptCredential(item.ciphertext)
		if err != nil {
			return nil, err
		}
		ciphertext, err := newKey.Encrypt([]byte(plaintext))
		if err != nil {
			return nil, err
		}
		fingerprint, err := s.credentialFingerprint(newRaw, plaintext)
		if err != nil {
			return nil, err
		}
		if _, err := s.db.Exec(`UPDATE credentials SET ciphertext=?, fingerprint=?, updated_at=?, updated_by=? WHERE secret_id=?`,
			ciphertext, fingerprint, nowISO(), identity.ActorID, item.id); err != nil {
			return nil, err
		}
		updated++
	}
	s.audit(identity, "credential.reencrypt", "credential", "all", 200, map[string]any{"updated": updated})
	return map[string]any{
		"reencrypted_count": updated, "switch_required": true,
		"note": "Set the new credential key file and restart the service before credential operations.",
	}, nil
}

func (s *Store) ReconcileForgottenCredentials() (map[string]any, error) {
	var tombstones []map[string]any
	if raw := s.GetMeta("credential_forgotten_tombstones"); strings.TrimSpace(raw) != "" {
		_ = json.Unmarshal([]byte(raw), &tombstones)
	}
	secretIDs := map[string]struct{}{}
	fingerprints := map[string]struct{}{}
	for _, item := range tombstones {
		if value := fmt.Sprint(item["secret_id"]); value != "" && value != "<nil>" {
			secretIDs[value] = struct{}{}
		}
		if value := fmt.Sprint(item["fingerprint"]); value != "" && value != "<nil>" {
			fingerprints[value] = struct{}{}
		}
	}
	removed := 0
	for secretID := range secretIDs {
		result, err := s.db.Exec(`DELETE FROM credentials WHERE secret_id=?`, secretID)
		if err == nil {
			if count, _ := result.RowsAffected(); count > 0 {
				removed += int(count)
			}
		}
	}
	sanitized := 0
	if len(fingerprints) > 0 {
		raw, _, err := s.credentialKey()
		if err == nil {
			rows, _ := s.db.Query(`SELECT memory_id, value, key FROM memories WHERE status='ACTIVE'`)
			if rows != nil {
				type item struct{ id, value, key string }
				list := []item{}
				for rows.Next() {
					var entry item
					if rows.Scan(&entry.id, &entry.value, &entry.key) == nil {
						list = append(list, entry)
					}
				}
				rows.Close()
				for _, entry := range list {
					if isCredentialPlaceholder(entry.value) || !looksLikeSecretValue(entry.value, entry.key) {
						continue
					}
					fp, _ := s.credentialFingerprint(raw, entry.value)
					if _, exists := fingerprints[fp]; exists {
						replacement := "credential_ref:[FORGOTTEN]"
						detail := map[string]any{"credential_ref": "[FORGOTTEN]", "credential_forgotten": true}
						if _, err := s.UpdateMemory(entry.id, MemoryUpdate{
							Value: &replacement, Detail: detail, HasDetail: true,
							Event: "CREDENTIAL_FORGOTTEN", Reason: "Reconciled forgotten credential",
						}); err == nil {
							sanitized++
						}
					}
				}
			}
		}
	}
	return map[string]any{
		"tombstones_loaded": len(tombstones), "credentials_removed": removed, "memories_sanitized": sanitized,
	}, nil
}
