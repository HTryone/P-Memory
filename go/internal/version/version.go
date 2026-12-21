package version

// Version is the single source of truth for the P-Memory release version.
// Release builds override it with -ldflags -X.
var Version = "0.6.2-go"

// ProtocolVersion is the client/server protocol revision.
const ProtocolVersion = "1.5"

// SchemaVersion is the SQLite schema revision.
const SchemaVersion = 6
