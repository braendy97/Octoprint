-- Explicit material properties of batches and physical spools.
-- Product catalogue data remains separate.
-- No automatic precedence or calibration rule is introduced.

CREATE TABLE scoped_properties (
    id INTEGER PRIMARY KEY,

    batch_id INTEGER REFERENCES batches(id),
    spool_id INTEGER REFERENCES spools(id),

    property_key TEXT NOT NULL CHECK (
        length(property_key) > 0
        AND substr(property_key, 1, 1) GLOB '[a-z]'
        AND property_key NOT GLOB '*[^a-z0-9_]*'
    ),

    number_value REAL,
    text_value TEXT,
    unit TEXT,

    source_kind TEXT NOT NULL CHECK (
        source_kind IN (
            'manufacturer',
            'label',
            'measurement',
            'research',
            'manual',
            'import'
        )
    ),

    locator TEXT,
    evidence TEXT,

    captured_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),

    CHECK (
        (batch_id IS NULL) <> (spool_id IS NULL)
    ),

    CHECK (
        (number_value IS NOT NULL AND text_value IS NULL)
        OR (
            number_value IS NULL
            AND text_value IS NOT NULL
            AND length(trim(text_value)) > 0
        )
    ),

    CHECK (
        number_value IS NULL
        OR number_value BETWEEN
            -1.7976931348623157e308
            AND 1.7976931348623157e308
    ),

    CHECK (
        property_key <> 'density_g_cm3'
        OR (
            number_value IS NOT NULL
            AND number_value > 0
        )
    )
) STRICT;

CREATE INDEX scoped_properties_batch_lookup
ON scoped_properties(batch_id, property_key)
WHERE batch_id IS NOT NULL;

CREATE INDEX scoped_properties_spool_lookup
ON scoped_properties(spool_id, property_key)
WHERE spool_id IS NOT NULL;
