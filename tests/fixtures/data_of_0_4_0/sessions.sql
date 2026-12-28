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
INSERT INTO sessions VALUES('d1a1207ef08b4029','2026-12-23T23:47:26.277384+00:00','2026-12-23T23:47:26.328691+00:00','gpt-4o',3,NULL,5500,0.0175,NULL);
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
INSERT INTO messages VALUES(1,'d1a1207ef08b4029','user','The harbor plan starts on Monday.',NULL,'2026-12-23T23:47:26.313825+00:00',NULL);
INSERT INTO messages VALUES(2,'d1a1207ef08b4029','assistant','Answer to: "The harbor plan starts on Monday."',NULL,'2026-12-23T23:47:26.313909+00:00','gpt-4o');
INSERT INTO messages VALUES(3,'d1a1207ef08b4029','user','USE write_file {"path": "plan.txt", "content": "Paint the harbor wall."} END',NULL,'2026-12-23T23:47:26.321191+00:00',NULL);
INSERT INTO messages VALUES(4,'d1a1207ef08b4029','assistant','Answer to: "Successfully wrote 22 characters to plan.txt',NULL,'2026-12-23T23:47:26.321203+00:00','gpt-4o');
INSERT INTO messages VALUES(5,'d1a1207ef08b4029','user','USE read_file {"path": "plan.txt"} END',NULL,'2026-12-23T23:47:26.327264+00:00',NULL);
INSERT INTO messages VALUES(6,'d1a1207ef08b4029','assistant','Answer to: "Paint the harbor wall."',NULL,'2026-12-23T23:47:26.327273+00:00','gpt-4o');
CREATE TABLE daily_spend (
                date        TEXT PRIMARY KEY,
                total_cost_usd  REAL NOT NULL DEFAULT 0.0,
                updated_at  REAL NOT NULL
            );
INSERT INTO daily_spend VALUES('2026-12-23',0.0175,1798069646.3273118);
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
INSERT INTO interaction_log VALUES('8ab2370b-8a77-4a9d-a785-5492550677bc','d1a1207ef08b4029','1ca5c53c','2026-12-23T23:47:26.314072+00:00','The harbor plan starts on Monday.','Answer to: "The harbor plan starts on Monday."','[]','[]','gpt-4o',0.0035,1100,NULL,NULL);
INSERT INTO interaction_log VALUES('747a46c1-0e7a-44d2-a05d-3b5e3facdd0d','d1a1207ef08b4029','f1312c4f','2026-12-23T23:47:26.321273+00:00','USE write_file {"path": "plan.txt", "content": "Paint the harbor wall."} END','Answer to: "Successfully wrote 22 characters to plan.txt','["write_file"]','[]','gpt-4o',0.007000000000000001,2200,NULL,NULL);
INSERT INTO interaction_log VALUES('b4df18c2-c0ce-404a-a7ae-ecd35d57d2de','d1a1207ef08b4029','2c4106ef','2026-12-23T23:47:26.327330+00:00','USE read_file {"path": "plan.txt"} END','Answer to: "Paint the harbor wall."','["read_file"]','[]','gpt-4o',0.007000000000000001,2200,NULL,NULL);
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
