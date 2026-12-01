CREATE TABLE IF NOT EXISTS audits (
  id TEXT PRIMARY KEY,
  share_id TEXT UNIQUE,
  session_id TEXT NOT NULL,
  project_name TEXT,
  playbook TEXT DEFAULT 'general',
  risk_score INTEGER DEFAULT 0,
  risk_level TEXT DEFAULT 'low',
  conflicts_count INTEGER DEFAULT 0,
  resolved_count INTEGER DEFAULT 0,
  model_name TEXT,
  payload_json TEXT NOT NULL,
  is_public INTEGER DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  audit_id TEXT,
  session_id TEXT,
  rating INTEGER NOT NULL,
  role TEXT DEFAULT 'other',
  comment TEXT DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audits_session_created ON audits(session_id, created_at);
CREATE INDEX IF NOT EXISTS idx_audits_share_id ON audits(share_id);
CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at DESC);
