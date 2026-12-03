# ha-migration

A lab for the two hardest questions in a move from one node to a three-node cluster:

1. When the PostgreSQL primary dies, is any committed data lost?
2. When the push service runs as several replicas, does anyone get the same push twice?

The repo answers both with a drill that kills things and counts the result.
It is a work sample, not a client project, and it is deliberately not a complete migration (see [Scope](#scope)).

## The drill

`drill/pg_failover_drill.py` starts a real three-node PostgreSQL cluster (one primary, two streaming standbys, synchronous replication) and three push workers sharing a queue of 20,000 notifications. Then it:

1. kills one worker with `SIGKILL` in the middle of a batch,
2. kills the primary with `SIGKILL` and promotes the most advanced standby,
3. waits for the queue to drain and compares what was sent with what was queued.

```
make drill
```

It needs only Python and the PostgreSQL server binaries, and it runs in CI on every push.

### Results

Four consecutive runs on a 2-CPU machine, PostgreSQL 16:

| Run | Batch size | Notifications | Lost | Repeat sends | Most sends for one notification | Longest write gap |
|-----|-----------:|--------------:|-----:|-------------:|--------------------------------:|------------------:|
| 1 | 20 | 20,000 | 0 | 14 | 2 | 0.21 s |
| 2 | 20 | 20,000 | 0 | 5 | 2 | 0.19 s |
| 3 | 20 | 20,000 | 0 | 15 | 2 | 0.17 s |
| 4 | 1 | 20,000 | 0 | 0 | 1 | 0.19 s |

How to read this:

- **Lost is always 0.** A claim is committed with synchronous replication before anything is sent, so it survives the loss of the primary.
- **Repeat sends come only from the killed worker.** They are the pushes it had sent but not yet recorded. They are bounded by the batch size and re-sent with the same collapse key, so APNs and FCM show the device one notification. With a batch size of 1 there were none.
- **The primary failover itself caused no repeats.** A worker that loses the database after sending keeps the acknowledgement in memory and writes it once it reconnects. It does not send again.
- **The write gap has no failure-detection time in it.** The drill promotes the standby at once. An operator such as CloudNativePG adds its own detection time on top.

## How duplicates are prevented

`push-worker/worker.py`, about 150 lines:

| Step | What happens | Why it matters |
|------|--------------|----------------|
| Claim | `SELECT ... FOR UPDATE SKIP LOCKED`, marked `sending` in the same transaction | Two replicas can never pick the same row |
| Send | The notification id is the collapse key | A repeat replaces the first push on the device |
| Ack | Marked `sent`; kept in memory and retried if the database is away | A failover between send and ack does not cause a resend |
| Reap | A claim older than the lease goes back to the queue | A dead worker's batch is not stuck forever |

Workers connect with every node in the connection string and `target_session_attrs=read-write`, so the driver finds the new primary by itself. Behind PgBouncer (`k8s/postgres/pooler.yaml`) the same code works in transaction pooling mode, because each step is a single statement.

## The same drill on Kubernetes

`drill/kind_drill.sh` is the same two kills against CloudNativePG on a local cluster: three workers labelled as three zones, a three-instance database with one synchronous replica, and PgBouncer in front.

```
make kind-drill     # needs docker, kind, kubectl and about 15 GB of free disk
make kind-down
```

The manifests in `k8s/` are checked in CI against the Kubernetes and CloudNativePG 1.24.1 schemas. The results table above is from the PostgreSQL drill; results from this one are not published here yet.

## Terraform

`terraform/modules` holds three small modules, and `terraform/envs/example` wires them together with remote state in S3 and DynamoDB locking.

| Module | What it creates |
|--------|-----------------|
| `network` | VPC over three zones, public subnets for the load balancer, private subnets for nodes, NAT per zone or shared, S3 gateway endpoint |
| `eks` | EKS control plane with encrypted secrets, one managed node group spread over the three zones, OIDC provider, core add-ons |
| `irsa` | An IAM role that exactly one Kubernetes service account can assume |

Adding capacity is one variable (`node_max`).

## Scope

This lab covers the cluster skeleton and the failure behaviour of the database and the push queue. A real migration also needs, and this repo does not contain:

- an audit of the current single node and a migration plan built from it
- the data migration and the cutover, with a rehearsal and a rollback path
- backups, WAL archiving and a tested point-in-time restore
- ingress, TLS and routing for the websites and the API
- the application workloads themselves, their autoscaling and zero-downtime deploys
- production and staging environments, monitoring, alerting and runbooks

## Layout

```
drill/          the two drills
push-worker/    worker, schema, mock push provider
k8s/            CloudNativePG cluster, PgBouncer, worker and sink
terraform/      modules and one example environment
```
