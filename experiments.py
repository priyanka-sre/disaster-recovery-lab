"""Cause a disaster, recover from the backups and measure the result.

Usage: python3 experiments.py cluster-loss [--archive-timeout 5min]
       python3 experiments.py bad-delete   [--archive-timeout 30s]
Start with no kind cluster called "primary" or "recovery".
"""
import argparse
import json
import subprocess
import sys
import tempfile
import time

from results import compare, confirmed_rows

PLUGIN = "barman-cloud.cloudnative-pg.io"
WRITES_EVERY = 0.2  # seconds
# Not a multiple of 30: otherwise the disaster always comes just after an upload, and
# the loss looks smaller than it usually is.
WRITE_SECONDS = 255
UPLOAD_MARGIN = 15  # seconds allowed for the last segment to reach the store


def run(*command, text=None, timeout=900):
    done = subprocess.run(command, input=text, text=True, capture_output=True, timeout=timeout)
    if done.returncode:
        raise SystemExit(f"{' '.join(command)[:200]} failed:\n{done.stdout[-1500:]}{done.stderr[-1500:]}")
    return done.stdout.strip()


def kubectl(cluster, *args, **options):
    return run("kubectl", "--context", f"kind-{cluster}", *args, **options)


def sql(cluster, database, statement):
    return kubectl(cluster, "exec", f"{database}-1", "-c", "postgres", "--",
                   "psql", "-v", "ON_ERROR_STOP=1", "-At", "app", "-c", statement)


def wait_until(description, check, timeout=600):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except SystemExit:
            pass  # not there yet
        time.sleep(2)
    raise SystemExit(f"gave up after {timeout}s waiting until {description}")


def create_database(cluster, name, archive_timeout, source=None, target_time=None):
    """Create a PostgreSQL database, empty or restored from the backups of source."""
    spec = {
        "instances": 1, "storage": {"size": "1Gi"},
        "postgresql": {"parameters": {"archive_timeout": archive_timeout}},
        # serverName defaults to the database name, so each one has its own archive.
        "plugins": [{"name": PLUGIN, "isWALArchiver": True,
                     "parameters": {"barmanObjectName": "backup-store"}}],
    }
    if source:
        recovery = {"source": "backup"}
        if target_time:
            recovery["recoveryTarget"] = {"targetTime": target_time}
        spec["bootstrap"] = {"recovery": recovery}
        spec["externalClusters"] = [{"name": "backup", "plugin": {
            "name": PLUGIN,
            "parameters": {"barmanObjectName": "backup-store", "serverName": source}}}]
    resource = {"apiVersion": "postgresql.cnpg.io/v1", "kind": "Cluster",
                "metadata": {"name": name}, "spec": spec}
    wait_until("the operator accepts the database",
               lambda: kubectl(cluster, "apply", "-f", "-", text=json.dumps(resource)), 60)
    wait_until(f"{name} accepts writes",
               lambda: sql(cluster, name, "SELECT NOT pg_is_in_recovery()") == "t")


def prepare(archive_timeout):
    """Start the primary cluster with one table and one full backup.

    Return archive_timeout in seconds: the most data that a disaster should cost.
    """
    run("./setup.sh", "primary")
    create_database("primary", "shop", archive_timeout)
    sql("primary", "shop", "CREATE TABLE orders (id bigserial PRIMARY KEY, "
                           "saved_at timestamptz NOT NULL DEFAULT clock_timestamp())")
    limit = float(sql("primary", "shop", "SELECT extract(epoch FROM "
                                         "current_setting('archive_timeout')::interval)"))
    backup = {"apiVersion": "postgresql.cnpg.io/v1", "kind": "Backup",
              "metadata": {"name": "full"},
              "spec": {"method": "plugin", "cluster": {"name": "shop"},
                       "pluginConfiguration": {"name": PLUGIN}}}
    kubectl("primary", "wait", "cluster/shop", "--for=condition=ContinuousArchiving", "--timeout=3m")
    kubectl("primary", "apply", "-f", "-", text=json.dumps(backup))
    kubectl("primary", "wait", "backup/full", "--for=jsonpath={.status.phase}=completed",
            "--timeout=5m")
    print(f"full backup done, archive_timeout={limit}s", flush=True)
    return limit


def start_writer(seconds):
    """Insert rows steadily and keep a log, outside the cluster, of every confirmed row."""
    log = tempfile.NamedTemporaryFile("w+", suffix=".log")
    script = ("INSERT INTO orders DEFAULT VALUES RETURNING id, extract(epoch FROM saved_at)"
              f"\n\\watch i={WRITES_EVERY} c={round(seconds / WRITES_EVERY)}\n")
    writer = subprocess.Popen(
        ["kubectl", "--context", "kind-primary", "exec", "-i", "shop-1", "-c", "postgres", "--",
         "psql", "-At", "app"], stdin=subprocess.PIPE, stdout=log, text=True)
    writer.stdin.write(script)
    writer.stdin.close()
    return writer, log


def read_log(log):
    log.seek(0)
    rows = confirmed_rows(log.read())
    if not rows:
        raise SystemExit("the writer confirmed no rows")
    return rows


def restored_ids(cluster, database):
    return {int(line) for line in sql(cluster, database, "SELECT id FROM orders").splitlines()}


def check_usable(cluster, database):
    sql(cluster, database, "INSERT INTO orders DEFAULT VALUES")


def report(name, message):
    # "::notice" also shows the line on the GitHub Actions run page.
    print(f"::notice title={name}::{message}", flush=True)


def cluster_loss(archive_timeout):
    """The whole cluster disappears while the application is writing."""
    limit = prepare(archive_timeout)
    writer, log = start_writer(WRITE_SECONDS * 2)
    time.sleep(WRITE_SECONDS)
    killed_at = time.time()
    run("docker", "kill", "primary-control-plane")
    start = time.monotonic()
    writer.kill()
    run("kind", "delete", "cluster", "--name", "primary")
    confirmed = read_log(log)
    if killed_at - max(confirmed.values()) > 5:
        raise SystemExit("the writer had stopped before the disaster, so the result means nothing")

    run("./setup.sh", "recovery")
    platform = round(time.monotonic() - start)
    create_database("recovery", "shop-recovered", archive_timeout, source="shop")
    ids = restored_ids("recovery", "shop-recovered")
    check_usable("recovery", "shop-recovered")
    total = round(time.monotonic() - start)
    result = compare(confirmed, ids)
    name = f"cluster-loss {archive_timeout}"
    report(name, f"recovered in {total}s (new cluster and operators {platform}s, "
                 f"database {total - platform}s)")
    report(name, f"data loss: {result}")
    # Losing the newest rows is expected. Losing more than the setting allows, or rows
    # from the middle, means the backups are broken.
    return 1 if result["gap_in_middle"] or result["lost_seconds"] > limit + UPLOAD_MARGIN else 0


def bad_delete(archive_timeout):
    """Someone deletes half of the orders. The cluster itself is healthy."""
    prepare(archive_timeout)
    writer, log = start_writer(60)
    if writer.wait(timeout=180):
        raise SystemExit("the writer failed")
    confirmed = read_log(log)
    good_time = sql("primary", "shop", "SELECT to_char(clock_timestamp() AT TIME ZONE 'UTC', "
                                       "'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')")
    time.sleep(5)
    sql("primary", "shop", "DELETE FROM orders WHERE id % 2 = 0")
    start = time.monotonic()
    damaged = compare(confirmed, restored_ids("primary", "shop"))
    report("bad-delete", f"after the delete: {damaged}")
    if not damaged["lost_rows"]:
        raise SystemExit("the delete did nothing")

    # Recovery to a point in time needs the archive to reach past that point.
    position = sql("primary", "shop", "SELECT pg_walfile_name(pg_current_wal_lsn())")
    wait_until("the delete is in the archive", lambda: sql(
        "primary", "shop", f"SELECT last_archived_wal >= '{position}' FROM pg_stat_archiver") == "t")
    archived = round(time.monotonic() - start)
    create_database("primary", "shop-recovered", archive_timeout, source="shop",
                    target_time=good_time)
    result = compare(confirmed, restored_ids("primary", "shop-recovered"))
    check_usable("primary", "shop-recovered")
    total = round(time.monotonic() - start)
    report("bad-delete", f"recovered in {total}s (waiting for the archive {archived}s, "
                         f"database {total - archived}s)")
    report("bad-delete", f"after recovery: {result}")
    return 1 if result["lost_rows"] else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("experiment", choices=["cluster-loss", "bad-delete"])
    parser.add_argument("--archive-timeout", default="30s")
    options = parser.parse_args()
    experiment = cluster_loss if options.experiment == "cluster-loss" else bad_delete
    sys.exit(experiment(options.archive_timeout))
