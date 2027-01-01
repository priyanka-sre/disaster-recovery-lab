# disaster-recovery-lab

Can we get the data back, how long does it take, and how much is gone? This lab causes two disasters to a PostgreSQL database on a local [kind](https://kind.sigs.k8s.io/) cluster, recovers from backups and measures the answer. It is a learning project, not a production setup.

```mermaid
flowchart LR
  W[writer] -- one row every 0.2s --> DB[(PostgreSQL<br/>primary cluster)]
  W -- logs each confirmed row --> L[log outside the cluster]
  DB -- full backup and change log --> S[(backup store<br/>outside the cluster)]
  S -- restore --> R[(recovered database)]
  L -- compare --> C{what is missing?}
  R -- compare --> C
```

## Results

From three GitHub Actions runs:

| Disaster | `archive_timeout` | Confirmed rows lost | Data lost | Time to recover |
|---|---|---|---|---|
| Whole cluster lost | 5 minutes (default) | **all 1275** | the last 255s | 89 to 120s |
| Whole cluster lost | 30 seconds | 90 of 1275 | the last 18s | 104 to 112s |
| Half the rows deleted | 30 seconds | 0 of 300 | none | 47 to 52s |

The rows lost are from the third run. In the first two, the cluster was killed exactly 240 seconds in, a multiple of 30, so it always came just after an upload and the 30-second setting appeared to lose only about 2 seconds. The kill now comes mid-cycle.

## The main finding

**A healthy backup still lost every row saved in the last four minutes.**

PostgreSQL sends its change log to the backup store in segments of 16 MB. A quiet database takes a long time to fill one, so `archive_timeout` forces a partly filled segment out. The operator's default is 5 minutes. Until then, confirmed rows exist only on the database's own disk, and this disaster destroyed that disk.

Setting `archive_timeout` to 30 seconds cut the loss to 18 seconds. The setting is the real limit: the worst case is about 30 seconds, plus the time to upload. The cost is more, mostly empty, files in the store. To lose nothing, you need a second live copy in another place, not a better backup.

## The two disasters

**`cluster-loss`**: the cluster is killed and deleted while the application is writing. Recovery creates a new cluster, installs the operators and restores the database. The run fails if more is lost than `archive_timeout` allows, or if rows are missing from the middle.

**`bad-delete`**: someone deletes half the orders. A second live copy would not help here, because it would repeat the delete. The database is restored next to the damaged one, to the moment before the mistake. The run fails if any row is missing.

## Run it

You need Docker, kind, kubectl and Python 3. It has been tested only on GitHub's Linux runners.

```bash
python3 experiments.py cluster-loss --archive-timeout 5min
kind delete cluster --name recovery
python3 experiments.py bad-delete
kind delete cluster --name primary
docker rm -f backup-store
```

Unit tests: `pip install pytest && python -m pytest -q`

## Design choices

- **Compare rows, not totals.** The writer logs every row the database confirmed. The log is outside the cluster, so it survives.
- **The backup store is outside the cluster.** A backup that dies with the cluster is not a backup.
- **A restored database gets its own archive.** Writing into the old one could damage the only good copy.
- **Recovery ends when the database accepts a write**, not when the pod is running.

## Limits

- The database is tiny, so restore time here says little about a large one. Time depends on size.
- The cluster is rebuilt on a machine that is already running. Real recovery also includes noticing the problem, deciding to recover and moving the application over.
- The backup store runs on the same machine, with fixed credentials and no TLS. Losing the store is not tested.
- Backups are not encrypted, and old ones are never removed.

## Next steps

1. Add a live replica in a second cluster and compare it with restoring from backup.
2. Restore the latest backup on a schedule, and alert when that fails.
3. Repeat with a larger database to see how recovery time grows.
