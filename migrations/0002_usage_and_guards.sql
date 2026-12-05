CREATE TABLE IF NOT EXISTS usage_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  client_ip_hash TEXT DEFAULT '',
  action TEXT NOT NULL,
  used_server_key INTEGER DEFAULT 1,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_session_action_time ON usage_events(session_id, action, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_ip_action_time ON usage_events(client_ip_hash, action, created_at);
CREATE INDEX IF NOT EXISTS idx_usage_server_action_time ON usage_events(used_server_key, action, created_at);
