PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE sessions (
                id          TEXT PRIMARY KEY,
                started_at  TEXT NOT NULL,
                ended_at    TEXT,
                model       TEXT,
                total_turns INTEGER DEFAULT 0,
                title       TEXT
            , total_tokens INTEGER DEFAULT 0, total_cost_usd REAL DEFAULT 0.0, owner_token_hash TEXT);
INSERT INTO sessions VALUES('b18c8495d5214972','2026-12-23T23:24:57.768281+00:00','2026-12-23T23:24:57.806093+00:00','gpt-4o',2,NULL,2200,0.007,NULL);
CREATE TABLE messages (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id  TEXT NOT NULL,
                role        TEXT NOT NULL,
                content     TEXT,
                tool_name   TEXT,
                timestamp   TEXT NOT NULL,
                model       TEXT,
                FOREIGN KEY (session_id) REFERENCES sessions(id)
            );
INSERT INTO messages VALUES(1,'b18c8495d5214972','user','The harbor plan starts on Monday.',NULL,'2026-12-23T23:24:57.799786+00:00',NULL);
INSERT INTO messages VALUES(2,'b18c8495d5214972','assistant','Answer to: "--- CURRENT TIME AND DATE ---\nThe current local time is: T',NULL,'2026-12-23T23:24:57.799863+00:00','gpt-4o');
INSERT INTO messages VALUES(3,'b18c8495d5214972','user','USE read_file {"path": "plan.txt"} END',NULL,'2026-12-23T23:24:57.804569+00:00',NULL);
INSERT INTO messages VALUES(4,'b18c8495d5214972','assistant','Answer to: "--- CURRENT TIME AND DATE ---\nThe current local time is: T',NULL,'2026-12-23T23:24:57.804580+00:00','gpt-4o');
CREATE TABLE daily_spend (
                date        TEXT PRIMARY KEY,
                total_cost_usd  REAL NOT NULL DEFAULT 0.0,
                updated_at  REAL NOT NULL
            );
INSERT INTO daily_spend VALUES('2026-12-23',0.007,1798068297.8046248);
CREATE TABLE idempotency_keys (
                session_id     TEXT NOT NULL,
                idem_key       TEXT NOT NULL,
                response_json  TEXT NOT NULL,
                created_at     REAL NOT NULL,
                PRIMARY KEY (session_id, idem_key)
            );
CREATE TABLE interaction_log (
                id            TEXT PRIMARY KEY,
                session_id    TEXT NOT NULL,
                turn_id       TEXT,
                ts            TEXT NOT NULL,
                user_input    TEXT,
                agent_output  TEXT,
                tool_calls    TEXT,
                memory_hits   TEXT,
                model_used    TEXT,
                token_cost    REAL,
                tokens        INTEGER,
                rating        TEXT,
                notes         TEXT
            );
INSERT INTO interaction_log VALUES('5dc03b7e-9744-4fd0-922d-bcba1683d24e','b18c8495d5214972','677323dd','2026-12-23T23:24:57.799979+00:00','The harbor plan starts on Monday.','Answer to: "--- CURRENT TIME AND DATE ---\nThe current local time is: T','[]','[]','gpt-4o',0.0035,1100,NULL,NULL);
INSERT INTO interaction_log VALUES('ef8ef6b4-858a-4d27-8a52-7211253210e1','b18c8495d5214972','dd8c40b9','2026-12-23T23:24:57.804645+00:00','USE read_file {"path": "plan.txt"} END','Answer to: "--- CURRENT TIME AND DATE ---\nThe current local time is: T','[]','[]','gpt-4o',0.0035,1100,NULL,NULL);
CREATE TABLE daily_spend_by_modality (
            date            TEXT NOT NULL,
            modality        TEXT NOT NULL,
            total_cost_usd  REAL NOT NULL DEFAULT 0.0,
            updated_at      REAL NOT NULL,
            PRIMARY KEY (date, modality)
        );
CREATE INDEX idx_msg_session_id
                ON messages(session_id, id);
CREATE INDEX idx_interaction_session
                ON interaction_log(session_id);
COMMIT;
