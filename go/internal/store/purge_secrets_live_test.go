package store

import (
	"os"
	"strings"
	"testing"
)

// TestPurgeSecretsLive is gated behind PMEMORY_PURGE_LIVE_DB and never runs by
// default. Point PMEMORY_PURGE_LIVE_DB at a database path to redact leaked
// plaintext credentials from its source documents, closeout entries and
// version snapshots.
func TestPurgeSecretsLive(t *testing.T) {
	path := strings.TrimSpace(os.Getenv("PMEMORY_PURGE_LIVE_DB"))
	if path == "" {
		t.Skip("PMEMORY_PURGE_LIVE_DB is not set")
	}
	dryRun := strings.EqualFold(strings.TrimSpace(os.Getenv("PMEMORY_PURGE_DRY_RUN")), "1")

	live, err := Open(path, false)
	if err != nil {
		t.Fatal(err)
	}
	defer live.Close()

	before, err := live.ScanCredentials("", nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("before: %v", before["summary"])

	result, err := live.PurgeSecrets(dryRun, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("purge(dry_run=%v): sources=%d/%d closeouts=%d/%d versions=%d/%d",
		dryRun,
		result.SourcesPurged, result.SourcesScanned,
		result.CloseoutsPurged, result.CloseoutsScan,
		result.VersionsPurged, result.VersionsScan)
	for _, purged := range result.Purged {
		t.Logf("purged %s %s (domain=%s)", purged.Kind, purged.ID, purged.Domain)
	}

	if dryRun {
		t.Skip("dry run only")
	}

	after, err := live.ScanCredentials("", nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Logf("after: %v", after["summary"])
	matches, _ := after["matches"].([]map[string]any)
	if len(matches) > 0 {
		t.Fatalf("still %d credential matches after purge", len(matches))
	}
}
