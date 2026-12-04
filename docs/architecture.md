# Architecture: Brightwater Bank AI-Enabled Microservices

## 1. Context

Brightwater Bank (a fictional bank) is replacing its monolith with microservices and adding a customer-facing **AI Assistant**. The assistant does two things:
- answers product, fee and policy questions from approved documents (RAG)
- explains a customer's own transactions in plain language (function calling)

The prototype runs locally with Docker Compose. Azure is used only for **Azure OpenAI** (chat and embeddings) and **Azure Blob Storage** (policy documents).

## 2. Service diagram

```mermaid
flowchart TB
    C["Client: Web console at :8080 / Postman"] --> GW["api-gateway<br/>routing · JWT validation · rate limit · correlation ID"]
    GW -- "validate token" --> AUTH["auth-service"]
    GW --> CUS["customer-service"]
    GW --> ACC["account-service"]
    GW --> TXN["transaction-service"]
    GW --> NOTI["notification-service"]
    GW --> DOC["document-service"]
    GW --> AI["ai-assistant-service"]

    AUTH --- AUTHDB[("auth-db<br/>users")]
    CUS --- CUSDB[("customer-db<br/>customers")]
    ACC --- ACCDB[("account-db<br/>accounts, applied_operations")]
    TXN --- TXNDB[("transaction-db<br/>transactions, ledger, outbox")]
    NOTI --- NOTIDB[("notification-db<br/>notifications")]
    DOC --- BLOB[("Azure Blob Storage<br/>container: bank-policies")]
    AI --- QD[("Qdrant<br/>vector DB")]
    AI --- AIDB[("ai-db<br/>audit log, ingestion runs")]
    AI --> AOAI["Azure OpenAI<br/>chat + embedding deployments"]

    ACC -- "REST: profile check" --> CUS
    TXN -- "REST: apply movement (idempotent)" --> ACC
    AI -- "REST: list/fetch blobs" --> DOC
    AI -- "REST tools: accounts, statement" --> ACC
    AI -- "REST tools: statement" --> TXN

    TXN -- "outbox relay publishes<br/>transfer/deposit/withdrawal.completed" --> MQ{{"RabbitMQ<br/>topic exchange bank.events"}}
    AUTH -- "user.login" --> MQ
    MQ -- "durable queue" --> NOTI
```

Only the gateway (`:8080`), the RabbitMQ UI (`:15672`) and the Qdrant dashboard (`:6333`) are published to the host. The other services can only be reached on the internal Docker network. The gateway refuses any `/internal/*` path.

## 3. Services and data ownership

| Service | Responsibility | Own data store | Key endpoints |
|---|---|---|---|
| api-gateway | Single entry point. Routes requests, validates JWTs with auth-service (30 s cache), applies admin route guards and a per-user/IP rate limit (120/min), checks downstream health, serves the demo UI | none | `GET /health`, `/*` |
| auth-service | Register, login, issue JWTs (HS256, 60 min), validate tokens, roles CUSTOMER/ADMIN, seed the admin user, publish `user.login` | **auth-db** (Postgres) `users` | `POST /auth/register`, `POST /auth/login`, `GET /auth/validate`, `GET /auth/me` |
| customer-service | Customer profile and KYC status | **customer-db** `customers` | `POST /customers`, `GET/PUT /customers/me`, `GET /customers` (admin), `PATCH /customers/{id}/kyc` (admin) |
| account-service | Open and list accounts, view balance. **Owns balances** and applies money movements atomically and idempotently | **account-db** `accounts`, `applied_operations` | `POST /accounts`, `GET /accounts`, `GET /accounts/{n}`, internal `POST /internal/accounts/apply` |
| transaction-service | Deposit, withdraw, transfer (`request_id`), ledger with running balance, statement, transactional outbox | **transaction-db** `transactions`, `ledger_entries`, `outbox_events` | `POST /transactions/deposit|withdraw|transfer`, `GET /accounts/{n}/statement?from=&to=` |
| notification-service | Consumes events and records notifications (idempotent on `event_id`) | **notification-db** `notifications` | `GET /notifications`, `GET /notifications/all` (admin) |
| document-service | Upload, list, fetch and delete policy documents (ADMIN only) | **Azure Blob Storage** `bank-policies` | `POST/GET /documents`, `GET/DELETE /documents/{name}` |
| ai-assistant-service | Chat, RAG ingestion and query, prompt templates, guardrails, tool calling, audit log, per-user AI rate limit | **Qdrant** collection `bank_policies` + **ai-db** `ai_audit_log`, `ingestion_runs` | `POST /ai/chat`, `POST /ai/explain-transactions`, `POST /ai/ingest`, `GET /ai/collection/stats`, `GET /ai/audit`, `GET /ai/usage`, `GET /ai/prompts`, `GET /ai/config` |

**No shared database.** Every Postgres instance is a separate container with its own credentials. A service reads another service's data only through that service's REST API. For example, transaction-service never reads balances. It asks account-service to apply a movement, and asks account-service whether the caller may see an account before returning a statement. Each service also has its own copy of the small plumbing module (`app/common.py`), so services share no runtime code.

## 4. Cross-cutting rules

- **Synchronous calls** use REST over HTTP through `call_service()`, with a 5 s timeout (90 s for AI, 300 s for ingestion at the gateway). A timeout becomes `504 UPSTREAM_TIMEOUT`, an unreachable service becomes `503 UPSTREAM_UNAVAILABLE`, and an upstream 4xx is passed through with its code (so a 403 from account-service reaches the client as a 403).
- **Structured errors.** Every error, from every service, has this shape:
  `{"error": {"status", "code", "message", "details", "correlation_id", "service"}}`.
- **Correlation ID.** The gateway accepts or creates `X-Correlation-ID`. Every service puts it in a context variable, writes it into every JSON log line, forwards it on outbound REST calls, and stores it on RabbitMQ messages (`correlation_id` property and payload). It is also stored in the transaction and notification rows and the AI audit log. Running `docker compose logs | grep <id>` shows one request across every service.
- **Health.** Every service exposes `GET /health`, which checks its DB, broker, Qdrant or Blob as relevant. Compose health checks use it, and `depends_on: service_healthy` gives the startup order: databases, broker and Qdrant first, then services, then the gateway.
- **Security.** The gateway validates JWTs through auth-service, and each service verifies the JWT signature again (defence in depth). Ownership is enforced by the service that owns the data. ADMIN-only routes are guarded at both the gateway and the service.

## 5. Money movement and event flow

```mermaid
sequenceDiagram
    autonumber
    participant Cl as Client
    participant GW as api-gateway
    participant T as transaction-service
    participant A as account-service
    participant MQ as RabbitMQ
    participant N as notification-service
    Cl->>GW: POST /transactions/transfer {request_id, source, destination, amount}
    GW->>T: forward (JWT, X-Correlation-ID)
    T->>T: INSERT transaction(request_id UNIQUE, PENDING)<br/>replay? return stored result (200, idempotent_replay=true)
    T->>A: POST /internal/accounts/apply {operation_id=request_id}
    A->>A: BEGIN; SELECT ... FOR UPDATE (both rows, sorted)<br/>check owner + balance; debit + credit;<br/>INSERT applied_operations(operation_id); COMMIT
    A-->>T: balances after (or 422 INSUFFICIENT_FUNDS / 403)
    T->>T: BEGIN; status=COMPLETED; 2 ledger entries (running balance);<br/>INSERT outbox_event; COMMIT
    T-->>Cl: 201 {transaction_id, status, balance_after}
    loop every 2 s (background relay)
        T->>MQ: publish transfer.completed (persistent)
    end
    MQ->>N: deliver (durable queue)
    N->>N: INSERT notification per recipient<br/>UNIQUE(event_id, user_id) - redelivery safe
```

- **Atomicity (B4).** Both balances change inside one database transaction in account-service, which owns both rows. Rows are locked in sorted order, so two concurrent transfers in opposite directions cannot deadlock.
- **Idempotency (B4).** `request_id` is unique in transaction-service and is reused as `operation_id` in account-service's `applied_operations` table. A retried request returns the stored result. If the first attempt timed out after account-service committed, the retry goes to account-service again and gets the original result, so the account is never debited twice. Reusing a `request_id` with a different payload returns `409 IDEMPOTENCY_KEY_REUSED`.
- **Asynchronous notification (B6).** The transfer API returns as soon as its own commit is done. It never calls notification-service. The **transactional outbox** means an event is never lost when RabbitMQ is down: the row waits and the relay retries. If notification-service is down, messages wait in the durable queue and are processed when it comes back.

## 6. AI flows

### 6.1 Ingestion (ADMIN: `POST /ai/ingest`)

```mermaid
flowchart LR
    U["Admin uploads PDF/DOCX/TXT"] --> D["document-service"] --> B[("Blob: bank-policies")]
    I["POST /ai/ingest"] --> L["list blobs via document-service"]
    L --> F["fetch each blob"] --> H{"SHA-256 equal to<br/>hash stored in Qdrant?"}
    H -- yes --> S["skip: unchanged<br/>(no embedding cost)"]
    H -- no --> X["extract text per page<br/>(pypdf / python-docx page breaks / \\f)"]
    X --> K["token chunks 300 / overlap 40<br/>(tiktoken cl100k), page_start/end"]
    K --> E["Azure OpenAI embeddings (batches of 16)"]
    E --> Q["upsert to Qdrant, id = uuid5(blob|hash|i)<br/>then delete chunks with old hash"]
    L --> R["delete chunks of blobs no longer in container"]
```

Metadata stored with every chunk: `document`, `blob_path`, `page_start`, `page_end`, `chunk_id`, `chunk_index`, `upload_date`, `etag`, `content_hash`, `ingested_at`, `chunk_size`, `chunk_overlap` and `token_count`.

### 6.2 Chat (`POST /ai/chat`)

```mermaid
flowchart TB
    Q["question"] --> RL["per-user AI rate limit (10/min)"] --> SZ["size limit: 2,000 chars / 512 tokens (reject)"]
    SZ --> PII["mask PII: card (Luhn), Aadhaar, phone, email, PAN"]
    PII --> INJ{"prompt injection?"} -- yes --> BLK["BLOCKED + audit"]
    INJ -- no --> ESC{"asks for a human?"} -- yes --> ES["escalation message + reference + audit"]
    ESC -- no --> SC{"scope: action / other customer /<br/>financial advice / off-topic?"} -- yes --> RF["refusal + audit"]
    SC -- no --> RT{"route"}
    RT -- "my transactions" --> TOOL["function calling<br/>list_my_accounts / get_recent_transactions<br/>(ownership checked by account-service)"]
    RT -- "policy question" --> EMB["embed question"] --> RET["Qdrant top-k=4"] --> TH{"any score >= 0.30?"}
    TH -- no --> NF["'I could not find this in the bank's documents'<br/>(model NOT called)"]
    TH -- yes --> PR["prompt rag_answer@v2 + context"] --> GEN["Azure OpenAI chat, JSON mode"]
    GEN --> VAL["validate JSON schema (1 repair retry)"] --> GR{"valid citation of a retrieved chunk?"}
    GR -- no --> NF
    GR -- yes --> OUT["mask PII in output, add disclaimer,<br/>escalate if confidence=low"]
    TOOL --> OUT
    OUT --> AUD["audit log: user, correlation ID, template@version,<br/>deployment, tokens, sources, guardrail outcome"]
```

## 7. Deployment view

`docker compose up -d --build` starts 16 containers: 8 services, 6 Postgres instances, RabbitMQ and Qdrant. Configuration comes only from environment variables (`.env`, which is git-ignored; `.env.example` is committed). Secrets such as the Azure key, storage connection string, JWT secret and database passwords never appear in the code or in Git.

**Moving to a managed environment:**
- Run the containers on AKS or Azure Container Apps.
- Keep secrets in Azure Key Vault (via CSI driver or managed identity), and use managed identity for OpenAI and Blob instead of keys.
- Use Azure Database for PostgreSQL (one database per service), Azure Service Bus or managed RabbitMQ, and Qdrant Cloud or Azure AI Search.
- Use Azure API Management or an ingress controller as the gateway.
- Scale horizontally with HPA. The rate-limit and token caches would move to Redis, because the in-memory versions only work for a single replica.
- Monitor with Azure Monitor and Application Insights through OpenTelemetry (correlation IDs map to trace IDs), with alerts on 5xx, 429, guardrail blocks and token spend.
