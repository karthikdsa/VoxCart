CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS rag_documents (
 policy_id text NOT NULL, version integer NOT NULL, source text NOT NULL,
 checksum text NOT NULL, profile text NOT NULL, metadata text NOT NULL,
 active integer NOT NULL DEFAULT 1, PRIMARY KEY(policy_id,version)
);
CREATE TABLE IF NOT EXISTS rag_chunks (
 policy_id text NOT NULL, version integer NOT NULL, clause text NOT NULL,
 part integer NOT NULL, content text NOT NULL, embedding vector NOT NULL,
 PRIMARY KEY(policy_id,version,clause,part),
 FOREIGN KEY(policy_id,version) REFERENCES rag_documents(policy_id,version) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS rag_ingestions (
 id text PRIMARY KEY, created_at text NOT NULL, report text NOT NULL
);
CREATE TABLE IF NOT EXISTS vc_decisions (
 correlation text NOT NULL, position integer NOT NULL, created_at text NOT NULL,
 decision text NOT NULL, PRIMARY KEY(correlation,position)
);
CREATE TABLE IF NOT EXISTS vc_evaluations (
 correlation text NOT NULL, position integer NOT NULL, rules text NOT NULL,
 reasons text NOT NULL, PRIMARY KEY(correlation,position)
);
