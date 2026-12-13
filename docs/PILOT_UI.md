# Step 6 Pilot UI and Runtime

## Purpose

Step 6 provides a minimum browser workflow for a finance reviewer. It connects the Step 3 screen
contracts to the Step 4 persistent database and encrypted storage boundary, the Step 5 identity and
deal-isolation controls, and the completed V1 diligence workflow. It does not change the V1 analysis
logic or imply production readiness.

## Reviewer journey

1. Sign in with an invited pilot account.
2. View only the deal workspaces the account is authorized to access.
3. Create a deal when signed in as the pilot administrator.
4. Open its overview, document, analysis, finding, financial, review, and report views.
5. Enter diligence questions and run them against the bundled demo or uploaded files.
6. Inspect evidence-linked findings, retained conflicts, missing information, and deterministic
   financial outputs.
7. Complete the explicit human-review gate when authorized as a reviewer or administrator.
8. Read the final evidence-linked report after the workflow releases it.

## Analyze uploaded evidence

In **Documents**, choose **Upload documents** and select the extracted PDF, XLSX, CSV, text,
Markdown, or HTML files. Check which files were indexed and resolve any upload issues.
Then open **Analysis** and enter one question per line under Financial, Commercial, Legal,
or Operational. Leave unused workstreams blank. Each run needs at least one question of up to
500 characters. There is no fixed question count. **Run analysis** searches the readable documents
using the questions you submitted. Expand **Evidence by question** to inspect the matching source
excerpts, their locations, and any retrieval warnings. Submitted questions and matches are saved
with the run. The Analysis tab reuses the latest questions as editable inputs for a new run.

On a rerun, DealLens can reuse retrieved passages for identical questions in the same workstream
when the document corpus and retrieval configuration match. It searches new and edited questions
and recomputes findings from the current question set. A document or release change triggers fresh
retrieval. The **What changed since the last run?** section shows searches, reuse, removed questions,
and finding changes. It also provides the previous PDF if that run released a report. An explicit
approval from that report can carry forward when both the finding and its cited evidence match.
Changed findings and open conflicts still require review. The review screen identifies the source
run and reviewer for carried approvals. Removed findings and remaining critical information gaps
can require a scope confirmation before the next report is released.

Uploaded finance compares evidence-backed revenue and reported EBITDA where the period, currency,
and units can be established. Adjusted EBITDA, normalized working capital, adjusted net debt, and
calculated customer concentration remain unknown until their schedules can be mapped and reviewed.
Uploaded analysis requires human review before report release. **Run demo analysis** uses the same
question input with the bundled synthetic corpus when the workspace has no uploaded documents.

API clients starting either type of analysis must send the question list as JSON in the
`POST /pilot/deals/{deal_id}/runs?source=uploaded` or `?source=demo` request.

```json
{"questions":[{"workstream":"legal_contractual","text":"Which customers must consent to a change of control?"}]}
```

## Deal rules

Open **Rules & Methodology** on an M&A workspace. Reviewers and pilot administrators can add,
edit, disable, or remove configurable rules. Deal analysts can read them. Each rule has a finding
title, a severity, and conditions combined with **All (AND)** or **Any (OR)**. For example, change
the largest-customer threshold from 20% to 25%, or add a rule for adjusted net debt above an amount
in the deal currency. Conditions compare supported deal-level metrics. Contract expiry and
customer share are deal-level measurements and do not imply that both refer to the same customer.

**Preview changes** uses the latest run’s evidence when available. Unknown inputs remain unknown.
**Publish rules** creates a version scoped to the deal. Future runs snapshot that policy and
create source-linked findings for rules that trigger. Earlier runs retain their rule snapshot
and decisions. Released reports and financial exports identify published rule versions.
Core calculations, evidence controls, access, and review gates remain part of the engine.

## Model assistance

When an adapter is configured, **Evidence by question** offers **Draft cited answer** for a
submitted question. It sends only the selected question and its retrieved excerpts to the adapter.
Each factual point must cite a supplied excerpt verbatim. The answer can flag conflicting or
insufficient evidence. These on-demand drafts stay separate from formal findings and reports.

**Rules & Methodology** also accepts a plain-language request to add, update, disable, or remove
a rule. DealLens validates the proposed change against the same metric and condition schema as
the manual editor. Review the proposed change, apply it to the draft, then use the existing
**Preview changes** and **Publish rules** controls. Suggesting a change does not publish it.

The two workflows call `StructuredModel.generate` with a task, context, instructions, and output
schema. Supply an adapter through `PilotApplicationRuntime(model_assistance=...)` when a model
is selected. The default starts with drafting disabled. Tests use an injected mock.

## Runtime

The `madd-pilot-api` command starts one local FastAPI application that serves the authenticated API
and static browser UI. It uses the existing pilot database, encrypted-document store, session
service, deal authorization service, and persistent LangGraph checkpoint store.

Required configuration:

- `MADD_CHECKPOINT_KEY`: URL-safe base64 for a 32-byte checkpoint encryption key.
- `MADD_BOOTSTRAP_ADMIN_EMAIL`: optional initial local pilot administrator email.
- `MADD_BOOTSTRAP_ADMIN_PASSWORD`: bootstrap password; must meet the configured password policy.
- `MADD_BOOTSTRAP_ADMIN_NAME`: administrator display name.
- `MADD_PILOT_DATA_DIR`: local directory for the SQLite database, encrypted objects, and workflow
  checkpoints. It defaults to `pilot-data` and is excluded from Git.

Example local start:

```powershell
$env:MADD_CHECKPOINT_KEY = "<base64-encoded-32-byte-key>"
$env:MADD_BOOTSTRAP_ADMIN_EMAIL = "reviewer@example.com"
$env:MADD_BOOTSTRAP_ADMIN_PASSWORD = "<strong-local-passphrase>"
$env:MADD_BOOTSTRAP_ADMIN_NAME = "Pilot Reviewer"
& .\.venv\Scripts\python.exe -m ma_due_diligence.pilot_api_cli
```

Open `http://127.0.0.1:8000/`. The bootstrap account is created only when the configured email does
not already exist. The browser uses session storage to carry the access token across refreshes in
the same tab. The UI verifies the token with the server before restoring the workspace and clears
it on sign-out or when the server rejects the session.
The address bar tracks the active workspace page so Back and Forward can reopen prior views.

## API boundary

The browser uses authenticated, deal-scoped endpoints to list and create deals, start and restore a
run, submit review decisions, and retrieve the report. The server independently enforces every
permission; hiding a UI action is not treated as authorization.

Run requests accept `source=uploaded` or `source=demo`. Uploaded analysis reads only documents
belonging to the selected deal and retains their upload IDs in evidence. The workflow persists
encrypted checkpoints so the server can restore and resume the run after restart.

## Security and data handling

- Passwords are verified by the Step 5 Argon2 service.
- Opaque sessions are revocable and stored server-side as hashes.
- Deal access is checked on every run, review, and report endpoint.
- Analysts can run an analysis but cannot release a reviewed report.
- Reviewers and pilot administrators can submit the controlled review action.
- Unknown or unauthorized deal/run identifiers return non-disclosing not-found responses.
- No real pilot documents are accepted in this step.

## Verification

Automated tests cover static delivery, the authenticated reviewer run-review-report journey, the
analyst prohibition on review, and the existing Step 5 isolation suite. The CI container job also
runs Chromium against a disposable pilot database. It checks sign-in across refresh, Back and
Forward, sign-out, and the upload-to-report flow, including the three grouped review decisions
required before release.

To run the browser suite locally, start a disposable pilot instance on `127.0.0.1` with
`MADD_ENVIRONMENT=ci`, `MADD_AI_MODE=disabled`, and test-only keys and bootstrap credentials.
Set `MADD_BROWSER_BASE_URL`, `MADD_BOOTSTRAP_ADMIN_EMAIL`, and `MADD_BOOTSTRAP_ADMIN_PASSWORD`
for the test process. The suite requires a loopback CI instance because it creates test workspaces.
From `tests/browser`, install the locked dependencies and run the suite with Node.js 22:

```sh
npm ci --ignore-scripts
npx --no-install playwright install chromium
npm test
```

## Known limitations

- The UI is a minimum local pilot interface, not a deployed multi-tenant product.
- Step 6 uses the synthetic VDR only; Step 7 subsequently adds the real upload inventory.
- Step 9 subsequently adds complete per-finding dispositions and immutable decision history.
- Step 10 subsequently adds reviewed PDF and Excel downloads generated from final application state.
- Deployment, monitoring, backup, and rollback controls are Step 13.

## Local model settings

Set `MADD_LOCAL_MODELS=1` when starting the local pilot to expose model settings in **Analysis** and enable explicit plain-language rule drafts. Set `MADD_OLLAMA_ORIGIN` only if Ollama is on a different loopback port or at `host.docker.internal` from a local Docker container. The adapter sends question passages to the configured local Ollama instance. It uses direct HTTP, blocks redirects, and excludes cloud tags.

The rule editor accepts explicit threshold changes, enabling or disabling a named rule, removing a named rule, and adding supported conditions. For example, "Raise customer concentration to 45%" drafts a change to the matching customer rule, while "Raise concentration to 45%" asks for the exact name. For additions, specify a title, severity, metric, comparison, and a threshold with units. For example, "Add a high rule called 'High adjusted debt' when adjusted net debt exceeds USD 75 million." The preview and publish steps still apply.

### Qualify a local answer model

For the evaluated local pilot, point `MADD_LOCAL_MODEL_MANIFEST` at `deploy/qualified-local-models.json`. It pins the Qwen 3.5 4B build that scored 15 of 16 in the qualification run. In Docker, mount that file read-only and point the environment variable at the container path. An operator can supply a separate manifest or an empty array. Enter builds only once their evidence selection has passed the evaluation, including exact claim support on unseen questions, period and basis checks, conflicts, and abstention. The file contains a ranked array with these fields:

| Field | Meaning |
| --- | --- |
| `name` | Exact installed Ollama tag |
| `digest` | Full lowercase SHA-256 digest from Ollama's tags endpoint |
| `minimum_ram_mib` | Observed free system memory required for this build and context |
| `minimum_gpu_mib` | Optional validated free NVIDIA GPU memory requirement |
| `qualification` | Short reference to the evaluation which approved this build |

Auto uses the first matching installed build that fits available memory. The first answer request loads a cold model and drafts the answer in one call. It can take up to four minutes. Ollama keeps the model loaded for five minutes after a successful request. **Choose model** selects a compatible build for the signed-in user and persists across restarts. **Off** turns off local answer drafting for that user. An unavailable manually selected build stays selected as the preference. The user can choose another build or switch to Auto. An answer draft shows the exact build and the selected source passages. These drafts do not publish a rule, approve a finding, or change the report.

## Local question model approval per deal

An administrator approves exact model names and digests in **Overview → Workspace access and
approved models**. The server accepts only qualified builds from the deployment manifest. Auto and
manual selection both require a match on the deal list, the manifest, and the build installed in
Ollama. Removing approval blocks subsequent answer requests. Missing approvals disable drafting by
default, including for pre-existing deals, without hiding retrieved excerpts or using another provider.
These approvals apply to local answers to diligence questions. Review-rationale drafting remains
subject to its separate provider policy.

## Stress cases for cited answers

For consent-status questions, a requirement clause does not establish that consent was given.
DealLens requires direct evidence of the event and abstains when the retrieved passages lack it.
When retrieved evidence includes an amendment explicitly changing the same section as another
source, the draft surfaces both passages for review of execution, effective date, and applicability.
For explicitly comparable fiscal-year figures in the supported formats, differing values are
shown together. Period, reporting basis, and currency must match, and equivalent scales are
normalized. These checks use the retrieved evidence and mark deterministic dispositions separately
from model-selected answers.

## Deal review policy

Pilot administrators can set **Review and release** under **Overview → Workspace access, models and review policy**. New workspaces open review as individual decisions. Existing workspaces retain their grouped demo layout until an administrator changes it. Both layouts require a decision for each pending finding, conflict, and blocking information item.

A deal may require evidence for every blocker. To clear an item, a reviewer selects **Confirm supporting evidence**, chooses an indexed document from that run, and records its location and why it answers the item. If the evidence arrives after the run, upload it and run analysis again before sign-off. The review history records the reviewer, source document, and rationale. The system validates that the document belongs to the run. The reviewer determines whether it supports the decision.

If a deal permits exceptions, a reviewer may explicitly accept one and own the follow-up. The report still identifies the item as unverified. Requesting evidence holds the report and both exports. Policy changes apply to pending reviews and are recorded in the audit log. Previously released reports retain their original review history.
