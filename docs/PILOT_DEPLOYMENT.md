# Pilot Deployment and Operations

## Status and boundary

This document is the repository-owned Step 13 deployment foundation. It provides a hardened
single-instance container, automatic HTTPS reverse proxy, isolated network, persistent volumes,
health and release endpoints, encrypted backup rotation, container smoke testing, and rollback
procedure.

Step 13 is **not complete** until an approved host and hostname are selected, DNS and firewall rules
are applied, secrets are installed outside Git, the stack is started, and an invited reviewer
successfully uses the resulting HTTPS URL. The repository does not claim a live deployment merely
because the image can be built.

## Runtime architecture

```mermaid
flowchart LR
    U[Invited reviewer] -->|HTTPS 443| C[Caddy edge proxy]
    C -->|private Docker network| A[Non-root FastAPI container]
    A --> D[(Persistent pilot data volume)]
    B[One-shot backup container] --> D
    B --> E[(Encrypted backup volume)]
    M[External uptime monitor] -->|/health and /ready| C
    O[Operator] -->|release / restore / rollback| H[Docker Compose host]
```

- Only Caddy publishes host ports. The application port is not mapped to the host.
- Caddy obtains and renews the certificate and redirects HTTP to HTTPS.
- The application runs as the unprivileged `madd` user with a read-only root filesystem, all Linux
  capabilities dropped, `no-new-privileges`, bounded memory/CPU/PIDs, and a writable data volume.
- The application and proxy share an internal backend network. Caddy also has an edge network so
  it can reach the certificate authority.
- SQLite, encrypted checkpoints, and encrypted document objects remain on one persistent data
  volume. Horizontal replicas are prohibited for this pilot architecture.
- The backup job has no network and receives only the backup key plus the data/backup volumes.

## Deployment prerequisites

Use a dedicated, supported Linux host with Docker Engine and Docker Compose v2. The host requires:

1. a static public IP;
2. a controlled DNS hostname whose A/AAAA record points to that IP;
3. inbound TCP 80 and TCP/UDP 443, with administrative access restricted to approved operators;
4. an encrypted host disk, automatic security updates, accurate system time, and restricted service
   account;
5. sufficient durable capacity for the VDR, checkpoints, database, reports, and retained backups;
6. an approved off-host destination for already-encrypted `.madd-backup` archives.

Do not place confidential pilot files, real secret values, or deployment environment files in Git.

## Secrets and environment isolation

Copy `deploy/.env.pilot.example` to `deploy/.env.pilot` on the host and restrict it to the deployment
service account. Populate the exact hostname, TLS contact, immutable release SHA/image tag, volume
names, invited administrator details, and three independent 32-byte keys:

- `MADD_DOCUMENT_KEY` — encrypted VDR objects;
- `MADD_CHECKPOINT_KEY` — encrypted LangGraph checkpoints;
- `MADD_BACKUP_KEY` — encrypted backup envelopes.

Generate keys on the trusted host with `generate_document_key()` and transfer them directly into the
host secret store. Never print them into tickets, chat, CI logs, or screenshots. Losing a key makes
the associated encrypted data unrecoverable; disclosing it requires incident response and rotation.

Production-like pilot and test environments use different hostnames, volumes, administrators, and
all three keys. `MADD_AI_MODE` remains `local_demo` for the synthetic pilot. External AI mode is a
separate approval decision and must not be enabled as part of deployment.

## Build and release

From a clean checkout of the reviewed commit:

```text
docker compose --env-file deploy/.env.pilot -f deploy/compose.yaml build --pull app
docker compose --env-file deploy/.env.pilot -f deploy/compose.yaml up --detach app caddy
docker compose --env-file deploy/.env.pilot -f deploy/compose.yaml ps
```

The release identity is visible at `GET /version`; it must equal the reviewed commit SHA. The image
must never be promoted under a mutable production tag without also recording the immutable digest.
CI independently builds the container, starts it, checks `/health`, `/ready`, `/version`, the browser
entry point, the Docker health status, and the non-root user.

## HTTPS and acceptance check

After DNS propagation, verify all of the following from a network outside the host:

- `https://<host>/health` returns `{"status":"ok"}`;
- `https://<host>/ready` returns a ready database status;
- `https://<host>/version` returns the intended environment and release SHA;
- HTTP redirects to HTTPS and the certificate chain/hostname are valid;
- HSTS, CSP, anti-framing, no-sniff, referrer, and permissions headers are present;
- the login page loads without browser console or network errors;
- an invited reviewer can sign in, open only an assigned deal, run the labelled synthetic analysis,
  complete review, and download the reviewed PDF and workbook;
- an analyst cannot perform reviewer-only actions and another deal remains undiscoverable.

The stable URL is not accepted until this reviewer journey and the backup/restore drill below pass.

## Monitoring and alerting

Configure an independent HTTPS monitor, not a process inside the same host:

| Signal | Suggested pilot check | Alert condition |
| --- | --- | --- |
| Liveness | `GET /health` every minute | Two consecutive failures |
| Readiness | `GET /ready` every minute | Any sustained `503` |
| Release | `GET /version` after deployment | SHA/environment mismatch |
| TLS | Certificate expiry | Less than 21 days |
| Container | Restart/health status | Unplanned restart or unhealthy |
| Disk | Data, backup, backup scratch, and replica volume use | Warning at 70%, critical at 85% |
| Backup | Latest verified archive timestamp | Older than 26 hours |
| Login | Repeated `429`/authentication failures | Material unexplained increase |

Caddy emits JSON access logs to standard output. Tokens stay in the Authorization header and must
never be copied into log enrichment, URLs, analytics, or support screenshots. Set log retention and
access according to the pilot data policy.

## Local model capacity

The app defaults to a 2 GiB container limit, which is suitable for the evidence-only workflow.
Auto checks available RAM against each approved model's qualification and respects the container
limit. When enabling a local model, set `MADD_APP_MEMORY_LIMIT` on the approved host to leave
headroom above the model's requirement after application usage. Reserve separate capacity for the
model process and parser workers. Verify the actual Auto selection and a cited answer with the app
and parser under representative load before setting a pilot model default.

For a firm-approved local model service, add `-f deploy/compose.local-model.yaml` to the existing
Compose command. The operator supplies `MADD_PILOT_MODEL_NETWORK` for a pre-created internal
Docker network shared only by the app and model service, `MADD_OLLAMA_ORIGIN` for that service's
private address, and `MADD_QUALIFIED_MODEL_MANIFEST` for the approved read-only manifest. Keep the
model port unpublished and confirm that the installed model digest matches the manifest. Approve
the model separately for each pilot deal before testing Auto. Pass `--local-model` as the third
argument to the scheduled `deploy/backup-pilot.sh` command so the app restarts with the same
model configuration after a maintenance backup.

## Backup schedule and custody

Run the one-shot backup service after deployment and then daily during the pilot:

```text
docker compose --profile ops --env-file deploy/.env.pilot -f deploy/compose.yaml run --rm backup
```

The command creates a consistent encrypted archive, verifies it immediately, and keeps the newest
`MADD_BACKUP_RETAIN_COUNT` safely named archives. Unrelated files are never removed. Copy verified
encrypted archives from the backup volume to the approved off-host destination; apply an independent
retention policy there. The backup key must be stored separately from both locations.

The backup service stages SQLite snapshots and encrypted document copies on the dedicated
`pilot_backup_scratch` volume. Put the Docker volume storage on firm-approved encrypted disk.
Exclude scratch from independent snapshots and limit access to the backup operator. Allocate
scratch for the largest projected workspace plus SQLite snapshot overhead. Allocate separate
space for the retained archives and a full restore. Backup and verification also hold the
compressed archive in memory, so measure peak memory, disk, and backup duration on the intended
host with representative data before setting a workspace limit. After an interrupted job, inspect
scratch for leftover `madd-backup-*` directories and remove them in an approved maintenance window
after confirming the backup service has stopped.

At least once before inviting reviewers, restore a selected archive into a **new** volume and data
subdirectory, point a temporary isolated stack at that restored state, and verify `/ready`, database
records, document decryption, paused-run recovery, and review history. Never test recovery by
overwriting the active volume.

## Rollback

### Application-only rollback

1. Stop user access or place the pilot in an announced maintenance window.
2. Record the failing release SHA and preserve logs.
3. Select the last verified image digest whose database schema is compatible.
4. Set `MADD_IMAGE_TAG` and `MADD_RELEASE_SHA` to that release and recreate `app` only.
5. Verify `/health`, `/ready`, `/version`, login, deal isolation, and one read-only workflow path.

### Application-and-data recovery

1. Stop `app` and `caddy`; do not delete either active volume.
2. Create a new named data volume.
3. Mount that volume at `/data-root` in the one-shot backup container and restore the chosen archive
   into a new absent subdirectory such as `/data-root/restored`.
4. Change `MADD_PILOT_DATA_VOLUME` and `MADD_DATA_SUBDIRECTORY` to the new volume/subdirectory and
   select the matching verified image release.
5. Start the stack, run the complete acceptance check, and retain the prior volume until the incident
   review authorizes disposal.

Rollback is a controlled release operation, not `git reset`, manual SQLite editing, or deletion of
the current volume.

## Operator response guide

- **`/health` fails:** inspect container state and recent logs; restart only after recording the
  failure and confirming disk/key/config availability.
- **`/ready` returns `503`:** treat the database as unavailable or corrupt; stop writes, preserve the
  volume, and begin the restore decision process.
- **TLS fails:** keep the application port private; inspect DNS, firewall, clock, and Caddy logs.
- **Disk threshold breached:** pause uploads, take and export a verified backup, then expand storage
  under change control.
- **Key or credential exposure:** suspend access, preserve audit evidence, notify the pilot owner,
  rotate affected secrets, and evaluate data re-encryption/restoration.
- **Suspected cross-deal access or report-integrity failure:** stop the pilot immediately. These are
  critical incidents, not warnings to defer.

## Live completion evidence still required

The operator must record the approved hostname, host owner, release SHA/image digest, deployment
time, certificate result, firewall review, monitoring destination, last verified backup, restore drill,
invited reviewer, and acceptance outcome. Only then may Step 13 be marked complete and Step 14 begin.

## Private rehearsal on a developer machine

Use a separate Compose project, distinct volumes and test accounts, loopback-only published
ports, and an internal TLS certificate trusted by the test client. Use synthetic documents for
the rehearsal. The application health probe sends the configured pilot Host header while
connecting over loopback.

Fresh backup volumes inherit the backup directory owner from the image. For an older volume
that was previously initialized with different ownership, migrate the retained archives to a
writable volume or have the deployment operator correct the ownership for the runtime user.
The backup process runs as the unprivileged application user.

## Step 7 incident controls and audit

The named pilot administrator on call owns incident decisions and records a ticket reference. In
**Overview → Incident controls and audit trail**, choose **Pause AI drafting** to block new draft
requests while retaining source review, or **Suspend team access and AI drafting** to hide the
deal from non-administrators and block subsequent requests from their existing sessions. The
administrator retains investigation access. In-flight work and downloads already delivered are
outside the reach of the switch. For suspected exposure, restrict ingress as well, preserve the
audit and backups, and follow the escalation contacts in the partner pilot brief.

The audit shows the actor, timestamp, affected object and event. Sensitive read events capture
IDs and actions, without source passages, prompts, or notes. The release event records the
input document IDs and checksums, report citation IDs, rule version, review action IDs, and
provider/model IDs for referenced finding drafts. Question answer model build digests already
appear on their own events. A separate answer draft does not become a report source. The audit is
append-only through the API, and database/backup access stays restricted to operators.

For a Linux pilot host, mount the approved off-host destination as a dedicated filesystem and
grant its directory to the unprivileged backup user. Keep its retention and backup key custody
separate from the primary host. Configure the host scheduler to run the following once daily
during the approved maintenance window. Alert the incident owner on a nonzero exit, a stale
replica, or a readiness failure.

```sh
bash deploy/backup-pilot.sh /etc/deallens/.env.pilot /mnt/deallens-backup
```

The job stops application writes, creates and verifies the encrypted archive, copies and
authenticates it on the replica mount, checks the replica's recovery point age, and restarts the
app. Restore a replica with the matching or newer backup tooling into an empty volume. Before
admitting users, reapply any suspensions or account revocations made after that recovery point.
For rollback to a release predating these controls, close ingress and inspect the old app
locally. Reopen ingress only after equivalent controls are verified on the chosen release.
