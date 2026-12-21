package store

import (
	"os"
	"regexp"
	"strings"
	"testing"
)

// TestPurgeSecretsDiskResidue scans the database file and its WAL/SHM siblings
// for plaintext credential bytes that survived the logical purge. Gated
// behind PMEMORY_PURGE_LIVE_DB.
func TestPurgeSecretsDiskResidue(t *testing.T) {
	path := strings.TrimSpace(os.Getenv("PMEMORY_PURGE_LIVE_DB"))
	if path == "" {
		t.Skip("PMEMORY_PURGE_LIVE_DB is not set")
	}
	patterns := []*regexp.Regexp{
		regexp.MustCompile(`\bpm_[A-Za-z0-9_-]{20,}\b`),
		regexp.MustCompile(`\bsk-[A-Za-z0-9_-]{20,}\b`),
		regexp.MustCompile(`\bgh[pousr]_[A-Za-z0-9]{20,}\b`),
		regexp.MustCompile(`-----BEGIN [A-Z ]*PRIVATE KEY-----`),
	}
	for _, suffix := range []string{"", "-wal", "-shm"} {
		target := path + suffix
		data, err := os.ReadFile(target)
		if err != nil {
			if os.IsNotExist(err) {
				continue
			}
			t.Fatal(err)
		}
		for _, pattern := range patterns {
			hits := pattern.FindAll(data, 3)
			if len(hits) > 0 {
				t.Errorf("%s: %d plaintext credential byte sequences remain", target, len(hits))
			}
		}
		t.Logf("%s: %d bytes scanned, no plaintext credential bytes", target, len(data))
	}
}
