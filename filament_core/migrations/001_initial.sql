CREATE TABLE manufacturers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL COLLATE NOCASE UNIQUE
        CHECK (length(trim(name)) > 0),
    website TEXT
) STRICT;

CREATE TABLE material_products (
    id INTEGER PRIMARY KEY,
    manufacturer_id INTEGER NOT NULL
        REFERENCES manufacturers(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    material_family TEXT NOT NULL
        CHECK (length(trim(material_family)) > 0),
    article_number TEXT,
    color_name TEXT,
    rgb_hex TEXT CHECK (
        rgb_hex IS NULL OR (
            length(rgb_hex) = 7
            AND substr(rgb_hex, 1, 1) = '#'
            AND substr(rgb_hex, 2) NOT GLOB '*[^0-9A-Fa-f]*'
        )
    ),
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    )
) STRICT;

CREATE INDEX idx_products_manufacturer
ON material_products(manufacturer_id);

CREATE TABLE product_sources (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL
        REFERENCES material_products(id),
    source_kind TEXT NOT NULL CHECK (
        source_kind IN (
            'manufacturer', 'label', 'measurement',
            'research', 'manual', 'import'
        )
    ),
    locator TEXT,
    evidence TEXT,
    captured_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    UNIQUE (id, product_id)
) STRICT;

CREATE TABLE product_properties (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL
        REFERENCES material_products(id),
    property_key TEXT NOT NULL
        CHECK (length(trim(property_key)) > 0),
    number_value REAL,
    text_value TEXT,
    unit TEXT,
    source_id INTEGER NOT NULL,
    CHECK (
        (number_value IS NOT NULL AND text_value IS NULL)
        OR
        (number_value IS NULL AND text_value IS NOT NULL)
    ),
    CHECK (
        property_key <> 'density_g_cm3'
        OR (number_value IS NOT NULL AND number_value > 0)
    ),
    FOREIGN KEY (source_id, product_id)
        REFERENCES product_sources(id, product_id),
    UNIQUE (product_id, property_key, source_id)
) STRICT;

CREATE TABLE batches (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL
        REFERENCES material_products(id),
    batch_code TEXT NOT NULL
        CHECK (length(trim(batch_code)) > 0),
    UNIQUE (product_id, batch_code),
    UNIQUE (id, product_id)
) STRICT;

CREATE TABLE roll_sequence (
    singleton_id INTEGER PRIMARY KEY CHECK (singleton_id = 1),
    last_serial INTEGER NOT NULL CHECK (last_serial >= 0)
) STRICT;

INSERT INTO roll_sequence(singleton_id, last_serial)
VALUES (1, 0);

CREATE TRIGGER roll_sequence_no_decrease
BEFORE UPDATE ON roll_sequence
WHEN NEW.last_serial < OLD.last_serial
    OR NEW.singleton_id <> OLD.singleton_id
BEGIN
    SELECT RAISE(ABORT, 'Roll sequence cannot decrease');
END;

CREATE TRIGGER roll_sequence_no_delete
BEFORE DELETE ON roll_sequence
BEGIN
    SELECT RAISE(ABORT, 'Roll sequence cannot be deleted');
END;

CREATE TABLE spools (
    id INTEGER PRIMARY KEY,
    roll_serial INTEGER NOT NULL UNIQUE CHECK (roll_serial > 0),
    roll_number TEXT GENERATED ALWAYS AS (
        printf('F%04d', roll_serial)
    ) STORED UNIQUE,
    product_id INTEGER NOT NULL
        REFERENCES material_products(id),
    batch_id INTEGER,
    nominal_net_weight_ug INTEGER
        CHECK (nominal_net_weight_ug > 0),
    tare_weight_ug INTEGER CHECK (tare_weight_ug >= 0),
    diameter_um INTEGER CHECK (diameter_um > 0),
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'archived')),
    archive_reason TEXT CHECK (
        archive_reason IN ('empty', 'disposed', 'manual')
    ),
    archived_at TEXT,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    CHECK (
        (
            status = 'active'
            AND archive_reason IS NULL
            AND archived_at IS NULL
        )
        OR
        (
            status = 'archived'
            AND archive_reason IS NOT NULL
            AND archived_at IS NOT NULL
        )
    ),
    FOREIGN KEY (batch_id, product_id)
        REFERENCES batches(id, product_id)
) STRICT;

CREATE INDEX idx_spools_product ON spools(product_id);

CREATE TRIGGER spools_validate_serial
BEFORE INSERT ON spools
BEGIN
    SELECT CASE
        WHEN NEW.roll_serial <= (
            SELECT last_serial
            FROM roll_sequence
            WHERE singleton_id = 1
        )
        THEN RAISE(ABORT, 'Roll number already reserved or obsolete')
    END;

    SELECT CASE
        WHEN NEW.status <> 'active'
        THEN RAISE(ABORT, 'Create spool before archiving')
    END;
END;

CREATE TRIGGER spools_reserve_serial
AFTER INSERT ON spools
BEGIN
    UPDATE roll_sequence
    SET last_serial = NEW.roll_serial
    WHERE singleton_id = 1;
END;

CREATE TRIGGER spools_identity_immutable
BEFORE UPDATE OF id, roll_serial ON spools
WHEN NEW.id <> OLD.id
    OR NEW.roll_serial <> OLD.roll_serial
BEGIN
    SELECT RAISE(ABORT, 'Spool identity is permanent');
END;

CREATE TRIGGER spools_no_delete
BEFORE DELETE ON spools
BEGIN
    SELECT RAISE(ABORT, 'Spools must be archived, not deleted');
END;

CREATE TABLE printers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
        CHECK (length(trim(name)) > 0),
    manufacturer TEXT,
    model TEXT,
    integration_kind TEXT NOT NULL DEFAULT 'manual',
    enabled INTEGER NOT NULL DEFAULT 1
        CHECK (enabled IN (0, 1))
) STRICT;

CREATE TABLE nozzle_configs (
    id INTEGER PRIMARY KEY,
    printer_id INTEGER NOT NULL REFERENCES printers(id),
    name TEXT NOT NULL CHECK (length(trim(name)) > 0),
    diameter_um INTEGER NOT NULL CHECK (diameter_um > 0),
    nozzle_material TEXT,
    enabled INTEGER NOT NULL DEFAULT 1
        CHECK (enabled IN (0, 1)),
    UNIQUE (printer_id, name),
    UNIQUE (id, printer_id)
) STRICT;

CREATE TRIGGER nozzle_identity_immutable
BEFORE UPDATE OF id, printer_id, diameter_um, nozzle_material
ON nozzle_configs
WHEN NEW.id <> OLD.id
    OR NEW.printer_id <> OLD.printer_id
    OR NEW.diameter_um <> OLD.diameter_um
    OR NEW.nozzle_material IS NOT OLD.nozzle_material
BEGIN
    SELECT RAISE(ABORT, 'Create a new nozzle configuration');
END;

CREATE TABLE print_jobs (
    id INTEGER PRIMARY KEY,
    printer_id INTEGER NOT NULL REFERENCES printers(id),
    nozzle_config_id INTEGER NOT NULL,
    source_system TEXT NOT NULL
        CHECK (length(trim(source_system)) > 0),
    external_job_id TEXT NOT NULL
        CHECK (length(trim(external_job_id)) > 0),
    file_name TEXT,
    status TEXT NOT NULL DEFAULT 'planned'
        CHECK (
            status IN (
                'planned', 'printing', 'completed',
                'failed', 'cancelled'
            )
        ),
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY (nozzle_config_id, printer_id)
        REFERENCES nozzle_configs(id, printer_id),
    UNIQUE (source_system, external_job_id)
) STRICT;

CREATE TABLE print_job_materials (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES print_jobs(id),
    spool_id INTEGER NOT NULL REFERENCES spools(id),
    tool_index INTEGER NOT NULL DEFAULT 0
        CHECK (tool_index >= 0),
    estimated_weight_ug INTEGER
        CHECK (estimated_weight_ug >= 0),
    UNIQUE (job_id, spool_id, tool_index),
    UNIQUE (id, spool_id)
) STRICT;

CREATE INDEX idx_job_materials_spool
ON print_job_materials(spool_id);

CREATE TABLE inventory_entries (
    id INTEGER PRIMARY KEY,
    spool_id INTEGER NOT NULL REFERENCES spools(id),
    entry_kind TEXT NOT NULL CHECK (
        entry_kind IN ('opening', 'consumption', 'correction')
    ),
    delta_ug INTEGER NOT NULL,
    source_system TEXT NOT NULL
        CHECK (length(trim(source_system)) > 0),
    source_event_id TEXT NOT NULL
        CHECK (length(trim(source_event_id)) > 0),
    job_material_id INTEGER,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    CHECK (
        (entry_kind = 'opening' AND delta_ug >= 0)
        OR
        (entry_kind = 'consumption' AND delta_ug < 0)
        OR
        (entry_kind = 'correction' AND delta_ug <> 0)
    ),
    CHECK (
        job_material_id IS NULL
        OR entry_kind = 'consumption'
    ),
    FOREIGN KEY (job_material_id, spool_id)
        REFERENCES print_job_materials(id, spool_id),
    UNIQUE (source_system, source_event_id)
) STRICT;

CREATE UNIQUE INDEX idx_one_opening_per_spool
ON inventory_entries(spool_id)
WHERE entry_kind = 'opening';

CREATE INDEX idx_inventory_spool
ON inventory_entries(spool_id, id);

CREATE INDEX idx_inventory_job_material
ON inventory_entries(job_material_id);

CREATE VIEW spool_balances AS
SELECT
    s.id AS spool_id,
    s.roll_number,
    s.status,
    (
        SELECT SUM(i.delta_ug)
        FROM inventory_entries AS i
        WHERE i.spool_id = s.id
    ) AS remaining_weight_ug
FROM spools AS s;

CREATE VIEW selectable_spools AS
SELECT s.*, b.remaining_weight_ug
FROM spools AS s
JOIN spool_balances AS b ON b.spool_id = s.id
WHERE s.status = 'active'
    AND b.remaining_weight_ug > 0;

CREATE TRIGGER spools_validate_empty_archive
BEFORE UPDATE OF status, archive_reason ON spools
WHEN NEW.status = 'archived'
    AND NEW.archive_reason = 'empty'
    AND (
        SELECT remaining_weight_ug
        FROM spool_balances
        WHERE spool_id = OLD.id
    ) IS NOT 0
BEGIN
    SELECT RAISE(ABORT, 'Empty spool requires zero balance');
END;

CREATE TRIGGER inventory_validate_insert
BEFORE INSERT ON inventory_entries
BEGIN
    SELECT CASE
        WHEN (
            SELECT status FROM spools WHERE id = NEW.spool_id
        ) = 'archived'
        THEN RAISE(ABORT, 'Archived spool is locked')
    END;

    SELECT CASE
        WHEN NEW.entry_kind <> 'opening'
            AND NOT EXISTS (
                SELECT 1 FROM inventory_entries
                WHERE spool_id = NEW.spool_id
                    AND entry_kind = 'opening'
            )
        THEN RAISE(ABORT, 'Opening balance is required')
    END;

    SELECT CASE
        WHEN NEW.delta_ug < -COALESCE(
            (
                SELECT remaining_weight_ug
                FROM spool_balances
                WHERE spool_id = NEW.spool_id
            ), 0
        )
        THEN RAISE(ABORT, 'Negative balance is not allowed')
    END;

    SELECT CASE
        WHEN NEW.delta_ug > 9223372036854775807 - COALESCE(
            (
                SELECT remaining_weight_ug
                FROM spool_balances
                WHERE spool_id = NEW.spool_id
            ), 0
        )
        THEN RAISE(ABORT, 'Inventory overflow')
    END;
END;

CREATE TRIGGER inventory_no_update
BEFORE UPDATE ON inventory_entries
BEGIN
    SELECT RAISE(ABORT, 'Inventory history is immutable');
END;

CREATE TRIGGER inventory_no_delete
BEFORE DELETE ON inventory_entries
BEGIN
    SELECT RAISE(ABORT, 'Inventory history is immutable');
END;

CREATE TRIGGER inventory_archive_empty_spool
AFTER INSERT ON inventory_entries
WHEN (
    SELECT remaining_weight_ug
    FROM spool_balances
    WHERE spool_id = NEW.spool_id
) = 0
BEGIN
    UPDATE spools
    SET status = 'archived',
        archive_reason = 'empty',
        archived_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    WHERE id = NEW.spool_id;
END;

CREATE TRIGGER job_material_validate_insert
BEFORE INSERT ON print_job_materials
WHEN (
    SELECT status FROM print_jobs WHERE id = NEW.job_id
) IN ('planned', 'printing')
AND NOT EXISTS (
    SELECT 1 FROM selectable_spools
    WHERE id = NEW.spool_id
)
BEGIN
    SELECT RAISE(ABORT, 'Spool is not selectable');
END;

CREATE TRIGGER job_material_identity_immutable
BEFORE UPDATE OF id, job_id, spool_id, tool_index
ON print_job_materials
WHEN NEW.id <> OLD.id
    OR NEW.job_id <> OLD.job_id
    OR NEW.spool_id <> OLD.spool_id
    OR NEW.tool_index <> OLD.tool_index
BEGIN
    SELECT RAISE(ABORT, 'Job material identity is immutable');
END;

CREATE TRIGGER print_job_validate_activation
BEFORE UPDATE OF status ON print_jobs
WHEN NEW.status IN ('planned', 'printing')
    AND NEW.status <> OLD.status
    AND EXISTS (
        SELECT 1 FROM print_job_materials AS m
        WHERE m.job_id = OLD.id
            AND NOT EXISTS (
                SELECT 1 FROM selectable_spools AS s
                WHERE s.id = m.spool_id
            )
    )
BEGIN
    SELECT RAISE(ABORT, 'Job contains unavailable spool');
END;

CREATE TABLE calibrations (
    id INTEGER PRIMARY KEY,
    spool_id INTEGER NOT NULL REFERENCES spools(id),
    printer_id INTEGER NOT NULL REFERENCES printers(id),
    nozzle_config_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (
            status IN (
                'draft', 'confirmed', 'rejected', 'superseded'
            )
        ),
    calibration_date TEXT,
    confirmed_at TEXT,
    confirmed_by TEXT,
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    CHECK (
        status <> 'confirmed'
        OR (
            confirmed_at IS NOT NULL
            AND confirmed_by IS NOT NULL
            AND length(trim(confirmed_by)) > 0
        )
    ),
    FOREIGN KEY (nozzle_config_id, printer_id)
        REFERENCES nozzle_configs(id, printer_id),
    UNIQUE (id, spool_id, printer_id, nozzle_config_id)
) STRICT;

CREATE UNIQUE INDEX idx_current_confirmed_calibration
ON calibrations(spool_id, printer_id, nozzle_config_id)
WHERE status = 'confirmed';

CREATE TRIGGER calibration_scope_immutable
BEFORE UPDATE OF id, spool_id, printer_id, nozzle_config_id
ON calibrations
WHEN NEW.id <> OLD.id
    OR NEW.spool_id <> OLD.spool_id
    OR NEW.printer_id <> OLD.printer_id
    OR NEW.nozzle_config_id <> OLD.nozzle_config_id
BEGIN
    SELECT RAISE(ABORT, 'Calibration scope is immutable');
END;

CREATE TABLE calibration_values (
    id INTEGER PRIMARY KEY,
    calibration_id INTEGER NOT NULL
        REFERENCES calibrations(id),
    parameter_key TEXT NOT NULL
        CHECK (length(trim(parameter_key)) > 0),
    number_value REAL NOT NULL,
    unit TEXT,
    value_origin TEXT NOT NULL CHECK (
        value_origin IN (
            'manufacturer', 'measured', 'manual', 'imported'
        )
    ),
    evidence TEXT,
    UNIQUE (calibration_id, parameter_key)
) STRICT;

CREATE TABLE feeder_units (
    id INTEGER PRIMARY KEY,
    printer_id INTEGER NOT NULL REFERENCES printers(id),
    name TEXT NOT NULL,
    model TEXT,
    UNIQUE (printer_id, name)
) STRICT;

CREATE TABLE feeder_slots (
    id INTEGER PRIMARY KEY,
    feeder_id INTEGER NOT NULL REFERENCES feeder_units(id),
    slot_number INTEGER NOT NULL CHECK (slot_number > 0),
    UNIQUE (feeder_id, slot_number)
) STRICT;

CREATE TABLE slot_assignments (
    id INTEGER PRIMARY KEY,
    slot_id INTEGER NOT NULL REFERENCES feeder_slots(id),
    spool_id INTEGER NOT NULL REFERENCES spools(id),
    assigned_at TEXT NOT NULL DEFAULT (
        strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
    ),
    released_at TEXT,
    CHECK (
        released_at IS NULL OR released_at >= assigned_at
    )
) STRICT;

CREATE UNIQUE INDEX idx_slot_current_assignment
ON slot_assignments(slot_id)
WHERE released_at IS NULL;

CREATE UNIQUE INDEX idx_spool_current_assignment
ON slot_assignments(spool_id)
WHERE released_at IS NULL;

CREATE TRIGGER slot_assignment_validate_insert
BEFORE INSERT ON slot_assignments
WHEN NEW.released_at IS NULL
AND NOT EXISTS (
    SELECT 1 FROM selectable_spools WHERE id = NEW.spool_id
)
BEGIN
    SELECT RAISE(ABORT, 'Spool is not selectable');
END;

CREATE TRIGGER slot_assignment_identity_immutable
BEFORE UPDATE OF id, slot_id, spool_id, assigned_at
ON slot_assignments
WHEN NEW.id <> OLD.id
    OR NEW.slot_id <> OLD.slot_id
    OR NEW.spool_id <> OLD.spool_id
    OR NEW.assigned_at <> OLD.assigned_at
BEGIN
    SELECT RAISE(ABORT, 'Slot assignment identity is immutable');
END;

CREATE TRIGGER slot_assignment_no_reopen
BEFORE UPDATE OF released_at ON slot_assignments
WHEN OLD.released_at IS NOT NULL
    AND NEW.released_at IS NOT OLD.released_at
BEGIN
    SELECT RAISE(ABORT, 'Released assignment is historical');
END;

CREATE TRIGGER slot_assignment_no_delete
BEFORE DELETE ON slot_assignments
BEGIN
    SELECT RAISE(ABORT, 'Slot history is immutable');
END;

CREATE TABLE asn_profile_mappings (
    id INTEGER PRIMARY KEY,
    spool_id INTEGER NOT NULL REFERENCES spools(id),
    printer_id INTEGER NOT NULL REFERENCES printers(id),
    nozzle_config_id INTEGER NOT NULL,
    calibration_id INTEGER,
    profile_namespace TEXT NOT NULL,
    profile_name TEXT NOT NULL,
    sync_status TEXT NOT NULL DEFAULT 'pending'
        CHECK (
            sync_status IN (
                'pending', 'synced', 'stale',
                'error', 'disabled'
            )
        ),
    content_sha256 TEXT CHECK (
        content_sha256 IS NULL OR (
            length(content_sha256) = 64
            AND content_sha256 NOT GLOB '*[^0-9a-f]*'
        )
    ),
    last_synced_at TEXT,
    FOREIGN KEY (nozzle_config_id, printer_id)
        REFERENCES nozzle_configs(id, printer_id),
    FOREIGN KEY (
        calibration_id, spool_id, printer_id, nozzle_config_id
    ) REFERENCES calibrations(
        id, spool_id, printer_id, nozzle_config_id
    ),
    UNIQUE (profile_namespace, profile_name),
    UNIQUE (
        spool_id, printer_id, nozzle_config_id, profile_namespace
    )
) STRICT;
