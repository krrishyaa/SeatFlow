"""Copy an unbooked legacy SeatFlow database into a freshly migrated database."""
import sqlite3
import sys
from pathlib import Path


def main():
    source, destination = (Path(arg).resolve() for arg in sys.argv[1:3])
    if source == destination or not source.is_file() or not destination.is_file():
        raise SystemExit("Provide distinct existing source and migrated destination files.")
    with sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True) as old, sqlite3.connect(destination) as new:
        old_tables = {row[0] for row in old.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        new_tables = {row[0] for row in new.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if old.execute("SELECT COUNT(*) FROM core_booking").fetchone()[0]:
            raise SystemExit("Legacy bookings require a separate conversion. No data was copied.")
        if old.execute("SELECT COUNT(*) FROM core_eventseat WHERE status <> 'AVAILABLE'").fetchone()[0]:
            raise SystemExit("Legacy held or booked seats require a separate conversion.")
        tables = sorted(t for t in old_tables & new_tables if not t.startswith("sqlite_") and t != "django_migrations")
        for table in old_tables - new_tables:
            if not table.startswith("sqlite_") and old.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]:
                raise SystemExit(f"Unrecognized nonempty table: {table}")
        new.execute("PRAGMA foreign_keys=OFF")
        for table in tables:
            if table not in ("django_content_type", "auth_permission", "django_admin_log") and new.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]:
                raise SystemExit(f"Destination contains application data in {table}.")
        with new:
            for table in tables:
                new.execute(f'DELETE FROM "{table}"')
            for table in tables:
                rows = old.execute(f'SELECT * FROM "{table}"')
                old_columns = [column[0] for column in rows.description]
                new_columns = {row[1] for row in new.execute(f'PRAGMA table_info("{table}")')}
                common = [column for column in old_columns if column in new_columns]
                indexes = [old_columns.index(column) for column in common]
                extra = ["price"] if table == "core_eventseat" and "price" not in old_columns else []
                columns = ", ".join(f'"{column}"' for column in common + extra)
                marks = ", ".join("?" for _ in common + extra)
                new.executemany(
                    f'INSERT INTO "{table}" ({columns}) VALUES ({marks})',
                    (tuple(row[i] for i in indexes) + ((0,) if extra else ()) for row in rows),
                )
            problems = new.execute("PRAGMA foreign_key_check").fetchall()
            if problems:
                raise RuntimeError(f"Foreign key validation failed: {problems[:3]}")
    print(f"Copied legacy data into {destination}")


if __name__ == "__main__":
    main()
