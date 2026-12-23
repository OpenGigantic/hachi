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
INSERT INTO jobs VALUES('68d54933-5136-4811-bed2-ba7d06bc8c53','fact_extraction','extract_fact','{"session_id": "", "text": "The harbor plan starts on Monday.\nAnswer to: \"--- CURRENT TIME AND DATE ---\\nThe current local time is: T"}','pending',0,3,2.0,'sync',NULL,NULL,'',NULL,'2026-12-23T23:24:57.799627+00:00',NULL,NULL,'2026-12-23T23:24:57.799646+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('b0f9a7e9-05d6-4835-a0df-8b0ce7e67e8b','prefetch_recall','','{}','pending',0,3,2.0,'prefetch','b18c8495d5214972','677323dd','11f75788ce974fb7b03b2ded2ca42b9a',NULL,'2026-12-23T23:24:57.799735+00:00',NULL,NULL,'2026-12-23T23:24:57.799746+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('d98695a7-ce47-40bc-a2e1-fa4940d919ba','session_title','','{}','pending',0,3,2.0,'background','b18c8495d5214972',NULL,'11f75788ce974fb7b03b2ded2ca42b9a',NULL,'2026-12-23T23:24:57.800020+00:00',NULL,NULL,'2026-12-23T23:24:57.800026+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('d65d8303-32a8-4bbf-a7fc-0aa3cd29a2c9','fact_extraction','extract_fact','{"session_id": "", "text": "USE read_file {\"path\": \"plan.txt\"} END\nAnswer to: \"--- CURRENT TIME AND DATE ---\\nThe current local time is: T"}','pending',0,3,2.0,'sync',NULL,NULL,'',NULL,'2026-12-23T23:24:57.804463+00:00',NULL,NULL,'2026-12-23T23:24:57.804475+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('355f7121-f76a-4d93-b817-d143327dfdf7','prefetch_recall','','{}','pending',0,3,2.0,'prefetch','b18c8495d5214972','dd8c40b9','11f75788ce974fb7b03b2ded2ca42b9a',NULL,'2026-12-23T23:24:57.804529+00:00',NULL,NULL,'2026-12-23T23:24:57.804535+00:00',NULL,NULL,NULL,NULL);
INSERT INTO jobs VALUES('left-by-old','extract_fact','extract_fact','{"text": "User: We deploy the billing service on Thursdays.\nAgent: Noted.", "session_id": "3c0437d7e11548b6"}','pending',0,3,2.0,'background',NULL,NULL,'',NULL,'2026-12-23T23:24:59.154679+00:00',NULL,NULL,'2026-12-23T23:24:59.154686+00:00',NULL,NULL,NULL,NULL);
CREATE INDEX idx_jobs_status ON jobs (status);
COMMIT;
