
DROP TRIGGER inventory_archive_empty_spool;

DROP VIEW selectable_spools;

CREATE VIEW selectable_spools AS
SELECT s.*, b.remaining_weight_ug
FROM spools AS s
JOIN spool_balances AS b ON b.spool_id = s.id
WHERE s.status = 'active';

CREATE TRIGGER spools_no_reactivation
BEFORE UPDATE OF status ON spools
WHEN OLD.status = 'archived'
    AND NEW.status <> 'archived'
BEGIN
    SELECT RAISE(ABORT, 'Archived spool cannot be reactivated');
END;
