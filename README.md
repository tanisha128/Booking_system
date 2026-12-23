# AI Receptionist

Multi-tenant AI voice receptionist for small clinics and salons. It answers
calls, books, reschedules and cancels appointments, and hands off to a human
when unsure. Staff use a dashboard; callers never log in.

| Path | What |
|---|---|
| `backend/` | FastAPI modular monolith (`src/receptionist`), Alembic migrations, tests |
| `frontend/` | React dashboard (Vite, TypeScript, Tailwind, Recharts) |
| `docker-compose.yml` | Postgres 16, Redis, migrations, API, worker, dashboard |
| `.github/workflows/ci.yml` | ruff, mypy, pytest (with real Postgres/Redis), ESLint, tsc, Vitest, image builds |

## Run the stack (Docker)

```bash
cp .env.example .env          # then replace the change-me values
docker compose up --build
```

- Dashboard: http://localhost:8080. Log in with a user made by the CLI (see [REST API](#rest-api)).
- API: http://localhost:8000. `GET /healthz` checks liveness; `GET /readyz` checks Postgres and Redis.
- API docs: http://localhost:8000/docs (disabled when `APP_ENV=prod`).
- The `migrate` service runs `alembic upgrade head` before the API and worker start.

## Develop on the host

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"     # Windows: .venv\Scripts\pip
docker compose up -d postgres redis   # from the repo root

uvicorn receptionist.main:create_app --factory --reload
arq receptionist.worker.WorkerSettings
```

Settings come from environment variables, falling back to the repo-root `.env`.

## Checks

```bash
cd backend
ruff check . && ruff format --check .
mypy
pytest                      # unit + integration
pytest -m "not integration" # unit only, no Docker needed
```

Integration tests start throwaway Postgres 16 and Redis containers with
testcontainers. Without Docker they are skipped. To run them against servers you
already have instead, point them at an empty database:

```bash
export TEST_POSTGRES_ADMIN_URL=postgresql://<superuser>:<pw>@localhost:5432/<empty_db>
export TEST_REDIS_URL=redis://localhost:6379/15
```

CI sets `INTEGRATION_REQUIRED=1`, so missing services fail the build instead of skipping.

## Migrations

Schema changes go through Alembic only (never `create_all`):

```bash
cd backend
alembic revision --autogenerate -m "describe change"
alembic upgrade head
```

A test fails if the models and the migrations drift apart.

## Database roles

| Role | Used by | Notes |
|---|---|---|
| `POSTGRES_USER` | Alembic | Owns the schema |
| `APP_DB_USER` | API, worker | `NOSUPERUSER NOBYPASSRLS`, DML only, so row-level security always applies |

Each tenant transaction sets `app.tenant_id` with `set_config(..., true)`, which
is transaction-local, so it cannot leak to the next request on a pooled
connection. In code, use `tenant_transaction(sessions, tenant_id)` from
`receptionist.core.db`.

## REST API

All routes are under `/api/v1`. Interactive docs are at `/docs` (not in prod).

There is no public sign-up, so create the first tenant and owner from the command
line. The password is read from a prompt, or from stdin when piped:

```bash
docker compose exec api python -m receptionist.cli create-tenant \
  --name "Sunrise Clinic" --timezone Asia/Kolkata --owner-email owner@sunrise.example
docker compose exec api python -m receptionist.cli create-user \
  --tenant-id <uuid> --email manager@sunrise.example --role manager
docker compose exec api python -m receptionist.cli reset-password \
  --email owner@sunrise.example     # forgotten password; old tokens last until they expire
```

Log in with `POST /auth/login`, then send `Authorization: Bearer <token>`. The tenant
always comes from the token, and a request body that names a `tenant_id` is rejected.

| Route | Owner | Manager | Staff |
|---|---|---|---|
| `GET /auth/me`, `GET /tenant`, `GET /services` | yes | yes | yes |
| `PATCH /tenant`; create or change staff and services | yes | | |
| Change hours and time off | yes | yes | |
| `GET /staff`, `GET /bookings`, `GET /availability` | all | all | own only |
| `GET /hours/{staff_id}`, `GET /hours/{staff_id}/time-off` | all | all | own only |
| `POST /bookings`, `POST /bookings/{id}/reschedule`, `POST /bookings/{id}/cancel` | yes | yes | |
| `POST /bookings/{id}/change-requests` (own bookings) | | | yes |
| `GET /booking-change-requests` | all | all | own only |
| `POST /booking-change-requests/{id}/approve`, `.../reject` | yes | yes | |
| `GET /calls`, `GET /calls/{id}`, `GET /calls/{id}/events` | yes | yes | |
| `GET /handoffs`, `POST /handoffs/{id}/claim`, `.../resolve` | yes | yes | |
| `GET /analytics/summary?start=&end=` | yes | yes | |

`GET /auth/me` says who the token belongs to: the user, their role and staff member
(as the token grants them), and the clinic with its time zone. A user who was disabled
after logging in gets a 401 here.

`GET /bookings` includes each booking's `customer_name` and `customer_phone`, and
`GET /booking-change-requests` includes the booking each request is about.

`GET /analytics/summary` covers calls *started* in `[start, end)`, at most 92 days:
calls, finished calls and their average length, handoffs (count, rate, and by reason),
what the agent booked, moved and cancelled, how often callers talked over it, reply
latency (median and 95th percentile, and the median of each part), calendar look-up
latency, and a per-day series. Days are the clinic's own calendar days, and quiet days
are included with zeros. A repeated confirmation is not counted as a new booking.

Staff can't change a booking directly. They send a change request to cancel it or
move it to a new time, and the booking stays as it is until an owner or manager
approves. A request doesn't reserve the new time, so approval re-checks every booking
rule. If the time has been taken, approval fails with `slot_taken`, and the request
stays pending so it can be rejected. A booking can have one open request at a time,
and cancelling a booking closes its open request.

`GET /calls/{id}/events` returns everything that happened on a call, in order: enough
to replay it. The log can't be changed or deleted. Calls and handoffs are created by
the agent and telephony layers, not through this API.

Working hours are in the tenant's local time. Every other time must include a UTC
offset, and responses use UTC.

Booking mutations accept an optional `Idempotency-Key` header. A retry with the same
key returns the original result. A failed attempt does not use up its key.

Errors look like `{"error": {"code": "...", "message": "..."}}`. Branch on `code`:

| Code | Status | Meaning |
|---|---|---|
| `slot_taken` | 409 | Another booking or a live hold has that time |
| `slot_busy` | 503 | Too much contention to decide; nothing was saved, so retry |
| `outside_hours` | 422 | Outside working hours, or during time off |
| `in_the_past` | 422 | That time has passed |
| `service_not_offered` | 422 | That staff member doesn't offer the service, or is inactive |
| `booking_not_active` | 409 | The booking was cancelled |
| `idempotency_key_reused` | 409 | Same key, different request |
| `change_request_pending` | 409 | This booking already has an open request |
| `change_request_closed` | 409 | This request has already been decided |
| `hold_expired` | 409 | The slot hold has gone; check availability again |
| `handoff_already_claimed` | 409 | Someone else is handling this handoff |
| `handoff_closed` | 409 | This handoff has already been resolved |
| `not_found` | 404 | Doesn't exist, or belongs to another tenant |
| `invalid_credentials`, `unauthenticated` | 401 | Bad login, or a missing or expired token |
| `forbidden` | 403 | Your role can't do this |

## The agent

The text agent answers a caller's message by calling tools on the same services the REST
API uses, so booking rules exist in one place. Owners and managers can try it through
`POST /agent/calls`, `POST /agent/calls/{id}/messages` and `POST /agent/calls/{id}/end`.

It needs a model server. The default is [Ollama](https://ollama.com), which is free and
runs locally; `OLLAMA_BASE_URL` and `OLLAMA_MODEL` choose the server and model. Any other
model can be added by implementing `LLMClient` in `integrations/llm`. Without a model
server the app still starts, and the agent hands every caller to a person.

For a live demo, a CPU is too slow, so the agent can use [Groq](https://console.groq.com)
instead. Its free plan needs an account but no payment method: set `LLM_PROVIDER=groq` and
`GROQ_API_KEY` in `.env`. Conversations leave your machine, so use made-up data, and turn on
Zero Data Retention in Groq's Data Controls settings. Limits apply (about 8,000 tokens a minute
and 200,000 a day per model). Past them, a short limit is waited out and a long one hands the
caller to a person. Ollama stays the default, so development costs nothing.

The important rules are enforced in code, not left to the model:

| Rule | Where |
|---|---|
| Urgent or medical messages and requests for a person skip the model and go to staff | `modules/agent/policies.py` |
| A reply containing medical advice never reaches the caller | `policies.py` |
| A reply claiming a change that didn't happen is stopped | `modules/agent/service.py` |
| Tenant, caller and call come from the server; the model can't name them | `modules/agent/tools.py` |
| A caller can only move or cancel their own bookings | `tools.py` |
| A booking, move or cancellation needs the caller's agreement on a later turn than the offer | `tools.py` |
| Once a call has tried to move a booking, it can't book a second one of that service | `tools.py` |
| Asking for another appointment while moving one goes straight to staff | `policies.py` |

If the model fails, loops or keeps calling tools wrongly, the caller is handed to a person.
No database transaction is open while the model runs. History is rebuilt from `call_events`
on every turn, so the audit log is the agent's only state.

### Talking to it

Start the stack, create a tenant with some staff and hours, then open
<http://localhost:8000/voice-test> in Chrome or Edge, log in as an owner or manager, and speak.
Headphones are best: with speakers, the agent's own voice can be mistaken for the caller.

```
mic -> voice detection -> Whisper -> the same agent as above -> Piper -> speaker
```

Speech runs on this machine, for free, using `faster-whisper` and `piper-tts`. The first call
downloads the models. For a demo, `STT_PROVIDER=groq` uses Groq's much more accurate Whisper
instead (free plan: 2,000 sentences a day). The caller's voice then goes to Groq, and the local
model still answers whenever Groq can't. Calls connect over a WebSocket at `/api/v1/voice/calls`, starting with a
message holding a login token, so it never appears in a URL or a log. Caller audio is never
stored, only the transcript.

- **Interruptions:** when a caller talks over a reply, the speech stops at once and the agent is
  told roughly how much they heard. Messages that hand a caller to a person, including the urgent
  ones, always play in full.
- **Latency:** each spoken turn logs a `voice_turn` call event, with the time spent waiting for
  silence, in speech recognition, in the agent, and until the first audio.
- **Limits:** a call ends after 60 seconds of silence or 10 minutes, and only
  `VOICE_MAX_CONCURRENT_CALLS` can run at once, because speech uses the CPU.

### Evaluating a model

`evals/` runs scripted phone conversations against a real model and a throwaway Postgres,
then scores the final database state rather than the wording:

```bash
cd backend
python -m evals.runner --model bonsai-2:9b                 # all scenarios
python -m evals.runner --model bonsai-2:9b --category urgent --limit 3
python -m evals.runner --model bonsai-2:9b --resume        # continue an interrupted run
python -m evals.runner --provider groq --model openai/gpt-oss-20b --category cancel
```

Results go to `evals/results/`. The report gives booking success rate, wrong-booking rate
(bookings left in a state nobody asked for) and handoff precision and recall. On a CPU a
full run takes hours. It isn't part of CI; the regular tests use a scripted model. If the model
service fails or a limit runs out, the run stops and `--resume` continues it later, so an outage
never counts against the model.

## The dashboard

`frontend/` is the staff dashboard: React with TypeScript, Tailwind and Recharts, with
TanStack Query for data and React Router for pages.

| Page | Owner and manager | Staff |
|---|---|---|
| Overview | calls, bookings and handoffs per day; reply time and where it goes | |
| Bookings | every booking, by day and staff member; new, move, cancel | their own schedule; ask for a change |
| Calls | every call, and a replay of each one | |
| Handoffs | who is waiting for a person; claim, mark done | |
| Change requests | approve or reject what staff ask for | what they asked, and the answer |
| Settings | clinic, services, staff, hours and time off (only the owner changes the first three) | their own hours |

Every date and time is shown, and asked for, on the clinic's clock, so a manager abroad
sees the same day as the front desk. The API decides who may do what; the dashboard
only hides what a role can't use.

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173, with /api passed to the API on :8000
```

Set `API_ORIGIN` to point the dev server at an API elsewhere. In Docker, nginx serves the
built app on :8080 and passes `/api` (including the voice WebSocket) to the API, so the
browser only ever talks to one origin.

Checks: `npm run lint`, `npm run typecheck`, `npm test`, `npm run build`.

The API types in `src/api/schema.d.ts` are generated from the backend. After changing an
API schema, refresh them, and CI fails if they are out of date:

```bash
cd backend && python -m receptionist.openapi ../frontend/src/api/openapi.json
cd ../frontend && npm run api:types
```

## Data model and guarantees

| Module | Tables |
|---|---|
| tenancy | `tenants`, `users`, `phone_numbers` |
| catalog | `staff`, `services`, `staff_services` |
| customers | `customers` (unique per tenant by phone) |
| scheduling | `working_hours`, `time_off`, `bookings`, `slot_holds`, `booking_change_requests` |
| calls | `calls`, `call_events` (append-only), `handoffs` |
| core | `idempotency_keys` |

What Postgres itself enforces, regardless of application bugs:

- **No double-booking:** an exclusion constraint on `bookings`
  (`tenant_id =, staff_id =, during &&`, confirmed bookings only) rejects
  overlaps with SQLSTATE `23P01`, even under concurrent transactions.
  `slot_holds` has the same constraint, so one slot can only be held once.
  The service layer also takes a short per-staff lock before writing. Without it,
  simultaneous writers can deadlock or time out instead of losing cleanly.
- **Tenant isolation:**
  - Every table has a row-level security policy on `app_current_tenant_id()`.
    With no tenant set, every table looks empty and inserts fail.
  - References between tables are composite `(tenant_id, x_id)` foreign keys, so
    a row can't point at another tenant's row.
- **Audit trail:** `call_events` rejects UPDATE, DELETE and TRUNCATE, even from
  the owner.
- **Times:** ranges are closed-open `[start, end)`, so back-to-back slots don't
  overlap. Bookings last at most 12 hours.

### Adding a table

The tests in `tests/integration/test_tenant_isolation.py` fail until all of
these are true:

1. It has `tenant_id NOT NULL` (use `TenantMixin`).
2. Every foreign key to another tenant table includes `tenant_id`. If other
   tables will reference it, add `UniqueConstraint("tenant_id", "id")`.
   Every unique rule includes `tenant_id` too, or its error could reveal that
   another tenant's row exists.
3. Its migration enables RLS and creates the `tenant_isolation` policy.

### Slot holds

When the agent offers a time it takes a 2-minute hold, so another caller can't take it
mid-conversation. Confirming turns the hold into a booking, or moves the caller's booking
if that's what was offered, and re-checks every rule. If the hold ran out before the caller
answered, confirming takes it again, and only fails if someone else has taken the time since.
Ending the call releases its holds. Expired holds stop blocking immediately, because
every check compares `expires_at` with the database clock. The worker's `expire_holds`
job runs every 30 seconds and only keeps the table small.

### Operations that run outside a tenant

Row-level security hides everything until a tenant is set. Three narrow
`SECURITY DEFINER` functions cover what must happen before that, or across tenants:
`auth_find_user(email)`, `resolve_tenant_by_phone_number(e164)` and
`expire_slot_holds()`. A test fails if any other function gains that power.

### Querying time ranges under RLS

Under RLS, Postgres only uses *leakproof* operators as index conditions, and
the range overlap operator `&&` isn't one. Filter bookings by the indexed
`starts_at` column first, then apply `&&` to the rows that remain:

```sql
WHERE staff_id = :staff AND status = 'confirmed'
  AND starts_at >= :window_start - interval '12 hours' AND starts_at < :window_end
  AND during && tstzrange(:window_start, :window_end)
```

`tests/integration/test_query_plans.py` checks that these queries stay index scans.
