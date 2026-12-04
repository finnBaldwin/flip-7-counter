# Flip 7 Counter — Database Schema (`v0.1` + Planned Extensions)

PostgreSQL 16 schema managed via Alembic migrations. All timestamps use `TIMESTAMPTZ` (UTC).

---

## 1. `v0.1` Tables (7 Tables)

```sql
-- flip 7 counter initial schema (v0.1)
-- target: PostgreSQL 16

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- unified table for registered accounts and reusable guests
CREATE TABLE players (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    is_guest      BOOLEAN NOT NULL DEFAULT FALSE,
    username      TEXT,
    password_hash TEXT,
    is_admin      BOOLEAN NOT NULL DEFAULT FALSE,
    last_nickname TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- guests have no credentials and cannot be admins; real users require both
    CONSTRAINT chk_players_identity CHECK (
        (is_guest = TRUE  AND username IS NULL AND password_hash IS NULL AND is_admin = FALSE) OR
        (is_guest = FALSE AND username IS NOT NULL AND password_hash IS NOT NULL)
    )
);

-- case-insensitive unique usernames for registered accounts
CREATE UNIQUE INDEX uq_players_username_lower
    ON players (LOWER(username))
    WHERE username IS NOT NULL;

-- 90-day server-side cookie sessions (store SHA-256 hash of raw token)
CREATE TABLE sessions (
    id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    player_id  UUID NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX ix_sessions_player_id ON sessions (player_id);
CREATE INDEX ix_sessions_expires_at ON sessions (expires_at);

-- single-table token flow for invite-only signup and password resets (no SMTP)
CREATE TABLE invite_tokens (
    code             TEXT PRIMARY KEY,
    type             TEXT NOT NULL CHECK (type IN ('server_signup', 'password_reset')),
    target_player_id UUID REFERENCES players(id) ON DELETE CASCADE,
    expires_at       TIMESTAMPTZ NOT NULL,
    max_uses         INTEGER NOT NULL DEFAULT 1 CHECK (max_uses > 0),
    uses             INTEGER NOT NULL DEFAULT 0 CHECK (uses >= 0 AND uses <= max_uses),
    created_by       UUID NOT NULL REFERENCES players(id) ON DELETE RESTRICT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- password resets must target one user and be single-use
    CONSTRAINT chk_invite_target CHECK (
        (type = 'password_reset' AND target_player_id IS NOT NULL AND max_uses = 1) OR
        (type = 'server_signup'  AND target_player_id IS NULL)
    )
);

CREATE TABLE games (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    room_code      TEXT NOT NULL,
    host_player_id UUID NOT NULL REFERENCES players(id) ON DELETE RESTRICT,
    target_score   INTEGER NOT NULL DEFAULT 200 CHECK (target_score > 0),
    scoring_rules  TEXT NOT NULL DEFAULT 'house' CHECK (scoring_rules IN ('house', 'official')),
    status         TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'abandoned')),
    started_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at       TIMESTAMPTZ,

    CONSTRAINT chk_games_ended_at CHECK (
        (status = 'active' AND ended_at IS NULL) OR
        (status IN ('completed', 'abandoned') AND ended_at IS NOT NULL)
    )
);

-- room codes only need to be unique amongst live games so short codes can be recycled
CREATE UNIQUE INDEX uq_games_active_room_code
    ON games (room_code)
    WHERE status = 'active';

CREATE INDEX ix_games_status_started_at ON games (status, started_at DESC);

CREATE TABLE game_players (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    game_id       UUID NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    player_id     UUID NOT NULL REFERENCES players(id) ON DELETE RESTRICT,
    nickname_used TEXT NOT NULL,
    seat_order    INTEGER NOT NULL CHECK (seat_order >= 0),
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'dropped')),
    joined_round  INTEGER NOT NULL DEFAULT 1 CHECK (joined_round >= 1),
    dropped_round INTEGER,
    final_score   INTEGER,
    placement     INTEGER CHECK (placement IS NULL OR placement >= 1),

    UNIQUE (game_id, player_id),

    -- dropped players cannot place and must record the round they left
    CONSTRAINT chk_game_players_drop CHECK (
        (status = 'active'  AND dropped_round IS NULL) OR
        (status = 'dropped' AND dropped_round IS NOT NULL AND dropped_round >= joined_round AND placement IS NULL)
    )
);

CREATE INDEX ix_game_players_player_id ON game_players (player_id);

CREATE TABLE rounds (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    game_id       UUID NOT NULL REFERENCES games(id) ON DELETE CASCADE,
    round_number  INTEGER NOT NULL CHECK (round_number >= 1),
    is_tiebreaker BOOLEAN NOT NULL DEFAULT FALSE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (game_id, round_number)
);

CREATE TABLE round_entries (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    round_id       UUID NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
    game_player_id UUID NOT NULL REFERENCES game_players(id) ON DELETE CASCADE,
    points         INTEGER NOT NULL CHECK (points >= 0),
    busted         BOOLEAN NOT NULL DEFAULT FALSE,
    got_flip7      BOOLEAN NOT NULL DEFAULT FALSE,
    entry_method   TEXT NOT NULL DEFAULT 'manual' CHECK (entry_method IN ('manual', 'card_builder')),
    cards_json     JSONB,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    UNIQUE (round_id, game_player_id),

    -- busted rounds always score 0 and cannot claim a Flip 7
    CONSTRAINT chk_round_entries_bust CHECK (
        NOT busted OR (points = 0 AND got_flip7 = FALSE)
    ),

    -- card_builder entries must include cards_json; manual entries leave it null
    CONSTRAINT chk_round_entries_cards CHECK (
        (entry_method = 'manual' AND cards_json IS NULL) OR
        (entry_method != 'manual' AND cards_json IS NOT NULL)
    )
);

CREATE INDEX ix_round_entries_game_player_id ON round_entries (game_player_id);
```

---

## 2. `cards_json` Shape

Stored on `round_entries.cards_json` when `entry_method` is `'card_builder'` (or `'photo'` in `v1.0`):

```json
{
  "numbers": [0, 5, 8, 12],
  "plus_modifiers": [4, 6],
  "has_x2": true
}
```

- `numbers`: unique integers `0–12`, length `0–7` (enforced by backend Pydantic + `scoring.py`).
- `plus_modifiers`: unique subset of `[2, 4, 6, 8, 10]`.
- `has_x2`: boolean.
- Action cards (`freeze`, `flip_three`, `second_chance`) score `0` and are omitted from `cards_json`.

---

## 3. Placement & Scoring Rules in DB

- **Running score:** `SUM(points)` over `round_entries` for a `game_player_id` (computed dynamically during active games; materialised into `game_players.final_score` when `status` becomes `'completed'`).
- **Shared placement:** Standard competition ranking (`1, 1, 3`) over active `game_players` ordered by `final_score DESC`. Dropped players always have `placement = NULL`.
- **Survived on 0 vs. Busted:** Both have `points = 0`, separated cleanly by `busted = FALSE` vs. `busted = TRUE`.

---

## 4. Planned Additive Migrations (`v0.2` – `v1.0`)

Designed so `v0.1` tables need no destructive rewrites:

- **`v0.2` (Groups & Managed Guests):**
  - Add `groups (id, name, default_scoring_rules, created_by, created_at)` and `group_members (group_id, player_id, role, joined_at, left_at)`.
  - Add nullable FKs: `players.home_group_id`, `games.group_id`, `invite_tokens.group_id`.
  - Extend `invite_tokens.type` check constraint with `'group_join'` and `'claim_guest'`.
  - Add partial GIN index on `round_entries (cards_json) WHERE cards_json IS NOT NULL` for card-level stats.
- **`v0.3` (Badges & Post-Game Edits):**
  - Add `badges (id, slug UNIQUE, name, description, category, icon)` and `player_badges (id, player_id, badge_id, game_id, awarded_at, UNIQUE(player_id, badge_id))`.
- **`v1.0` (Local YOLO Photo Scoring):**
  - Extend `round_entries.entry_method` check constraint with `'photo'`.
