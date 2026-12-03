"""Fill services.duration_min so the duration-aware slot check can use it.

The running web app only reads this table (db._service_minutes); nothing in the
app writes it. This script is the supported write path, so it has to run on the
host that owns the database file (BOOKING_DB_PATH, else /data/bookings.db when
/data exists, else ./bookings.db - the same rule as db.py).

    python set_service_duration.py --list
    python set_service_duration.py --shop default --service "cleaning" --minutes 45
    python set_service_duration.py --shop default --service "cleaning" --delete
    python set_service_duration.py --shop default --service "x-ray" --minutes 20 --dry-run

A service without a row falls back to DEFAULT_SERVICE_MINUTES (60 by default),
so only services that differ from that default need a row.

Exit codes: 0 = done, 1 = database problem, 2 = bad arguments.
"""
import argparse
import logging
import sqlite3
from pathlib import Path

import db

logger = logging.getLogger("set_service_duration")

MAX_MINUTES = 24 * 60


def parse_minutes(raw) -> int:
    """Return a positive duration for one service; raise ValueError otherwise."""
    text = str(raw if raw is not None else "").strip()
    if not text:
        raise ValueError("minutes is required")
    try:
        value = int(text)
    except (TypeError, ValueError):
        raise ValueError("minutes must be an integer: %r" % (raw,))
    if value <= 0:
        raise ValueError("minutes must be greater than 0: %d" % value)
    if value > MAX_MINUTES:
        raise ValueError("minutes must be at most %d: %d" % (MAX_MINUTES, value))
    return value


def normalize_shop(raw) -> str:
    """Shop ids are stored lowercase, the same way db._service_minutes queries."""
    shop = str(raw if raw is not None else "").strip().lower()
    if not shop:
        raise ValueError("shop is required")
    return shop


def normalize_service(raw) -> str:
    service = str(raw if raw is not None else "").strip()
    if not service:
        raise ValueError("service is required")
    return service


def _fetch(conn, shop_id: str, service_name: str):
    return conn.execute(
        "SELECT duration_min FROM services WHERE shop_id = ? AND service_name = ?",
        (shop_id, service_name),
    ).fetchone()


def list_services(conn, shop_id: str = "") -> list:
    """Return (shop_id, service_name, duration_min) rows, sorted for stable output."""
    if shop_id:
        rows = conn.execute(
            "SELECT shop_id, service_name, duration_min FROM services"
            " WHERE shop_id = ? ORDER BY service_name",
            (shop_id,),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT shop_id, service_name, duration_min FROM services"
            " ORDER BY shop_id, service_name"
        ).fetchall()
    return [(row[0], row[1], int(row[2])) for row in rows]


def set_service(conn, shop_id: str, service_name: str, minutes: int) -> str:
    """Insert or update one duration. Returns 'created' or 'updated'."""
    if _fetch(conn, shop_id, service_name) is None:
        conn.execute(
            "INSERT INTO services (shop_id, service_name, duration_min) VALUES (?, ?, ?)",
            (shop_id, service_name, minutes),
        )
        return "created"
    conn.execute(
        "UPDATE services SET duration_min = ? WHERE shop_id = ? AND service_name = ?",
        (minutes, shop_id, service_name),
    )
    return "updated"


def delete_service(conn, shop_id: str, service_name: str) -> bool:
    """Remove the row so the service falls back to DEFAULT_SERVICE_MINUTES."""
    cursor = conn.execute(
        "DELETE FROM services WHERE shop_id = ? AND service_name = ?",
        (shop_id, service_name),
    )
    return (cursor.rowcount or 0) > 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="set_service_duration.py",
        description="Set the per-service duration used by the booking slot check.",
    )
    parser.add_argument("--shop", help="shop id, e.g. default (stored lowercase)")
    parser.add_argument("--service", help="service name exactly as stored in bookings")
    parser.add_argument("--minutes", help="duration in minutes, 1-%d" % MAX_MINUTES)
    parser.add_argument(
        "--delete",
        action="store_true",
        help="drop the row and fall back to DEFAULT_SERVICE_MINUTES",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        dest="list_rows",
        help="print the stored durations and exit",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate and report the change without writing",
    )
    parser.add_argument(
        "--create",
        action="store_true",
        help="allow creating the database file when it is missing",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    try:
        shop = normalize_shop(args.shop) if args.shop else ""
        service = normalize_service(args.service) if args.service else ""
        minutes = parse_minutes(args.minutes) if args.minutes is not None else None
    except ValueError as exc:
        parser.error(str(exc))

    path = Path(db.DB_PATH)
    if not path.exists() and not args.create:
        logger.error("database not found: %s (set BOOKING_DB_PATH or pass --create)", path)
        return 1

    if args.list_rows:
        try:
            db.init_db()
            with db._connect() as conn:
                rows = list_services(conn, shop)
        except sqlite3.Error as exc:
            logger.error("cannot read services from %s: %s", path, exc)
            return 1
        if not rows:
            logger.info("no services rows in %s%s", path, " for shop " + shop if shop else "")
            return 0
        for shop_id, service_name, value in rows:
            logger.info("%s | %s | %d", shop_id, service_name, value)
        return 0

    if not shop or not service:
        parser.error("--shop and --service are required unless --list is used")
    if not args.delete and minutes is None:
        parser.error("--minutes is required unless --delete or --list is used")

    logger.info("database: %s", path)
    try:
        db.init_db()
        with db._connect() as conn:
            before = _fetch(conn, shop, service)
            if args.delete:
                if args.dry_run:
                    logger.info(
                        "would delete %s/%s (currently %s)",
                        shop,
                        service,
                        before[0] if before else "absent",
                    )
                    return 0
                removed = delete_service(conn, shop, service)
                logger.info(
                    "%s %s/%s -> now falls back to DEFAULT_SERVICE_MINUTES",
                    "deleted" if removed else "not found",
                    shop,
                    service,
                )
                return 0
            action = "updated" if before is not None else "created"
            if args.dry_run:
                logger.info(
                    "would %s %s/%s: %s -> %d",
                    action,
                    shop,
                    service,
                    before[0] if before else "absent",
                    minutes,
                )
                return 0
            set_service(conn, shop, service, minutes)
            after = _fetch(conn, shop, service)
            logger.info(
                "%s %s/%s duration_min=%s",
                action,
                shop,
                service,
                after[0] if after else "?",
            )
    except sqlite3.Error as exc:
        logger.error("write failed on %s: %s", path, exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
