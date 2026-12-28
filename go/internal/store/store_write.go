package store

import (
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

var (
	ErrReadOnlyStore = errors.New("store is read-only")
	termNameRE       = regexp.MustCompile(`^[a-z][a-z0-9_-]{1,63}$`)
)

var categories = map[string]struct{}{
	"USER_PROFILE": {}, "PREFERENCES": {}, "SKILLS": {}, "DEVICES": {}, "FINANCE": {},
	"TECHNICAL": {}, "PROJECTS": {}, "PROJECT_STATUS": {}, "ARCHITECTURE": {},
	"CONFIGURATION": {}, "DECISIONS": {}, "HISTORY": {}, "EPISODES": {}, "EVENTS": {},
	"CONVERSATION_SUMMARIES": {}, "COMPLETED_TASKS": {}, "PENDING_TASKS": {},
}

var memoryTypes = map[string]struct{}{
	"FACT": {}, "PREFERENCE": {}, "GOAL": {}, "INFERENCE": {}, "UNKNOWN": {},
}

var memoryTypeRank = map[string]int{
	"UNKNOWN": 0, "INFERENCE": 1, "GOAL": 2, "PREFERENCE": 3, "FACT": 3,
}

var statuses = map[string]struct{}{
	"ACTIVE": {}, "SUPERSEDED": {}, "EXPIRED": {}, "ARCHIVED": {}, "DELETED": {},
}

var valueFormats = map[string]struct{}{
	"text": {}, "number": {}, "integer": {}, "boolean": {}, "date": {}, "datetime": {}, "enum": {}, "json": {},
}

type StoreError struct {
	Code    string
	Message string
	Status  int
	Details any
}

func (err *StoreError) Error() string { return err.Message }

func (err *StoreError) ErrorCode() (string, int, string, any) {
	return err.Code, err.Status, err.Message, err.Details
}

type WriteIdentity struct {
	ActorID  string
	ClientID string
}

type CandidateRequest struct {
	Domain         string
	WorkspacePath  string
	WorkspaceKey   string
	Entity         string
	Category       string
	Key            string
	Value          string
	Type           string
	Detail         map[string]any
	SourceIDs      []string
	Tags           []string
	Confidence     float64
	Importance     *float64
	Supersedes     string
	IdempotencyKey string
	Headline       string
	Summary        string
	Reason         string
	AutoRegister   bool
	Identity       WriteIdentity
}

type TermRequest struct {
	Domain            string
	Dimension         string
	CanonicalName     string
	Category          string
	Definition        string
	Aliases           []string
	ValueFormat       string
	EnumValues        []string
	Examples          []string
	Reason            string
	DomainName        string
	DomainDescription string
	AutoApprove       bool
	Identity          WriteIdentity
}

type MemoryUpdate struct {
	Value      *string
	Detail     map[string]any
	HasDetail  bool
	Status     *string
	Confidence *float64
	Importance *float64
	Tags       []string
	HasTags    bool
	SourceIDs  []string
	HasSources bool
	Event      string
	Reason     string
	Identity   WriteIdentity
}

type SourceRequest struct {
	Domain     string
	Kind       string
	Title      string
	Content    string
	Metadata   map[string]any
	CapturedAt string
	Redacted   bool
	Identity   WriteIdentity
}

type ConflictRequest struct {
	MemoryID        string
	ProposedValue   string
	ProposedDetail  map[string]any
	ProposedSources []string
	Reason          string
	Identity        WriteIdentity
}

func (s *Store) ensureWritable() error {
	if s.readOnly {
		return ErrReadOnlyStore
	}
	return nil
}

func newID(prefix string) string {
	buffer := make([]byte, 16)
	_, _ = rand.Read(buffer)
	return prefix + hex.EncodeToString(buffer)
}

func nowISO() string {
	return time.Now().UTC().Format(time.RFC3339Nano)
}

func canonicalJSON(value any) string {
	raw, _ := json.Marshal(value)
	return string(raw)
}

func checksumPayload(value any) string {
	sum := sha256.Sum256([]byte(canonicalJSON(value)))
	return hex.EncodeToString(sum[:])
}

func stableHeadline(value string) string {
	return textindex.Excerpt(value, 120)
}

func stableSummary(value string) string {
	return textindex.Excerpt(value, 240)
}

func memorySearchFields(entity, key, value string, detail any, tags []string) (map[string]string, string) {
	headline := stableHeadline(value)
	fields := textindex.BuildSearchFields(key, entity, value, headline, detail, tags)
	searchText := textindex.BuildIndexText(
		fields["key"], fields["entity"], fields["tags"],
		fields["value_headline"], fields["value"], fields["detail"],
	)
	return fields, searchText
}

func uniqueStrings(values []string) []string {
	result := make([]string, 0, len(values))
	seen := make(map[string]struct{})
	for _, value := range values {
		if _, ok := seen[value]; ok {
			continue
		}
		seen[value] = struct{}{}
		result = append(result, value)
	}
	return result
}

func stringsFromAny(values []any) []string {
	result := make([]string, 0, len(values))
	for _, value := range values {
		text := strings.TrimSpace(fmt.Sprint(value))
		if text != "" {
			result = append(result, text)
		}
	}
	return result
}

func mapFromAny(value any) map[string]any {
	if typed, ok := value.(map[string]any); ok {
		return typed
	}
	return map[string]any{}
}

func normalizeTermName(dimension, raw string) (string, error) {
	normalized := textindex.NormalizeValue(raw)
	if dimension == "entity" || dimension == "key" {
		if !termNameRE.MatchString(normalized) {
			return "", fmt.Errorf("%s name must be lowercase snake_case/kebab-case", dimension)
		}
		return normalized, nil
	}
	tag := textindex.NormalizeTag(raw)
	if tag == "" || len([]rune(tag)) > 64 {
		return "", errors.New("tag term must be 1-64 characters")
	}
	return tag, nil
}

type termRow struct {
	TermID         string
	DomainID       string
	Dimension      string
	Category       string
	CanonicalName  string
	NormalizedName string
	Aliases        []string
	Definition     string
	ValueFormat    string
	EnumValues     []string
	Examples       []string
	Status         string
	Version        int
	ProposedBy     string
	ProposedClient string
	CreatedAt      string
	UpdatedAt      string
	ReviewedBy     sql.NullString
	ReviewedAt     sql.NullString
	ReviewReason   string
	MergedInto     sql.NullString
}

func scanTermRow(scanner scanner) (termRow, error) {
	var row termRow
	var aliases, enumValues, examples, mergedInto sql.NullString
	err := scanner.Scan(&row.TermID, &row.DomainID, &row.Dimension, &row.Category,
		&row.CanonicalName, &row.NormalizedName, &aliases, &row.Definition, &row.ValueFormat,
		&enumValues, &examples, &row.Status, &row.Version, &row.ProposedBy, &row.ProposedClient,
		&row.CreatedAt, &row.UpdatedAt, &row.ReviewedBy, &row.ReviewedAt, &row.ReviewReason, &mergedInto)
	if err != nil {
		return row, err
	}
	row.Aliases = stringSlice(aliases)
	row.EnumValues = stringSlice(enumValues)
	row.Examples = stringSlice(examples)
	row.MergedInto = mergedInto
	return row, nil
}

func stringSlice(value sql.NullString) []string {
	if !value.Valid || strings.TrimSpace(value.String) == "" {
		return []string{}
	}
	var values []string
	if err := json.Unmarshal([]byte(value.String), &values); err != nil {
		return []string{}
	}
	return values
}

func (s *Store) termByAlias(domain, dimension, name string) (termRow, error) {
	row := s.db.QueryRow(`SELECT t.term_id, t.domain_id, t.dimension, t.category, t.canonical_name,
		t.normalized_name, t.aliases, t.definition, t.value_format, t.enum_values, t.examples,
		t.status, t.version, t.proposed_by, t.proposed_client, t.created_at, t.updated_at,
		t.reviewed_by, t.reviewed_at, t.review_reason, t.merged_into
		FROM vocab_terms t
		LEFT JOIN vocab_term_aliases a ON a.term_id = t.term_id
		WHERE t.domain_id = ? AND t.dimension = ?
		  AND (t.normalized_name = ? OR a.alias_norm = ?)
		ORDER BY CASE WHEN t.normalized_name = ? THEN 0 ELSE 1 END LIMIT 1`,
		domain, dimension, name, name, name)
	return scanTermRow(row)
}

func requiredTermError(domain, dimension, name, category string) *StoreError {
	suggested := map[string]any{"domain": domain, "dimension": dimension, "canonical_name": name}
	if dimension == "key" && strings.TrimSpace(category) != "" {
		suggested["category"] = category
	}
	return &StoreError{
		Code: "VOCABULARY_TERM_REQUIRED", Status: 422,
		Message: fmt.Sprintf("%s '%s' is not an ACTIVE term in domain '%s'.", dimension, name, domain),
		Details: map[string]any{
			"domain": domain, "dimension": dimension, "canonical_name": name,
			"suggested_tool":      "memory_propose_term",
			"suggested_arguments": suggested,
			"auto_register_hint": "manage_vocabulary/admin keys may pass auto_register_terms=true to register ACTIVE terms in one call.",
		},
	}
}

func (s *Store) resolveTerm(domain, dimension, raw, category string, autoRegister bool, identity WriteIdentity) (termRow, error) {
	name, err := normalizeTermName(dimension, raw)
	if err != nil {
		return termRow{}, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	row, err := s.termByAlias(domain, dimension, name)
	if errors.Is(err, sql.ErrNoRows) {
		if !autoRegister {
			return termRow{}, requiredTermError(domain, dimension, name, category)
		}
		status := "ACTIVE"
		if dimension == "key" {
			if _, ok := categories[category]; !ok {
				return termRow{}, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported category"}
			}
		}
		termID := newID("term_")
		timestamp := nowISO()
		_, err = s.db.Exec(`INSERT INTO vocab_terms
			(term_id, domain_id, dimension, category, canonical_name, normalized_name, aliases, definition,
			 value_format, enum_values, examples, status, version, proposed_by, proposed_client,
			 created_at, updated_at, reviewed_by, reviewed_at, review_reason)
			VALUES (?, ?, ?, ?, ?, ?, '[]', '', 'text', '[]', '[]', ?, 1, ?, ?, ?, ?, ?, ?, '')`,
			termID, domain, dimension, category, name, name, status, identity.ActorID, identity.ClientID,
			timestamp, timestamp, identity.ActorID, timestamp)
		if err != nil {
			return termRow{}, err
		}
		_, _ = s.db.Exec(`INSERT OR IGNORE INTO vocab_term_aliases(domain_id, dimension, alias, alias_norm, term_id)
			VALUES (?, ?, ?, ?, ?)`, domain, dimension, name, name, termID)
		s.bumpVocabulary()
		return s.termByAlias(domain, dimension, name)
	}
	if err != nil {
		return termRow{}, err
	}
	current := row
	if row.MergedInto.Valid {
		current, err = s.termByID(row.MergedInto.String)
		if err != nil {
			return termRow{}, err
		}
	}
	switch current.Status {
	case "ACTIVE":
		return current, nil
	case "PENDING":
		return termRow{}, &StoreError{
			Code: "VOCABULARY_TERM_PENDING", Status: 409,
			Message: fmt.Sprintf("%s '%s' is pending vocabulary review.", dimension, current.CanonicalName),
			Details: map[string]any{"domain": domain, "dimension": dimension, "term_id": current.TermID,
				"canonical_name": current.CanonicalName, "status": "PENDING"},
		}
	case "REJECTED":
		if !autoRegister {
			return termRow{}, requiredTermError(domain, dimension, name, category)
		}
		if _, err := s.db.Exec(`UPDATE vocab_terms SET status='ACTIVE', version=version+1, updated_at=?,
			reviewed_by=?, reviewed_at=? WHERE term_id=?`, nowISO(), identity.ActorID, nowISO(), current.TermID); err != nil {
			return termRow{}, err
		}
		s.bumpVocabulary()
		return s.termByID(current.TermID)
	case "DEPRECATED":
		return termRow{}, &StoreError{
			Code: "VOCABULARY_TERM_DEPRECATED", Status: 422,
			Message: fmt.Sprintf("%s '%s' is deprecated.", dimension, current.CanonicalName),
			Details: map[string]any{"domain": domain, "dimension": dimension, "term_id": current.TermID,
				"canonical_name": current.CanonicalName},
		}
	default:
		return termRow{}, requiredTermError(domain, dimension, name, category)
	}
}

func (s *Store) termByID(termID string) (termRow, error) {
	row := s.db.QueryRow(`SELECT term_id, domain_id, dimension, category, canonical_name,
		normalized_name, aliases, definition, value_format, enum_values, examples, status, version,
		proposed_by, proposed_client, created_at, updated_at, reviewed_by, reviewed_at, review_reason, merged_into
		FROM vocab_terms WHERE term_id = ?`, termID)
	return scanTermRow(row)
}

func (s *Store) bumpVocabulary() {
	_, _ = s.db.Exec(`INSERT INTO meta(key, value) VALUES ('vocabulary_version', '2')
		ON CONFLICT(key) DO UPDATE SET value = CAST(CAST(value AS INTEGER) + 1 AS TEXT)`)
}

func (s *Store) audit(identity WriteIdentity, action, resourceType, resourceID string, statusCode int, detail any) {
	_, _ = s.db.Exec(`INSERT INTO audit_log(created_at, actor_id, client_id, action, resource_type, resource_id,
		result, status_code, detail) VALUES (?, ?, ?, ?, ?, ?, 'success', ?, ?)`,
		nowISO(), identity.ActorID, identity.ClientID, action, resourceType, resourceID, statusCode, canonicalJSON(detail))
}

func validateValueFormat(term termRow, value string) error {
	switch term.ValueFormat {
	case "", "text":
		return nil
	case "json":
		var parsed any
		if err := json.Unmarshal([]byte(value), &parsed); err != nil {
			return &StoreError{Code: "VALUE_FORMAT_ERROR", Status: 422, Message: "value must be valid JSON"}
		}
	case "integer":
		var parsed int64
		if _, err := fmt.Sscan(value, &parsed); err != nil {
			return &StoreError{Code: "VALUE_FORMAT_ERROR", Status: 422, Message: "value must be an integer"}
		}
	case "number":
		var parsed float64
		if _, err := fmt.Sscan(value, &parsed); err != nil {
			return &StoreError{Code: "VALUE_FORMAT_ERROR", Status: 422, Message: "value must be a number"}
		}
	case "boolean":
		if value != "true" && value != "false" {
			return &StoreError{Code: "VALUE_FORMAT_ERROR", Status: 422, Message: "value must be true or false"}
		}
	case "enum":
		for _, item := range term.EnumValues {
			if item == value {
				return nil
			}
		}
		return &StoreError{Code: "VALUE_FORMAT_ERROR", Status: 422, Message: "value is not an allowed enum value"}
	case "date", "datetime":
		layout := "2006-01-02"
		if term.ValueFormat == "datetime" {
			layout = time.RFC3339
		}
		if _, err := time.Parse(layout, value); err != nil {
			return &StoreError{Code: "VALUE_FORMAT_ERROR", Status: 422, Message: "value has an invalid date format"}
		}
	}
	return nil
}

func (s *Store) ensureDomain(domain string, identity WriteIdentity, autoCreate bool) error {
	var status string
	err := s.db.QueryRow(`SELECT status FROM vocab_domains WHERE domain_id = ?`, domain).Scan(&status)
	if err == nil {
		if status == "ACTIVE" {
			return nil
		}
		return &StoreError{Code: "VOCABULARY_DOMAIN_NOT_ACTIVE", Status: 422,
			Message: fmt.Sprintf("vocabulary domain '%s' is not active", domain)}
	}
	if !errors.Is(err, sql.ErrNoRows) || !autoCreate {
		return &StoreError{Code: "VOCABULARY_DOMAIN_REQUIRED", Status: 422,
			Message: fmt.Sprintf("vocabulary domain '%s' must exist", domain)}
	}
	timestamp := nowISO()
	_, err = s.db.Exec(`INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
		VALUES (?, ?, ?, 'ACTIVE', ?, ?)`, domain, domain, "", timestamp, timestamp)
	if err != nil {
		return err
	}
	if err := s.seedCoreCloseoutTerms(domain, identity); err != nil {
		return err
	}
	s.bumpVocabulary()
	s.audit(identity, "vocab.domain.create", "vocab_domain", domain, 201, map[string]any{})
	return nil
}

func (s *Store) AddCandidate(request CandidateRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	domain, err := normalizeDomain(request.Domain)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	if request.Entity == "" || request.Key == "" || strings.TrimSpace(request.Value) == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "entity, key and value are required"}
	}
	if _, ok := categories[request.Category]; !ok {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported category"}
	}
	memoryType := strings.ToUpper(request.Type)
	if memoryType == "" {
		memoryType = "INFERENCE"
	}
	if _, ok := memoryTypes[memoryType]; !ok {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported memory type"}
	}
	if request.Confidence < 0 || request.Confidence > 1 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "confidence must be between 0 and 1"}
	}
	if request.Importance != nil && (*request.Importance < 0 || *request.Importance > 1) {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "importance must be between 0 and 1"}
	}
	if err := s.ensureDomain(domain, request.Identity, request.AutoRegister); err != nil {
		return nil, err
	}
	entityTerm, err := s.resolveTerm(domain, "entity", request.Entity, "", request.AutoRegister, request.Identity)
	if err != nil {
		return nil, err
	}
	keyTerm, err := s.resolveTerm(domain, "key", request.Key, request.Category, request.AutoRegister, request.Identity)
	if err != nil {
		return nil, err
	}
	if keyTerm.Category != request.Category {
		return nil, &StoreError{
			Code: "VOCABULARY_CATEGORY_MISMATCH", Status: 422,
			Message: fmt.Sprintf("key '%s' is bound to category '%s'", keyTerm.CanonicalName, keyTerm.Category),
			Details: map[string]any{"domain": domain, "key": keyTerm.CanonicalName,
				"bound_category": keyTerm.Category, "given_category": request.Category, "term_id": keyTerm.TermID},
		}
	}
	tags := make([]string, 0, len(request.Tags))
	for _, tag := range request.Tags {
		term, err := s.resolveTerm(domain, "tag", tag, "", true, request.Identity)
		if err != nil {
			return nil, err
		}
		tags = append(tags, term.CanonicalName)
	}
	tags = uniqueStrings(tags)
	isCloseout := entityTerm.CanonicalName == "task" && request.Category == "EVENTS" && keyTerm.CanonicalName == "task_closeout_log"
	if isCloseout {
		memoryType = "INFERENCE"
		tagTerm, err := s.resolveTerm(domain, "tag", "日志", "", true, request.Identity)
		if err != nil {
			return nil, err
		}
		tags = uniqueStrings(append(tags, tagTerm.CanonicalName))
	}
	value := strings.TrimSpace(request.Value)
	if err := validateValueFormat(keyTerm, value); err != nil {
		return nil, err
	}
	for _, sourceID := range request.SourceIDs {
		var found int
		if err := s.db.QueryRow(`SELECT 1 FROM sources WHERE source_id = ?`, sourceID).Scan(&found); err != nil {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unknown source_id: " + sourceID}
		}
	}
	if memoryType == "FACT" && request.Confidence < 0.95 {
		memoryType = "INFERENCE"
	}
	detail := map[string]any{}
	for key, item := range request.Detail {
		detail[key] = item
	}
	sourceSnapshot := map[string]any{
		"domain": domain, "entity": entityTerm.CanonicalName, "category": request.Category,
		"key": keyTerm.CanonicalName, "value": value, "type": memoryType, "detail": detail,
		"source_ids": request.SourceIDs, "tags": tags, "confidence": request.Confidence,
		"importance": request.Importance, "reason": request.Reason,
	}
	sourceID, err := s.createSource(SourceRequest{
		Domain: domain, Kind: "message", Title: "Candidate: " + keyTerm.CanonicalName,
		Content: canonicalJSON(sourceSnapshot), Metadata: map[string]any{"candidate": true},
		Identity: request.Identity,
	})
	if err != nil {
		return nil, err
	}
	sourceIDs := uniqueStrings(append(append([]string{}, request.SourceIDs...), sourceID))
	existingRows, err := s.listActiveByIdentity(domain, entityTerm.CanonicalName, request.Category, keyTerm.CanonicalName)
	if err != nil {
		return nil, err
	}
	if isCloseout {
		return s.appendCloseout(existingRows, domain, entityTerm.CanonicalName, request.Category,
			keyTerm.CanonicalName, value, memoryType, detail, sourceIDs, tags, request, sourceID)
	}
	if len(existingRows) > 0 {
		current := existingRows[0]
		if textindex.NormalizeValue(fmt.Sprint(current["value"])) == textindex.NormalizeValue(value) {
			mergedDetail := map[string]any{}
			for key, item := range mapFromAny(current["detail"]) {
				mergedDetail[key] = item
			}
			for key, item := range detail {
				mergedDetail[key] = item
			}
			updated, err := s.UpdateMemory(fmt.Sprint(current["memory_id"]), MemoryUpdate{
				Detail: mergedDetail, HasDetail: true, Importance: request.Importance,
				Tags: uniqueStrings(append(stringValueSlice(current["tags"]), tags...)), HasTags: true,
				SourceIDs: sourceIDs, HasSources: true, Event: "MERGE_SOURCE",
				Reason: "Duplicate candidate merged: " + request.Reason, Identity: request.Identity,
			})
			if err != nil {
				return nil, err
			}
			updated["candidate_status"] = "DUPLICATE_MERGED"
			updated["merged_source_id"] = sourceID
			return updated, nil
		}
		stronger := memoryTypeRank[memoryType] > memoryTypeRank[fmt.Sprint(current["type"])] ||
			(memoryTypeRank[memoryType] == memoryTypeRank[fmt.Sprint(current["type"])] &&
				request.Confidence >= floatValue(current["confidence"]))
		memoryID := fmt.Sprint(current["memory_id"])
		if request.Supersedes != "" && request.Supersedes != memoryID {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422,
				Message: "supersedes must reference the active memory with the same identity"}
		}
		if request.Supersedes != "" || stronger {
			oldDetail := mapFromAny(current["detail"])
			mergedDetail := map[string]any{}
			for key, item := range oldDetail {
				mergedDetail[key] = item
			}
			for key, item := range detail {
				mergedDetail[key] = item
			}
			mergedDetail["superseded_version"] = current["version"]
			updated, err := s.UpdateMemory(memoryID, MemoryUpdate{
				Value: &value, Detail: mergedDetail, HasDetail: true, Confidence: &request.Confidence,
				Importance: request.Importance,
				Tags:       uniqueStrings(append(stringValueSlice(current["tags"]), tags...)), HasTags: true,
				SourceIDs: sourceIDs, HasSources: true, Event: "SUPERSEDE",
				Reason: "Auto-superseded by stronger candidate: " + request.Reason, Identity: request.Identity,
			})
			if err != nil {
				return nil, err
			}
			updated["candidate_status"] = "AUTO_UPDATED"
			updated["merged_source_id"] = sourceID
			updated["previous_version"] = current["version"]
			updated["previous_value"] = current["value"]
			return updated, nil
		}
		conflict, err := s.CreateConflict(ConflictRequest{
			MemoryID: memoryID, ProposedValue: value, ProposedDetail: detail,
			ProposedSources: sourceIDs, Reason: request.Reason, Identity: request.Identity,
		})
		if err != nil {
			return nil, err
		}
		return map[string]any{
			"status": "CONFLICT", "candidate_status": "CONFLICT_CREATED",
			"memory_id": memoryID, "source_id": sourceID, "conflict": conflict,
		}, nil
	}
	importance := mathMin(0.7, request.Confidence)
	if request.Importance != nil {
		importance = *request.Importance
	}
	created, err := s.addMemory(domain, entityTerm.CanonicalName, request.Category, keyTerm.CanonicalName,
		value, memoryType, "ACTIVE", request.Confidence, importance, detail, sourceIDs, tags, request.Identity)
	if err != nil {
		return nil, err
	}
	created["candidate_status"] = "CREATED"
	created["merged_source_id"] = sourceID
	return created, nil
}

func floatValue(value any) float64 {
	switch typed := value.(type) {
	case float64:
		return typed
	case int:
		return float64(typed)
	default:
		return 0
	}
}

func mathMin(left, right float64) float64 {
	if left < right {
		return left
	}
	return right
}

func stringValueSlice(value any) []string {
	switch typed := value.(type) {
	case []string:
		return append([]string{}, typed...)
	case []any:
		return stringsFromAny(typed)
	default:
		return []string{}
	}
}

func (s *Store) listActiveByIdentity(domain, entity, category, key string) ([]map[string]any, error) {
	rows, err := s.db.Query(`SELECT `+memoryColumns+` FROM memories
		WHERE status='ACTIVE' AND domain=? AND lower(entity)=lower(?) AND category=? AND lower(key)=lower(?)
		ORDER BY updated_at DESC`, domain, entity, category, key)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		payload, err := memoryPayload(rows, true)
		if err != nil {
			return nil, err
		}
		result = append(result, payload)
	}
	return result, rows.Err()
}

func (s *Store) createSource(request SourceRequest) (string, error) {
	domain, err := normalizeDomain(request.Domain)
	if err != nil {
		return "", err
	}
	sourceID := newID("src_")
	timestamp := request.CapturedAt
	if timestamp == "" {
		timestamp = nowISO()
	}
	kind := request.Kind
	if kind == "" {
		kind = "message"
	}
	contentSum := sha256.Sum256([]byte(request.Content))
	_, err = s.db.Exec(`INSERT INTO sources(source_id, domain, kind, title, client_id, actor_id,
		captured_at, redacted, content, content_sha256, metadata)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		sourceID, domain, kind, request.Title, request.Identity.ClientID, request.Identity.ActorID,
		timestamp, boolToInt(request.Redacted), request.Content, hex.EncodeToString(contentSum[:]),
		canonicalJSON(request.Metadata))
	if err != nil {
		return "", err
	}
	return sourceID, nil
}

func boolToInt(value bool) int {
	if value {
		return 1
	}
	return 0
}

func (s *Store) addMemory(domain, entity, category, key, value, memoryType, status string,
	confidence, importance float64, detail map[string]any, sourceIDs, tags []string, identity WriteIdentity) (map[string]any, error) {
	memoryID := newID("mem_")
	timestamp := nowISO()
	compact := fmt.Sprintf("[%s/%s] %s: %s", category, memoryType, key, textindex.Excerpt(value, 120))
	searchFields, searchText := memorySearchFields(entity, key, value, detail, tags)
	headline := stableHeadline(value)
	summary := stableSummary(value)
	snapshot := map[string]any{
		"memory_id": memoryID, "domain": domain, "entity": entity, "category": category,
		"key": key, "value": value, "type": memoryType, "status": status,
		"confidence": confidence, "importance": importance, "importance_base": importance,
		"auto_delta": 0.0, "importance_updated_at": timestamp, "created_at": timestamp,
		"updated_at": timestamp, "source_ids": sourceIDs, "tags": tags, "detail": detail, "version": 1,
	}
	semanticHash := checksumPayload(snapshot)
	_, err := s.db.Exec(`INSERT INTO memories
		(memory_id, domain, entity, category, key, value, value_norm, type, status, confidence,
		 importance, importance_base, auto_delta, importance_updated_at, created_at, updated_at,
		 source_ids, tags, version, checksum, compact_text, headline, summary, detail_json,
		 search_text, search_key, search_entity, search_tags, search_value_headline,
		 search_value, search_detail, semantic_hash, semantic_version)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?,
		 ?, ?, ?, ?, ?, ?, ?, ?, 1)`,
		memoryID, domain, entity, category, key, value, textindex.NormalizeValue(value), memoryType,
		status, confidence, importance, importance, timestamp, timestamp, timestamp,
		canonicalJSON(sourceIDs), canonicalJSON(tags), checksumPayload(snapshot), compact,
		headline, summary, canonicalJSON(detail), searchText, searchFields["key"],
		searchFields["entity"], searchFields["tags"], searchFields["value_headline"],
		searchFields["value"], searchFields["detail"], semanticHash)
	if err != nil {
		return nil, err
	}
	if err := s.insertVersion(memoryID, 1, "ADD", "Initial memory", snapshot, identity); err != nil {
		return nil, err
	}
	s.audit(identity, "memory.add", "memory", memoryID, 201, map[string]any{})
	return s.GetMemory(memoryID, true)
}

func (s *Store) insertVersion(memoryID string, version int, event, reason string, snapshot map[string]any, identity WriteIdentity) error {
	_, err := s.db.Exec(`INSERT INTO versions(version_id, memory_id, version, event, reason, snapshot,
		snapshot_sha256, created_at, actor_id, client_id)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		newID("ver_"), memoryID, version, event, reason, canonicalJSON(snapshot),
		checksumPayload(snapshot), nowISO(), identity.ActorID, identity.ClientID)
	return err
}

func (s *Store) UpdateMemory(memoryID string, update MemoryUpdate) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	current, err := s.GetMemory(memoryID, true)
	if err != nil {
		return nil, err
	}
	if update.Status != nil {
		if _, ok := statuses[*update.Status]; !ok {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported status"}
		}
	}
	if update.Confidence != nil && (*update.Confidence < 0 || *update.Confidence > 1) {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "confidence must be between 0 and 1"}
	}
	if update.Importance != nil && (*update.Importance < 0 || *update.Importance > 1) {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "importance must be between 0 and 1"}
	}
	domain := fmt.Sprint(current["domain"])
	value := fmt.Sprint(current["value"])
	if update.Value != nil {
		value = strings.TrimSpace(*update.Value)
	}
	if value == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "value must not be empty"}
	}
	detail := mapFromAny(current["detail"])
	if update.HasDetail {
		detail = update.Detail
	}
	tags := stringValueSlice(current["tags"])
	if update.HasTags {
		cleaned := make([]string, 0, len(update.Tags))
		for _, tag := range update.Tags {
			term, err := s.resolveTerm(domain, "tag", tag, "", true, update.Identity)
			if err != nil {
				return nil, err
			}
			cleaned = append(cleaned, term.CanonicalName)
		}
		tags = uniqueStrings(cleaned)
	}
	sourceIDs := stringValueSlice(current["source_ids"])
	if update.HasSources {
		sourceIDs = uniqueStrings(update.SourceIDs)
		for _, sourceID := range sourceIDs {
			var found int
			if err := s.db.QueryRow(`SELECT 1 FROM sources WHERE source_id = ?`, sourceID).Scan(&found); err != nil {
				return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unknown source_id: " + sourceID}
			}
		}
	}
	status := fmt.Sprint(current["status"])
	if update.Status != nil {
		status = *update.Status
	}
	confidence := floatValue(current["confidence"])
	if update.Confidence != nil {
		confidence = *update.Confidence
	}
	importance := floatValue(current["importance"])
	importanceBase := floatValue(current["importance_base"])
	autoDelta := floatValue(current["auto_delta"])
	importanceUpdatedAt := fmt.Sprint(current["importance_updated_at"])
	if update.Importance != nil {
		importance = *update.Importance
		importanceBase = *update.Importance
		autoDelta = 0
		importanceUpdatedAt = nowISO()
	}
	version := intValue(current["version"]) + 1
	updatedAt := nowISO()
	snapshot := map[string]any{
		"memory_id": memoryID, "domain": domain, "entity": current["entity"],
		"category": current["category"], "key": current["key"], "value": value,
		"type": current["type"], "status": status, "confidence": confidence,
		"importance": importance, "importance_base": importanceBase, "auto_delta": autoDelta,
		"importance_updated_at": importanceUpdatedAt, "created_at": current["created_at"],
		"updated_at": updatedAt, "valid_from": current["valid_from"], "valid_until": current["valid_until"],
		"source_ids": sourceIDs, "tags": tags, "detail": detail, "version": version,
	}
	compact := fmt.Sprintf("[%s/%s] %s: %s", snapshot["category"], snapshot["type"], snapshot["key"], textindex.Excerpt(value, 120))
	searchFields, searchText := memorySearchFields(fmt.Sprint(snapshot["entity"]), fmt.Sprint(snapshot["key"]), value, detail, tags)
	headline := stableHeadline(value)
	summary := stableSummary(value)
	snapshot["headline"] = headline
	snapshot["summary"] = summary
	semanticHash := checksumPayload(snapshot)
	result, err := s.db.Exec(`UPDATE memories SET value=?, value_norm=?, status=?, confidence=?, source_ids=?, tags=?,
		version=?, importance=?, importance_base=?, auto_delta=?, importance_updated_at=?, checksum=?,
		updated_at=?, compact_text=?, detail_json=?, search_text=?, headline=?, summary=?,
		search_key=?, search_entity=?, search_tags=?, search_value_headline=?, search_value=?,
		search_detail=?, semantic_hash=? WHERE memory_id=? AND version=?`,
		value, textindex.NormalizeValue(value), status, confidence, canonicalJSON(sourceIDs), canonicalJSON(tags),
		version, importance, importanceBase, autoDelta, importanceUpdatedAt, checksumPayload(snapshot),
		updatedAt, compact, canonicalJSON(detail), searchText, headline, summary,
		searchFields["key"], searchFields["entity"], searchFields["tags"],
		searchFields["value_headline"], searchFields["value"], searchFields["detail"],
		semanticHash, memoryID, version-1)
	if err != nil {
		return nil, err
	}
	rows, err := result.RowsAffected()
	if err != nil || rows != 1 {
		return nil, &StoreError{Code: "CONFLICT", Status: 409, Message: "memory was changed concurrently"}
	}
	event := update.Event
	if event == "" {
		event = "UPDATE"
	}
	if err := s.insertVersion(memoryID, version, event, update.Reason, snapshot, update.Identity); err != nil {
		return nil, err
	}
	s.audit(update.Identity, "memory.update", "memory", memoryID, 200, map[string]any{"version": version, "reason": update.Reason})
	return s.GetMemory(memoryID, true)
}

func intValue(value any) int {
	switch typed := value.(type) {
	case int:
		return typed
	case float64:
		return int(typed)
	default:
		return 0
	}
}

func (s *Store) appendCloseout(existing []map[string]any, domain, entity, category, key, value, memoryType string,
	detail map[string]any, sourceIDs, tags []string, request CandidateRequest, sourceID string) (map[string]any, error) {
	contentHash := checksumPayload(map[string]any{"value": strings.TrimSpace(value), "detail": detail})
	idempotencyKey := strings.TrimSpace(request.IdempotencyKey)
	if idempotencyKey != "" {
		var replayEntryID, replayMemoryID, replayDomain, replayLoggedAt, replayContentHash string
		var replayIndex, replayLogVersion int
		var replayWorkspacePath, replayWorkspaceKey sql.NullString
		err := s.db.QueryRow(`SELECT entry_id, memory_id, domain, entry_index, log_version,
			logged_at, content_sha256, workspace_path, workspace_key
			FROM closeout_entries WHERE domain = ? AND idempotency_key = ? LIMIT 1`,
			domain, idempotencyKey).Scan(
			&replayEntryID, &replayMemoryID, &replayDomain, &replayIndex, &replayLogVersion,
			&replayLoggedAt, &replayContentHash, &replayWorkspacePath, &replayWorkspaceKey,
		)
		if err == nil {
			if replayContentHash != "" && replayContentHash != contentHash {
				return nil, &StoreError{
					Code: "IDEMPOTENCY_CONFLICT", Status: 409,
					Message: "The idempotency_key was already used with different closeout content.",
				}
			}
			memory, err := s.GetMemory(replayMemoryID, true)
			if err != nil {
				return nil, err
			}
			memory["candidate_status"] = "IDEMPOTENT_REPLAY"
			memory["log_entry_count"] = intValue(mapFromAny(memory["detail"])["entry_count"])
			memory["closeout"] = map[string]any{
				"entry_id": replayEntryID, "domain": replayDomain, "memory_id": replayMemoryID,
				"entry_index": replayIndex, "entry_count": memory["log_entry_count"],
				"log_version": replayLogVersion, "logged_at": replayLoggedAt,
				"workspace_path": nullableString(replayWorkspacePath),
				"workspace_key":  nullableString(replayWorkspaceKey),
			}
			return memory, nil
		}
		if !errors.Is(err, sql.ErrNoRows) {
			return nil, err
		}
	}
	loggedAt := nowISO()
	entry := map[string]any{
		"entry_id": newID("log_"), "domain": domain, "logged_at": loggedAt,
		"value": value, "detail": detail, "type": memoryType, "client_id": request.Identity.ClientID,
		"source_id": sourceID, "workspace_path": request.WorkspacePath,
		"workspace_key": request.WorkspaceKey, "content_sha256": contentHash,
	}
	var storedIdempotency any
	if idempotencyKey != "" {
		entry["idempotency_key"] = idempotencyKey
		storedIdempotency = idempotencyKey
	}
	if len(existing) > 0 {
		current := existing[0]
		var maxIndex sql.NullInt64
		if err := s.db.QueryRow(
			`SELECT COALESCE(MAX(entry_index), 0) FROM closeout_entries WHERE memory_id = ?`,
			fmt.Sprint(current["memory_id"]),
		).Scan(&maxIndex); err != nil {
			return nil, err
		}
		entryIndex := int(maxIndex.Int64) + 1
		version := intValue(current["version"]) + 1
		entry["log_version"] = version
		headDetail := map[string]any{
			"log_type": "task_closeout", "entry_count": entryIndex,
			"latest_entry_id": entry["entry_id"], "last_logged_at": loggedAt,
			"latest_summary": stableSummary(value),
		}
		updated, err := s.UpdateMemory(fmt.Sprint(current["memory_id"]), MemoryUpdate{
			Value: &value, Detail: headDetail, HasDetail: true,
			Confidence: &request.Confidence,
			Tags:       uniqueStrings(append(stringValueSlice(current["tags"]), tags...)), HasTags: true,
			SourceIDs: uniqueStrings(append(stringValueSlice(current["source_ids"]), sourceIDs...)), HasSources: true,
			Event: "APPEND", Reason: "Task closeout log append: " + request.Reason, Identity: request.Identity,
		})
		if err != nil {
			return nil, err
		}
		if err := s.saveCloseoutEntry(fmt.Sprint(current["memory_id"]), domain, entryIndex, entry, storedIdempotency); err != nil {
			return nil, err
		}
		updated["candidate_status"] = "APPENDED"
		updated["merged_source_id"] = sourceID
		updated["log_entry_count"] = entryIndex
		updated["closeout"] = map[string]any{
			"entry_id": entry["entry_id"], "domain": domain, "memory_id": current["memory_id"],
			"entry_index": entryIndex, "entry_count": entryIndex, "log_version": version,
			"logged_at": loggedAt, "workspace_path": request.WorkspacePath,
			"workspace_key": request.WorkspaceKey,
		}
		return updated, nil
	}
	entry["log_version"] = 1
	closeoutDetail := map[string]any{
		"log_type": "task_closeout", "entry_count": 1,
		"latest_entry_id": entry["entry_id"], "last_logged_at": loggedAt,
		"latest_summary": stableSummary(value),
	}
	importance := mathMin(0.45, request.Confidence)
	created, err := s.addMemory(domain, entity, category, key, value, "INFERENCE", "ACTIVE",
		request.Confidence, importance, closeoutDetail, sourceIDs, tags, request.Identity)
	if err != nil {
		return nil, err
	}
	if err := s.saveCloseoutEntry(fmt.Sprint(created["memory_id"]), domain, 1, entry, storedIdempotency); err != nil {
		return nil, err
	}
	created["candidate_status"] = "CREATED"
	created["merged_source_id"] = sourceID
	created["log_entry_count"] = 1
	created["closeout"] = map[string]any{
		"entry_id": entry["entry_id"], "domain": domain, "memory_id": created["memory_id"],
		"entry_index": 1, "entry_count": 1, "log_version": 1,
		"logged_at": loggedAt, "workspace_path": request.WorkspacePath,
		"workspace_key": request.WorkspaceKey,
	}
	return created, nil
}

func (s *Store) saveCloseoutEntry(memoryID, domain string, entryIndex int, entry map[string]any, idempotency any) error {
	value := fmt.Sprint(entry["value"])
	detail := entry["detail"]
	contentHash := fmt.Sprint(entry["content_sha256"])
	searchText := textindex.BuildIndexText(value, detail)
	_, err := s.db.Exec(`INSERT INTO closeout_entries(entry_id, memory_id, domain, entry_index, logged_at,
		value, detail_json, type, client_id, source_id, workspace_path, workspace_key, log_version,
		idempotency_key, content_sha256, search_text, created_at)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
		fmt.Sprint(entry["entry_id"]), memoryID, domain, entryIndex, fmt.Sprint(entry["logged_at"]),
		value, canonicalJSON(detail), fmt.Sprint(entry["type"]),
		fmt.Sprint(entry["client_id"]), fmt.Sprint(entry["source_id"]), entry["workspace_path"],
		entry["workspace_key"], entry["log_version"], idempotency, contentHash,
		searchText, nowISO())
	if err != nil {
		return err
	}
	_, err = s.db.Exec(
		`INSERT INTO closeout_entries_fts(entry_id, search_text) VALUES (?, ?)`,
		fmt.Sprint(entry["entry_id"]), searchText,
	)
	return err
}

func (s *Store) CreateConflict(request ConflictRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	if request.ProposedValue == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "proposed_value is required"}
	}
	if _, err := s.GetMemory(request.MemoryID, false); err != nil {
		return nil, err
	}
	conflictID := newID("conf_")
	_, err := s.db.Exec(`INSERT INTO conflicts(conflict_id, memory_id, proposed_value, proposed_detail,
		proposed_sources, reason, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 'OPEN', ?)`,
		conflictID, request.MemoryID, request.ProposedValue, canonicalJSON(request.ProposedDetail),
		canonicalJSON(request.ProposedSources), request.Reason, nowISO())
	if err != nil {
		return nil, err
	}
	s.audit(request.Identity, "conflict.create", "conflict", conflictID, 201, map[string]any{"memory_id": request.MemoryID})
	return s.GetConflict(conflictID)
}

func (s *Store) GetConflict(conflictID string) (map[string]any, error) {
	row := s.db.QueryRow(`SELECT conflict_id, memory_id, proposed_value, proposed_detail, proposed_sources,
		reason, status, created_at, resolved_at, resolved_by, resolution FROM conflicts WHERE conflict_id=?`, conflictID)
	var id, memoryID, proposedValue, detailJSON, sourcesJSON, reason, status, createdAt string
	var resolvedAt, resolvedBy, resolution sql.NullString
	if err := row.Scan(&id, &memoryID, &proposedValue, &detailJSON, &sourcesJSON, &reason, &status,
		&createdAt, &resolvedAt, &resolvedBy, &resolution); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	return map[string]any{
		"conflict_id": id, "memory_id": memoryID, "proposed_value": proposedValue,
		"proposed_detail":  loadJSON(sql.NullString{String: detailJSON, Valid: true}, map[string]any{}),
		"proposed_sources": loadJSON(sql.NullString{String: sourcesJSON, Valid: true}, []any{}),
		"reason":           reason, "status": status, "created_at": createdAt,
		"resolved_at": nullableString(resolvedAt), "resolved_by": nullableString(resolvedBy),
		"resolution": nullableString(resolution),
	}, nil
}

func (s *Store) ResolveConflict(conflictID, resolution string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	conflict, err := s.GetConflict(conflictID)
	if err != nil {
		return nil, err
	}
	if fmt.Sprint(conflict["status"]) != "OPEN" {
		return nil, &StoreError{Code: "CONFLICT", Status: 409, Message: "conflict is already resolved"}
	}
	if resolution != "accept" && resolution != "reject" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "resolution must be accept or reject"}
	}
	var applied map[string]any
	if resolution == "accept" {
		value := fmt.Sprint(conflict["proposed_value"])
		current, err := s.GetMemory(fmt.Sprint(conflict["memory_id"]), true)
		if err != nil {
			return nil, err
		}
		detail := mapFromAny(current["detail"])
		for key, item := range mapFromAny(conflict["proposed_detail"]) {
			detail[key] = item
		}
		applied, err = s.UpdateMemory(fmt.Sprint(conflict["memory_id"]), MemoryUpdate{
			Value: &value, Detail: detail, HasDetail: true,
			SourceIDs: uniqueStrings(append(stringValueSlice(current["source_ids"]),
				stringValueSlice(conflict["proposed_sources"])...)),
			HasSources: true, Event: "CONFLICT_ACCEPT",
			Reason: fmt.Sprintf("Conflict %s accepted", conflictID), Identity: identity,
		})
		if err != nil {
			return nil, err
		}
	}
	status := "RESOLVED"
	if resolution == "reject" {
		status = "REJECTED"
	}
	_, err = s.db.Exec(`UPDATE conflicts SET status=?, resolved_at=?, resolved_by=?, resolution=? WHERE conflict_id=?`,
		status, nowISO(), identity.ActorID, resolution, conflictID)
	if err != nil {
		return nil, err
	}
	s.audit(identity, "conflict.resolve", "conflict", conflictID, 200, map[string]any{"resolution": resolution})
	result, err := s.GetConflict(conflictID)
	if err == nil && applied != nil {
		result["applied_memory"] = applied
	}
	return result, err
}

func (s *Store) RestoreVersion(memoryID string, version int, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	var snapshotJSON string
	if err := s.db.QueryRow(`SELECT snapshot FROM versions WHERE memory_id=? AND version=?`, memoryID, version).Scan(&snapshotJSON); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	var snapshot map[string]any
	if err := json.Unmarshal([]byte(snapshotJSON), &snapshot); err != nil {
		return nil, err
	}
	value := fmt.Sprint(snapshot["value"])
	return s.UpdateMemory(memoryID, MemoryUpdate{
		Value: &value, Detail: mapFromAny(snapshot["detail"]), HasDetail: true,
		Status:     stringPtr(fmt.Sprint(snapshot["status"])),
		Confidence: floatPtr(floatValue(snapshot["confidence"])),
		Importance: floatPtr(floatValue(snapshot["importance_base"])),
		Tags:       stringValueSlice(snapshot["tags"]), HasTags: true,
		SourceIDs: stringValueSlice(snapshot["source_ids"]), HasSources: true,
		Event: "RESTORE", Reason: fmt.Sprintf("Restored version %d", version), Identity: identity,
	})
}

func stringPtr(value string) *string  { return &value }
func floatPtr(value float64) *float64 { return &value }

func (s *Store) ReclassifyMemory(memoryID, domain, entity, category, key, memoryType, reason string,
	autoRegister bool, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	current, err := s.GetMemory(memoryID, true)
	if err != nil {
		return nil, err
	}
	targetDomain, err := normalizeDomain(domain)
	if err != nil {
		return nil, err
	}
	targetCategory := strings.ToUpper(category)
	if _, ok := categories[targetCategory]; !ok {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported category"}
	}
	targetType := strings.ToUpper(memoryType)
	if _, ok := memoryTypes[targetType]; !ok {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported memory type"}
	}
	if err := s.ensureDomain(targetDomain, identity, autoRegister); err != nil {
		return nil, err
	}
	entityTerm, err := s.resolveTerm(targetDomain, "entity", entity, "", autoRegister, identity)
	if err != nil {
		return nil, err
	}
	keyTerm, err := s.resolveTerm(targetDomain, "key", key, targetCategory, autoRegister, identity)
	if err != nil {
		return nil, err
	}
	if keyTerm.Category != targetCategory {
		return nil, &StoreError{Code: "VOCABULARY_CATEGORY_MISMATCH", Status: 422,
			Message: "key is bound to a different category"}
	}
	value := fmt.Sprint(current["value"])
	if err := validateValueFormat(keyTerm, value); err != nil {
		return nil, err
	}
	tags := stringValueSlice(current["tags"])
	cleanedTags := make([]string, 0, len(tags))
	for _, tag := range tags {
		term, err := s.resolveTerm(targetDomain, "tag", tag, "", true, identity)
		if err != nil {
			return nil, err
		}
		cleanedTags = append(cleanedTags, term.CanonicalName)
	}
	version := intValue(current["version"]) + 1
	updatedAt := nowISO()
	detail := mapFromAny(current["detail"])
	snapshot := map[string]any{
		"memory_id": memoryID, "domain": targetDomain, "entity": entityTerm.CanonicalName,
		"category": targetCategory, "key": keyTerm.CanonicalName, "value": value,
		"type": targetType, "status": current["status"], "confidence": current["confidence"],
		"importance": current["importance"], "importance_base": current["importance_base"],
		"auto_delta": current["auto_delta"], "importance_updated_at": current["importance_updated_at"],
		"created_at": current["created_at"], "updated_at": updatedAt,
		"valid_from": current["valid_from"], "valid_until": current["valid_until"],
		"source_ids": current["source_ids"], "tags": uniqueStrings(cleanedTags),
		"detail": detail, "version": version,
	}
	compact := fmt.Sprintf("[%s/%s] %s: %s", targetCategory, targetType, keyTerm.CanonicalName, textindex.Excerpt(value, 120))
	searchFields, searchText := memorySearchFields(entityTerm.CanonicalName, keyTerm.CanonicalName, value, detail, stringValueSlice(snapshot["tags"]))
	headline := stableHeadline(value)
	summary := stableSummary(value)
	snapshot["headline"] = headline
	snapshot["summary"] = summary
	semanticHash := checksumPayload(snapshot)
	if fmt.Sprint(current["status"]) == "ACTIVE" {
		existing, err := s.listActiveByIdentity(targetDomain, entityTerm.CanonicalName, targetCategory, keyTerm.CanonicalName)
		if err != nil {
			return nil, err
		}
		for _, row := range existing {
			if fmt.Sprint(row["memory_id"]) != memoryID {
				return nil, &StoreError{
					Code: "IDENTITY_CONFLICT", Status: 409,
					Message: "Reclassifying this memory would create a duplicate ACTIVE identity.",
					Details: map[string]any{
						"existing_memory_id": row["memory_id"], "domain": targetDomain,
						"entity": entityTerm.CanonicalName, "category": targetCategory,
						"key": keyTerm.CanonicalName,
					},
				}
			}
		}
	}
	_, err = s.db.Exec(`UPDATE memories SET domain=?, entity=?, category=?, key=?, type=?, tags=?, version=?,
		checksum=?, updated_at=?, compact_text=?, detail_json=?, search_text=?, headline=?, summary=?,
		search_key=?, search_entity=?, search_tags=?, search_value_headline=?, search_value=?,
		search_detail=?, semantic_hash=? WHERE memory_id=? AND version=?`,
		targetDomain, entityTerm.CanonicalName, targetCategory, keyTerm.CanonicalName, targetType,
		canonicalJSON(snapshot["tags"]), version, checksumPayload(snapshot), updatedAt, compact,
		canonicalJSON(detail), searchText, headline, summary, searchFields["key"],
		searchFields["entity"], searchFields["tags"], searchFields["value_headline"],
		searchFields["value"], searchFields["detail"], semanticHash, memoryID, version-1)
	if err != nil {
		return nil, err
	}
	if err := s.insertVersion(memoryID, version, "RECLASSIFY", reason, snapshot, identity); err != nil {
		return nil, err
	}
	s.audit(identity, "memory.reclassify", "memory", memoryID, 200, map[string]any{"version": version, "reason": reason})
	return s.GetMemory(memoryID, true)
}

func (s *Store) DeleteMemory(memoryID string, hard bool, reason string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	current, err := s.GetMemory(memoryID, true)
	if err != nil {
		return nil, err
	}
	if !hard {
		result, err := s.UpdateMemory(memoryID, MemoryUpdate{
			Status: stringPtr("DELETED"), Event: "DELETE",
			Reason: reasonOr(reason, "Administrative delete"), Identity: identity,
		})
		if err != nil {
			return nil, err
		}
		result["deleted"] = true
		result["hard"] = false
		return result, nil
	}
	_, err = s.db.Exec(`DELETE FROM memories WHERE memory_id=?`, memoryID)
	if err != nil {
		return nil, err
	}
	s.audit(identity, "memory.purge", "memory", memoryID, 200, map[string]any{"reason": reason})
	return map[string]any{"deleted": true, "hard": true, "memory_id": memoryID, "reason": reason,
		"previous_domain": current["domain"]}, nil
}

func reasonOr(value, fallback string) string {
	if strings.TrimSpace(value) == "" {
		return fallback
	}
	return value
}

func (s *Store) ProposeTerm(request TermRequest) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	domain, err := normalizeDomain(request.Domain)
	if err != nil {
		return nil, err
	}
	dimension := strings.ToLower(request.Dimension)
	if dimension != "entity" && dimension != "key" && dimension != "tag" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "dimension must be entity, key or tag"}
	}
	name, err := normalizeTermName(dimension, request.CanonicalName)
	if err != nil {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: err.Error()}
	}
	category := strings.ToUpper(request.Category)
	if dimension == "key" {
		if _, ok := categories[category]; !ok {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "category is required for key terms"}
		}
	}
	format := strings.ToLower(request.ValueFormat)
	if format == "" {
		format = "text"
	}
	if _, ok := valueFormats[format]; !ok {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported value_format"}
	}
	if request.AutoApprove {
		if err := s.ensureDomain(domain, request.Identity, true); err != nil {
			return nil, err
		}
	} else {
		var status string
		err := s.db.QueryRow(`SELECT status FROM vocab_domains WHERE domain_id=?`, domain).Scan(&status)
		if errors.Is(err, sql.ErrNoRows) {
			if strings.TrimSpace(request.DomainName) == "" && strings.TrimSpace(request.DomainDescription) == "" {
				return nil, &StoreError{
					Code: "VOCABULARY_DOMAIN_REQUIRED", Status: 422,
					Message: fmt.Sprintf("vocabulary domain '%s' does not exist", domain),
					Details: map[string]any{"domain": domain, "suggested_tool": "memory_propose_term",
						"suggested_arguments": map[string]any{"domain": domain, "domain_name": domain,
							"domain_description": request.DomainDescription}},
				}
			}
			timestamp := nowISO()
			_, err = s.db.Exec(`INSERT INTO vocab_domains(domain_id, name, description, status, created_at, updated_at)
				VALUES (?, ?, ?, 'PENDING', ?, ?)`, domain, request.DomainName, request.DomainDescription, timestamp, timestamp)
			if err != nil {
				return nil, err
			}
		} else if err != nil {
			return nil, err
		} else if status != "ACTIVE" && status != "PENDING" {
			return nil, &StoreError{Code: "VOCABULARY_DOMAIN_NOT_ACTIVE", Status: 422, Message: "vocabulary domain is not active"}
		}
	}
	aliases := make([]string, 0, len(request.Aliases))
	for _, alias := range request.Aliases {
		normalizedAlias, err := normalizeTermName(dimension, alias)
		if err == nil && normalizedAlias != name {
			aliases = append(aliases, normalizedAlias)
		}
	}
	aliases = uniqueStrings(aliases)
	status := "PENDING"
	if request.AutoApprove {
		status = "ACTIVE"
	}
	termID := newID("term_")
	timestamp := nowISO()
	var reviewedBy, reviewedAt any
	reviewReason := ""
	if status == "ACTIVE" {
		reviewedBy = request.Identity.ActorID
		reviewedAt = timestamp
		reviewReason = request.Reason
	}
	_, err = s.db.Exec(`INSERT INTO vocab_terms(term_id, domain_id, dimension, category, canonical_name,
		normalized_name, aliases, definition, value_format, enum_values, examples, status, version,
		proposed_by, proposed_client, created_at, updated_at, reviewed_by, reviewed_at, review_reason)
		VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)`,
		termID, domain, dimension, category, name, name, canonicalJSON(aliases), request.Definition,
		format, canonicalJSON(request.EnumValues), canonicalJSON(request.Examples), status,
		request.Identity.ActorID, request.Identity.ClientID, timestamp, timestamp, reviewedBy, reviewedAt, reviewReason)
	if err != nil {
		return nil, err
	}
	_, _ = s.db.Exec(`INSERT OR IGNORE INTO vocab_term_aliases(domain_id, dimension, alias, alias_norm, term_id)
		VALUES (?, ?, ?, ?, ?)`, domain, dimension, name, name, termID)
	for _, alias := range aliases {
		_, _ = s.db.Exec(`INSERT OR IGNORE INTO vocab_term_aliases(domain_id, dimension, alias, alias_norm, term_id)
			VALUES (?, ?, ?, ?, ?)`, domain, dimension, alias, alias, termID)
	}
	s.bumpVocabulary()
	s.audit(request.Identity, "vocab.term.propose", "vocab_term", termID, 201, map[string]any{"canonical_name": name})
	term, err := s.termByID(termID)
	if err != nil {
		return nil, err
	}
	return termPayload(term), nil
}

func termPayload(term termRow) map[string]any {
	var category any
	if strings.TrimSpace(term.Category) != "" {
		category = term.Category
	}
	return map[string]any{
		"term_id": term.TermID, "domain": term.DomainID, "dimension": term.Dimension,
		"category": category, "canonical_name": term.CanonicalName, "aliases": term.Aliases,
		"definition": term.Definition, "value_format": term.ValueFormat, "enum_values": term.EnumValues,
		"examples": term.Examples, "status": term.Status, "version": term.Version,
		"proposed_by": term.ProposedBy, "proposed_client": term.ProposedClient,
		"created_at": term.CreatedAt, "updated_at": term.UpdatedAt,
		"reviewed_by": nullableString(term.ReviewedBy), "reviewed_at": nullableString(term.ReviewedAt),
		"review_reason": term.ReviewReason, "merged_into": nullableString(term.MergedInto),
	}
}

func (s *Store) ReviewTerm(termID, action, reason string, identity WriteIdentity) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	term, err := s.termByID(termID)
	if err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	status := ""
	switch action {
	case "approve":
		if term.Status == "ACTIVE" {
			payload := termPayload(term)
			payload["already_active"] = true
			return payload, nil
		}
		if term.Status != "PENDING" {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "only PENDING terms can be approved"}
		}
		status = "ACTIVE"
	case "reject":
		if term.Status == "REJECTED" {
			payload := termPayload(term)
			payload["already_rejected"] = true
			return payload, nil
		}
		if term.Status != "PENDING" {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "only PENDING terms can be rejected"}
		}
		status = "REJECTED"
	case "deprecate":
		if term.Status == "DEPRECATED" {
			payload := termPayload(term)
			payload["already_deprecated"] = true
			return payload, nil
		}
		if term.CanonicalName == "task" || term.CanonicalName == "task_closeout_log" || textindex.NormalizeTag(term.CanonicalName) == "日志" {
			return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "core closeout vocabulary terms cannot be deprecated"}
		}
		status = "DEPRECATED"
	default:
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "unsupported review action"}
	}
	timestamp := nowISO()
	_, err = s.db.Exec(`UPDATE vocab_terms SET status=?, version=version+1, updated_at=?, reviewed_by=?, reviewed_at=?, review_reason=? WHERE term_id=?`,
		status, timestamp, identity.ActorID, timestamp, reason, termID)
	if err != nil {
		return nil, err
	}
	if status == "ACTIVE" {
		_, _ = s.db.Exec(`UPDATE vocab_domains SET status='ACTIVE', updated_at=? WHERE domain_id=? AND status='PENDING'`, timestamp, term.DomainID)
	}
	s.bumpVocabulary()
	s.audit(identity, "vocab.term."+action, "vocab_term", termID, 200, map[string]any{"canonical_name": term.CanonicalName, "reason": reason})
	updated, err := s.termByID(termID)
	if err != nil {
		return nil, err
	}
	payload := termPayload(updated)
	if status == "ACTIVE" {
		payload["domain_activated"] = true
	}
	return payload, nil
}

func (s *Store) RegisterClient(clientID, clientVersion string, capabilities []string) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	clientID = strings.TrimSpace(clientID)
	if clientID == "" {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "client_id must not be empty"}
	}
	timestamp := nowISO()
	_, err := s.db.Exec(`INSERT INTO clients(client_id, client_version, capabilities, first_seen_at,
		last_seen_at, bootstrap_count, registered) VALUES (?, ?, ?, ?, ?, 0, 1)
		ON CONFLICT(client_id) DO UPDATE SET client_version=excluded.client_version,
		capabilities=excluded.capabilities, last_seen_at=excluded.last_seen_at, registered=1`,
		clientID, strings.TrimSpace(clientVersion), canonicalJSON(capabilities), timestamp, timestamp)
	if err != nil {
		return nil, err
	}
	return s.GetClient(clientID)
}

func (s *Store) GetClient(clientID string) (map[string]any, error) {
	row := s.db.QueryRow(`SELECT client_id, client_version, capabilities, first_seen_at, last_seen_at,
		bootstrap_count, registered FROM clients WHERE client_id=?`, clientID)
	var id, version, firstSeen, lastSeen string
	var capabilities string
	var bootstrapCount, registered int
	if err := row.Scan(&id, &version, &capabilities, &firstSeen, &lastSeen, &bootstrapCount, &registered); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	return map[string]any{
		"client_id": id, "client_version": version, "capabilities": stringSlice(sql.NullString{String: capabilities, Valid: true}),
		"first_seen_at": firstSeen, "last_seen_at": lastSeen, "bootstrap_count": bootstrapCount,
		"registered": registered == 1,
	}, nil
}

func maintenanceDomains(args map[string]any) []string {
	if domains, ok := args["domains"].([]string); ok {
		return domains
	}
	return stringValueSlice(args["domains"])
}

func maintenanceBool(args map[string]any, key string, fallback bool) bool {
	value, ok := args[key]
	if !ok || value == nil {
		return fallback
	}
	if typed, ok := value.(bool); ok {
		return typed
	}
	return fallback
}

func maintenanceFloat(args map[string]any, key string, fallback float64) float64 {
	value, ok := args[key]
	if !ok || value == nil {
		return fallback
	}
	if typed, ok := value.(float64); ok {
		return typed
	}
	if typed, ok := value.(int); ok {
		return float64(typed)
	}
	return fallback
}

func maintenanceIdentity(args map[string]any) WriteIdentity {
	return WriteIdentity{ActorID: stringFromAny(args["actor_id"]), ClientID: stringFromAny(args["client_id"])}
}

func stringFromAny(value any) string {
	if value == nil {
		return ""
	}
	return strings.TrimSpace(fmt.Sprint(value))
}

func stringWithDefault(value any, fallback string) string {
	result := stringFromAny(value)
	if result == "" {
		return fallback
	}
	return result
}

func stringValue(value any) string {
	return stringFromAny(value)
}

func (s *Store) MaintenanceStatus(args map[string]any) (map[string]any, error) {
	var report any
	if raw := s.GetMeta("maintenance_last_report"); strings.TrimSpace(raw) != "" {
		var parsed map[string]any
		if err := json.Unmarshal([]byte(raw), &parsed); err == nil {
			report = parsed
		}
	}
	return map[string]any{
		"enabled": true, "interval_seconds": 21600, "running": false,
		"last_run": s.GetMeta("maintenance_last_run"), "last_report": report,
		"operations": []string{"consolidate", "evolve", "audit"},
	}, nil
}

func (s *Store) Evolve(args map[string]any) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	dryRun := maintenanceBool(args, "dry_run", true)
	domains, err := normalizeDomains(maintenanceDomains(args))
	if err != nil {
		return nil, err
	}
	where := "status='ACTIVE'"
	params := make([]any, 0)
	if len(domains) > 0 {
		where += " AND domain IN (" + placeholders(len(domains)) + ")"
		for _, domain := range domains {
			params = append(params, domain)
		}
	}
	rows, err := s.db.Query(`SELECT memory_id, domain, key, importance, importance_base, auto_delta,
		reinforced_hits, last_used_at, importance_updated_at, updated_at FROM memories WHERE `+where, params...)
	if err != nil {
		return nil, err
	}
	type evolveRow struct {
		memoryID                    string
		domain, key                 string
		importance, base, delta     float64
		reinforced                  int
		lastUsed, importanceUpdated sql.NullString
		updated                     string
	}
	candidates := make([]evolveRow, 0)
	for rows.Next() {
		var item evolveRow
		var reinforced sql.NullInt64
		if err := rows.Scan(&item.memoryID, &item.domain, &item.key, &item.importance, &item.base,
			&item.delta, &reinforced, &item.lastUsed, &item.importanceUpdated, &item.updated); err != nil {
			rows.Close()
			return nil, err
		}
		item.reinforced = nullInt(reinforced)
		candidates = append(candidates, item)
	}
	rows.Close()
	adjustments := make([]map[string]any, 0)
	for _, item := range candidates {
		delta := item.delta
		reasons := []string{}
		if item.reinforced > 0 {
			delta = mathMin(0.15, delta+mathMin(0.10, float64(item.reinforced)*0.02))
			reasons = append(reasons, "reinforced")
		} else if item.lastUsed.Valid {
			changed := false
			if timestamp, err := time.Parse(time.RFC3339Nano, item.lastUsed.String); err == nil && time.Since(timestamp) >= 30*24*time.Hour {
				delta = mathMax(-0.12, delta-0.005)
				reasons = append(reasons, "decayed")
				changed = true
			}
			_ = changed
		}
		effective := mathMin(1.0, mathMax(0.0, item.base+delta))
		if effective == item.importance && len(reasons) == 0 {
			continue
		}
		adjustments = append(adjustments, map[string]any{
			"memory_id": item.memoryID, "domain": item.domain, "key": item.key,
			"before": item.importance, "after": round6(effective), "base": item.base,
			"auto_delta": round6(delta), "reasons": reasons,
		})
		if !dryRun {
			_, err := s.db.Exec(`UPDATE memories SET importance=?, auto_delta=?, reinforced_hits=0,
				importance_updated_at=? WHERE memory_id=?`, round6(effective), round6(delta), nowISO(), item.memoryID)
			if err != nil {
				return nil, err
			}
		}
	}
	return map[string]any{
		"dry_run": dryRun, "reinforced_count": 0, "decayed_count": 0,
		"adjustment_count": len(adjustments), "adjustments": firstN(adjustments, 100),
	}, nil
}

func mathMax(left, right float64) float64 {
	if left > right {
		return left
	}
	return right
}

func firstN(values []map[string]any, limit int) []map[string]any {
	if len(values) <= limit {
		return values
	}
	return values[:limit]
}

func (s *Store) Consolidate(args map[string]any) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	dryRun := maintenanceBool(args, "dry_run", true)
	threshold := maintenanceFloat(args, "threshold", 0.86)
	if threshold < 0.5 || threshold > 1.0 {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "threshold must be between 0.5 and 1.0"}
	}
	domains, err := normalizeDomains(maintenanceDomains(args))
	if err != nil {
		return nil, err
	}
	where := "status='ACTIVE' AND lower(key) != 'task_closeout_log'"
	params := make([]any, 0)
	if len(domains) > 0 {
		where += " AND domain IN (" + placeholders(len(domains)) + ")"
		for _, domain := range domains {
			params = append(params, domain)
		}
	}
	rows, err := s.db.Query(`SELECT memory_id FROM memories WHERE `+where+` ORDER BY created_at, memory_id`, params...)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0)
	for rows.Next() {
		var id string
		if err := rows.Scan(&id); err != nil {
			rows.Close()
			return nil, err
		}
		ids = append(ids, id)
	}
	rows.Close()
	actions := make([]map[string]any, 0)
	merged := 0
	for index := 0; index+1 < len(ids); index++ {
		left, err := s.GetMemory(ids[index], false)
		if err != nil {
			return nil, err
		}
		right, err := s.GetMemory(ids[index+1], false)
		if err != nil {
			return nil, err
		}
		normalizedLeft := strings.Join(strings.Fields(strings.ToLower(fmt.Sprint(left["value"]))), " ")
		normalizedRight := strings.Join(strings.Fields(strings.ToLower(fmt.Sprint(right["value"]))), " ")
		if normalizedLeft != normalizedRight || len(normalizedLeft) < 8 {
			continue
		}
		action := map[string]any{"primary_id": left["memory_id"], "duplicate_id": right["memory_id"],
			"score": 1.0, "reason": "exact_normalized", "primary_key": left["key"], "duplicate_key": right["key"]}
		if !dryRun {
			if _, err := s.MergeMemories(map[string]any{
				"primary_id": left["memory_id"], "duplicate_id": right["memory_id"],
				"reason": "Automatic consolidation", "actor_id": maintenanceIdentity(args).ActorID,
				"client_id": maintenanceIdentity(args).ClientID,
			}); err != nil {
				return nil, err
			}
			merged++
		}
		actions = append(actions, action)
	}
	return map[string]any{
		"dry_run": dryRun, "threshold": threshold, "candidate_count": len(actions),
		"merged_count": merged, "merges": firstN(actions, 100),
	}, nil
}

func (s *Store) RunMaintenance(args map[string]any) (map[string]any, error) {
	consolidation, err := s.Consolidate(args)
	if err != nil {
		return nil, err
	}
	evolution, err := s.Evolve(args)
	if err != nil {
		return nil, err
	}
	report := map[string]any{
		"started_at": nowISO(), "finished_at": nowISO(), "domains": maintenanceDomains(args),
		"consolidation": consolidation, "evolution": evolution,
	}
	raw := canonicalJSON(report)
	_, _ = s.db.Exec(`INSERT INTO meta(key,value) VALUES('maintenance_last_report',?)
		ON CONFLICT(key) DO UPDATE SET value=excluded.value`, raw)
	if !maintenanceBool(args, "dry_run", true) {
		_, _ = s.db.Exec(`INSERT INTO meta(key,value) VALUES('maintenance_last_run',?)
			ON CONFLICT(key) DO UPDATE SET value=excluded.value`, nowISO())
	}
	return report, nil
}

func (s *Store) MergeMemories(args map[string]any) (map[string]any, error) {
	if err := s.ensureWritable(); err != nil {
		return nil, err
	}
	primaryID := stringFromAny(args["primary_id"])
	duplicateID := stringFromAny(args["duplicate_id"])
	if primaryID == "" || duplicateID == "" || primaryID == duplicateID {
		return nil, &StoreError{Code: "VALIDATION_ERROR", Status: 422, Message: "primary_id and duplicate_id must differ"}
	}
	primary, err := s.GetMemory(primaryID, true)
	if err != nil {
		return nil, err
	}
	duplicate, err := s.GetMemory(duplicateID, true)
	if err != nil {
		return nil, err
	}
	detail := mapFromAny(primary["detail"])
	for key, item := range mapFromAny(duplicate["detail"]) {
		if _, exists := detail[key]; !exists {
			detail[key] = item
		}
	}
	value := fmt.Sprint(primary["value"])
	updated, err := s.UpdateMemory(primaryID, MemoryUpdate{
		Value: &value, Detail: detail, HasDetail: true,
		Tags:       uniqueStrings(append(stringValueSlice(primary["tags"]), stringValueSlice(duplicate["tags"])...)),
		HasTags:    true,
		SourceIDs:  uniqueStrings(append(stringValueSlice(primary["source_ids"]), stringValueSlice(duplicate["source_ids"])...)),
		HasSources: true, Event: "MERGE", Reason: stringWithDefault(args["reason"], "Administrative merge"),
		Identity: maintenanceIdentity(args),
	})
	if err != nil {
		return nil, err
	}
	if _, err := s.DeleteMemory(duplicateID, false, "Merged into "+primaryID, maintenanceIdentity(args)); err != nil {
		return nil, err
	}
	updated["duplicate_id"] = duplicateID
	return updated, nil
}
