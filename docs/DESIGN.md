# Flip 7 Counter — Design Doc

- **Status:** Ready to build (`v0.1`)
- **Last updated:** 2026-12-04
- **Users:** Friends and family
- **Server:** Huawei MateBook D14 (Ryzen 5 3500U, ~8 GB RAM), Ubuntu Server running Jellyfin + \*arr stack

---

## 1. Background

I need **Flip 7** stats for everyone I know that plays even if they don't want to create their own account (plus fun badges!).

This is a **self-hosted PWA** for **Flip 7** only. Starts with manual score entry and a card-tap calculator, then adds groups, stats, and badges, ending with a **100% local camera card scanner** via custom YOLO running on my home server.

---

## 2. Goals & Non-Goals

### Goals
- **Mobile-first PWA:** Install via *Add to Home Screen* over HTTPS. No App Store. Native camera access.
- **Hybrid table play:** Host can run whole scoreboard on one phone, or players join live via room code / QR on their own phone to enter scores and watch live updates.
- **Persistent names + guests:** Registered users keep permanent username and saved nickname from last game. Groups can add reusable guest profiles (e.g. *"Grandma"*) that track stats without login and can be claimed into full accounts later.
- **House rules by default:** Per-game toggle between **House Rules** (default: `×2` applied *after* `+` cards and `+15` bonus) and **Official Rules**.
- **Stats, rivalries & badges:** Group leaderboards, career stats, head-to-head records, and milestone badges.
- **Local photo scoring (`v1.0`):** Snap hand with phone camera, detect cards locally with YOLO on MateBook, confirm/fix in one tap.

### Non-Goals
- **Other games:** Flip 7 only.
- **Native iOS / Android apps:** PWA only.
- **Email / push notifications:** No SMTP server. Invites and password resets are copy-paste links.
- **Full offline play:** Needs connection; only handles short drops cleanly.
- **Public scaling:** Tens of users, not thousands.
- **Cloud Vision APIs:** Detection runs locally on home server.

---

## 3. How It Fits Together

```text
[Phones at table (PWA over HTTPS)]
        │  REST API + WebSockets (live scoreboard)
        ▼
[Cloudflare Tunnel] ──(encrypted, no open router ports)──▶ [MateBook D14 (Ubuntu Server)]
                                                                   │
                                          ┌────────────────────────┴──────────────────────┐
                                          ▼                                               │
                             [FastAPI Backend (Python)]                                   │
                             • Login, invites & groups                                    │
                             • Live game WebSockets                                       │
                             • Flip 7 scoring & badges                                    │
                             • Local YOLO scanner (v1.0)                                  │
                                    │                 │                                   │
                                    ▼                 ▼                                   │
                        [PostgreSQL 16]      [Local storage:                              │
                                              opt-in training photos (max 2 GB)           │
                                              + model.onnx]                               │
                                                                                          │
                             (Built React + Tailwind PWA served by FastAPI) ◀─────────────┘
```

- **Frontend:** React + Vite + TypeScript + Tailwind CSS (PWA)
- **Backend:** Python + FastAPI
- **Database:** PostgreSQL 16 (Alembic migrations)
- **Hosting:** Docker Compose + Cloudflare Tunnel (`cloudflared`)

---

## 4. Detailed Design

### 4.1 Database
Registered users and reusable guests share one `players` table so stats, rivalries, and badges need no special cases.

- **`players`** — `id`, `is_guest`, `username` *(unique, null for guests)*, `password_hash`, `is_admin`, `last_nickname`, `home_group_id` *(guests)*, `created_at`.
  - Claiming a guest flips `is_guest = false` and adds credentials; old games and badges stay attached.
- **`sessions`** — `id`, `player_id`, `token_hash`, `expires_at` (90-day secure cookie sessions).
- **`invite_tokens`** — `code`, `type`, `group_id`, `target_player_id`, `expires_at`, `max_uses`, `uses`.
  - Four types: `server_signup`, `group_join`, `password_reset` (admin-generated link), `claim_guest`.
- **`groups`** & **`group_members`** — Users can join multiple groups. Each group has `default_scoring_rules` (default `house`). Leaving hides user from active roster but keeps past games intact for everyone's stats.
- **`games`** — `id`, `group_id`, `room_code`, `host_player_id`, `target_score` *(default `200`)*, `scoring_rules` (`house` | `official`), `status` (`active`, `completed`, `abandoned`), `started_at`, `ended_at`.
  - Stored per game so old edits recalculate under original rules and leaderboards can filter by rule mode.
- **`game_players`** — `id`, `game_id`, `player_id`, `nickname_used`, `seat_order`, `status` (`active` | `dropped`), `joined_round`, `dropped_round`, `final_score`, `placement`.
  - `nickname_used` copied from `players.last_nickname` at join time so renaming later never rewrites history.
- **`rounds`** & **`round_entries`** — Per-player round record: `points`, `busted` (`bool`), `got_flip7` (`bool`), `entry_method` (`manual`, `card_builder`, `photo`), optional `cards_json` (`{"numbers": [...], "modifiers": [...]}`).
  - Separate `busted` flag splits **Busted** (`points = 0, busted = true`) from **Survived on 0** (`points = 0, busted = false`).
- **`badges`** & **`player_badges`** — Badge catalogue + `(player_id, badge_id, game_id)` with unique constraint on `(player_id, badge_id)` so one-time badges never double-award.

### 4.2 Scoring Rules & Round Entry

#### House Rules vs. Official Rules
Same pure scoring function on frontend and backend:
- **House Rules (Default):** `×2` doubles full round total (numbers + `+` modifiers + `+15` Flip 7 bonus):
  - `(sum(numbers) + sum(+ modifiers) + (15 if Flip 7)) × (2 if ×2 else 1)`
  - *Example:* Numbers totalling `40`, `+6`, `+4`, Flip 7 (`+15`), `×2` → `(40 + 10 + 15) × 2 = 130`.
- **Official Rules:** `×2` doubles number cards only, then adds `+` modifiers and `+15` Flip 7 bonus:
  - `(sum(numbers) × (2 if ×2 else 1)) + sum(+ modifiers) + (15 if Flip 7)`
  - *Same example:* `(40 × 2) + 10 + 15 = 105`.

*(Action cards—Freeze, Flip Three, Second Chance—score 0.)*

#### Three Entry Modes
1. **Manual total (Default):** Type total added in head. Two quick pills alongside: **`Bust`** (enters `0`, marks busted) and **`Flip 7`** (optional toggle so Flip 7 stats track).
2. **Add Cards (Card Builder):** Tap held cards on Flip 7 grid (`0–12`, `+2`, `+4`, `+6`, `+8`, `+10`, `×2`). Single-deck limits enforced (max 1 of each card, max 7 unique numbers). Live maths, saves `cards_json`.
3. **Scan Photo (`v1.0`):** Opens camera, runs local YOLO, drops straight into **same Card Builder screen** pre-filled with detected cards. Fixing misreads takes one tap.

### 4.3 Live Games & Edge Cases
- **Permissions:** Joined players edit only their own current-round score. Host edits anyone's score, sees submission ticks, taps **Next Round**, or transfers host.
- **Dead host phone:** Any group member in lobby can tap **Take Over Host** (with confirmation).
- **Late joiners:** Added mid-game at `0` pts; missed rounds stay blank.
- **Early leavers:** Marked **Dropped**. Prior rounds stay in log; cannot win; game excluded from their win-rate stats.
- **Winning & ties:** Round ends with player `>= target_score` (default `200`) → banner prompts **Finish Game** or **Start Tiebreaker Round** (if tied for 1st). Finishing tied awards shared 1st.
- **Post-game typo fixes:** Host (within **24h**) or admin (anytime) can edit finished rounds. Recalculates scores, placements, and badges tied to that game (revoking badges if no longer earned).

### 4.4 Stats, Rivalries & Badges
- **Filtering rules:** Completed games only (abandoned/active excluded). Dropped players excluded from win rate. Group leaderboards have **`All | House | Official`** filter and require **3+ completed games** for rate rankings (Win %, Avg Round).
- **Tracked stats** (career profile + per-group filter):
  1. **Core:** Games played, wins, win %, avg round score, highest round, biggest comeback.
  2. **Flip 7 events & streaks:** Bust rate, total Flip 7s, *"Survived on 0"* count, longest win streak, longest bust streak.
  3. **Rivalries (per group):** Head-to-head vs. each friend, **Nemesis** (beats you most), **Favourite Victim** (you beat most), min 3 shared games.
  4. **Card stats** *(Card Builder / Photo rounds only)*: Most-held card, total `×2` landed, best modifier combo.
- **Badges:** Pure Python checks run on game finish/edit, pushing unlock toasts over WebSockets. Covers milestones (*First Win*, *10 Wins*, *1,000 Lifetime Pts*), round feats (*Century Club 100+*, *Cold Feet* survived on 0, *Double Trouble* Flip 7 + `×2`), and streaks/shame (*Hat Trick* 3 wins straight, *Icarus* bust right after 50+ round, *Cold Streak* 3 busts straight).

### 4.5 Local Photo Scanner (`v1.0`)
- **Model:** Custom **YOLO11n** exported to ONNX (~6 MB). Trained externally (Colab or desktop GPU); only `.onnx` deployed to MateBook.
- **22 classes:** Numbers `0–12` (13), modifiers `+2/+4/+6/+8/+10` & `×2` (6), action cards `freeze`, `flip_three`, `second_chance` (3 — trained so model recognises and ignores them instead of misreading as numbers).
- **Post-processing:** Single-deck cleanup prevents double-counting same card; flags duplicate number cards as possible bust.
- **Data collection (`v0.3`):** Opt-in checkbox in Card Builder (*"Snap photo to help train AI"*) pairs real game-night photos with confirmed `cards_json` ahead of `v1.0`.

---

## 5. Why This Stack? (Alternatives Considered)

| Choice | Picked | Considered | Why |
| :--- | :--- | :--- | :--- |
| **App format** | Mobile PWA | Native iOS / Android | No App Store fees or review delays; works from link; supports camera over HTTPS. |
| **Backend** | Python + FastAPI | Rust (Axum) | Already strong in Python; keeps API and `v1.0` ONNX inference in one language. |
| **Frontend** | React + Vite + TS | HTMX + Jinja2 | Cleaner for interactive card grid, live WebSocket board, and camera preview. |
| **Database** | PostgreSQL (Docker) | SQLite | Good SQL practice, native `JSONB` for cards, no multi-phone write-lock issues. |
| **Photo scan** | Local YOLO11n (ONNX) | Cloud Vision API | 100% self-hosted, free, solid ML project. |
| **Remote access** | Cloudflare Tunnel | Tailscale / Port-forwarding | No VPN app for family, automatic HTTPS (needed for camera), no open router ports. |

---

## 6. Hosting, Security & Testing

### Co-Hosting with Jellyfin + \*arr on MateBook D14
MateBook has ~8 GB soldered RAM and runs Jellyfin + \*arr on Ubuntu Server:
- **RAM:** Use `onnxruntime` + `numpy` + `Pillow` only—never full PyTorch. Set Docker memory caps (e.g. `512m` Postgres, `768m` FastAPI) and **4 GB swap** so media unpacks never OOM-kill Postgres.
- **CPU:** Cap ONNX to **2 CPU threads** in background thread pool (keeps WebSockets instant). Enable **VA-API hardware transcoding** (`/dev/dri`) in Jellyfin.
- **Networking & Cloudflare ToS:** Separate Compose stack and Docker network (away from Gluetun/VPN). Avoid \*arr ports (`8080`, `8096`, `7878`, `8989`, `9696`). **Never proxy Jellyfin video through Cloudflare Tunnel** (violates free-tier ToS)—tunnel only lightweight apps like Flip 7.
- **Disk & backups:** Keep \*arr media/downloads off Postgres disk so full downloads can't crash DB. Daily `pg_dump` cron backup (14-day retention).
- **Laptop tweaks:** `HandleLidSwitch=ignore` in `/etc/systemd/logind.conf`; cap battery charge at **60–70%** to prevent swelling.

### Security & Privacy
- Invite-only signup; `argon2id` passwords.
- CSRF protection, rate limiting on auth and uploads, 8 MB max upload size, image magic-byte check.
- **Photo privacy:** Strip EXIF/GPS and resize on upload. Live scans deleted from memory immediately by default; opt-in training photos capped at **2 GB** on disk.

### Reconnects & Monitoring
- WebSocket auto-reconnects with *"Reconnecting..."* banner and reloads full game state. Unsent inputs stay in `localStorage` across refreshes.
- No Prometheus/Grafana RAM overhead—Docker stdout logs, `/healthz` for healthchecks, simple built-in **Admin page** (create invite/reset links, active games, training-photo disk usage, YOLO scan latency).

### Testing
- **Unit (`pytest`):** House vs. Official scoring maths, single-deck limits, `0` vs. Bust, badge rules.
- **Integration (`pytest` + test Postgres):** Auth/invites, guest claiming, lobby permissions & host takeover, SQL leaderboards/rivalries, post-game badge revocation.
- **YOLO (`v1.0`):** Offline benchmark script on held-out tabletop photos before swapping `model.onnx`.

---

## 7. Release Plan

### `v0.1` — Playable Core on Home Server
*Working manual Flip 7 scorekeeper live on MateBook ASAP.*
- Repo scaffold (`backend/`, `frontend/`, `docker-compose.yml`), Postgres + Alembic migrations.
- Invite-only login, 90-day sessions, admin password-reset links, saved `last_nickname`.
- Create Game (`target_score`, **`House Rules` | `Official`** toggle, room code + QR).
- Live Hybrid lobby (WebSockets, auto-reconnect, Host transfer / Take Over Host).
- Manual entry (`Bust` / `Flip 7` pills) + single-deck **Card Builder**.
- Late joiners, dropped players, mid-game edits, win/tiebreaker prompts, Game History.
- PWA manifest/icons, Cloudflare Tunnel deploy, daily `pg_dump`, `/healthz`, basic Admin page.
- **Done when:** 4 people register via invite, play full game on separate phones over Wi-Fi/4G, survive refresh/disconnect, see game in history.

### `v0.2` — Groups, Guests & Stats
- Multi-group membership, group invite links, per-group default rules, soft-leave preserving history.
- Reusable **Managed Guests** + **Claim Guest** invite flow.
- Group Leaderboards (`All | House | Official` filter, min 3 games for rate stats).
- Career profile + per-group stats across all 4 tiers (Core, Flip 7 events/streaks, Rivalries, Card stats).
- **Done when:** Leaderboards, rivalries, and guest claiming pass Postgres integration tests (ties, dropped players, abandoned games).

### `v0.3` — Badges, Post-Game Fixes & Photo Collection
- Badge catalogue, Python badge checks (10–15 badges), live unlock toasts, Trophy Case.
- **24h Host / anytime Admin post-game edits** recalculating scores, placements, and badges.
- Opt-in **"Snap photo to help train AI"** in Card Builder (EXIF stripped, resized, 2 GB cap + Admin monitor).
- **Done when:** Post-game typo fix updates winner and revokes/re-awards badges; 200+ real labelled tabletop photos collected.

### `v1.0` — Local YOLO Photo Scoring
- Labelled 22-class dataset, YOLO11n training notebook, ONNX export.
- `POST /api/scan-cards` running `onnxruntime` (2 CPU threads) + single-deck cleanup.
- **`Scan Photo`** button in round entry → pre-filled Card Builder confirmation UI (low-confidence highlights) + opt-in save toggle.
- Admin page scan speed and model version readout.
- **Done when:** Upload → confirmation takes `< 1.5s` on MateBook with `>= 90%` card recall on real tabletop hands, zero external API calls, EXIF stripped.

---

## 8. Risks

- **8 GB MateBook OOM** during Jellyfin/unpack spikes → Docker memory caps, ONNX-only image (no PyTorch), 4 GB swap.
- **Full downloads crashing Postgres** → Separate media drive/partition, download client min-free-space pause, 2 GB photo cap.
- **Fanned/overlapping cards confusing YOLO** → Always confirm in Card Builder; train on real fanned photos from `v0.3`.
- **Host phone dies mid-game** → **Take Over Host** button for any group member in lobby.
- **Cloudflare ToS breach** → Never put Jellyfin on Cloudflare Tunnel.

---

## 9. Open Questions
- **Badge list & thresholds (`v0.3`):** Finalise initial 10–15 badges; check if thresholds like *100+ round* feel fair under both House and Official rules.
- **YOLO box labelling (`v1.0`):** Test corner numbers/symbols vs. whole-card boxes on fanned hands.
- **MateBook battery cap (`v0.1`):** Check during Ubuntu setup whether `huawei-wmi` exposes charge limit or if BIOS/UEFI handles it.

---

## 10. Future Docs (`docs/`)
- `docs/SCHEMA.md` — Full PostgreSQL DDL and indexes
- `docs/API.md` — REST endpoints and WebSocket events
- `docs/DEPLOYMENT.md` — MateBook Ubuntu, Docker Compose, Cloudflare Tunnel, backups
- `docs/YOLO_TRAINING.md` — Dataset labelling, training setup, ONNX export
