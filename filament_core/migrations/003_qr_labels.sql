CREATE TABLE qr_labels (
    roll_serial INTEGER PRIMARY KEY CHECK (roll_serial > 0),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    )
) STRICT;

-- Existing rolls retain their permanent identities.

INSERT INTO qr_labels(roll_serial, created_at)
SELECT roll_serial, created_at
FROM spools
ORDER BY roll_serial;

CREATE TRIGGER qr_labels_validate_new_serial
BEFORE INSERT ON qr_labels
WHEN NEW.roll_serial <= (
    SELECT last_serial
    FROM roll_sequence
    WHERE singleton_id = 1
)
BEGIN
    SELECT RAISE(
        ABORT,
        'Label number already reserved or obsolete'
    );
END;

CREATE TRIGGER qr_labels_advance_sequence
AFTER INSERT ON qr_labels
BEGIN
    UPDATE roll_sequence
    SET last_serial = MAX(last_serial, NEW.roll_serial)
    WHERE singleton_id = 1;
END;

CREATE TRIGGER qr_labels_no_update
BEFORE UPDATE ON qr_labels
BEGIN
    SELECT RAISE(ABORT, 'Label identity is permanent');
END;

CREATE TRIGGER qr_labels_no_delete
BEFORE DELETE ON qr_labels
BEGIN
    SELECT RAISE(ABORT, 'Label numbers must not be deleted');
END;

DROP TRIGGER spools_validate_serial;

CREATE TRIGGER spools_validate_serial
BEFORE INSERT ON spools
BEGIN
    SELECT CASE
        WHEN NEW.roll_serial <= (
            SELECT last_serial
            FROM roll_sequence
            WHERE singleton_id = 1
        )
        AND NOT EXISTS (
            SELECT 1
            FROM qr_labels
            WHERE roll_serial = NEW.roll_serial
        )
        THEN RAISE(
            ABORT,
            'Roll number already reserved or obsolete'
        )
    END;

    SELECT CASE
        WHEN NEW.status <> 'active'
        THEN RAISE(
            ABORT,
            'Create spool before archiving'
        )
    END;
END;

DROP TRIGGER spools_reserve_serial;

CREATE TRIGGER spools_reserve_serial
AFTER INSERT ON spools
BEGIN
    INSERT INTO qr_labels(roll_serial)
    SELECT NEW.roll_serial
    WHERE NOT EXISTS (
        SELECT 1 FROM qr_labels
        WHERE roll_serial = NEW.roll_serial
    );

    UPDATE roll_sequence
    SET last_serial = MAX(last_serial, NEW.roll_serial)
    WHERE singleton_id = 1;
END;
