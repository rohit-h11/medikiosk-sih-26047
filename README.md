# 🩺 MediKiosk — AI Clinical History Software Platform

> **Smart India Hackathon (SIH) — Problem Statement 26047**  
> **Organization:** Ministry of Ayush / All India Institute of Ayurveda (AIIA)  
> **Category:** Software · **Theme:** MedTech / BioTech / HealthTech  

---

## 📌 Executive Summary

Indian OPDs handle 4,000–10,000 patients daily with only 2–5 minutes available per consultation. Clinical history taking—the most diagnostically critical activity—is often severely compressed or skipped. AYUSH institutions (specifically Ayurvedic hospitals) face an even greater challenge: Ayurvedic history taking (**Dashavidha Pariksha**) requires evaluating patient constitution (*Prakriti*), dosha imbalance (*Vikriti*), digestive power (*Agni*), and lifestyle (*Ahara-Vihara*), making thorough history taking impossible within standard consultation limits.

**MediKiosk** solves this by serving as an AI-powered voice & touch intake kiosk used by patients **prior** to entering the consultation room. It captures adaptive clinical history in native Indian languages, digitizes physical records, extracts structured medical data, maps AYUSH diagnoses to **NAMASTE/ICD-11** standards, and generates FHIR-compliant clinical summaries for immediate doctor review.

---

> 📘 **For full technical architecture, clinical benchmarks, and verification details, see [PROJECT_STATUS.md](./PROJECT_STATUS.md).**

---

## 🌟 Key Features & Capabilities

- 🗣️ **Multilingual Voice Intake Engine:** Powered by **Sarvam AI Saaras v3** (ASR with automatic Language Identification), **Mayura v1** (bidirectional translation), and **Bulbul v3** (regional voice synthesis) with English reasoning core.
- 🩺 **Doctor-Grade Allopathic Intake:** Full **SOCRATES** framework with hypothesis-driven Bayesian life-threat screening, strict single-question constraint (< 25 words, 1 `?`), spontaneous multi-slot extraction (never re-asks volunteered info), and attending physician SOAP summaries.
- 🌿 **AYUSH-Native Dual Dialogue Engine:** Features a 12-question **CCRAS Prakriti Assessment** with permanent Supabase storage, 3-question **Dashavidha** functional evaluation, dynamic **Vikriti / Rogi-Roga Pariksha**, and provisional **NAMASTE** morbidity coding (`SM39`).
- 📄 **Document Digitization & Structured Extraction:** Google Cloud Vision OCR extraction of handwritten/typed prescriptions, lab reports, and discharge summaries with automated abnormal lab value detection.
- 🔍 **Real-Time Clinical & Patient RAG:** Dual-source vector search grounded on **ICMR guidelines / NAMASTE terminology** and the patient's past medical records, scoped by `patient_id`.
- ⚡ **Progressive SSE Streaming:** Delivers transcribed speech in ~1.5s, touchscreen quick-tap options in ~2.1s, and audio playback in ~3.5s for near-instant perceived response times.
- 🚨 **Life-Threat & Arishta Lakshana Triage:** Instant emergency detection (cardiac ischemia equivalents, stroke FAST signs, *Tamaka Shwasa* crisis) triggering priority queue alerts.
- 🔐 **ABDM & DPDP Act 2023 Compliant:** ABHA authentication, tokenized/encrypted identity storage, AES-256 document encryption at rest, and cryptographic audit trails.

---

## 🏗️ Architecture & Backend Structure

```
backend/
├── .env
├── .env.example
├── requirements.txt
├── tests/                        # 🧪 Unit & Integration Test Suites (28 passing tests)
│   ├── conftest.py               # Auto sys.path injection
│   ├── verify_doctor_dialogue.py # Live Allopathy SOCRATES intake verification
│   ├── verify_ayurveda_dialogue.py # Live Ayurveda Rogi-Roga intake verification
│   ├── test_dialogue_protocols.py# Dialogue strategy unit tests
│   ├── test_prakriti_scorer.py   # Prakriti 12-question algorithm tests
│   └── test_dashavidha_scorer.py # Dashavidha functional capacity tests
└── app/
    ├── main.py                   # FastAPI initialization, middlewares, /healthz
    ├── config.py                 # Pydantic BaseSettings & Environment config
    ├── db.py                     # Supabase DB client connection setup
    ├── core/
    │   ├── security.py           # JWT auth tokens, password hashing & RBAC
    │   └── middleware.py         # CORS, Request logging, Security headers, Exceptions
    ├── api/
    │   ├── deps.py               # FastAPI dependency injection (Current User, DB)
    │   └── v1/
    │       ├── router.py         # Master API v1 router
    │       └── endpoints/
    │           ├── auth.py       # /api/v1/auth (Login, Register, Profiles)
    │           ├── interview.py  # /api/v1/interview (Voice/Text Intake, SOCRATES, AYUSH PAS)
    │           ├── ocr.py        # /api/v1/ocr (Document upload & OCR extraction)
    │           ├── summary.py    # /api/v1/summary (FHIR Clinical Summary & Doctor RAG)
    │           └── abdm.py       # /api/v1/abdm (ABHA Sandbox Auth & Linkage)
    ├── schemas/                  # Pydantic data validation schemas
    └── ai/                       # Isolated AI package subdirectories
        ├── asr/                  # 🎧 Audio-to-Text & Speech Synthesis (Sarvam Saaras/Bulbul)
        ├── translation/          # 🌐 Text-to-Text Translation (Sarvam Mayura)
        ├── dialogue/             # 🧠 Prompt Engineering, Protocols (Allopathy & Ayurveda)
        ├── ocr/                  # 📄 Document OCR & Extraction (Google Cloud Vision)
        └── rag/                  # 🔍 Vector Store & Clinical RAG (ICMR & NAMASTE)
```

---

## 🔌 API Routes Overview

| Route Module | Prefix | Description |
|---|---|---|
| **Health Check** | `/healthz` | System health check (DB connection, AI model service connectivity) |
| **Authentication** | `/api/v1/auth` | User login, doctor/staff registration, JWT token generation |
| **Clinical Interview** | `/api/v1/interview` | Adaptive voice/text intake sessions, SOCRATES branching & CCRAS PAS |
| **Document OCR** | `/api/v1/ocr` | Upload prescriptions/lab reports, run OCR & extract structured JSON |
| **Patient History** | `/api/v1/patient/history` | Browse documents, search OCR and embeddings, and view private scans |
| **Clinical Summary & RAG** | `/api/v1/summary` | Generate 30-second FHIR summaries & doctor Q&A assistant |
| **ABDM Integration** | `/api/v1/abdm` | ABHA OTP verification, patient health ID link & consent records |

### Patient history

Open **My records** from the kiosk profile or visit `/records`. The page shows synthetic sample records until a linked patient signs in.

To enable stored records, apply [the patient history migration](backend/app/patient_history_migration.sql) after the base Supabase schema. Configure the Supabase service-role key on the backend. A Supabase administrator must link each verified patient account by setting its `app_metadata.patient_id` to the corresponding `patients.id`. Use HTTPS for real patient sessions. The existing demo OTP and OCR upload flows need production identity checks before the kiosk handles real patient data.

Run the hybrid and vector-only comparison from `backend` with `python -m pytest tests/test_patient_history_search.py -q -s`. It uses synthetic documents and the local BGE embedding model.

---

## 🚀 Quickstart & Developer Setup Guide

### 📋 Prerequisites
- **Git**
- **Python 3.10+**
- **Node.js 18+ (LTS)** & **npm** (for Frontend)

---

### ⚡ Option A: 1-Command Automated Setup (Recommended Fast-Track)

Run the automated setup script from the root directory:

**Windows (PowerShell):**
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1
```

**Mac / Linux / Git Bash (Terminal):**
```bash
chmod +x ./scripts/setup.sh && ./scripts/setup.sh
```

*This automatically creates `backend/venv`, installs dependencies, and creates `backend/.env` from `.env.example`.*

> 💡 **Troubleshooting / Rebuilding Environment:**
> If your virtual environment becomes corrupted or missing `python.exe`, force a fresh rebuild using:
> - Windows: `powershell -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Clean`
> - Mac / Linux: `./scripts/setup.sh --clean`

---

## 📦 Managing Python Packages in `venv`

When adding new libraries or dependencies to the backend, follow these steps so the entire team stays in sync:

### 1. Activating the Virtual Environment
Always activate your virtual environment before installing packages:
* **Windows (PowerShell):**
  ```powershell
  cd backend
  .\venv\Scripts\Activate.ps1
  ```
* **Windows (CMD):**
  ```cmd
  cd backend
  .\venv\Scripts\activate.bat
  ```
* **Mac / Linux / Git Bash:**
  ```bash
  cd backend
  source venv/bin/activate
  ```

### 2. Installing a New Package & Updating `requirements.txt`
After installing a new package into your venv:
```bash
# Example: installing a new package
pip install package-name

# Freeze and update requirements.txt
pip freeze > requirements.txt
```
*(Or manually add `package-name>=version` into `backend/requirements.txt` to keep the file clean).*

### 3. Syncing `venv` when Teammates Add New Packages
Whenever you pull new changes from git that update `requirements.txt`:
```bash
cd backend
pip install -r requirements.txt
```

---

## 💻 Frontend Setup Guide (React)

## 🔍 Dependency Health Check

Use the operational health-check script to verify the local databases, local
app endpoints, and configured external providers. It retries transient failures
up to four total attempts and reports attempts, retries, HTTP status, and
response time. API keys are loaded from `backend/.env` and are never printed.

From the repository root:

```bash
python scripts/health_check.py
```

Useful options:

```bash
python scripts/health_check.py --retries 4 --timeout 15
python scripts/health_check.py --no-app       # skip backend/frontend URLs
python scripts/health_check.py --no-local     # skip local SQLite/app checks
python scripts/health_check.py --json         # machine-readable output
```

The checker covers Supabase for patient data and retrieval, FreeLLMAPI for the
configured interview and OCR routes, Sarvam for speech and translation, and the
local SQLite, backend, and frontend checks. FreeLLMAPI checks verify that the
router responds and can list available models. The backend startup checks make
small text and image requests through the selected routes. Sarvam is checked through text translation.
A provider without credentials is shown as `SKIPPED`. A failed check returns a
nonzero exit code. Sarvam HTTP 402 means its organization credit balance is exhausted.

The MediKiosk frontend is structured as a modular React application designed for high-contrast kiosk touchscreens and doctor dashboards.

### 1. Setup & Install Dependencies
Navigate into the `frontend` folder from the root directory:
```bash
cd frontend
npm install
```

### 2. Configure Environment Variables
Create a `.env` file in the `frontend/` directory (or copy from `.env.example`):
```env
VITE_API_BASE_URL=http://localhost:8000
```

### 3. Start Frontend Development Server
```bash
npm run dev
```
Once started, the React app will be live at `http://localhost:5173` (or the port displayed in your terminal).

### 4. Build for Production
```bash
npm run build
```

---

## 🏃 How to Start Frontend & Backend for Live Testing

### ⚡ Option A: Start Both with a Single Command (Recommended)
From the root project directory, run:
```bash
npm run dev
```
*(Or on Windows PowerShell: `.\scripts\dev.ps1` or double-click `dev.bat`)*

FastAPI starts serving on port 8000 after the required services pass their
startup checks and the retrieval model loads. The React frontend then starts
on port 3000. Press `Ctrl + C` to stop both servers.

The required external APIs are Supabase for auth, patient data, document storage,
and pgvector; FreeLLMAPI as the sole LLM gateway for interview and OCR; and Sarvam
for speech and translation. Interview uses the `auto:interview-json` chain and OCR
uses the `auto:vision` chain. Keep only models that support the required structured
output in those chains, and only image-capable models in `vision`. Startup probes send synthetic text and an image through the configured chains,
and use a small amount of Sarvam credits. The embedding model runs locally and
may download from Hugging Face the first time it loads.

If startup stops, read the backend terminal for the failed service and reason.
Supabase needs the configured document bucket and both retrieval RPCs. FreeLLMAPI
needs to be running with enabled, available models in the `interview-json` and
`vision` chains that support the request formats used by MediKiosk. Sarvam needs
an active credit balance.

---

### 🖥️ Option B: Start in Separate Terminals
If you prefer dedicated terminal windows:

#### 1️⃣ Terminal 1: Backend
```powershell
cd backend
.\venv\Scripts\activate
uvicorn app.main:app --port 8000
```
- **Backend API:** [http://localhost:8000](http://localhost:8000)
- **Interactive Swagger UI:** [http://localhost:8000/docs](http://localhost:8000/docs)
- **Unified Interview Route:** `POST /api/v1/interview/turn`

#### 2️⃣ Terminal 2: Frontend
```powershell
npm run dev:frontend:ready
```
- **Frontend Kiosk UI:** [http://localhost:5173](http://localhost:5173)

---

### 🧪 Live Testing Walkthrough:
1. Open [http://localhost:3000](http://localhost:3000) in Chrome/Edge.
2. Choose your language from the top-right dropdown (**Hindi, Tamil, Telugu, Marathi, Bengali, or English**).
3. **Press & hold the large microphone button (or Spacebar)** and describe your symptoms:
   * *Example:* *"मुझे 2 दिन से पेट में बहुत तेज जलन और दर्द है"*
4. **Release the button**:
   * Client-side Web Audio DSP removes fan noise & AC rumble.
   * **Sarvam AI** transcribes the recording and translates the transcript to English when needed.
   * **Supabase pgvector** retrieves prior medical records for that patient.
   * **FreeLLMAPI** selects a model through its reliable route to generate the interview response and structured clinical state.
   * **Sarvam Bulbul:v3 TTS** synthesizes and **speaks the next question back to you out loud**!
   * 4 dynamic touch options appear on screen for one-tap answering.
5. Tap an option or speak again to continue the intake until the final clinical summary is generated!

---

## 👥 Team & Task Split (5 ML + 1 Dev)

| Team Member | Primary Responsibility | Key Deliverables |
|---|---|---|
| **ML 1 + Dev** | ASR & Audio Processing | Browser WebAudio (Push-to-Talk) → HTTP POST → IndicConformer/Whisper ASR pipeline |
| **ML 2** | Translation & Voice Synth | IndicTrans2 bidirectional translation engine & Bhashini TTS integration |
| **ML 3** | Clinical Dialogue Manager | Adaptive SOCRATES engine, CCRAS-PAS AYUSH module, Red-flag alert rules |
| **ML 4** | Document OCR & Extraction | Prescription OCR pipeline, structured JSON parsing, abnormal lab flagging |
| **ML 5** | RAG & Clinical Summarizer | pgvector index & doctor Q&A engine, single-visit FHIR summary generator |
| **Full-Stack Dev** | Platform Infrastructure | FastAPI backend, React (Vite) Kiosk & Doctor UI, Supabase Auth/DB, ABDM wiring |

---

## 📄 License & Standards

Developed under **Smart India Hackathon (SIH 2026)** for Problem Statement 26047.  
Designed in accordance with **ABDM (Ayushman Bharat Digital Mission)** standards and **DPDP Act 2023** data privacy requirements.
