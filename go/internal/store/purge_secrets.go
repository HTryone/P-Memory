package store

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strings"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

// SecretPurgeResult summarizes a secret-redaction pass over non-memory payloads.
type SecretPurgeResult struct {
	DryRun          bool           `json:"dry_run"`
	SourcesScanned  int            `json:"sources_scanned"`
	SourcesPurged   int            `json:"sources_purged"`
	CloseoutsScan   int            `json:"closeouts_scanned"`
	CloseoutsPurged int            `json:"closeouts_purged"`
	VersionsScan    int            `json:"versions_scanned"`
	VersionsPurged  int            `json:"versions_purged"`
	Purged          []PurgedSecret `json:"purged"`
	Notes           []string       `json:"notes"`
}

// PurgedSecret identifies one redacted payload without exposing its content.
type PurgedSecret struct {
	Kind   string `json:"kind"`
	ID     string `json:"id"`
	Domain string `json:"domain"`
	Reason string `json:"reason"`
}

// PurgeSecrets redacts plaintext credentials that leaked into source documents,
// closeout entries and version snapshots. Memory values are handled by the
// credential migration path; this pass covers the payloads that path skips.
func (s *Store) PurgeSecrets(dryRun bool, domains []string) (SecretPurgeResult, error) {
	result := SecretPurgeResult{DryRun: dryRun}
	domainClause, domainParams := buildDomainFilter(domains, "s.domain")
	if domainClause != "" {
		result.Notes = append(result.Notes, "domain filter applied")
	}

	if err := s.purgeSources(&result, dryRun, domainClause, domainParams); err != nil {
		return result, err
	}
	if err := s.purgeCloseouts(&result, dryRun); err != nil {
		return result, err
	}
	if err := s.purgeVersions(&result, dryRun); err != nil {
		return result, err
	}
	if !dryRun && (result.SourcesPurged > 0 || result.CloseoutsPurged > 0 || result.VersionsPurged > 0) {
		s.rebuildSearchIndexes()
		result.Notes = append(result.Notes, "search indexes rebuilt and stale pages compacted")
	}
	return result, nil
}

func (s *Store) purgeSources(result *SecretPurgeResult, dryRun bool, domainClause string, domainParams []any) error {
	query := `SELECT source_id, domain, kind, title, content, metadata FROM sources s` + domainClause
	rows, err := s.db.Query(query, domainParams...)
	if err != nil {
		return err
	}
	type sourceRow struct {
		sourceID string
		domain   string
		kind     string
		title    string
		content  string
		metadata string
	}
	var found []sourceRow
	for rows.Next() {
		var row sourceRow
		var domain *string
		if err := rows.Scan(&row.sourceID, &domain, &row.kind, &row.title, &row.content, &row.metadata); err != nil {
			rows.Close()
			return err
		}
		if domain != nil {
			row.domain = *domain
		}
		found = append(found, row)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return err
	}

	for _, row := range found {
		result.SourcesScanned++
		newTitle := redactSecrets(row.title)
		newContent := redactSecrets(row.content)
		newMetadata := redactSecrets(row.metadata)
		if newTitle == row.title && newContent == row.content && newMetadata == row.metadata {
			continue
		}
		result.SourcesPurged++
		result.Purged = append(result.Purged, PurgedSecret{
			Kind: "source", ID: row.sourceID, Domain: row.domain, Reason: "secret_pattern",
		})
		if dryRun {
			continue
		}
		sum := sha256.Sum256([]byte(newContent))
		if _, err := s.db.Exec(`UPDATE sources SET title = ?, content = ?, metadata = ?, content_sha256 = ? WHERE source_id = ?`,
			newTitle, newContent, newMetadata, hex.EncodeToString(sum[:]), row.sourceID); err != nil {
			return err
		}
	}
	return nil
}

func (s *Store) purgeCloseouts(result *SecretPurgeResult, dryRun bool) error {
	rows, err := s.db.Query(`SELECT entry_id, domain, value, detail_json, search_text FROM closeout_entries`)
	if err != nil {
		return err
	}
	type closeoutRow struct {
		entryID    string
		domain     string
		value      string
		detailJSON string
		searchText string
	}
	var found []closeoutRow
	for rows.Next() {
		var row closeoutRow
		if err := rows.Scan(&row.entryID, &row.domain, &row.value, &row.detailJSON, &row.searchText); err != nil {
			rows.Close()
			return err
		}
		found = append(found, row)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return err
	}

	for _, row := range found {
		result.CloseoutsScan++
		newValue := redactSecrets(row.value)
		newDetail := redactSecrets(row.detailJSON)
		if newValue == row.value && newDetail == row.detailJSON {
			continue
		}
		result.CloseoutsPurged++
		result.Purged = append(result.Purged, PurgedSecret{
			Kind: "closeout", ID: row.entryID, Domain: row.domain, Reason: "secret_pattern",
		})
		if dryRun {
			continue
		}
		newSearch := textindex.BuildIndexText(newValue, newDetail)
		sum := sha256.Sum256([]byte(newValue))
		if _, err := s.db.Exec(`UPDATE closeout_entries SET value = ?, detail_json = ?, search_text = ?, content_sha256 = ? WHERE entry_id = ?`,
			newValue, newDetail, newSearch, hex.EncodeToString(sum[:]), row.entryID); err != nil {
			return err
		}
		if _, err := s.db.Exec(`DELETE FROM closeout_entries_fts WHERE entry_id = ?`, row.entryID); err != nil {
			return err
		}
		if _, err := s.db.Exec(`INSERT INTO closeout_entries_fts(entry_id, search_text) VALUES (?, ?)`,
			row.entryID, newSearch); err != nil {
			return err
		}
	}
	return nil
}

func (s *Store) purgeVersions(result *SecretPurgeResult, dryRun bool) error {
	rows, err := s.db.Query(`SELECT version_id, memory_id, event, snapshot FROM versions`)
	if err != nil {
		return err
	}
	type versionRow struct {
		versionID string
		memoryID  string
		event     string
		snapshot  string
	}
	var found []versionRow
	for rows.Next() {
		var row versionRow
		if err := rows.Scan(&row.versionID, &row.memoryID, &row.event, &row.snapshot); err != nil {
			rows.Close()
			return err
		}
		found = append(found, row)
	}
	rows.Close()
	if err := rows.Err(); err != nil {
		return err
	}

	for _, row := range found {
		result.VersionsScan++
		var payload map[string]any
		if json.Unmarshal([]byte(row.snapshot), &payload) != nil {
			continue
		}
		value := fmt.Sprint(payload["value"])
		detail := canonicalJSON(mapFromAny(payload["detail"]))
		if !looksLikeSecretValue(value, "") && !looksLikeSecretValue(detail, "") {
			continue
		}
		newValue := redactSecrets(value)
		newDetail := redactSecrets(detail)
		if newValue == value && newDetail == detail {
			continue
		}
		result.VersionsPurged++
		result.Purged = append(result.Purged, PurgedSecret{
			Kind: "version", ID: row.versionID, Reason: "secret_pattern",
		})
		if dryRun {
			continue
		}
		payload["value"] = newValue
		payload["detail"] = json.RawMessage(newDetail)
		snapshot := canonicalJSON(payload)
		sum := sha256.Sum256([]byte(snapshot))
		if _, err := s.db.Exec(`UPDATE versions SET snapshot = ?, snapshot_sha256 = ? WHERE version_id = ?`,
			snapshot, hex.EncodeToString(sum[:]), row.versionID); err != nil {
			return err
		}
	}
	return nil
}

// redactSecrets replaces plaintext credential patterns with a placeholder.
func redactSecrets(value string) string {
	if value == "" {
		return value
	}
	out := value
	for _, pattern := range secretValuePatterns {
		out = pattern.ReplaceAllStringFunc(out, func(match string) string {
			return "[REDACTED]"
		})
	}
	return out
}

// buildDomainFilter builds a reusable domain predicate for purge queries.
func buildDomainFilter(domains []string, column string) (string, []any) {
	cleaned := make([]string, 0, len(domains))
	for _, domain := range domains {
		if trimmed := strings.TrimSpace(domain); trimmed != "" {
			cleaned = append(cleaned, trimmed)
		}
	}
	if len(cleaned) == 0 {
		return "", nil
	}
	placeholders := make([]string, 0, len(cleaned))
	params := make([]any, 0, len(cleaned))
	for _, domain := range cleaned {
		placeholders = append(placeholders, "?")
		params = append(params, domain)
	}
	return " WHERE " + column + " IN (" + strings.Join(placeholders, ",") + ")", params
}
