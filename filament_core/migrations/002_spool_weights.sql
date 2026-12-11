-- Optional measured gross weight of the physical spool.
-- Existing tare and nominal net weight remain optional.

ALTER TABLE spools
ADD COLUMN gross_weight_ug INTEGER
CHECK (
    gross_weight_ug IS NULL
    OR (
        gross_weight_ug >= 0
        AND (
            tare_weight_ug IS NULL
            OR gross_weight_ug >= tare_weight_ug
        )
    )
);

-- Unknown balance must not prevent use of an active spool.
-- A known empty balance remains unavailable.

DROP VIEW selectable_spools;

CREATE VIEW selectable_spools AS
SELECT s.*, b.remaining_weight_ug
FROM spools AS s
JOIN spool_balances AS b ON b.spool_id = s.id
WHERE s.status = 'active'
  AND (
      b.remaining_weight_ug IS NULL
      OR b.remaining_weight_ug > 0
  );
