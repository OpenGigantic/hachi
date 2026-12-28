PRAGMA foreign_keys=OFF;
BEGIN TRANSACTION;
CREATE TABLE jobs (
    job_id              TEXT PRIMARY KEY,
    name                TEXT NOT NULL,
    handler_name        TEXT NOT NULL DEFAULT '',
    payload             TEXT NOT NULL DEFAULT '{}',
    status              TEXT NOT NULL DEFAULT 'pending',
    attempt             INTEGER NOT NULL DEFAULT 0,
    max_retries         INTEGER NOT NULL DEFAULT 3,
    backoff_base_secs   REAL NOT NULL DEFAULT 2.0,
    job_type            TEXT NOT NULL DEFAULT 'background',
    session_id          TEXT,
    turn_id             TEXT,
    owner_id            TEXT NOT NULL DEFAULT '',
    claim_slot          INTEGER,
    created_at          TEXT NOT NULL,
    started_at          TEXT,
    completed_at        TEXT,
    scheduled_for       TEXT,
    result_status       TEXT,
    result_output       TEXT,
    result_error        TEXT,
    result_duration     REAL
);
INSERT INTO jobs VALUES('0c088f31-4e6f-4879-a6dd-2492260068f2','fact_extraction','extract_fact','{"session_id": "", "text": "The harbor plan starts on Monday.\nAnswer to: \"The harbor plan starts on Monday.\""}','pending',0,3,2.0,'sync',NULL,NULL,'',NULL,'2026-12-23T23:47:26.313652+00:00',NULL,NULL,'2026-12-23T23:47:26.313667+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('b27ef8f6-aee3-4096-9f0c-910f00c4d53a','prefetch_recall','','{}','pending',0,3,2.0,'prefetch','d1a1207ef08b4029','1ca5c53c','ec62804388334e68ba04d6d5a3add033',NULL,'2026-12-23T23:47:26.313777+00:00',NULL,NULL,'2026-12-23T23:47:26.313785+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('88b99456-9f16-4e41-b564-1fb733cb3abc','session_title','','{}','pending',0,3,2.0,'background','d1a1207ef08b4029',NULL,'ec62804388334e68ba04d6d5a3add033',NULL,'2026-12-23T23:47:26.314121+00:00',NULL,NULL,'2026-12-23T23:47:26.314128+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('accb4e44-50f1-4fad-a86d-a2dc22beb261','fact_extraction','extract_fact','{"session_id": "", "text": "USE write_file {\"path\": \"plan.txt\", \"content\": \"Paint the harbor wall.\"} END\nAnswer to: \"Successfully wrote 22 characters to plan.txt"}','pending',0,3,2.0,'sync',NULL,NULL,'',NULL,'2026-12-23T23:47:26.321072+00:00',NULL,NULL,'2026-12-23T23:47:26.321081+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('9151ae25-d9ea-4989-86fc-3f7d2c811623','prefetch_recall','','{}','pending',0,3,2.0,'prefetch','d1a1207ef08b4029','f1312c4f','ec62804388334e68ba04d6d5a3add033',NULL,'2026-12-23T23:47:26.321150+00:00',NULL,NULL,'2026-12-23T23:47:26.321156+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('9c4d247d-cc46-4a8a-8e75-f38012a74f47','fact_extraction','extract_fact','{"session_id": "", "text": "USE read_file {\"path\": \"plan.txt\"} END\nAnswer to: \"Paint the harbor wall.\""}','pending',0,3,2.0,'sync',NULL,NULL,'',NULL,'2026-12-23T23:47:26.327174+00:00',NULL,NULL,'2026-12-23T23:47:26.327185+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('b861280b-174c-46e3-a6af-e960977ee140','prefetch_recall','','{}','pending',0,3,2.0,'prefetch','d1a1207ef08b4029','2c4106ef','ec62804388334e68ba04d6d5a3add033',NULL,'2026-12-23T23:47:26.327229+00:00',NULL,NULL,'2026-12-23T23:47:26.327234+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('left-by-old','extract_fact','extract_fact','{"text": "User: We deploy the billing service on Thursdays.\nAgent: Noted.", "session_id": "3c0437d7e11548b6"}','pending',0,3,2.0,'background',NULL,NULL,'',NULL,'2026-12-23T23:47:27.724891+00:00',NULL,NULL,'2026-12-23T23:47:27.724896+00:00',NULL,NULL,NULL,NULL);
CREATE INDEX idx_jobs_status ON jobs (status);
COMMIT;
