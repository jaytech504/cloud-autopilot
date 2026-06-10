# Cloud Autopilot ☁️🤖

> Autonomous cloud operations powered by Qwen AI — monitors, diagnoses, and remediates infrastructure incidents end-to-end.

Built for the **Global AI Hackathon Series with Qwen Cloud** (Track 4: Autopilot Agent).

---

## What It Does

1. **Monitor Agent** polls Alibaba Cloud metrics and logs every 30 seconds
2. **Memory Agent** recalls similar past incidents before investigation begins
3. **Root Cause Agent** runs a Qwen-powered ReAct loop to diagnose the issue
4. **Remediation Agent** executes safe fixes automatically; destructive actions pause for human approval (HiTL)
5. **Memory Agent** stores the resolved incident pattern for future learning

Every agent thought, tool call, and decision streams live to the dashboard via WebSocket.

---

## Architecture

```
Frontend (Next.js) ──WebSocket──► Backend (FastAPI)
                                        │
                    ┌───────────────────┤
                    │  Agent Orchestrator│
                    │  ├── Monitor Agent │──► Alibaba CloudMonitor + SLS
                    │  ├── Root Cause    │──► Qwen-Max ReAct Loop
                    │  ├── Remediation   │──► Alibaba ECS SDK + HiTL
                    │  └── Memory Agent  │──► PostgreSQL Pattern Store
                    └───────────────────┘
```

---

## Stack

| Layer | Tech |
|---|---|
| AI | Qwen-Max via Qwen Cloud API |
| Backend | FastAPI + Python 3.11 |
| Database | PostgreSQL (asyncpg + SQLAlchemy) |
| Real-time | WebSockets |
| Cloud | Alibaba Cloud ECS, CloudMonitor, SLS |
| Frontend | Next.js 14 + TypeScript + Tailwind |

---

## Quick Start

### 1. Backend

```bash
cd backend
cp .env.example .env
# Fill in QWEN_API_KEY (required) and Alibaba Cloud credentials (optional — runs in sim mode without them)

pip install -r requirements.txt

# Start PostgreSQL
docker run -d -p 5432:5432 -e POSTGRES_DB=cloud_autopilot -e POSTGRES_PASSWORD=postgres postgres:15

# Run
uvicorn backend.main:app --reload --port 8000
```

### 2. Frontend

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:3000

---

## Environment Variables

| Variable | Required | Description |
|---|---|---|
| `QWEN_API_KEY` | ✅ | Qwen Cloud API key |
| `ALIBABA_ACCESS_KEY_ID` | Optional | Without this, runs in simulation mode |
| `ALIBABA_ACCESS_KEY_SECRET` | Optional | |
| `DATABASE_URL` | ✅ | PostgreSQL connection string |

---

## Key Features

### ReAct Agent Loop
Every agent uses Reason → Act → Observe cycles with Qwen-Max. Full trace is visible in the dashboard.

### Human-in-the-Loop (HiTL)
Destructive actions (rollbacks, database restarts) pause and require human approval before executing.

### Persistent Memory
The Memory Agent fingerprints every incident. Future similar incidents get instant context: *"This pattern occurred 3 times. Root cause was connection pool exhaustion. Fix: restart + scale up."*

### Simulation Mode
No Alibaba Cloud account needed for development. Set no credentials and realistic simulated metrics/logs are used automatically.

---

## Alibaba Cloud Deployment Proof

See `backend/tools/alibaba_cloud.py` for direct usage of:
- `alibabacloud-ecs20140526` — instance restart and scaling
- `alibabacloud-cms20190101` — CloudMonitor metrics
- `alibabacloud-sls20201230` — Simple Log Service

---

## License

MIT
