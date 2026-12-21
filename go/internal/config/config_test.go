package config

import (
	"strings"
	"testing"
)

func TestValidateRejectsSidecarMode(t *testing.T) {
	settings := Default()
	settings.Vector.Mode = VectorSidecar
	if err := Validate(settings); err == nil {
		t.Fatal("sidecar mode should be rejected while unimplemented")
	}
}

func TestValidateRejectsInvalidUpstream(t *testing.T) {
	settings := Default()
	settings.UpstreamURL = "not-a-url"
	if err := Validate(settings); err == nil {
		t.Fatal("invalid upstream should be rejected")
	}
}

func TestValidateScopes(t *testing.T) {
	settings := Default()
	settings.Scopes = map[string][]string{"test-key": {"read", "write_candidate"}}
	if err := Validate(settings); err != nil {
		t.Fatalf("valid scopes rejected: %v", err)
	}
	settings.Scopes["test-key"] = []string{"write_everything"}
	if err := Validate(settings); err == nil || !strings.Contains(err.Error(), "unsupported scope") {
		t.Fatalf("invalid scope error = %v", err)
	}
	settings.Scopes = map[string][]string{" ": {"read"}}
	if err := Validate(settings); err == nil {
		t.Fatal("empty API key should be rejected")
	}
}
