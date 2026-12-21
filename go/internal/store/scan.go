package store

import "database/sql"

type limitedScanner struct {
	scanner scanner
	count   int
}

func (s limitedScanner) Scan(dest ...any) error {
	return s.scanner.Scan(dest[:s.count]...)
}

func limitScanner(value scanner, count int) limitedScanner {
	return limitedScanner{scanner: value, count: count}
}

func nullFloat(value sql.NullFloat64, fallback float64) float64 {
	if value.Valid {
		return value.Float64
	}
	return fallback
}

func nullInt(value sql.NullInt64) int {
	if value.Valid {
		return int(value.Int64)
	}
	return 0
}
