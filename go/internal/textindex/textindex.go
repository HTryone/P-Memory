package textindex

import (
	"bytes"
	"encoding/json"
	"fmt"
	"math"
	"sort"
	"strings"
	"unicode"

	"golang.org/x/text/cases"
	"golang.org/x/text/unicode/norm"
)

type Segment struct {
	Kind string
	Text string
}

type Unit struct {
	Kind string
	Term string
}

var enStopwords = map[string]struct{}{
	"a": {}, "an": {}, "and": {}, "are": {}, "as": {}, "at": {}, "be": {}, "by": {},
	"did": {}, "do": {}, "does": {}, "for": {}, "from": {}, "had": {}, "has": {}, "have": {},
	"he": {}, "her": {}, "his": {}, "how": {}, "i": {}, "in": {}, "is": {}, "it": {}, "its": {},
	"me": {}, "my": {}, "of": {}, "on": {}, "or": {}, "our": {}, "she": {}, "that": {}, "the": {},
	"their": {}, "them": {}, "there": {}, "they": {}, "this": {}, "to": {}, "was": {}, "we": {},
	"were": {}, "what": {}, "when": {}, "where": {}, "which": {}, "who": {}, "why": {}, "will": {},
	"with": {}, "you": {}, "your": {},
}

var questionBigrams = map[string]struct{}{
	"什么": {}, "怎么": {}, "如何": {}, "是否": {}, "哪些": {}, "哪个": {}, "这个": {}, "那个": {},
	"可以": {}, "能否": {}, "请问": {}, "一下": {}, "我们": {}, "我的": {}, "你的": {}, "的是": {},
	"是不": {}, "不是": {}, "有无": {}, "多少": {}, "几时": {}, "为什": {},
}

func normalizeText(value string) string {
	return cases.Fold().String(norm.NFKC.String(value))
}

func isCJK(r rune) bool {
	return (r >= 0x3400 && r <= 0x4DBF) ||
		(r >= 0x4E00 && r <= 0x9FFF) ||
		(r >= 0xF900 && r <= 0xFAFF) ||
		(r >= 0x20000 && r <= 0x2FA1F) ||
		(r >= 0x3040 && r <= 0x30FF) ||
		(r >= 0xAC00 && r <= 0xD7AF)
}

func segments(text string) []Segment {
	normalized := normalizeText(text)
	result := make([]Segment, 0)
	kind := ""
	var buffer strings.Builder
	flush := func() {
		if buffer.Len() > 0 {
			result = append(result, Segment{Kind: kind, Text: buffer.String()})
			buffer.Reset()
		}
		kind = ""
	}
	for _, r := range normalized {
		current := ""
		if isCJK(r) {
			current = "cjk"
		} else if unicode.IsLetter(r) || unicode.IsDigit(r) {
			current = "word"
		}
		if current == "" {
			flush()
			continue
		}
		if kind != "" && kind != current {
			flush()
		}
		kind = current
		buffer.WriteRune(r)
	}
	flush()
	return result
}

func IndexTokens(text string) []string {
	tokens := make([]string, 0)
	seen := make(map[string]struct{})
	add := func(token string) {
		if token == "" {
			return
		}
		if _, ok := seen[token]; ok {
			return
		}
		seen[token] = struct{}{}
		tokens = append(tokens, token)
	}
	for _, segment := range segments(text) {
		if segment.Kind != "cjk" {
			add(segment.Text)
			continue
		}
		runes := []rune(segment.Text)
		for _, r := range runes {
			add(string(r))
		}
		for index := 0; index < len(runes)-1; index++ {
			add(string(runes[index : index+2]))
		}
	}
	return tokens
}

func flatten(value any) []string {
	if value == nil {
		return nil
	}
	if _, ok := value.(bool); ok {
		return nil
	}
	switch typed := value.(type) {
	case string:
		if strings.TrimSpace(typed) == "" {
			return nil
		}
		return []string{typed}
	case float64:
		return []string{fmt.Sprint(typed)}
	case float32:
		return []string{fmt.Sprint(typed)}
	case int:
		return []string{fmt.Sprint(typed)}
	case int64:
		return []string{fmt.Sprint(typed)}
	case json.Number:
		return []string{typed.String()}
	case map[string]any:
		keys := make([]string, 0, len(typed))
		for key := range typed {
			keys = append(keys, key)
		}
		sort.Strings(keys)
		result := make([]string, 0)
		for _, key := range keys {
			if strings.TrimSpace(key) != "" {
				result = append(result, key)
			}
			result = append(result, flatten(typed[key])...)
		}
		return result
	case []any:
		result := make([]string, 0)
		for _, item := range typed {
			result = append(result, flatten(item)...)
		}
		return result
	case []string:
		result := make([]string, 0, len(typed))
		for _, item := range typed {
			if strings.TrimSpace(item) != "" {
				result = append(result, item)
			}
		}
		return result
	default:
		return []string{fmt.Sprint(value)}
	}
}

func BuildIndexText(parts ...any) string {
	tokens := make([]string, 0)
	seen := make(map[string]struct{})
	for _, part := range parts {
		for _, text := range flatten(part) {
			for _, token := range IndexTokens(text) {
				if _, ok := seen[token]; ok {
					continue
				}
				seen[token] = struct{}{}
				tokens = append(tokens, token)
			}
		}
	}
	return strings.Join(tokens, " ")
}

func BuildSearchFields(key, entity, value, headline string, detail any, tags []string) map[string]string {
	join := func(values ...any) string {
		return BuildIndexText(values...)
	}
	if strings.TrimSpace(headline) == "" {
		headline = value
	}
	return map[string]string{
		"key":            join(key),
		"entity":         join(entity),
		"tags":           join(tags),
		"value_headline": join(headline),
		"value":          join(value),
		"detail":         join(detail),
	}
}

func QueryUnits(query string) []Unit {
	units := make([]Unit, 0)
	seen := make(map[string]struct{})
	add := func(kind, token string) {
		if token == "" {
			return
		}
		if _, ok := seen[token]; ok {
			return
		}
		seen[token] = struct{}{}
		units = append(units, Unit{Kind: kind, Term: token})
	}
	for _, segment := range segments(query) {
		if segment.Kind == "cjk" {
			runes := []rune(segment.Text)
			if len(runes) == 1 {
				add("cjk", segment.Text)
				continue
			}
			for index := 0; index < len(runes)-1; index++ {
				add("cjk", string(runes[index:index+2]))
			}
			continue
		}
		if _, stop := enStopwords[segment.Text]; !stop && len(segment.Text) >= 1 {
			add("word", segment.Text)
		}
	}
	return units
}

func FTSAllTerms(query string) (string, []Unit) {
	clauses := make([]string, 0)
	units := make([]Unit, 0)
	seen := make(map[string]struct{})
	add := func(kind, token string, clause string) {
		if _, ok := seen[token]; ok {
			return
		}
		seen[token] = struct{}{}
		units = append(units, Unit{Kind: kind, Term: token})
		clauses = append(clauses, clause)
	}
	for _, segment := range segments(query) {
		if segment.Kind == "cjk" {
			runes := []rune(segment.Text)
			candidates := []string{segment.Text}
			if len(runes) > 1 {
				candidates = candidates[:0]
				for index := 0; index < len(runes)-1; index++ {
					candidates = append(candidates, string(runes[index:index+2]))
				}
			}
			for _, token := range candidates {
				add("cjk", token, token)
			}
			continue
		}
		if _, stop := enStopwords[segment.Text]; stop {
			continue
		}
		if _, ok := seen[segment.Text]; ok {
			continue
		}
		clause := segment.Text
		if len([]rune(segment.Text)) >= 2 {
			clause += "*"
		}
		add("word", segment.Text, clause)
	}
	if len(clauses) == 0 {
		return "", nil
	}
	if len(clauses) == 1 {
		return clauses[0], units
	}
	return "(" + strings.Join(clauses, " AND ") + ")", units
}

func FTSAnyTerm(query string) (string, []Unit) {
	allUnits := QueryUnits(query)
	informative := make([]Unit, 0, len(allUnits))
	for _, unit := range allUnits {
		if unit.Kind == "cjk" {
			if _, question := questionBigrams[unit.Term]; question && len(allUnits) > 2 {
				continue
			}
		}
		informative = append(informative, unit)
	}
	selected := informative
	if len(selected) == 0 {
		selected = allUnits
	}
	clauses := make([]string, 0)
	seen := make(map[string]struct{})
	for index, unit := range selected {
		if index >= 48 {
			break
		}
		clause := unit.Term
		if unit.Kind == "word" && len([]rune(unit.Term)) >= 2 {
			clause += "*"
		}
		if _, ok := seen[clause]; ok {
			continue
		}
		seen[clause] = struct{}{}
		clauses = append(clauses, clause)
	}
	if len(clauses) == 0 {
		return "", nil
	}
	return "(" + strings.Join(clauses, " OR ") + ")", selected
}

func collapseSpace(value string) string {
	return strings.Join(strings.FieldsFunc(value, unicode.IsSpace), " ")
}

func NormalizeValue(value string) string {
	return normalizeText(collapseSpace(strings.TrimSpace(norm.NFKC.String(value))))
}

func NormalizeTag(tag string) string {
	normalized := strings.TrimSpace(norm.NFKC.String(tag))
	parts := strings.FieldsFunc(normalized, func(r rune) bool {
		return r == ' ' || unicode.IsSpace(r)
	})
	return normalizeText(strings.Join(parts, "-"))
}

var matchedFieldOrder = []string{"key", "entity", "tags", "value_headline", "value", "detail"}

func MatchUnits(units []Unit, fields map[string]string) ([]string, float64) {
	if len(units) == 0 {
		return []string{}, 0
	}
	tokenSets := make(map[string]map[string]struct{}, len(fields))
	for name, value := range fields {
		tokens := make(map[string]struct{})
		for _, token := range strings.Fields(value) {
			if token != "" {
				tokens[token] = struct{}{}
			}
		}
		tokenSets[name] = tokens
	}
	ordered := make([]string, 0, len(fields))
	seen := make(map[string]struct{}, len(fields))
	for _, name := range matchedFieldOrder {
		if _, ok := fields[name]; ok {
			ordered = append(ordered, name)
			seen[name] = struct{}{}
		}
	}
	remaining := make([]string, 0, len(fields))
	for name := range fields {
		if _, ok := seen[name]; !ok {
			remaining = append(remaining, name)
		}
	}
	sort.Strings(remaining)
	ordered = append(ordered, remaining...)
	matches := func(unit Unit, tokens map[string]struct{}) bool {
		if len(tokens) == 0 {
			return false
		}
		if _, ok := tokens[unit.Term]; ok {
			return true
		}
		if unit.Kind == "word" {
			for token := range tokens {
				if strings.HasPrefix(token, unit.Term) {
					return true
				}
			}
		}
		return false
	}
	matchedFields := make([]string, 0)
	for _, name := range ordered {
		tokens := tokenSets[name]
		for _, unit := range units {
			if matches(unit, tokens) {
				matchedFields = append(matchedFields, name)
				break
			}
		}
	}
	matchedCount := 0
	for _, unit := range units {
		found := false
		for _, tokens := range tokenSets {
			if matches(unit, tokens) {
				found = true
				break
			}
		}
		if found {
			matchedCount++
		}
	}
	coverage := float64(matchedCount) / float64(len(units))
	return matchedFields, math.Round(coverage*1e6) / 1e6
}

func Excerpt(text string, limit int) string {
	collapsed := collapseSpace(strings.TrimSpace(text))
	runes := []rune(collapsed)
	if limit < 1 || len(runes) <= limit {
		return collapsed
	}
	return strings.TrimRight(string(runes[:limit-1]), " ") + "…"
}

func jsonValue(value any) any {
	switch typed := value.(type) {
	case map[string]any:
		result := make(map[string]any, len(typed))
		for key, item := range typed {
			result[key] = jsonValue(item)
		}
		return result
	case []any:
		result := make([]any, len(typed))
		for index, item := range typed {
			result[index] = jsonValue(item)
		}
		return result
	case float32, int, int64, bool, string, json.Number, nil:
		return value
	default:
		return fmt.Sprint(value)
	}
}

func CanonicalJSON(value any) string {
	var buffer bytes.Buffer
	encoder := json.NewEncoder(&buffer)
	encoder.SetEscapeHTML(false)
	_ = encoder.Encode(jsonValue(value))
	return strings.TrimSuffix(buffer.String(), "\n")
}
