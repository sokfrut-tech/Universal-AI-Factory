-- Legacy index snapshots are immutable evidence of what was imported.
CREATE TRIGGER legacy_records_no_update
BEFORE UPDATE ON legacy_records BEGIN
    SELECT RAISE(ABORT, 'legacy_records are append-only');
END;

CREATE TRIGGER legacy_records_no_delete
BEFORE DELETE ON legacy_records BEGIN
    SELECT RAISE(ABORT, 'legacy_records are append-only');
END;
