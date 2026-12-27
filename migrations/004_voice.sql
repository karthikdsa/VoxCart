CREATE TABLE IF NOT EXISTS voice_sessions (
 id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES vc_threads(id), actor TEXT NOT NULL,
 customer TEXT NOT NULL, ticket_digest TEXT UNIQUE, expires_at TEXT NOT NULL, created_at TEXT NOT NULL,
 started_at TEXT, ended_at TEXT, status TEXT NOT NULL, metrics TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS voice_owner ON voice_sessions(customer,conversation_id,status);
CREATE TABLE IF NOT EXISTS conversation_turns (
 id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES vc_threads(id), customer TEXT NOT NULL,
 channel TEXT NOT NULL CHECK(channel IN ('TEXT','CASCADED_VOICE','REALTIME_VOICE')),
 session_id TEXT REFERENCES voice_sessions(id), tool_call TEXT, created_at TEXT NOT NULL,
 status TEXT NOT NULL, result TEXT, UNIQUE(session_id,tool_call)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_turn ON conversation_turns(conversation_id) WHERE status='RUNNING';
CREATE INDEX IF NOT EXISTS voice_turns_by_thread ON conversation_turns(conversation_id,created_at);
CREATE TABLE IF NOT EXISTS voice_challenges (
 conversation_id TEXT PRIMARY KEY REFERENCES vc_threads(id), request_id TEXT NOT NULL REFERENCES approval_requests(id),
 version INTEGER NOT NULL, phrase TEXT NOT NULL, expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS voice_events (
 id TEXT PRIMARY KEY, conversation_id TEXT NOT NULL REFERENCES vc_threads(id), session_id TEXT REFERENCES voice_sessions(id),
 event TEXT NOT NULL, created_at TEXT NOT NULL, metrics TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS voice_events_time ON voice_events(conversation_id,created_at);

