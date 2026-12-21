package store

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"sync"
	"unicode"

	_ "modernc.org/sqlite"

	"github.com/HTryone/P-Memory/go/internal/textindex"
)

var (
	ErrNotFound = errors.New("not found")
	domainRE    = regexp.MustCompile(`^[a-z][a-z0-9_-]{1,39}$`)
)

type Filter struct {
	Domain           string
	Domains          []string
	Category         string
	MemoryType       string
	Status           string
	Entity           string
	Tag              string
	ValidFrom        string
	ValidUntil       string
	AsOf             string
	IncludeExpired   bool
	ExcludeCloseouts bool
	Cursor           string
	Limit            int
	Detail           bool
}

type SearchResult struct {
	Query                 string           `json:"query"`
	Strategy              string           `json:"strategy"`
	Units                 []map[string]any `json:"units"`
	QueryExpansions       []string         `json:"query_expansions"`
	QueryExpansionSources []map[string]any `json:"query_expansion_sources"`
	RankingVersion        string           `json:"ranking_version"`
	Count                 int              `json:"count"`
	Limit                 int              `json:"limit"`
	HasMore               bool             `json:"has_more"`
	NextCursor            any              `json:"next_cursor"`
	Results               []map[string]any `json:"results"`
}

type Store struct {
	db                *sql.DB
	dbPath            string
	readOnly          bool
	configMu          sync.Mutex
	dataDir           string
	backupDir         string
	backupKeyFile     string
	backupRetention   int
	credentialKeyFile string
}

func CreateSchema(path string) error {
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return err
	}
	defer db.Close()
	_, err = db.Exec(schemaSQL)
	return err
}

func EnsureSchema(path string) error {
	directory := filepath.Dir(path)
	if err := os.MkdirAll(directory, 0o700); err != nil {
		return err
	}
	db, err := sql.Open("sqlite", path)
	if err != nil {
		return err
	}
	defer db.Close()
	if _, err := db.Exec(schemaSQL); err != nil {
		return err
	}
	seedStatements := []string{
		`INSERT INTO meta(key, value) VALUES ('schema_version', '6')
			ON CONFLICT(key) DO UPDATE SET value = excluded.value`,
		`INSERT INTO meta(key, value)
			SELECT 'initialized_at', strftime('%Y-%m-%dT%H:%M:%SZ','now')
			WHERE NOT EXISTS (SELECT 1 FROM meta WHERE key = 'initialized_at')`,
	}
	for _, statement := range seedStatements {
		if _, err := db.Exec(statement); err != nil {
			return err
		}
	}
	return nil
}

func Open(path string, readOnly bool) (*Store, error) {
	dsn := path
	if readOnly {
		dsn = "file:" + path + "?mode=ro"
	}
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, err
	}
	db.SetMaxOpenConns(4)
	db.SetMaxIdleConns(2)
	return &Store{db: db, dbPath: path, readOnly: readOnly, dataDir: filepath.Dir(path)}, nil
}

func (s *Store) Close() error {
	return s.db.Close()
}

func (s *Store) DBPath() string {
	return s.dbPath
}

func (s *Store) DB() *sql.DB {
	return s.db
}

func (s *Store) ConfigureRuntime(dataDir, backupDir, backupKeyFile string, backupRetention int, credentialKeyFile string) {
	s.configMu.Lock()
	defer s.configMu.Unlock()
	if strings.TrimSpace(dataDir) != "" {
		s.dataDir = dataDir
	}
	if strings.TrimSpace(backupDir) != "" {
		s.backupDir = backupDir
	}
	if strings.TrimSpace(backupKeyFile) != "" {
		s.backupKeyFile = backupKeyFile
	}
	if backupRetention > 0 {
		s.backupRetention = backupRetention
	}
	if strings.TrimSpace(credentialKeyFile) != "" {
		s.credentialKeyFile = credentialKeyFile
	}
}

func (s *Store) ConfigureCredentials(keyFile string) {
	s.configMu.Lock()
	defer s.configMu.Unlock()
	s.credentialKeyFile = keyFile
}

func (s *Store) ConfigureBackup(backupDir, keyFile string, retention int) {
	s.configMu.Lock()
	defer s.configMu.Unlock()
	s.backupDir = backupDir
	s.backupKeyFile = keyFile
	if retention > 0 {
		s.backupRetention = retention
	}
}

func (s *Store) runtimeConfig() (string, string, string, int, string) {
	s.configMu.Lock()
	defer s.configMu.Unlock()
	return s.dataDir, s.backupDir, s.backupKeyFile, s.backupRetention, s.credentialKeyFile
}

func normalizeDomain(domain string) (string, error) {
	cleaned := strings.ToLower(strings.TrimSpace(normNFKC(domain)))
	if cleaned == "" {
		cleaned = "general"
	}
	if !domainRE.MatchString(cleaned) {
		return "", fmt.Errorf("domain must be 2-40 characters: lowercase letters, digits, '_' or '-', starting with a letter")
	}
	return cleaned, nil
}

func NormalizeDomain(domain string) (string, error) {
	return normalizeDomain(domain)
}

func normNFKC(value string) string {
	return textindex.NormalizeValue(value)
}

func normalizeDomains(domains []string) ([]string, error) {
	if len(domains) == 0 {
		return nil, nil
	}
	result := make([]string, 0, len(domains))
	seen := make(map[string]struct{})
	for _, item := range domains {
		if strings.TrimSpace(item) == "" {
			continue
		}
		normalized, err := normalizeDomain(item)
		if err != nil {
			return nil, err
		}
		if _, ok := seen[normalized]; ok {
			continue
		}
		seen[normalized] = struct{}{}
		result = append(result, normalized)
	}
	if len(result) == 0 {
		return nil, nil
	}
	return result, nil
}

func loadJSON(value sql.NullString, fallback any) any {
	if !value.Valid || strings.TrimSpace(value.String) == "" {
		return fallback
	}
	var result any
	if err := json.Unmarshal([]byte(value.String), &result); err != nil {
		return fallback
	}
	return result
}

func jsonString(value any) string {
	raw, _ := json.Marshal(value)
	return string(raw)
}

func nullableString(value sql.NullString) any {
	if !value.Valid {
		return nil
	}
	return value.String
}

func round6(value float64) float64 {
	return math.Round(value*1e6) / 1e6
}

type scanner interface {
	Scan(dest ...any) error
}

func memoryPayload(row scanner, detail bool) (map[string]any, error) {
	var memoryID, domain, entity, category, key, value, memoryType, status string
	var confidence, importance float64
	var importanceBase sql.NullFloat64
	var autoDelta sql.NullFloat64
	var hitCount, reinforcedHits sql.NullInt64
	var lastUsedAt, importanceUpdatedAt sql.NullString
	var createdAt, updatedAt string
	var validFrom, validUntil sql.NullString
	var observedAt, effectiveAt sql.NullString
	var sourceIDs, tags, detailJSON sql.NullString
	var detailRef sql.NullString
	var version int
	var checksum, compactText string
	var headline, summary string
	var impressionCount, openedCount, reusedCount sql.NullInt64
	err := row.Scan(
		&memoryID, &domain, &entity, &category, &key, &value, &memoryType, &status,
		&confidence, &importance, &importanceBase, &autoDelta, &hitCount, &reinforcedHits,
		&lastUsedAt, &importanceUpdatedAt, &createdAt, &updatedAt, &validFrom, &validUntil,
		&observedAt, &effectiveAt, &sourceIDs, &detailRef, &tags, &version, &checksum, &compactText,
		&headline, &summary, &detailJSON, &impressionCount, &openedCount, &reusedCount,
	)
	if err != nil {
		return nil, err
	}
	importanceBaseValue := importance
	if importanceBase.Valid {
		importanceBaseValue = importanceBase.Float64
	}
	autoDeltaValue := 0.0
	if autoDelta.Valid {
		autoDeltaValue = autoDelta.Float64
	}
	hitCountValue := 0
	if hitCount.Valid {
		hitCountValue = int(hitCount.Int64)
	}
	reinforcedHitsValue := 0
	if reinforcedHits.Valid {
		reinforcedHitsValue = int(reinforcedHits.Int64)
	}
	if strings.TrimSpace(headline) == "" {
		headline = stableHeadline(value)
	}
	if strings.TrimSpace(summary) == "" {
		summary = stableSummary(value)
	}
	payload := map[string]any{
		"memory_id": memoryID, "domain": domain, "entity": entity, "category": category,
		"key": key, "value": value, "type": memoryType, "status": status,
		"confidence": confidence, "importance": importance, "importance_base": importanceBaseValue,
		"auto_delta": autoDeltaValue, "hit_count": hitCountValue, "reinforced_hits": reinforcedHitsValue,
		"impression_count": nullInt(impressionCount), "opened_count": nullInt(openedCount),
		"reused_count":          nullInt(reusedCount),
		"last_used_at":          nullableString(lastUsedAt),
		"importance_updated_at": nullableString(importanceUpdatedAt),
		"created_at":            createdAt, "updated_at": updatedAt,
		"valid_from": nullableString(validFrom), "valid_until": nullableString(validUntil),
		"observed_at": nullableString(observedAt), "effective_at": nullableString(effectiveAt),
		"source_ids": loadJSON(sourceIDs, []any{}), "detail_ref": nullableString(detailRef),
		"tags": loadJSON(tags, []any{}), "version": version, "checksum": checksum,
		"compact_text": compactText, "headline": headline, "summary": summary,
	}
	if detail {
		payload["detail"] = loadJSON(detailJSON, map[string]any{})
	}
	return payload, nil
}

const memoryColumns = `memory_id, domain, entity, category, key, value, type, status,
confidence, importance, importance_base, auto_delta, hit_count, reinforced_hits,
last_used_at, importance_updated_at, created_at, updated_at, valid_from, valid_until,
observed_at, effective_at, source_ids, detail_ref, tags, version, checksum, compact_text,
headline, summary, detail_json, impression_count, opened_count, reused_count`

func buildFilter(filter Filter) (string, []any, error) {
	clauses := make([]string, 0)
	params := make([]any, 0)
	domains, err := normalizeDomains(filter.Domains)
	if err != nil {
		return "", nil, err
	}
	if len(domains) > 0 {
		clauses = append(clauses, "m.domain IN ("+placeholders(len(domains))+")")
		for _, item := range domains {
			params = append(params, item)
		}
	} else if filter.Domain != "" {
		normalized, err := normalizeDomain(filter.Domain)
		if err != nil {
			return "", nil, err
		}
		clauses = append(clauses, "m.domain = ?")
		params = append(params, normalized)
	}
	for column, value := range map[string]string{
		"category": filter.Category, "type": filter.MemoryType, "status": filter.Status, "entity": filter.Entity,
	} {
		if value != "" {
			clauses = append(clauses, "m."+column+" = ?")
			params = append(params, value)
		}
	}
	if filter.Tag != "" {
		clauses = append(clauses, "EXISTS (SELECT 1 FROM json_each(m.tags) WHERE value = ?)")
		params = append(params, textindex.NormalizeTag(filter.Tag))
	}
	if filter.ExcludeCloseouts {
		clauses = append(clauses, "NOT (lower(m.entity) = ? AND m.category = ? AND lower(m.key) = ?)")
		params = append(params, "task", "EVENTS", "task_closeout_log")
	}
	if !filter.IncludeExpired {
		atTime := nowISO()
		if strings.TrimSpace(filter.AsOf) != "" {
			normalized, timeErr := normalizeTimeValue(filter.AsOf, "as_of")
			if timeErr != nil {
				return "", nil, timeErr
			}
			atTime = normalized
		}
		clauses = append(clauses, "(m.valid_from IS NULL OR m.valid_from <= ?) AND (m.valid_until IS NULL OR m.valid_until >= ?)")
		params = append(params, atTime, atTime)
	}
	if filter.ValidFrom != "" {
		normalized, timeErr := normalizeTimeValue(filter.ValidFrom, "valid_from")
		if timeErr != nil {
			return "", nil, timeErr
		}
		clauses = append(clauses, "(m.valid_from IS NULL OR m.valid_from >= ?)")
		params = append(params, normalized)
	}
	if filter.ValidUntil != "" {
		normalized, timeErr := normalizeTimeValue(filter.ValidUntil, "valid_until")
		if timeErr != nil {
			return "", nil, timeErr
		}
		clauses = append(clauses, "(m.valid_until IS NULL OR m.valid_until <= ?)")
		params = append(params, normalized)
	}
	if len(clauses) == 0 {
		return "", params, nil
	}
	return " WHERE " + strings.Join(clauses, " AND "), params, nil
}

func placeholders(count int) string {
	items := make([]string, count)
	for index := range items {
		items[index] = "?"
	}
	return strings.Join(items, ",")
}

func (s *Store) GetMemory(memoryID string, detail bool) (map[string]any, error) {
	row := s.db.QueryRow(`SELECT `+memoryColumns+` FROM memories WHERE memory_id = ?`, memoryID)
	payload, err := memoryPayload(row, detail)
	if errors.Is(err, sql.ErrNoRows) {
		return nil, ErrNotFound
	}
	return payload, err
}

func (s *Store) ListMemories(filter Filter) ([]map[string]any, error) {
	where, params, err := buildFilter(filter)
	if err != nil {
		return nil, err
	}
	limit := filter.Limit
	if limit <= 0 {
		limit = 100
	}
	query := `SELECT ` + memoryColumns + ` FROM memories m` + where + ` ORDER BY updated_at DESC LIMIT ?`
	params = append(params, limit)
	rows, err := s.db.Query(query, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		payload, err := memoryPayload(rows, filter.Detail)
		if err != nil {
			return nil, err
		}
		result = append(result, payload)
	}
	return result, rows.Err()
}

type extraScanner struct {
	row   scanner
	extra []any
}

func (wrapper extraScanner) Scan(dest ...any) error {
	combined := make([]any, 0, len(dest)+len(wrapper.extra))
	combined = append(combined, dest...)
	combined = append(combined, wrapper.extra...)
	return wrapper.row.Scan(combined...)
}

type searchCandidate struct {
	payload      map[string]any
	raw          sql.NullFloat64
	fields       map[string]string
	strategyName string
}

type scoredSearchHit struct {
	memoryID          string
	payload           map[string]any
	score             float64
	coverage          float64
	importance        float64
	matchedFields     []string
	matchedExpansions []string
	strategy          string
}

func (s *Store) SearchMemories(query string, filter Filter) (SearchResult, error) {
	query = strings.TrimSpace(query)
	if query == "" {
		return SearchResult{}, validationError("query must not be empty.")
	}
	exactExpression, units := textindex.FTSAllTerms(query)
	expansionRows, err := s.queryExpansionDetails(query, filter.Domain, filter.Domains)
	if err != nil {
		return SearchResult{}, err
	}
	expansions := make([]string, 0)
	seenExpansion := map[string]struct{}{}
	for _, item := range expansionRows {
		canonical := fmt.Sprint(item["canonical"])
		if _, ok := seenExpansion[canonical]; ok {
			continue
		}
		seenExpansion[canonical] = struct{}{}
		expansions = append(expansions, canonical)
	}
	expansionUnits := make([]struct {
		row   map[string]any
		units []textindex.Unit
	}, 0, len(expansionRows))
	for _, item := range expansionRows {
		expansionUnits = append(expansionUnits, struct {
			row   map[string]any
			units []textindex.Unit
		}{row: item, units: textindex.QueryUnits(fmt.Sprint(item["canonical"]))})
	}
	broadQuery := query
	if len(expansions) > 0 {
		broadQuery = query + " " + strings.Join(expansions, " ")
	}
	broadExpression, _ := textindex.FTSAnyTerm(broadQuery)
	where, params, err := buildFilter(filter)
	if err != nil {
		return SearchResult{}, err
	}
	limit := filter.Limit
	if limit <= 0 {
		limit = 20
	}
	poolLimit := limit * 20
	if poolLimit < 200 {
		poolLimit = 200
	}
	if poolLimit > 1000 {
		poolLimit = 1000
	}
	normalizedQuery := textindex.NormalizeValue(query)
	unitPayload := make([]map[string]any, 0, len(units))
	for _, unit := range units {
		unitPayload = append(unitPayload, map[string]any{"kind": unit.Kind, "term": unit.Term})
	}
	result := SearchResult{
		Query: query, Strategy: "none", Units: unitPayload,
		QueryExpansions: expansions, QueryExpansionSources: expansionRows,
		RankingVersion: "v3", Results: []map[string]any{},
	}
	if expansionRows == nil {
		result.QueryExpansionSources = []map[string]any{}
	}
	if expansions == nil {
		result.QueryExpansions = []string{}
	}
	candidates := make([]searchCandidate, 0)
	candidateIndex := map[string]int{}
	strategies := map[string]struct{}{}
	searchSelect := memoryColumns + `, %s AS raw_score, m.search_key, m.search_entity, m.search_tags,
		m.search_value_headline, m.search_value, m.search_detail`
	for _, candidate := range []struct {
		expression string
		strategy   string
		scoreExpr  string
	}{
		{exactExpression, "all_terms", "bm25(memory_fts, 5.0, 4.0, 3.0, 2.0, 1.0, 0.5)"},
		{broadExpression, "any_term", "bm25(memory_fts, 5.0, 4.0, 3.0, 2.0, 1.0, 0.5)"},
	} {
		if candidate.expression == "" {
			continue
		}
		sqlQuery := `SELECT ` + fmt.Sprintf(searchSelect, candidate.scoreExpr) + `
			FROM memory_fts
			JOIN memories m ON m.rowid = memory_fts.rowid
			WHERE memory_fts MATCH ?` + strings.Replace(where, " WHERE ", " AND ", 1) + `
			ORDER BY raw_score ASC, m.importance DESC, m.memory_id ASC
			LIMIT ?`
		args := append([]any{candidate.expression}, params...)
		args = append(args, poolLimit)
		rows, err := s.db.Query(sqlQuery, args...)
		if err != nil {
			continue
		}
		found := 0
		for rows.Next() {
			var rawScore sql.NullFloat64
			var searchKey, searchEntity, searchTags, searchValueHeadline, searchValue, searchDetail sql.NullString
			payload, scanErr := memoryPayload(extraScanner{rows, []any{
				&rawScore, &searchKey, &searchEntity, &searchTags, &searchValueHeadline, &searchValue, &searchDetail,
			}}, filter.Detail)
			if scanErr != nil {
				rows.Close()
				return SearchResult{}, scanErr
			}
			found++
			memoryID := fmt.Sprint(payload["memory_id"])
			fields := searchFieldsFromRow(payload, searchKey, searchEntity, searchTags, searchValueHeadline, searchValue, searchDetail)
			if index, ok := candidateIndex[memoryID]; ok {
				existing := &candidates[index]
				if candidate.strategy == "all_terms" && existing.strategyName != "all_terms" {
					existing.strategyName = "all_terms"
					existing.raw = rawScore
				} else if existing.strategyName == candidate.strategy &&
					(!existing.raw.Valid || (rawScore.Valid && rawScore.Float64 < existing.raw.Float64)) {
					existing.raw = rawScore
				}
			} else {
				candidateIndex[memoryID] = len(candidates)
				candidates = append(candidates, searchCandidate{
					payload: payload, raw: rawScore, fields: fields, strategyName: candidate.strategy,
				})
			}
		}
		rows.Close()
		if found > 0 {
			strategies[candidate.strategy] = struct{}{}
		}
	}
	exactQuery := strings.TrimSpace(query)
	exactSQL := `SELECT ` + fmt.Sprintf(searchSelect, "NULL") + `
		FROM memories m
		WHERE (
			m.memory_id = ? OR lower(m.key) = ? OR lower(m.entity) = ?
			OR m.value_norm = ?
			OR EXISTS (SELECT 1 FROM json_each(m.tags) WHERE lower(value) = ?)
		)` + strings.Replace(where, " WHERE ", " AND ", 1) + `
		ORDER BY CASE
			WHEN m.memory_id = ? THEN 0
			WHEN lower(m.key) = ? THEN 1
			WHEN m.value_norm = ? THEN 2
			WHEN lower(m.entity) = ? THEN 3
			ELSE 4
		END, m.importance DESC, m.updated_at DESC, m.memory_id ASC
		LIMIT ?`
	exactLimit := poolLimit
	if exactLimit > 100 {
		exactLimit = 100
	}
	exactArgs := []any{exactQuery, normalizedQuery, normalizedQuery, normalizedQuery, normalizedQuery}
	exactArgs = append(exactArgs, params...)
	exactArgs = append(exactArgs, exactQuery, normalizedQuery, normalizedQuery, normalizedQuery, exactLimit)
	if rows, queryErr := s.db.Query(exactSQL, exactArgs...); queryErr == nil {
		for rows.Next() {
			var rawScore sql.NullFloat64
			var searchKey, searchEntity, searchTags, searchValueHeadline, searchValue, searchDetail sql.NullString
			payload, scanErr := memoryPayload(extraScanner{rows, []any{
				&rawScore, &searchKey, &searchEntity, &searchTags, &searchValueHeadline, &searchValue, &searchDetail,
			}}, filter.Detail)
			if scanErr != nil {
				rows.Close()
				return SearchResult{}, scanErr
			}
			memoryID := fmt.Sprint(payload["memory_id"])
			if _, ok := candidateIndex[memoryID]; ok {
				continue
			}
			fields := searchFieldsFromRow(payload, searchKey, searchEntity, searchTags, searchValueHeadline, searchValue, searchDetail)
			candidateIndex[memoryID] = len(candidates)
			candidates = append(candidates, searchCandidate{
				payload: payload, raw: rawScore, fields: fields, strategyName: "exact_identity",
			})
		}
		rows.Close()
	} else if queryErr != nil {
		// Exact identity lookup is best-effort, matching the previous implementation.
	}
	adaptiveThreshold := 0.25
	if len(units) > 1 {
		threshold := 2.0 / float64(len(units))
		if threshold < adaptiveThreshold {
			adaptiveThreshold = threshold
		}
	}
	structuredFields := map[string]struct{}{"key": {}, "entity": {}, "tags": {}}
	scored := make([]scoredSearchHit, 0, len(candidates))
	for _, entry := range candidates {
		payload := entry.payload
		matchedFields, coverage := textindex.MatchUnits(units, entry.fields)
		matchedExpansions := make([]string, 0)
		for _, expansion := range expansionUnits {
			expansionFields, expansionCoverage := textindex.MatchUnits(expansion.units, entry.fields)
			if len(expansionFields) == 0 && expansionCoverage <= 0 {
				continue
			}
			matchedExpansions = append(matchedExpansions, fmt.Sprint(expansion.row["canonical"]))
			for _, fieldName := range expansionFields {
				found := false
				for _, existing := range matchedFields {
					if existing == fieldName {
						found = true
						break
					}
				}
				if !found {
					matchedFields = append(matchedFields, fieldName)
				}
			}
			candidateCoverage := round6(expansionCoverage * 0.85)
			if candidateCoverage > coverage {
				coverage = candidateCoverage
			}
		}
		bm25Score := 0.0
		if entry.raw.Valid && entry.raw.Float64 < 0 {
			strength := -entry.raw.Float64
			bm25Score = strength / (1.0 + strength)
		}
		exactScore := 0.0
		switch {
		case strings.EqualFold(fmt.Sprint(payload["memory_id"]), exactQuery):
			exactScore = 1.0
		case textindex.NormalizeValue(fmt.Sprint(payload["key"])) == normalizedQuery:
			exactScore = 0.92
		case textindex.NormalizeValue(fmt.Sprint(payload["entity"])) == normalizedQuery:
			exactScore = 0.82
		case tagMatches(payload["tags"], normalizedQuery):
			exactScore = 0.78
		default:
			valueNorm := textindex.NormalizeValue(fmt.Sprint(payload["value"]))
			if valueNorm == normalizedQuery {
				exactScore = 0.70
			} else if len([]rune(normalizedQuery)) >= 2 && strings.Contains(valueNorm, normalizedQuery) {
				exactScore = 0.35
			}
		}
		strategyBonus := 0.0
		if entry.strategyName == "all_terms" {
			strategyBonus = 0.10
		} else if entry.strategyName == "exact_identity" {
			strategyBonus = 0.03
		}
		importance := round6(toFloat(payload["importance"]))
		confidence := toFloat(payload["confidence"])
		score := round6(0.50*bm25Score + 0.25*coverage + 0.90*exactScore + strategyBonus + 0.03*importance + 0.02*confidence)
		structuredHit := false
		for _, fieldName := range matchedFields {
			if _, ok := structuredFields[fieldName]; ok {
				structuredHit = true
				break
			}
		}
		if exactScore < 0.70 && !structuredHit && len(matchedExpansions) == 0 &&
			entry.strategyName != "all_terms" && coverage < adaptiveThreshold {
			continue
		}
		scored = append(scored, scoredSearchHit{
			memoryID: fmt.Sprint(payload["memory_id"]), payload: payload,
			score: score, coverage: coverage, importance: importance,
			matchedFields: matchedFields, matchedExpansions: matchedExpansions, strategy: entry.strategyName,
		})
	}
	sort.SliceStable(scored, func(left, right int) bool {
		if scored[left].score != scored[right].score {
			return scored[left].score > scored[right].score
		}
		if scored[left].coverage != scored[right].coverage {
			return scored[left].coverage > scored[right].coverage
		}
		if scored[left].importance != scored[right].importance {
			return scored[left].importance > scored[right].importance
		}
		return scored[left].memoryID < scored[right].memoryID
	})
	if cursor := filter.Cursor; cursor != "" {
		cursorScore, cursorCoverage, cursorImportance, cursorID, cursorErr := decodeSearchCursor(cursor)
		if cursorErr != nil {
			return SearchResult{}, cursorErr
		}
		filtered := make([]scoredSearchHit, 0, len(scored))
		for _, item := range scored {
			if item.score < cursorScore {
				filtered = append(filtered, item)
				continue
			}
			if item.score > cursorScore {
				continue
			}
			if item.coverage < cursorCoverage {
				filtered = append(filtered, item)
				continue
			}
			if item.coverage > cursorCoverage {
				continue
			}
			if item.importance < cursorImportance {
				filtered = append(filtered, item)
				continue
			}
			if item.importance > cursorImportance {
				continue
			}
			if item.memoryID > cursorID {
				filtered = append(filtered, item)
			}
		}
		scored = filtered
	}
	boundedLimit := limit
	if boundedLimit < 1 {
		boundedLimit = 1
	}
	if boundedLimit > 100 {
		boundedLimit = 100
	}
	page := scored
	if len(page) > boundedLimit+1 {
		page = page[:boundedLimit+1]
	}
	hasMore := len(page) > boundedLimit
	selected := page
	if hasMore {
		selected = page[:boundedLimit]
	}
	for _, item := range selected {
		payload := item.payload
		payload["score"] = item.score
		payload["match_strategy"] = item.strategy
		payload["matched_fields"] = item.matchedFields
		payload["matched_expansions"] = item.matchedExpansions
		payload["coverage"] = item.coverage
		snippetSource := fmt.Sprint(payload["headline"])
		if strings.TrimSpace(snippetSource) == "" {
			snippetSource = fmt.Sprint(payload["value"])
		}
		payload["snippet"] = textindex.Excerpt(snippetSource, 200)
		payload["ranking_version"] = "v3"
		result.Results = append(result.Results, payload)
	}
	if len(strategies) == 2 {
		result.Strategy = "hybrid"
	} else if _, ok := strategies["all_terms"]; ok {
		result.Strategy = "all_terms"
	} else if _, ok := strategies["any_term"]; ok {
		result.Strategy = "any_term"
	} else if len(candidates) > 0 {
		result.Strategy = "exact_identity"
	}
	var nextCursor any
	if hasMore && len(selected) > 0 {
		last := selected[len(selected)-1]
		nextCursor = encodeSearchCursor(last.score, last.coverage, last.importance, last.memoryID)
	}
	result.Count = len(result.Results)
	result.Limit = boundedLimit
	result.HasMore = hasMore
	result.NextCursor = nextCursor
	return result, nil
}

func (s *Store) ListCloseouts(filter Filter, before, query string) (map[string]any, error) {
	limit := filter.Limit
	if limit <= 0 {
		limit = 20
	}
	if limit > 200 {
		limit = 200
	}
	clauses := make([]string, 0)
	params := make([]any, 0)
	domains, err := normalizeDomains(filter.Domains)
	if err != nil {
		return nil, err
	}
	if len(domains) > 0 {
		clauses = append(clauses, "ce.domain IN ("+placeholders(len(domains))+")")
		for _, item := range domains {
			params = append(params, item)
		}
	} else if filter.Domain != "" {
		normalized, err := normalizeDomain(filter.Domain)
		if err != nil {
			return nil, err
		}
		clauses = append(clauses, "ce.domain = ?")
		params = append(params, normalized)
	}
	if before != "" {
		clauses = append(clauses, "ce.logged_at < ?")
		params = append(params, before)
	}
	normalizedQuery := strings.ToLower(strings.TrimSpace(query))
	if normalizedQuery != "" {
		escaped := strings.NewReplacer(`\`, `\\`, `%`, `\%`, `_`, `\_`).Replace(normalizedQuery)
		pattern := "%" + escaped + "%"
		clauses = append(clauses, `(lower(ce.value) LIKE ? ESCAPE '\' OR lower(ce.detail_json) LIKE ? ESCAPE '\')`)
		params = append(params, pattern, pattern)
	}
	where := ""
	if len(clauses) > 0 {
		where = " WHERE " + strings.Join(clauses, " AND ")
	}
	params = append(params, limit+1)
	rows, err := s.db.Query(`SELECT ce.entry_id, ce.domain, ce.memory_id, ce.entry_index, ce.logged_at,
		ce.value, ce.detail_json, ce.type, ce.client_id, ce.source_id, ce.workspace_path,
		ce.workspace_key, ce.log_version, m.status AS memory_status, m.version AS memory_version
		FROM closeout_entries ce JOIN memories m ON m.memory_id = ce.memory_id`+where+
		` ORDER BY ce.logged_at DESC, ce.entry_index DESC, ce.entry_id DESC LIMIT ?`, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	entries := make([]map[string]any, 0)
	for rows.Next() {
		var entryID, domain, memoryID, loggedAt, value, detailJSON, memoryType, clientID string
		var entryIndex, memoryVersion int
		var sourceID, workspacePath, workspaceKey, memoryStatus sql.NullString
		var logVersion sql.NullInt64
		if err := rows.Scan(&entryID, &domain, &memoryID, &entryIndex, &loggedAt, &value, &detailJSON,
			&memoryType, &clientID, &sourceID, &workspacePath, &workspaceKey, &logVersion,
			&memoryStatus, &memoryVersion); err != nil {
			return nil, err
		}
		entry := map[string]any{
			"entry_id": entryID, "domain": domain, "memory_id": memoryID, "entry_index": entryIndex,
			"logged_at": loggedAt, "value": value, "type": memoryType, "client_id": clientID,
			"source_id": nullableString(sourceID), "workspace_path": nullableString(workspacePath),
			"workspace_key": nullableString(workspaceKey), "log_version": nullableInt(logVersion),
			"memory_status": nullableString(memoryStatus), "memory_version": memoryVersion,
			"detail": loadJSON(sql.NullString{String: detailJSON, Valid: true}, map[string]any{}),
		}
		entries = append(entries, entry)
	}
	hasMore := len(entries) > limit
	selected := entries
	if hasMore {
		selected = entries[:limit]
	}
	var nextBefore any
	if hasMore && len(selected) > 0 {
		nextBefore = selected[len(selected)-1]["logged_at"]
	}
	return map[string]any{
		"count": len(selected), "limit": limit, "has_more": hasMore,
		"next_before": nextBefore, "entries": selected,
	}, rows.Err()
}

func nullableInt(value sql.NullInt64) any {
	if !value.Valid {
		return nil
	}
	return value.Int64
}

func (s *Store) GetMeta(key string) string {
	var value string
	if err := s.db.QueryRow(`SELECT value FROM meta WHERE key = ?`, key).Scan(&value); err != nil {
		return ""
	}
	return value
}

func (s *Store) VocabVersion() int {
	value, err := strconv.Atoi(s.GetMeta("vocabulary_version"))
	if err != nil {
		return 1
	}
	return value
}

func (s *Store) GetInstruction(docKey string) (map[string]any, error) {
	row := s.db.QueryRow(`SELECT doc_key, title, format, version, checksum, created_at, updated_at, updated_by, updated_client, content FROM instruction_docs WHERE doc_key = ?`, docKey)
	var docKeyOut, title, format, checksum, createdAt, updatedAt, updatedBy, updatedClient, content string
	var version int
	if err := row.Scan(&docKeyOut, &title, &format, &version, &checksum, &createdAt, &updatedAt, &updatedBy, &updatedClient, &content); err != nil {
		if errors.Is(err, sql.ErrNoRows) {
			return nil, ErrNotFound
		}
		return nil, err
	}
	return map[string]any{
		"doc_key": docKeyOut, "title": title, "format": format, "version": version,
		"checksum": checksum, "created_at": createdAt, "updated_at": updatedAt,
		"updated_by": updatedBy, "updated_client": updatedClient, "content": content, "text": content,
	}, nil
}

func (s *Store) ListVocabulary(domains []string, dimension, status string, compact bool, maxBytes int) (map[string]any, error) {
	normalizedDomains, err := normalizeDomains(domains)
	if err != nil {
		return nil, err
	}
	clauses := make([]string, 0)
	params := make([]any, 0)
	if len(normalizedDomains) > 0 {
		clauses = append(clauses, "domain_id IN ("+placeholders(len(normalizedDomains))+")")
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
	}
	if dimension != "" {
		clauses = append(clauses, "dimension = ?")
		params = append(params, strings.ToLower(dimension))
	}
	statusValue := strings.ToUpper(status)
	if statusValue == "" {
		statusValue = "ACTIVE"
	}
	includePending := statusValue == "PENDING" || statusValue == "ALL"
	if statusValue != "ALL" {
		clauses = append(clauses, "status = ?")
		params = append(params, statusValue)
	}
	where := ""
	if len(clauses) > 0 {
		where = " WHERE " + strings.Join(clauses, " AND ")
	}
	order := "domain_id, dimension, category, canonical_name"
	if compact {
		order = `CASE WHEN dimension = 'entity' AND lower(canonical_name) IN ('user', 'task') THEN 0 WHEN dimension = 'entity' THEN 1 WHEN dimension = 'key' THEN 2 ELSE 3 END`
	}
	rows, err := s.db.Query(`SELECT * FROM vocab_terms`+where+` ORDER BY `+order, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	terms := make([]map[string]any, 0)
	usedBytes := 0
	totalCount := 0
	for rows.Next() {
		term, err := scanTerm(rows)
		if err != nil {
			return nil, err
		}
		totalCount++
		if compact {
			item := map[string]any{"domain": term["domain"], "dimension": term["dimension"], "canonical_name": term["canonical_name"]}
			if term["dimension"] == "key" {
				item["category"] = term["category"]
			}
			if aliases, ok := term["aliases"].([]any); ok && len(aliases) > 0 {
				item["aliases"] = aliases
			}
			if term["value_format"] != "text" {
				item["value_format"] = term["value_format"]
				if enums, ok := term["enum_values"].([]any); ok && len(enums) > 0 {
					item["enum_values"] = enums
				}
			}
			itemBytes := len([]byte(textindex.CanonicalJSON(item)))
			if len(terms) > 0 && usedBytes+itemBytes > maxBytes && maxBytes > 0 {
				break
			}
			usedBytes += itemBytes
			terms = append(terms, item)
		} else {
			terms = append(terms, term)
		}
	}
	domainsPayload, err := s.listVocabDomains(includePending)
	if err != nil {
		return nil, err
	}
	counts, err := s.vocabCounts(normalizedDomains)
	if err != nil {
		return nil, err
	}
	payload := map[string]any{
		"version": s.VocabVersion(), "default_domain": "general",
		"value_formats": []string{"text", "number", "integer", "boolean", "date", "datetime", "enum", "json"},
		"dimensions":    []string{"entity", "key", "tag"}, "domains": domainsPayload,
		"terms": terms, "counts": counts,
	}
	if compact {
		payload["terms_count"] = totalCount
		payload["terms_returned"] = len(terms)
		payload["terms_truncated"] = len(terms) < totalCount
		payload["terms_bytes"] = usedBytes
		payload["details_omitted"] = true
	}
	return payload, rows.Err()
}

func scanTerm(row scanner) (map[string]any, error) {
	var termID, domainID, dimension, category, canonicalName, normalizedName, aliases, definition string
	var valueFormat, enumValues, examples, status, proposedBy, proposedClient, createdAt, updatedAt, reviewReason string
	var version int
	var reviewedBy, reviewedAt, mergedInto sql.NullString
	err := row.Scan(&termID, &domainID, &dimension, &category, &canonicalName, &normalizedName, &aliases,
		&definition, &valueFormat, &enumValues, &examples, &status, &version, &proposedBy,
		&proposedClient, &createdAt, &updatedAt, &reviewedBy, &reviewedAt, &reviewReason, &mergedInto)
	if err != nil {
		return nil, err
	}
	var categoryValue any
	if strings.TrimSpace(category) != "" {
		categoryValue = category
	}
	return map[string]any{
		"term_id": termID, "domain": domainID, "dimension": dimension, "category": categoryValue,
		"canonical_name": canonicalName, "aliases": loadJSON(sql.NullString{String: aliases, Valid: true}, []any{}),
		"definition": definition, "value_format": valueFormat,
		"enum_values": loadJSON(sql.NullString{String: enumValues, Valid: true}, []any{}),
		"examples":    loadJSON(sql.NullString{String: examples, Valid: true}, []any{}),
		"status":      status, "version": version, "proposed_by": proposedBy, "proposed_client": proposedClient,
		"created_at": createdAt, "updated_at": updatedAt, "reviewed_by": nullableString(reviewedBy),
		"reviewed_at": nullableString(reviewedAt), "review_reason": reviewReason,
		"merged_into": nullableString(mergedInto),
	}, nil
}

func (s *Store) listVocabDomains(includePending bool) ([]map[string]any, error) {
	query := `SELECT domain_id, name, description, status, created_at, updated_at FROM vocab_domains`
	if !includePending {
		query += ` WHERE status = 'ACTIVE'`
	} else {
		query += ` WHERE status IN ('ACTIVE','PENDING')`
	}
	query += ` ORDER BY domain_id`
	rows, err := s.db.Query(query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	for rows.Next() {
		var domainID, name, description, status, createdAt, updatedAt string
		if err := rows.Scan(&domainID, &name, &description, &status, &createdAt, &updatedAt); err != nil {
			return nil, err
		}
		result = append(result, map[string]any{
			"domain": domainID, "name": name, "description": description,
			"status": status, "created_at": createdAt, "updated_at": updatedAt,
		})
	}
	return result, rows.Err()
}

func (s *Store) vocabCounts(domains []string) (map[string]int, error) {
	query := `SELECT status, COUNT(*) FROM vocab_terms`
	params := make([]any, 0)
	if len(domains) > 0 {
		query += ` WHERE domain_id IN (` + placeholders(len(domains)) + `)`
		for _, item := range domains {
			params = append(params, item)
		}
	}
	query += ` GROUP BY status`
	rows, err := s.db.Query(query, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make(map[string]int)
	for rows.Next() {
		var status string
		var count int
		if err := rows.Scan(&status, &count); err != nil {
			return nil, err
		}
		result[status] = count
	}
	return result, rows.Err()
}

func (s *Store) CompactIndex(limit int, domains []string, maxBytes int) ([]map[string]any, error) {
	normalizedDomains, err := normalizeDomains(domains)
	if err != nil {
		return nil, err
	}
	where := "WHERE status = 'ACTIVE'"
	params := make([]any, 0)
	if len(normalizedDomains) > 0 {
		where += " AND domain IN (" + placeholders(len(normalizedDomains)) + ")"
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
	}
	if limit <= 0 {
		limit = 500
	}
	params = append(params, limit)
	rows, err := s.db.Query(`SELECT memory_id, domain, category, key, type, importance, value, updated_at
		FROM memories `+where+` ORDER BY importance DESC, updated_at DESC LIMIT ?`, params...)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := make([]map[string]any, 0)
	usedBytes := 0
	for rows.Next() {
		var memoryID, domain, category, key, memoryType, value, updatedAt string
		var importance float64
		if err := rows.Scan(&memoryID, &domain, &category, &key, &memoryType, &importance, &value, &updatedAt); err != nil {
			return nil, err
		}
		item := map[string]any{
			"memory_id": memoryID, "domain": domain, "category": category, "key": key,
			"type": memoryType, "importance": importance,
			"compact_text": "[" + category + "/" + memoryType + "] " + key + ": " + textindex.Excerpt(value, 64),
			"updated_at":   updatedAt,
		}
		itemBytes := len([]byte(textindex.CanonicalJSON(item)))
		if maxBytes > 0 && len(result) > 0 && usedBytes+itemBytes > maxBytes {
			break
		}
		usedBytes += itemBytes
		result = append(result, item)
	}
	return result, rows.Err()
}

func (s *Store) ActiveMemoryCount(domains []string) (int, error) {
	normalizedDomains, err := normalizeDomains(domains)
	if err != nil {
		return 0, err
	}
	query := `SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE'`
	params := make([]any, 0)
	if len(normalizedDomains) > 0 {
		query += ` AND domain IN (` + placeholders(len(normalizedDomains)) + `)`
		for _, item := range normalizedDomains {
			params = append(params, item)
		}
	}
	var count int
	err = s.db.QueryRow(query, params...).Scan(&count)
	return count, err
}

func countRows(db *sql.DB, query string) int {
	var count int
	if err := db.QueryRow(query).Scan(&count); err != nil {
		return 0
	}
	return count
}

func (s *Store) Health() map[string]any {
	activeCount := countRows(s.db, `SELECT COUNT(*) FROM memories WHERE status = 'ACTIVE'`)
	sourceCount := countRows(s.db, `SELECT COUNT(*) FROM sources`)
	versionCount := countRows(s.db, `SELECT COUNT(*) FROM versions`)
	ftsStatus := "ok"
	if _, err := s.db.Exec(`INSERT INTO memory_fts(memory_fts) VALUES('integrity-check')`); err != nil {
		ftsStatus = "error: " + err.Error()
	}
	status := "healthy"
	if ftsStatus != "ok" {
		status = "degraded"
	}
	return map[string]any{
		"status": status, "database": s.dbPath, "memory_count": activeCount,
		"source_count": sourceCount, "version_count": versionCount, "fts5": ftsStatus,
		"schema_version": s.GetMeta("schema_version"), "vocabulary_version": s.VocabVersion(),
		"initialized_at": s.GetMeta("initialized_at"),
		"stats": map[string]any{
			"memory_count":        countRows(s.db, `SELECT COUNT(*) FROM memories`),
			"active_memory_count": activeCount,
			"source_count":        sourceCount, "version_count": versionCount,
			"client_count":          countRows(s.db, `SELECT COUNT(*) FROM clients`),
			"open_conflicts":        countRows(s.db, `SELECT COUNT(*) FROM conflicts WHERE status = 'OPEN'`),
			"audit_count":           countRows(s.db, `SELECT COUNT(*) FROM audit_log`),
			"vocabulary_version":    s.VocabVersion(),
			"vocab_term_count":      countRows(s.db, `SELECT COUNT(*) FROM vocab_terms`),
			"vocab_active_count":    countRows(s.db, `SELECT COUNT(*) FROM vocab_terms WHERE status = 'ACTIVE'`),
			"vocab_pending_count":   countRows(s.db, `SELECT COUNT(*) FROM vocab_terms WHERE status = 'PENDING'`),
			"instruction_doc_count": countRows(s.db, `SELECT COUNT(*) FROM instruction_docs`),
		},
	}
}

func (s *Store) BootstrapRaw(domains []string, compactLimit, maxBytes, vocabMaxBytes int) (map[string]any, error) {
	compact, err := s.CompactIndex(compactLimit, domains, maxBytes)
	if err != nil {
		return nil, err
	}
	vocabulary, err := s.ListVocabulary(domains, "", "ACTIVE", true, vocabMaxBytes)
	if err != nil {
		return nil, err
	}
	instructions := make([]map[string]any, 0)
	rows, err := s.db.Query(`SELECT doc_key, title, format, version, checksum, created_at, updated_at, updated_by, updated_client FROM instruction_docs ORDER BY doc_key`)
	if err != nil {
		return nil, err
	}
	for rows.Next() {
		var docKey, title, format, checksum, createdAt, updatedAt, updatedBy, updatedClient string
		var version int
		if err := rows.Scan(&docKey, &title, &format, &version, &checksum, &createdAt, &updatedAt, &updatedBy, &updatedClient); err != nil {
			rows.Close()
			return nil, err
		}
		instructions = append(instructions, map[string]any{
			"doc_key": docKey, "title": title, "format": format, "version": version,
			"checksum": checksum, "created_at": createdAt, "updated_at": updatedAt,
			"updated_by": updatedBy, "updated_client": updatedClient,
		})
	}
	rows.Close()
	activeCount, err := s.ActiveMemoryCount(domains)
	if err != nil {
		return nil, err
	}
	global := map[string]any{}
	if doc, err := s.GetInstruction("global-memory"); err == nil {
		global = doc
	}
	return map[string]any{
		"compact_index": compact, "compact_index_count": len(compact), "compact_index_limit": compactLimit,
		"compact_index_truncated": activeCount > len(compact), "vocabulary": vocabulary,
		"instruction_docs": instructions, "global_instructions": global,
		"schema_version": s.GetMeta("schema_version"), "vocabulary_version": s.VocabVersion(),
	}, nil
}

var _ = unicode.IsSpace
