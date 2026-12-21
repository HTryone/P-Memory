package textindex

import (
	"reflect"
	"testing"
)

func TestIndexTokensChineseAndEnglish(t *testing.T) {
	got := IndexTokens("P-Memory 记忆库")
	want := []string{"p", "memory", "记", "忆", "库", "记忆", "忆库"}
	if !reflect.DeepEqual(got, want) {
		t.Fatalf("IndexTokens = %#v want %#v", got, want)
	}
}

func TestBuildIndexText(t *testing.T) {
	got := BuildIndexText("记忆测试", map[string]any{"key": "P-Memory"})
	want := "记 忆 测 试 记忆 忆测 测试 key p memory"
	if got != want {
		t.Fatalf("BuildIndexText = %q want %q", got, want)
	}
}

func TestFTSAllTerms(t *testing.T) {
	expression, units := FTSAllTerms("记忆测试")
	if expression != "(记忆 AND 忆测 AND 测试)" {
		t.Fatalf("expression = %q", expression)
	}
	if len(units) != 3 {
		t.Fatalf("units = %#v", units)
	}
}

func TestFTSAnyTermFiltersQuestionBigramsWhenMoreThanTwoUnits(t *testing.T) {
	expression, _ := FTSAnyTerm("这个 测试 记忆")
	if expression != "(测试 OR 记忆)" {
		t.Fatalf("expression = %q", expression)
	}
}

func TestNormalizeValueAndTag(t *testing.T) {
	if got := NormalizeValue("  Ａ　B\tC "); got != "a b c" {
		t.Fatalf("NormalizeValue = %q", got)
	}
	if got := NormalizeTag("  My  Tag  "); got != "my-tag" {
		t.Fatalf("NormalizeTag = %q", got)
	}
}

func TestCanonicalJSONSortedAndUTF8(t *testing.T) {
	value := map[string]any{"b": "测试", "a": 1}
	if got := CanonicalJSON(value); got != `{"a":1,"b":"测试"}` {
		t.Fatalf("CanonicalJSON = %q", got)
	}
}
