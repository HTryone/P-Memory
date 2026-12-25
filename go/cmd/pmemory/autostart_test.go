package main

import (
	"strings"
	"testing"
)

func TestAutostartScriptRunsHidden(t *testing.T) {
	script := autostartScript(`D:\P-Memory\dist\pmemory-go.exe`, `D:\P-Memory\dist`)
	want := `shell.Run """D:\P-Memory\dist\pmemory-go.exe"" service start", 0, False`
	if !strings.Contains(script, want) {
		t.Fatalf("script missing hidden Run line: %s", script)
	}
	if !strings.Contains(script, `shell.CurrentDirectory = "D:\P-Memory\dist"`) {
		t.Fatalf("script missing CurrentDirectory: %s", script)
	}
	if strings.Contains(strings.ToLower(script), ".cmd") {
		t.Fatalf("script must not reference cmd: %s", script)
	}
}

func TestAutostartScriptQuotesEmbeddedQuotes(t *testing.T) {
	script := autostartScript(`C:\odd "quote"\pmemory-go.exe`, `C:\odd "quote"`)
	if !strings.Contains(script, `""quote""`) {
		t.Fatalf("embedded quotes not escaped: %s", script)
	}
}

func TestEncodeAutostartScriptIsUTF16LEWithBOM(t *testing.T) {
	got := encodeAutostartScript("ab")
	want := []byte{0xFF, 0xFE, 'a', 0, 'b', 0}
	if len(got) != len(want) {
		t.Fatalf("len=%d want %d", len(got), len(want))
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("byte %d = %x, want %x", i, got[i], want[i])
		}
	}
}
