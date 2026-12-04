# Flip 7 Counter — API & WebSocket Spec (`v0.1`)

REST JSON API under `/api/*` plus live game sync over `WS /ws/games/{game_id}`.

---

## 1. Conventions, Auth & Security

- **Format:** JSON request/response bodies; UUID strings; UTC ISO-8601 timestamps.
- **Session cookie:** `flip7_session` (`HttpOnly; Secure; SameSite=Lax`, 90-day TTL).
- **CSRF protection:** Double-submit cookie `flip7_csrf` (JS-readable) must be sent in `X-CSRF-Token` header on every `POST`, `PUT`, `PATCH`, and `DELETE` call (exempt: `/api/auth/login`, `/api/auth/register`, `/api/auth/reset-password`).
- **Rate limits:** `10 req/min` per IP on `/api/auth/*` (and `/api/scan-cards` in `v1.0`).
- **Error shape:**
  ```json
  { "detail": "human-readable message", "code": "invalid_cards" }
  ```

---

## 2. Shared Payload: `GameState`

Returned by `GET /api/games/{game_id}` and broadcast on every WebSocket update. Sending the full snapshot avoids diff bugs and makes reconnects idempotent.

```json
{
  "id": "uuid",
  "room_code": "K7PM",
  "host_player_id": "uuid",
  "target_score": 200,
  "scoring_rules": "house",
  "status": "active",
  "current_round": 3,
  "target_reached": false,
  "is_tied_for_first": false,
  "started_at": "2026-12-04T20:00:00Z",
  "ended_at": null,
  "players": [
    {
      "game_player_id": "uuid",
      "player_id": "uuid",
      "is_guest": false,
      "nickname_used": "Finn",
      "seat_order": 0,
      "status": "active",
      "joined_round": 1,
      "dropped_round": null,
      "total_score": 84,
      "submitted_current_round": true,
      "placement": null
    }
  ],
  "rounds": [
    {
      "round_number": 1,
      "is_tiebreaker": false,
      "entries": [
        {
          "game_player_id": "uuid",
          "points": 42,
          "busted": false,
          "got_flip7": false,
          "entry_method": "card_builder",
          "cards_json": { "numbers": [5, 8, 12], "plus_modifiers": [4], "has_x2": false }
        }
      ]
    }
  ]
}
```

---

## 3. REST Endpoints (`v0.1`)

### Health
| Method & Path | Auth | Purpose & Response |
| :--- | :--- | :--- |
| `GET /healthz` | None | Runs `SELECT 1` on Postgres. Returns `200 {"status": "ok", "db": "ok"}` or `503`. |

### Auth
| Method & Path | Auth | Request Body | Response |
| :--- | :--- | :--- | :--- |
| `POST /api/auth/register` | None | `{"invite_code", "username", "password", "nickname"}` | `201` player object + sets `flip7_session` & `flip7_csrf` cookies. |
| `POST /api/auth/login` | None | `{"username", "password"}` | `200` player object + sets cookies. |
| `POST /api/auth/logout` | Cookie | *(empty)* | `204` deletes server session + clears cookies. |
| `GET /api/auth/me` | Cookie | — | `200 {"id", "username", "last_nickname", "is_admin"}`. |
| `POST /api/auth/reset-password` | None | `{"code", "new_password"}` | `200 {"ok": true}` consumes reset token and revokes old sessions for that user. |

### Admin (`is_admin = true` required)
| Method & Path | Request Body | Response |
| :--- | :--- | :--- |
| `POST /api/admin/invites` | `{"type": "server_signup" \| "password_reset", "target_player_id"?: "uuid", "max_uses"?: 1, "expires_hours"?: 48}` | `201 {"code", "url", "expires_at"}` ready for 1-click copy. |
| `GET /api/admin/overview` | — | `200 {"users": [...], "active_games": [...]}`. |

### Games & Lobby
| Method & Path | Who | Request Body | Response |
| :--- | :--- | :--- | :--- |
| `POST /api/games` | Auth | `{"target_score"?: 200, "scoring_rules"?: "house" \| "official", "nickname"?: "Finn"}` | `201 GameState` (creates game, adds host as seat 0, starts Round 1, updates `last_nickname`). |
| `GET /api/games` | Auth | Query: `?status=active\|completed&limit=20&offset=0` | `200 {"games": [...]}` games current user participated in (most recent first). |
| `GET /api/games/{game_id}` | Member | — | `200 GameState`. |
| `POST /api/games/join/{room_code}` | Auth | `{"nickname"?: "Alex"}` | `200 GameState` (adds player if not already in game, updates `last_nickname`, broadcasts update). |

### Roster & Host Control
| Method & Path | Who | Request Body | Response |
| :--- | :--- | :--- | :--- |
| `POST /api/games/{game_id}/players` | Host | `{"player_id"?: "uuid", "guest_name"?: "Grandma", "nickname"?: "Alex"}` | `201 GameState` adds existing user or ad-hoc guest (`joined_round = current_round`, `0` pts). |
| `PATCH /api/games/{game_id}/players/{gp_id}` | Host | `{"status"?: "dropped" \| "active", "nickname_used"?: "Al"}` | `200 GameState` marks dropped (`dropped_round = current_round`) or edits nickname. |
| `POST /api/games/{game_id}/host` | Host or Member | `{"action": "transfer" \| "takeover", "new_host_player_id"?: "uuid"}` | `200 GameState` (`transfer` requires current host; `takeover` allowed for any joined non-guest player). |

### Rounds, Scoring & Finishing
| Method & Path | Who | Request Body | Response |
| :--- | :--- | :--- | :--- |
| `PUT /api/games/{game_id}/rounds/{num}/entries/{gp_id}` | Self (current round) or Host (any round) | **Manual:** `{"entry_method": "manual", "points": 34, "busted": false, "got_flip7": false}`<br>**Card Builder:** `{"entry_method": "card_builder", "busted": false, "cards": {"numbers": [5, 12], "plus_modifiers": [4], "has_x2": true}}` | `200 GameState` (server validates single-deck limits, computes `points` & `got_flip7` for `card_builder`, broadcasts update). |
| `POST /api/games/{game_id}/rounds/next` | Host | `{"is_tiebreaker"?: false}` | `201 GameState` creates `current_round + 1` and broadcasts. |
| `POST /api/games/{game_id}/finish` | Host | `{"action": "complete" \| "abandon"}` | `200 GameState` sets `status` & `ended_at`; if `complete`, computes `final_score` and shared `placement`. |

---

## 4. WebSocket Contract (`WS /ws/games/{game_id}`)

- **Auth:** Reads `flip7_session` cookie during WebSocket handshake.
- **Close codes:** `4401` unauthorised, `4403` not a player in this game, `4404` game not found.
- **Server → Client messages:**
  - `{"type": "game_state", "data": <GameState>}` — sent immediately on connect and after any mutation to that game.
  - `{"type": "ping"}` — heartbeat every 30s to keep Cloudflare Tunnel connections alive.
- **Client → Server messages:**
  - `{"type": "pong"}` — heartbeat reply.
  - *(All mutations go through normal REST endpoints so validation, CSRF, and error codes stay in one place.)*
- **Reconnect behaviour:** On disconnect, client shows *"Reconnecting..."* banner, backs off exponentially (`1s, 2s, 4s, max 10s`), reconnects WS, and receives a fresh `game_state` snapshot automatically.

---

## 5. Reserved Route Namespaces (`v0.2` – `v1.0`)

- **`v0.2`:** `/api/groups/*`, `/api/groups/{id}/guests`, `/api/stats/*`
- **`v0.3`:** `/api/badges/*`, `POST /api/games/{id}/reopen`, `POST /api/training-photos`
- **`v1.0`:** `POST /api/scan-cards`
