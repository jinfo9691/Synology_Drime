"""Execution of backup and restore jobs."""

import os
import re
import threading
import time

from . import config, db, paths, planner, remote_folders, scanner
from .drime_client import DrimeClient
from .rclone_engine import RcloneCancelled, RcloneEngine, RcloneError, terminate_all


class RunCancelled(Exception):
    """The run was stopped by the user."""


#: How many uploaded files are collected before the manifest is written.
#: One transaction per file would mean one commit (and one fsync) per file,
#: which is slow on a NAS and keeps the write lock of the database busy -
#: that is what made a second job fail with "database is locked".
MANIFEST_BATCH = 200

#: Regular expression used to pull the transfer counters out of rclone's
#: statistics output.
_TRANSFER_RE = re.compile(
    r"Transferred:\s+(?P<done>[0-9.]+\s*\w+)\s*/\s*(?P<total>[0-9.]+\s*\w+),\s*(?P<pct>\d+)%",
    re.IGNORECASE,
)

_SIZE_RE = re.compile(r"^([0-9.]+)\s*([KMGT]i?B?)$", re.IGNORECASE)

#: The timestamp and level rclone puts in front of every log line.
_LOG_PREFIX_RE = re.compile(
    r"^\d{4}/\d{2}/\d{2}\s+\d{1,2}:\d{2}:\d{2}\s+\w+\s*:?\s*"
)
_UNITS = {
    "B": 1,
    "KIB": 1024,
    "MIB": 1024 ** 2,
    "GIB": 1024 ** 3,
    "TIB": 1024 ** 4,
    "KB": 1000,
    "MB": 1000 ** 2,
    "GB": 1000 ** 3,
    "TB": 1000 ** 4,
}


def _remote_folder_missing(exc):
    """Does this rclone error mean "the remote folder does not exist"?

    ``rclone lsjson`` reports a missing target folder as "directory not
    found"; that is not a problem for the first backup run because
    ``rclone copy`` creates the folder while it transfers.
    """
    text = str(exc).lower()
    return "directory not found" in text or "folder not found" in text


def copied_file_name(line):
    """Extract the transferred file name from an rclone log line.

    rclone writes either ``<file>: Copied (new)`` or ``Copied (new): <file>``
    depending on the version, so both shapes are accepted.
    """
    text = _LOG_PREFIX_RE.sub("", str(line).strip())
    for marker in ("Copied (new)", "Copied (replaced)"):
        index = text.find(marker)
        if index < 0:
            continue
        before = text[:index].strip()
        after = text[index + len(marker):].strip()
        if after.startswith(":"):
            name = after[1:].strip()
        else:
            name = before.rstrip(":").strip()
        return name or None
    return None


def parse_size(text):
    """Convert an rclone size string (``1.234 GiB``) into bytes."""
    if not text:
        return 0
    match = _SIZE_RE.match(text.strip())
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).upper()
    return int(value * _UNITS.get(unit, 1))


class Cancellation(object):
    """Cooperative cancellation flag shared with the scheduler."""

    def __init__(self):
        self._event = threading.Event()

    def cancel(self):
        self._event.set()

    def cancelled(self):
        return self._event.is_set()

    def wait(self, seconds):
        return self._event.wait(seconds)


class Runner(object):
    """Runs jobs.

    A single job never runs twice in parallel. How many *different* jobs
    may run at the same time is limited by ``max_concurrent_jobs`` (default
    one): a NAS is a small machine and two parallel transfers would fight
    over the bandwidth, the disk and the state database. The jobs that do
    not fit are queued and start as soon as a slot is free.
    """

    #: How many jobs may wait in the queue before new requests are refused.
    MAX_QUEUE = 20

    def __init__(self, engine_factory=None, client_factory=None,
                 max_concurrent=None):
        self._engine_factory = engine_factory or self._default_engine
        self._client_factory = client_factory or self._default_client
        self._lock = threading.Lock()
        self._running = {}
        self._cancellations = {}
        self._run_ids = {}
        self._queue = []
        self._max_concurrent = max_concurrent

    @staticmethod
    def _default_engine():
        settings = config.load()
        return RcloneEngine(token=(settings.get("drime") or {}).get("token", ""))

    @staticmethod
    def _default_client(token):
        return DrimeClient(token=token)

    # -- public API -------------------------------------------------------

    def is_running(self, job_id):
        with self._lock:
            return job_id in self._running

    def is_queued(self, job_id):
        with self._lock:
            return any(entry["job_id"] == job_id for entry in self._queue)

    def max_concurrent(self):
        """How many jobs may run at the same time."""
        if self._max_concurrent is not None:
            return max(1, int(self._max_concurrent))
        settings = config.load()
        transfer = settings.get("transfer") or {}
        try:
            value = int(transfer.get("max_concurrent_jobs") or 1)
        except (TypeError, ValueError):
            value = 1
        return max(1, value)

    def queue_state(self):
        """Return the jobs that are waiting for a free slot."""
        with self._lock:
            return [
                {"job_id": entry["job_id"], "run_id": entry["run_id"],
                 "trigger": entry["trigger"]}
                for entry in self._queue
            ]

    def cancel(self, job_id):
        """Stop the job - whether it is running or still queued."""
        with self._lock:
            cancellation = self._cancellations.get(job_id)
            if cancellation:
                cancellation.cancel()
                return True
            for entry in list(self._queue):
                if entry["job_id"] == job_id:
                    self._queue.remove(entry)
                    queued_run = entry["run_id"]
                    break
            else:
                return False
        db.finish_run(queued_run, "cancelled", "已取消（尚未開始執行）")
        return True

    def cancel_run(self, run_id):
        """Stop a single run - whether it is running or still queued.

        A job can have several run records; the older ones are leftovers of
        an earlier session and have no worker behind them. Stopping one of
        those must not interrupt the transfer that is going on right now.

        Returns True when a worker was asked to stop or a queued run was
        removed from the queue.
        """
        queued = False
        with self._lock:
            for entry in list(self._queue):
                if entry["run_id"] == run_id:
                    self._queue.remove(entry)
                    queued = True
                    break
            if not queued:
                for job_id, current in self._run_ids.items():
                    if current != run_id:
                        continue
                    cancellation = self._cancellations.get(job_id)
                    if cancellation:
                        cancellation.cancel()
                        return True
                    return False
        if queued:
            db.finish_run(run_id, "cancelled", "已取消（尚未開始執行）")
            return True
        return False

    def shutdown(self, timeout=15.0):
        """Stop every running job and leave no transfer behind.

        This is called when the package is stopped or uninstalled. The jobs
        are asked to stop first, so the rclone processes are terminated
        cleanly; whatever is still running afterwards is killed directly.
        Otherwise rclone would survive the service as an orphan and keep
        uploading to Drime after the package is gone.
        """
        with self._lock:
            cancellations = list(self._cancellations.values())
            queued = list(self._queue)
            self._queue = []
        for cancellation in cancellations:
            cancellation.cancel()
        for entry in queued:
            db.finish_run(entry["run_id"], "cancelled", "服務已停止")
        deadline = time.time() + timeout
        while time.time() < deadline:
            with self._lock:
                if not self._running:
                    break
            time.sleep(0.2)
        killed = terminate_all()
        return {"cancelled": len(cancellations) + len(queued), "killed": killed}

    def start(self, job_id, trigger="manual"):
        """Start a backup job - or queue it when no slot is free.

        Returns the id of the run record. The record has the status
        ``queued`` when the job had to wait for a free slot.
        """
        job = db.get_job(job_id)
        if not job:
            raise ValueError("Unknown job %s" % job_id)
        limit = self.max_concurrent()
        with self._lock:
            # The lock is not re-entrant, so the queue is checked inline.
            if job_id in self._running or any(
                    entry["job_id"] == job_id for entry in self._queue):
                raise RuntimeError("Job %s is already running" % job_id)
            if len(self._running) >= limit:
                if len(self._queue) >= self.MAX_QUEUE:
                    raise RuntimeError("Too many jobs are waiting")
                run_id = db.start_run(job_id, trigger=trigger, action="backup",
                                      status="queued")
                self._queue.append({"job_id": job_id, "run_id": run_id,
                                    "trigger": trigger,
                                    "cancellation": Cancellation()})
                return run_id
            cancellation = Cancellation()
            self._cancellations[job_id] = cancellation
            self._running[job_id] = cancellation
            run_id = db.start_run(job_id, trigger=trigger, action="backup")
        self._launch(job, trigger, cancellation, run_id)
        return run_id

    def start_restore(self, job_id, target_path, rel_paths=None, trigger="manual"):
        """Restore files from the remote back onto the NAS."""
        job = db.get_job(job_id)
        if not job:
            raise ValueError("Unknown job %s" % job_id)
        run_id = db.start_run(job_id, trigger=trigger, action="restore")
        thread = threading.Thread(
            target=self._restore_guarded,
            args=(job, target_path, rel_paths or [], run_id),
            name="drimesync-restore-%s" % job_id,
            daemon=True,
        )
        thread.start()
        return run_id

    # -- internals --------------------------------------------------------

    def _execute_guarded(self, job, trigger, cancellation, run_id):
        try:
            self.execute(job, trigger=trigger, cancellation=cancellation,
                         run_id=run_id)
        except Exception:
            pass
        finally:
            with self._lock:
                self._running.pop(job["id"], None)
                self._cancellations.pop(job["id"], None)
                self._run_ids.pop(job["id"], None)
            self._pump_queue()

    def _launch(self, job, trigger, cancellation, run_id):
        """Start the worker thread of a job."""
        thread = threading.Thread(
            target=self._execute_guarded,
            args=(job, trigger, cancellation, run_id),
            name="drimesync-job-%s" % job["id"],
            daemon=True,
        )
        thread.start()
        return thread

    def _pump_queue(self):
        """Start the queued jobs that fit into the slots that are free."""
        limit = self.max_concurrent()
        while True:
            with self._lock:
                if len(self._running) >= limit or not self._queue:
                    return
                entry = self._queue.pop(0)
                job_id = entry["job_id"]
                if job_id in self._running:
                    continue
                job = db.get_job(job_id)
                if not job:
                    continue
                cancellation = entry["cancellation"]
                self._cancellations[job_id] = cancellation
                self._running[job_id] = cancellation
            self._launch(job, entry["trigger"], cancellation, entry["run_id"])

    def _restore_guarded(self, job, target_path, rel_paths, run_id):
        try:
            self._restore(job, target_path, rel_paths, run_id)
        except Exception as exc:
            db.append_log(run_id, "error", "Restore failed: %s" % exc)
            db.finish_run(run_id, "failed", str(exc))

    def _remote(self, job, engine):
        """Point rclone at the Drime remote that belongs to this job."""
        remote_name = engine.remote_name(job["id"])
        engine.write_config([(remote_name, job.get("remote_workspace_id") or "0", None)])
        path = (job.get("remote_path") or "").strip("/")
        return remote_name, ("%s:%s" % (remote_name, path)) if path else "%s:" % remote_name

    @staticmethod
    def _bind_engine(engine, job_id):
        """Give the engine a configuration file of its own.

        Two jobs that run at the same time must not share the rclone config:
        each of them rewrites the file with its own remote definition, so the
        transfer that is already running would lose its remote and fail.
        """
        try:
            engine.config_path = str(paths.rclone_conf(job_id))
        except Exception:
            pass
        return engine

    def execute(self, job, trigger="manual", cancellation=None, run_id=None):
        """Run a full backup pass for ``job`` and return the run id."""
        settings = config.load()
        token = (settings.get("drime") or {}).get("token", "")
        if run_id is None:
            run_id = db.start_run(job["id"], trigger=trigger, action="backup")
        else:
            # The job was queued and waited for a free slot.
            db.set_run_status(run_id, "running")
        with self._lock:
            self._run_ids[job["id"]] = run_id
        counters = {"total": 0, "uploaded": 0, "skipped": 0, "failed": 0,
                    "deleted": 0, "bytes": 0}
        state = {"cancelled": False}

        def log(level, message):
            db.append_log(run_id, level, message)

        try:
            if not token:
                raise RuntimeError("No Drime API token configured")
            local_path = os.path.abspath(job.get("local_path") or "")
            if not os.path.isdir(local_path):
                raise RuntimeError("Local folder does not exist: %s" % local_path)

            engine = self._bind_engine(self._engine_factory(), job["id"])
            if not engine.available():
                raise RuntimeError("rclone binary is missing from the package")
            remote_name, remote_root = self._remote(job, engine)
            log("info", "Remote %s -> %s" % (remote_name, remote_root))

            log("info", "Scanning %s" % local_path)
            scan_result = scanner.scan(
                local_path,
                include_patterns=job.get("include_patterns") or "",
                exclude_patterns=job.get("exclude_patterns") or "",
                max_size_mb=job.get("max_size_mb") or 0,
                min_size_kb=job.get("min_size_kb") or 0,
                follow_symlinks=bool(job.get("follow_symlinks")),
            )
            for warning in scan_result.warnings[:10]:
                log("warn", warning)
            log("info", "Found %d files (%.2f MiB)" % (
                len(scan_result.files), scan_result.total_bytes / 1048576.0))

            manifest = db.manifest_for(job["id"])
            remote_files = {}
            try:
                remote_files = engine.list_files(remote_root)
            except RcloneError as exc:
                if _remote_folder_missing(exc):
                    # Normal on the very first run: the target folder does not
                    # exist on Drime yet. "rclone copy" creates it while the
                    # files are transferred.
                    log("info", "遠端資料夾尚未建立（%s），將於傳輸時自動建立" % remote_root)
                else:
                    log("warn", "Could not list the remote folder: %s" % exc)

            plan = planner.build(
                scan_result,
                manifest,
                remote_files=remote_files,
                duplicate_policy=job.get("duplicate_policy") or "replace",
            )
            counters["total"] = plan.total
            counters["skipped"] = len(plan.skip)
            log("info", "Plan: %d new, %d changed, %d unchanged, %d removed" % (
                len(plan.upload), len(plan.replace), len(plan.skip), len(plan.removed)))

            if cancellation and cancellation.cancelled():
                state["cancelled"] = True
                raise RunCancelled("Cancelled before the transfer started")

            # The folder structure is created before the first file is
            # transferred, so the remote mirrors the local layout right away.
            self._create_remote_folders(job, token, plan, log)

            counters["bytes"] = self._transfer(
                engine, job, local_path, remote_root, plan, log, cancellation,
                counters, run_id
            )

            if job.get("mode") == "mirror" and plan.removed:
                counters["deleted"] = self._delete_remote(
                    engine, remote_root, plan.removed, log
                )

            if state["cancelled"]:
                db.finish_run(run_id, "cancelled",
                              "Cancelled after %d uploads" % counters["uploaded"],
                              counters)
            else:
                db.finish_run(
                    run_id,
                    "success",
                    "%d uploaded, %d unchanged, %d failed" % (
                        counters["uploaded"], counters["skipped"], counters["failed"]),
                    counters,
                )
            db.touch_last_run(job["id"])
            return run_id
        except RunCancelled:
            state["cancelled"] = True
            log("warn", "執行已停止")
            db.finish_run(run_id, "cancelled",
                          "Stopped after %d uploads" % counters["uploaded"],
                          counters)
            db.touch_last_run(job["id"])
            return run_id
        except Exception as exc:
            log("error", str(exc))
            db.finish_run(run_id, "failed", str(exc), counters)
            db.touch_last_run(job["id"])
            raise

    # -- transfer steps ----------------------------------------------------

    def _create_remote_folders(self, job, token, plan, log):
        """Create the remote folder structure before the files are uploaded."""
        entries = plan.upload + plan.replace
        if not entries:
            return
        workspace_id = job.get("remote_workspace_id") or "0"
        remote_path = job.get("remote_path") or ""
        try:
            client = self._client_factory(token)
            created = remote_folders.create_structure(
                client,
                workspace_id=workspace_id,
                remote_path=remote_path,
                rel_paths=[item.rel_path for item in entries],
                log=log,
            )
        except Exception as exc:
            log("warn", "Could not prepare the remote folder structure: %s" % exc)
            return
        log("info", "遠端資料夾結構準備完成（本次新建 %d 個資料夾）" % created)

    def _transfer(self, engine, job, local_path, remote_root, plan, log, cancellation,
                  counters, run_id):
        """Upload everything the plan asks for. Returns bytes transferred."""
        transferred = 0
        job_id = job["id"]

        straight = [item for item in plan.replace if item.remote_name == item.rel_path]
        renamed = [item for item in plan.replace if item.remote_name != item.rel_path]

        # 1) Brand new files - a single batched copy.
        if plan.upload:
            transferred += self._copy_batch(
                engine, job_id, local_path, remote_root, plan.upload, log, counters,
                run_id, cancellation
            )

        # 2) Changed files - drop the stale remote copy first, then upload
        #    again. Drime refuses two entries with the same name and rclone
        #    would skip a file whose size did not change.
        if straight:
            log("info", "Replacing %d changed files" % len(straight))
            self._delete_remote(engine, remote_root,
                                [item.rel_path for item in straight], log, quiet=True)
            transferred += self._copy_batch(
                engine, job_id, local_path, remote_root, straight, log, counters, run_id,
                cancellation
            )

        # 3) Collisions that asked for a renamed copy: upload under the new
        #    name first, only then remove the old entry.
        if renamed:
            self._copy_renamed(engine, job_id, local_path, remote_root, renamed, log,
                                counters, cancellation)
        return transferred

    def _copy_batch(self, engine, job_id, local_path, remote_root, entries, log,
                    counters, run_id, cancellation=None):
        if not entries:
            return 0
        listing = self._write_listing("upload", [item.rel_path for item in entries])
        total = len(entries)
        index = {}
        for item in entries:
            index[item.rel_path.replace("\\", "/")] = item
        uploaded = []      # the entries rclone has confirmed
        uploaded_paths = set()
        pending = []       # the entries that are not written to the manifest yet

        def flush():
            """Write the manifest entries that are still pending."""
            if not pending:
                return
            db.record_files(job_id, pending)
            del pending[:]

        def on_copied(name):
            """Called for every file rclone finished."""
            rel = str(name).replace("\\", "/").lstrip("./")
            item = index.get(rel)
            if item is None:
                for candidate in entries:
                    candidate_rel = candidate.rel_path.replace("\\", "/")
                    if rel.endswith("/" + candidate_rel):
                        item = candidate
                        break
            if item is None:
                return
            uploaded.append(item)
            uploaded_paths.add(item.rel_path)
            pending.append({
                "rel_path": item.rel_path,
                "remote_path": item.remote_name,
                "size": item.size,
                "mtime": item.mtime,
                "status": "uploaded",
            })
            if len(pending) >= MANIFEST_BATCH:
                flush()

        meter = _TransferMeter(on_events=self._event_logger(run_id, total),
                               on_file=on_copied)
        try:
            log("info", "Uploading %d files" % total)
            engine.copy(
                local_path,
                remote_root,
                files_from=listing,
                extra=[
                    # Drime exposes neither hashes nor modification times, so
                    # rclone would consider a file with an unchanged size as
                    # "already there". --no-check-dest copies regardless.
                    "--no-check-dest",
                    "--stats", "5s",
                    "--log-level", "INFO",
                ],
                on_line=meter.feed,
                cancel=cancellation,
            )
            meter.flush()
            for message in meter.messages[:50]:
                log("info", message)
            # One transaction for the whole batch instead of one per file.
            db.record_files(job_id, [
                {"rel_path": item.rel_path, "remote_path": item.remote_name,
                 "size": item.size, "mtime": item.mtime, "status": "uploaded"}
                for item in entries
            ])
            del pending[:]
            counters["uploaded"] += len(entries)
            return meter.bytes
        except RcloneCancelled:
            # The user pressed "stop": the files that made it through are
            # kept in the manifest, the rest is simply still pending.
            meter.flush()
            flush()
            log("warn", "已停止傳輸（已完成 %d/%d 個檔案）" % (len(uploaded), total))
            counters["uploaded"] += len(uploaded)
            raise RunCancelled("transfer stopped by the user")
        except RcloneError as exc:
            log("error", "Transfer failed: %s" % exc)
            flush()
            counters["failed"] += len(entries) - len(uploaded)
            if len(uploaded) < len(entries):
                db.record_files(job_id, [
                    {"rel_path": item.rel_path, "remote_path": item.remote_name,
                     "size": item.size, "mtime": item.mtime, "status": "failed"}
                    for item in entries if item.rel_path not in uploaded_paths
                ])
            raise
        finally:
            self._remove_listing(listing)

    @staticmethod
    def _event_logger(run_id, total):
        """Turn the meter's events into run log lines.

        Every finished transfer is logged on its own line, so the log always
        shows which file is currently being worked on.
        """

        def on_events(events):
            rows = []
            for kind, index, text in events:
                if kind == "file":
                    rows.append(("info", "上傳 %d/%d：%s" % (index, total, text)))
                else:
                    rows.append(("info", text))
            db.append_logs(run_id, rows)

        return on_events

    def _copy_renamed(self, engine, job_id, local_path, remote_root, entries, log,
                      counters, cancellation=None):
        for item in entries:
            if cancellation is not None and cancellation.cancelled():
                raise RunCancelled("transfer stopped by the user")
            source = os.path.join(local_path, item.rel_path)
            destination = "%s/%s" % (remote_root.rstrip("/"), item.remote_name)
            try:
                engine.execute_stream(
                    ["copyto", source, destination, "--stats", "5s",
                     "--log-level", "INFO"],
                    on_line=lambda line: None,
                    cancel=cancellation,
                )
                log("info", "Uploaded %s as %s" % (item.rel_path, item.remote_name))
                db.record_file(job_id, item.rel_path, item.size, item.mtime,
                               status="uploaded", remote_path=item.remote_name)
                counters["uploaded"] += 1
            except RcloneCancelled:
                log("warn", "已停止傳輸（%s 尚未上傳）" % item.rel_path)
                raise RunCancelled("transfer stopped by the user")
            except RcloneError as exc:
                log("error", "Could not upload %s: %s" % (item.rel_path, exc))
                db.record_file(job_id, item.rel_path, item.size, item.mtime,
                               status="failed", remote_path=item.remote_name)
                counters["failed"] += 1
        # The original remote entry is only removed after the new copy exists.
        self._delete_remote(engine, remote_root,
                            [item.rel_path for item in entries], log, quiet=True)

    def _delete_remote(self, engine, remote_root, rel_paths, log, quiet=False):
        if not rel_paths:
            return 0
        listing = self._write_listing("delete", rel_paths)
        try:
            engine.delete(
                remote_root,
                files_from=listing,
                extra=["--log-level", "INFO"],
            )
            if not quiet:
                log("info", "Deleted %d remote files" % len(rel_paths))
            return len(rel_paths)
        except RcloneError as exc:
            log("error", "Could not delete remote files: %s" % exc)
            return 0
        finally:
            self._remove_listing(listing)

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _write_listing(kind, rel_paths):
        path = paths.home() / ("drimesync-%s-%s.txt" % (kind, int(time.time() * 1000)))
        with open(path, "w", encoding="utf-8") as handle:
            for rel_path in rel_paths:
                handle.write(rel_path.replace("\\", "/") + "\n")
        return path

    @staticmethod
    def _remove_listing(path):
        try:
            os.remove(str(path))
        except OSError:
            pass

    def _restore(self, job, target_path, rel_paths, run_id):
        def log(level, message):
            db.append_log(run_id, level, message)

        try:
            token = (config.load().get("drime") or {}).get("token", "")
            if not token:
                raise RuntimeError("No Drime API token configured")
            engine = self._bind_engine(self._engine_factory(), job["id"])
            _, remote_root = self._remote(job, engine)
            os.makedirs(target_path, exist_ok=True)
            args = ["copy", remote_root, target_path, "--stats", "5s",
                    "--log-level", "INFO"]
            listing = None
            if rel_paths:
                listing = self._write_listing("restore", rel_paths)
                args.extend(["--files-from-raw", str(listing)])
            log("info", "Restoring into %s" % target_path)
            engine.execute_stream(args, lambda line: log("info", line))
            db.finish_run(run_id, "success", "Restored into %s" % target_path,
                          {"total": len(rel_paths) or 1, "uploaded": len(rel_paths) or 1})
        except Exception as exc:
            log("error", str(exc))
            db.finish_run(run_id, "failed", str(exc))
        finally:
            if listing:
                self._remove_listing(listing)


class _TransferMeter(object):
    """Parses the statistics output of rclone.

    rclone reports every finished transfer on its own log line ("<file>:
    Copied (new)"). Those lines are forwarded to the run log right away, so
    the log always shows which file is currently being worked on.
    """

    FLUSH_EVERY = 50
    FLUSH_SECONDS = 1.0

    def __init__(self, on_events=None, on_file=None):
        self.bytes = 0
        self.messages = []
        self.files = 0
        self.names = []
        self._on_events = on_events
        self._on_file = on_file
        self._pending = []
        self._last_flush = time.time()

    def feed(self, line):
        match = _TRANSFER_RE.search(line)
        if match:
            self.bytes = parse_size(match.group("total"))
            self._emit("progress", "已傳輸 %s（%s%%）"
                       % (match.group("total"), match.group("pct")))
            return

        name = copied_file_name(line)
        if name:
            self.files += 1
            self.names.append(name)
            if self._on_file:
                try:
                    self._on_file(name)
                except Exception:
                    # A broken callback must not stop the transfer.
                    pass
            self._emit("file", name)
            return

        if len(self.messages) < 200:
            self.messages.append(line.strip())

    def _emit(self, kind, text):
        self._pending.append((kind, self.files, text))
        if len(self._pending) >= self.FLUSH_EVERY or \
                (time.time() - self._last_flush) >= self.FLUSH_SECONDS:
            self.flush()

    def flush(self):
        if not self._pending:
            return
        pending, self._pending = self._pending, []
        self._last_flush = time.time()
        if self._on_events:
            self._on_events(pending)
