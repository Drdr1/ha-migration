-- Queue of push notifications. One row per (notification, device).
CREATE TABLE IF NOT EXISTS notifications (
    id          bigserial PRIMARY KEY,
    device_id   text        NOT NULL,
    payload     jsonb       NOT NULL DEFAULT '{}',
    status      text        NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'sending', 'sent')),
    claimed_by  text,
    claimed_at  timestamptz,
    attempts    int         NOT NULL DEFAULT 0,
    sent_at     timestamptz
);

-- Workers only ever scan rows that still need work.
CREATE INDEX IF NOT EXISTS notifications_todo
    ON notifications (id) WHERE status <> 'sent';
