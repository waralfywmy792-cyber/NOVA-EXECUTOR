<p align="center">
  <img src="docs/assets/banner.svg" alt="VAX — Talk to it, it replies, and it scans from the chat itself" width="100%">
</p>

<h1 align="center">VAX — Talk to it, it replies, and it scans from the chat itself</h1>

<p align="center">
  <b>A general-purpose AI with a simple chat interface</b><br>
  Ask it about any topic and it answers; tell it “scan” and it runs a passive
  scan and returns the report — and scanning any real website requires
  recorded written permission first.
</p>

<p align="center">
  <img src="docs/assets/badges.svg" alt="Python 3.11+ · FastAPI · 747 tests passing · Version 0.5.0 · Arabic chat · Permission-gated scan">
</p>

<p align="center">
  🚧 <b>Under Construction · Work in Progress</b> 🚧<br>
  <i>This project is still being built. Features, wording, and deployment may change.</i>
</p>

<p align="center">
  <a href="README.md">🇪🇬 النسخة العربية (Arabic version)</a> ·
  <a href="#-what-does-vax-do">✨ What does it do?</a> ·
  <a href="#-the-interface">📱 The interface</a> ·
  <a href="#-the-seven-systems">🧩 The seven systems</a> ·
  <a href="#-how-it-works">⚙️ How it works</a> ·
  <a href="#-run-it-yourself">🚀 Run it yourself</a> ·
  <a href="#-project-structure">🗂️ Project structure</a> ·
  <a href="#-documentation">📚 Documentation</a> ·
  <a href="#-coming-soon">🔜 Coming Soon</a> ·
  <a href="#️-roadmap">🗺️ Roadmap</a>
</p>

> [!IMPORTANT]
> **A simple face, with power behind the scenes.** What you see is one chat,
> one writing box, and a “Send” button — while all the systems, scanning, and
> approvals run behind the screen and appear only when you ask for them.

---

## ✨ What does VAX do?

| | Feature | Details |
|---|---|---|
| 💬 | **General chat** | Talk to it like any AI, about any topic, and it remembers your conversations |
| 🔍 | **Scanning from the chat itself** | “Scan the system” · “Scan the training lab” · “Scan example.com” |
| 📊 | **Arabic report with a score** | Security headers, DNS, SPF, DMARC, cookies, redirects — ordered by severity |
| ✍️ | **Written permission before any real scan** | Without recorded permission for the exact target it refuses, and never pretends or runs a substitute scan |
| 🛑 | **Human approval** | Any dangerous step needs your approval and runs exactly once |
| 🔐 | **Encrypted vault** | Your keys are encrypted on the server, and their values never appear in any reply |
| 🧠 | **Memory, tools, and agents** | Long-term memory, a permissioned tool registry, and task dispatch to specialist agents |
| 📱 | **Works on mobile** | A responsive Arabic interface, installable as a web app |

## 📱 The interface

<p align="center">
  <img src="docs/assets/chat-preview.svg" alt="Illustrative design of the VAX chat interface on mobile" width="300">
  &nbsp;&nbsp;
  <img src="web/icon.svg" alt="VAX logo — a robot face with glowing red eyes" width="220">
</p>

<p align="center"><i>On the left, an illustrative design of the chat screen; on the right, the VAX logo.</i></p>

## 🧩 The seven systems

<p align="center">
  <img src="docs/assets/systems.svg" alt="Diagram of the seven VAX systems behind one chat screen" width="100%">
</p>

| System | What it does |
|---|---|
| 🕶️ Stealth | Hides secrets and sensitive data in any text |
| 📡 Radar | Watches the health of the server, database, and tasks |
| ⚡ Quick Reply | Answers short requests instantly |
| 🔒 Encryption | AES-256-GCM encryption with per-user keys |
| 🤖 VAX Core | Connects the systems and runs composite commands |
| ⏱️ Trial | A timed trial session with automatic locking |
| 👀 Code View | Shows project files read-only, without touching them |

## ⚙️ How it works

```text
        ┌─────────────────────────────────────────────┐
        │              💬  VAX Chat  💬               │
        │        One writing box · “Send” button      │
        └──────────────────┬──────────────────────────┘
                           │
          ┌────────────────┼────────────────┐
          ▼                ▼                ▼
     General question     “Scan”        Composite command
     AI reply         Passive scan      The seven systems
                      + Arabic report   + human approval
                           │
                    Recorded written permission?
                     No ───► Clear refusal
                     Yes ──► Scan + report
```

## 🚀 Run it yourself

```bash
scripts/run-local.sh        # Run the server locally
scripts/smoke.sh            # Check the site is awake and responding
scripts/check.sh            # Full tests on an isolated database
scripts/doctor.sh           # What is missing for it to run in full?
scripts/count.sh            # Count files, lines, and the largest file
```

Then open `http://127.0.0.1:8000` in your browser or on your phone,
and type “افحص النظام” (“Scan the system”) in the chat.

## 🗂️ Project structure

```text
VAX
├── vax_api/        # The brain: accounts, chat, agents, tools, vault, scanning
├── web/            # The face: a simple Arabic chat + logo and background
├── database/       # Numbered SQL migrations
├── docs/           # Arabic and English documentation + interface images
│   └── assets/     # Project banner, badges, and diagrams
├── scripts/        # Run, test, diagnose, and count
├── mobile/         # Dart mobile client
├── systems/        # System parts in other languages
├── deploy/         # Ready-made deployment configuration
└── tests/          # 747 tests
```

## 📚 Documentation

| Document | What is in it |
|---|---|
| [docs/VAX.md](docs/VAX.md) | The core system and how the systems connect |
| [docs/API.md](docs/API.md) | API endpoint reference |
| [docs/SCAN_MODES.md](docs/SCAN_MODES.md) | Training mode, real-scan mode, and written permission |
| [docs/DEPLOY_AR.md](docs/DEPLOY_AR.md) | Step-by-step deployment guide in Arabic |
| [docs/STEALTH.md](docs/STEALTH.md) · [docs/RADAR.md](docs/RADAR.md) · [docs/CRYPTO.md](docs/CRYPTO.md) | Stealth, Radar, and Encryption |
| [docs/QUICK_REPLY.md](docs/QUICK_REPLY.md) · [docs/TRIAL.md](docs/TRIAL.md) · [docs/CODEVIEW.md](docs/CODEVIEW.md) | Quick Reply, Trial, and Code View |
| [docs/TRAINING_LABS_REPORT.md](docs/TRAINING_LABS_REPORT.md) | Training-lab results in detail |
| [docs/SECURITY_BASELINE.md](docs/SECURITY_BASELINE.md) | Security basics |

## 🛡️ Security and privacy

- 🔑 **No secrets in the code** — all keys live only in the server's private environment.
- 🚫 **No scanning without permission** — real scanning is tied to recorded written permission for the exact target.
- 👤 **The human is in control** — dangerous steps need human approval and run exactly once.
- 🧾 **Audit log** — every sensitive action is recorded, without secret values.
- 🧪 **Training is separate from real** — training-lab results are clearly labelled as training.

## 🔜 Coming Soon

> [!NOTE]
> **Still building.** What follows is the direction of upcoming work,
> not a promise with a date — priorities may change, and every step
> ships only after it has been tested.

What we are preparing for the next stages:

- 📧 **Real email delivery** — account confirmation and password reset with actual sending once an email provider is connected.
- ☁️ **Complete production setup** — server, vault, and AI-provider keys in the deployment environment, plus a security review before any public opening.
- 📱 **A fuller mobile experience** — developing the mobile client and testing it on real devices.
- 🔌 **Wider integrations, carefully** — new external services only with human approval and clear allowlists.
- 🌍 **Clearer docs and onboarding** — simpler explanations in Arabic and English for every system and step.

### 📈 Progress status

```text
Foundation, chat, seven systems  ████████████████████  Working & tested ✅
Permission-gated scanning        ████████████████████  Working & tested ✅
Deployment & full configuration  ██████████░░░░░░░░░░  Being prepared  🚧
Mobile & wider integrations      █████░░░░░░░░░░░░░░░  On the way      🔜
```

## 🗺️ Roadmap

| Stage | Status | What it includes |
|---|---|---|
| **1 — Foundation** | ✅ Done | Accounts, chat, memory, tools, encrypted vault, human approvals |
| **2 — The seven systems** | ✅ Done | Stealth, Radar, Quick Reply, Encryption, VAX Core, Trial, Code View |
| **3 — Chat & scanning** | ✅ Done | Simple chat interface, passive scanning from the chat, written permission before any real scan |
| **4 — Production** | 🚧 In progress | Complete deployment setup, real email, security review before public opening |
| **5 — Expansion** | 🔜 Next | Fuller mobile, wider integrations with human approval, simpler docs |

No fixed dates: each stage is done when it is tested and truly works,
not when a particular date arrives.

### ⭐ Follow the project

Want to watch VAX grow?

- ⭐ Hit **Star** to bookmark the project and find it again fast.
- 👀 Hit **Watch** to get notified when something new lands.
- 💬 Try the chat and tell us what you think — your feedback shapes what comes next.

**Stay tuned… there is a lot more being built behind this simple chat.** 🤖🔴🟣

## 📌 At a glance

| | |
|---|---|
| **Name** | VAX |
| **Version** | 0.5.0 |
| **Main language** | Python 3.11+ (FastAPI) + an Arabic web interface |
| **Systems** | 7 systems running behind one chat screen |
| **Tests** | 747 tests passing |
| **Database** | SQLite for development · PostgreSQL for production |
| **Deployment** | Docker · Railway · Render |
| **Status** | 🚧 Under Construction · Work in Progress |

---

For the full technical reference — implemented features, local setup, API
quick start, deployment notes, security, browser-agent operations, health
and metrics endpoints, troubleshooting, and verification — see the
[main README](README.md#implemented).

---

<p align="center">
  <img src="web/icon.svg" alt="VAX logo" width="72" height="72"><br>
  <b>VAX</b> — Talk to it, it replies, and it scans from the chat itself 🤖🔴🟣
</p>
