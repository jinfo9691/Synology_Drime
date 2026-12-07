#!/usr/bin/env python3
"""Entry point of the DrimeSync service.

Usage:
    python3 main.py [--port 5055] [--host 0.0.0.0] [--foreground]
"""

import argparse
import logging
import logging.handlers
import os
import signal
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from drimesync import config, db, paths  # noqa: E402
from drimesync.runner import Runner  # noqa: E402
from drimesync.scheduler import Scheduler  # noqa: E402
from drimesync.server import serve  # noqa: E402


def setup_logging():
    logger = logging.getLogger("drimesync")
    logger.setLevel(logging.INFO)
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"
    )
    try:
        handler = logging.handlers.RotatingFileHandler(
            str(paths.log_file()), maxBytes=2 * 1024 * 1024, backupCount=3,
            encoding="utf-8",
        )
    except OSError:
        handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.propagate = False
    return logger


#: Password that is used on the very first start. It is only applied while
#: no password has been stored yet, so it never overwrites an existing one.
DEFAULT_PASSWORD = "admin123"


def ensure_admin_password(logger):
    """Set the initial admin password on the very first start."""
    settings = config.load()
    auth = settings.get("auth") or {}
    if auth.get("password_hash"):
        return None

    password = DEFAULT_PASSWORD
    from drimesync.server import hash_password

    digest, salt = hash_password(password)
    auth["password_hash"] = digest
    auth["password_salt"] = salt
    auth.setdefault("username", "admin")
    settings["auth"] = auth
    config.save(settings)

    # Also drop the password into a 0600 file so the user can find it after
    # the installation without digging through the DSM log.
    try:
        password_file = paths.home() / "INITIAL_PASSWORD.txt"
        password_file.write_text(
            "DrimeSync Web UI\n"
            "user: %s\npassword: %s\n\n"
            "Change the password in the web interface and delete this file.\n"
            % (auth.get("username", "admin"), password),
            encoding="utf-8",
        )
        os.chmod(str(password_file), 0o600)
    except OSError:
        pass

    logger.warning(
        "Initial Web UI password for user '%s': %s (change it in the settings)",
        auth.get("username", "admin"), password,
    )
    return password


def main(argv=None):
    parser = argparse.ArgumentParser(description="DrimeSync service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)

    logger = setup_logging()
    db.init()

    # Runs that were still marked "running" when the service was killed
    # (a restart of the package, a reboot of the NAS) can never finish.
    # They are closed here, otherwise they would say "running" for ever
    # and could not be stopped any more.
    stale = db.recover_stale_runs()
    if stale:
        logger.warning("Closed %d run(s) that were left behind by an earlier "
                       "session.", stale)

    settings = config.load()
    server_settings = settings.get("server") or {}
    host = args.host or server_settings.get("bind") or "0.0.0.0"
    port = args.port or int(server_settings.get("port") or 5055)
    session_hours = int(server_settings.get("session_hours") or 72)

    password = ensure_admin_password(logger)
    if password:
        logger.info("Web UI is ready - log in as '%s' with the initial password.",
                    (settings.get("auth") or {}).get("username", "admin"))

    runner = Runner()
    scheduler = Scheduler(runner)
    scheduler.start()

    httpd = serve(runner, scheduler, host=host, port=port,
                  session_hours=session_hours)
    logger.info("DrimeSync Web UI listening on http://%s:%s", host, port)

    stop_event = threading.Event()

    def shutdown(signum, frame):  # pragma: no cover - signal path
        logger.info("Shutting down")
        stop_event.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()
        # Stop the running transfers first. Otherwise rclone survives the
        # service as an orphan and keeps uploading to Drime after the package
        # has been stopped or removed.
        try:
            report = runner.shutdown()
            logger.info(
                "Stopped %d running job(s) and %d rclone process(es)",
                report["cancelled"], report["killed"],
            )
        except Exception:
            pass

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    try:
        httpd.serve_forever(poll_interval=0.5)
    finally:
        scheduler.stop()
        try:
            runner.shutdown(timeout=5)
        except Exception:
            pass
        httpd.server_close()
        logger.info("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
