package server

import "context"

type StoreQuery struct {
	Query            string
	Domain           string
	Domains          []string
	Category         string
	Type             string
	Status           string
	Entity           string
	Tag              string
	ValidFrom        string
	ValidUntil       string
	AsOf             string
	IncludeExpired   bool
	IncludeCloseouts bool
	Cursor           string
	Limit            int
	Detail           bool
}

type CloseoutQuery struct {
	Domain  string
	Domains []string
	Limit   int
	Before  string
	Query   string
}

type VocabularyQuery struct {
	Domain    string
	Domains   []string
	Dimension string
	Status    string
	Category  string
	Limit     int
}

type Store interface {
	Health(ctx context.Context) (map[string]any, error)
	Search(ctx context.Context, query StoreQuery) (map[string]any, error)
	ListMemories(ctx context.Context, query StoreQuery) (map[string]any, error)
	GetMemory(ctx context.Context, memoryID string, detail bool) (map[string]any, error)
	ListCloseouts(ctx context.Context, query CloseoutQuery) (map[string]any, error)
	ListVocabulary(ctx context.Context, query VocabularyQuery) (map[string]any, error)
	GetInstruction(ctx context.Context, docKey string) (map[string]any, error)
	ListInstructions(ctx context.Context) (map[string]any, error)
	UpdateInstruction(ctx context.Context, docKey string, payload map[string]any, identity Identity) (map[string]any, error)
	InstructionHistory(ctx context.Context, docKey string, includeContent bool) (map[string]any, error)
	ListSources(ctx context.Context, limit int, domains []string) ([]map[string]any, error)
	ListConflicts(ctx context.Context, status string, limit int, domains []string) ([]map[string]any, error)
	ListClients(ctx context.Context) ([]map[string]any, error)
	ListAudit(ctx context.Context, limit int) ([]map[string]any, error)
	AddCandidate(ctx context.Context, request CandidateRequest) (map[string]any, error)
	UpdateMemory(ctx context.Context, memoryID string, update MemoryUpdate) (map[string]any, error)
	RestoreVersion(ctx context.Context, memoryID string, version int, identity Identity) (map[string]any, error)
	ReclassifyMemory(ctx context.Context, memoryID string, entity, category, key, domain, memoryType, reason string, autoRegister bool, identity Identity) (map[string]any, error)
	DeleteMemory(ctx context.Context, memoryID string, hard bool, reason string, identity Identity) (map[string]any, error)
	CreateConflict(ctx context.Context, request ConflictRequest) (map[string]any, error)
	GetConflict(ctx context.Context, conflictID string) (map[string]any, error)
	ResolveConflict(ctx context.Context, conflictID, resolution string, identity Identity) (map[string]any, error)
	ProposeTerm(ctx context.Context, request TermRequest) (map[string]any, error)
	ReviewTerm(ctx context.Context, termID, action, reason string, identity Identity) (map[string]any, error)
	MaintenanceStatus(ctx context.Context, payload map[string]any) (map[string]any, error)
	RunMaintenance(ctx context.Context, payload map[string]any) (map[string]any, error)
	Consolidate(ctx context.Context, payload map[string]any) (map[string]any, error)
	Evolve(ctx context.Context, payload map[string]any) (map[string]any, error)
	RegisterClient(ctx context.Context, clientID, version string, capabilities []string) (map[string]any, error)
	ArchiveMemory(ctx context.Context, memoryID, status, reason string, identity Identity) (map[string]any, error)
	MergeMemories(ctx context.Context, payload map[string]any) (map[string]any, error)
	CreateSource(ctx context.Context, request SourceRequest) (map[string]any, error)
	GetSource(ctx context.Context, sourceID string) (map[string]any, error)
	History(ctx context.Context, memoryID string) ([]map[string]any, error)
	CreateDomain(ctx context.Context, payload map[string]any) (map[string]any, error)
	BatchUpdate(ctx context.Context, payload map[string]any) (map[string]any, error)
	UpdateTerm(ctx context.Context, termID string, changes map[string]any, reason string, identity Identity) (map[string]any, error)
	MergeTerm(ctx context.Context, sourceTermID, targetTermID, reason string, identity Identity) (map[string]any, error)
	RebuildIndex(ctx context.Context, payload map[string]any) (map[string]any, error)
	Bootstrap(ctx context.Context, payload map[string]any) (map[string]any, error)
}

type Identity struct {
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
	Identity       Identity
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
	Identity          Identity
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
	Identity   Identity
}

type ConflictRequest struct {
	MemoryID        string
	ProposedValue   string
	ProposedDetail  map[string]any
	ProposedSources []string
	Reason          string
	Identity        Identity
}

type SourceRequest struct {
	Domain     string
	Kind       string
	Title      string
	Content    string
	Metadata   map[string]any
	CapturedAt string
	Redacted   bool
	Identity   Identity
}
