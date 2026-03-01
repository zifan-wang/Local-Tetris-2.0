from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
import random

from .game import TetrisGame
from .pieces import BOARD_HEIGHT, BOARD_WIDTH, ROTATIONS


@dataclass
class _Candidate:
    x: int
    r: int
    y: int
    score: float
    cleared: int
    well_depth: int


@dataclass(frozen=True)
class _PlanSnapshot:
    spawn_seq: int
    board: tuple[tuple[str | None, ...], ...]
    current_kind: str
    current_x: int
    current_r: int
    queue: tuple[str, ...]
    hold_kind: str | None
    hold_used: bool
    hold_enabled: bool
    allow_180: bool


class RandomPlacementBot:
    """
    Baseline stacking bot with strict PPS pacing.
    Strategy:
    - Enumerate reachable drop placements by x/rotation.
    - Greedy prioritize Quad (4-line clear).
    - Maintain one deep well (for I-piece quads).
    - Minimize holes, bumpiness, and excessive height.
    """

    def __init__(self, target_pps: float = 1.2, seed: int | None = None):
        self.target_pps = max(0.1, float(target_pps))
        self._rng = random.Random(seed)
        self._spawn_seq_seen = -1
        self._piece_elapsed_ms = 0.0
        self._piece_target_ms = 1000.0 / self.target_pps
        self._action_cd_ms = 0.0
        self._actions: list[str] = []
        self._action_idx = 0
        self._step_ms = 30.0
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="tetris-bot-plan")
        self._future: Future[tuple[int, list[str], float]] | None = None

    def __del__(self):
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def set_pps(self, pps: float) -> None:
        self.target_pps = max(0.1, float(pps))
        self._piece_target_ms = 1000.0 / self.target_pps

    @staticmethod
    def _cells(kind: str, x: int, y: int, r: int):
        m = ROTATIONS[kind][r]
        for dy in range(4):
            for dx in range(4):
                if m[dy][dx]:
                    yield x + dx, y + dy

    @staticmethod
    def _valid(board: list[list[str | None]], kind: str, x: int, y: int, r: int) -> bool:
        for cx, cy in RandomPlacementBot._cells(kind, x, y, r):
            if cx < 0 or cx >= BOARD_WIDTH or cy >= BOARD_HEIGHT:
                return False
            if cy >= 0 and board[cy][cx] is not None:
                return False
        return True

    @staticmethod
    def _drop_y(board: list[list[str | None]], kind: str, x: int, r: int) -> int | None:
        y = -4
        while y < BOARD_HEIGHT and not RandomPlacementBot._valid(board, kind, x, y, r):
            y += 1
        if y >= BOARD_HEIGHT:
            return None
        while RandomPlacementBot._valid(board, kind, x, y + 1, r):
            y += 1
        return y

    @staticmethod
    def _place_and_clear(
        board: list[list[str | None]], kind: str, x: int, y: int, r: int
    ) -> tuple[list[list[str | None]], int]:
        b = [row[:] for row in board]
        for cx, cy in RandomPlacementBot._cells(kind, x, y, r):
            if cy >= 0:
                b[cy][cx] = kind
        kept = [row for row in b if any(c is None for c in row)]
        cleared = BOARD_HEIGHT - len(kept)
        for _ in range(cleared):
            kept.insert(0, [None for _ in range(BOARD_WIDTH)])
        return kept, cleared

    @staticmethod
    def _features(board: list[list[str | None]]) -> tuple[list[int], int, int]:
        heights = [0] * BOARD_WIDTH
        holes = 0
        for x in range(BOARD_WIDTH):
            top = BOARD_HEIGHT
            for y in range(BOARD_HEIGHT):
                if board[y][x] is not None:
                    top = y
                    break
            heights[x] = 0 if top == BOARD_HEIGHT else BOARD_HEIGHT - top
            seen = False
            for y in range(BOARD_HEIGHT):
                if board[y][x] is not None:
                    seen = True
                elif seen:
                    holes += 1
        bump = sum(abs(heights[i] - heights[i + 1]) for i in range(BOARD_WIDTH - 1))
        return heights, holes, bump

    @staticmethod
    def _covered_holes(board: list[list[str | None]]) -> int:
        # Sum of cells above each hole (penalize buried holes heavily).
        covered = 0
        for x in range(BOARD_WIDTH):
            blocks_above = 0
            for y in range(BOARD_HEIGHT):
                if board[y][x] is not None:
                    blocks_above += 1
                elif blocks_above > 0:
                    covered += blocks_above
        return covered

    @staticmethod
    def _row_transitions(board: list[list[str | None]]) -> int:
        t = 0
        for y in range(BOARD_HEIGHT):
            prev = True
            for x in range(BOARD_WIDTH):
                filled = board[y][x] is not None
                if filled != prev:
                    t += 1
                prev = filled
            if not prev:
                t += 1
        return t

    @staticmethod
    def _well_col(heights: list[int]) -> int:
        # Keep a single deep well near right side for I-piece quads.
        # Choose between col 8/9 whichever is currently lower.
        return 8 if heights[8] <= heights[9] else 9

    @staticmethod
    def _well_depth(heights: list[int], col: int) -> int:
        left = heights[col - 1] if col > 0 else heights[col]
        right = heights[col + 1] if col < BOARD_WIDTH - 1 else heights[col]
        return max(0, min(left, right) - heights[col])

    def _score_candidate(
        self,
        kind: str,
        board_after: list[list[str | None]],
        cleared: int,
        well_col: int,
        well_depth_before: int,
    ) -> tuple[float, int]:
        heights, holes, bump = self._features(board_after)
        covered = self._covered_holes(board_after)
        row_t = self._row_transitions(board_after)
        agg_h = sum(heights)
        max_h = max(heights)
        well_depth = self._well_depth(heights, well_col)
        well_fill_penalty = 0.0
        if kind != "I" and well_depth_before >= 2 and well_depth < well_depth_before:
            # Avoid accidentally filling quad well with non-I pieces.
            well_fill_penalty = (well_depth_before - well_depth) * 24.0

        quad_bonus = 0.0
        if cleared == 4:
            quad_bonus = 200.0
        elif cleared == 3:
            quad_bonus = 20.0
        elif cleared == 2:
            quad_bonus = 8.0
        elif cleared == 1:
            quad_bonus = 2.0

        # Encourage keeping I-piece for quad opportunity.
        i_well_bonus = 0.0
        if kind == "I" and well_depth >= 3:
            i_well_bonus += 40.0
        if kind != "I" and well_depth >= 3 and cleared <= 1:
            i_well_bonus += 6.0

        # Safety penalties.
        danger = max(0, max_h - (BOARD_HEIGHT - 6))
        safe = max_h < BOARD_HEIGHT - 8
        # Avoid random single clears in safe state to preserve clean quad stack.
        single_penalty = 10.0 if (cleared == 1 and safe and kind != "I") else 0.0
        # Under danger, reward any clear more.
        emergency_clear = (18.0 if cleared >= 2 else 8.0 if cleared == 1 else 0.0) if not safe else 0.0

        score = (
            quad_bonus
            + i_well_bonus
            + emergency_clear
            - holes * 18.0
            - covered * 0.42
            - bump * 1.5
            - row_t * 0.28
            - agg_h * 0.62
            - danger * 28.0
            - single_penalty
            - well_fill_penalty
        )
        return score, well_depth

    def _best_placement_core(
        self,
        board: list[list[str | None]],
        kind: str,
        next_kind: str | None,
        fast_mode: bool = False,
    ) -> _Candidate | None:
        heights_before, _, _ = self._features(board)
        well_col = self._well_col(heights_before)
        well_depth_before = self._well_depth(heights_before, well_col)
        # O has one effective rotation; I/S/Z often 2; others 4.
        rots = (0,) if kind == "O" else ((0, 1) if kind in ("I", "S", "Z") else (0, 1, 2, 3))
        candidates: list[_Candidate] = []
        for r in rots:
            for x in range(-2, BOARD_WIDTH + 2):
                y = self._drop_y(board, kind, x, r)
                if y is None:
                    continue
                b2, cleared = self._place_and_clear(board, kind, x, y, r)
                score, well_depth = self._score_candidate(kind, b2, cleared, well_col, well_depth_before)
                candidates.append(_Candidate(x=x, r=r, y=y, score=score, cleared=cleared, well_depth=well_depth))
        if not candidates:
            return None

        # Keep top base candidates, then optionally add a light one-piece lookahead.
        candidates.sort(key=lambda c: (c.score, c.cleared), reverse=True)
        top_n = 4 if fast_mode else 8
        top = candidates[: min(top_n, len(candidates))]
        if next_kind is None or fast_mode:
            return top[0]

        best = top[0]
        best_total = -1e18
        for c in top:
            b2, _ = self._place_and_clear(board, kind, c.x, c.y, c.r)
            nbest = self._best_on_board(b2, next_kind)
            next_score = nbest.score if nbest else 0.0
            total = c.score + 0.38 * next_score
            if c.cleared == 4:
                total += 16.0
            if nbest and nbest.cleared == 4:
                total += 10.0
            if total > best_total:
                best_total = total
                best = c
        return best

    def _best_on_board(self, board: list[list[str | None]], kind: str) -> _Candidate | None:
        heights_before, _, _ = self._features(board)
        well_col = self._well_col(heights_before)
        well_depth_before = self._well_depth(heights_before, well_col)
        rots = (0,) if kind == "O" else ((0, 1) if kind in ("I", "S", "Z") else (0, 1, 2, 3))
        best: _Candidate | None = None
        for r in rots:
            for x in range(-2, BOARD_WIDTH + 2):
                y = self._drop_y(board, kind, x, r)
                if y is None:
                    continue
                b2, cleared = self._place_and_clear(board, kind, x, y, r)
                score, well_depth = self._score_candidate(kind, b2, cleared, well_col, well_depth_before)
                c = _Candidate(x=x, r=r, y=y, score=score, cleared=cleared, well_depth=well_depth)
                if best is None or c.score > best.score or (c.score == best.score and c.cleared > best.cleared):
                    best = c
        return best

    def _best_placement(self, game: TetrisGame, kind: str) -> _Candidate | None:
        fast_mode = self.target_pps >= 1.8
        next_kind = (game.queue[0] if game.queue else None) if not fast_mode else None
        return self._best_placement_core(game.board, kind, next_kind, fast_mode=fast_mode)

    def _build_actions(self, kind: str, cur_x: int, cur_r: int, allow_180: bool, target: _Candidate) -> list[str]:
        actions: list[str] = []
        if kind != "O":
            cw = (target.r - cur_r) % 4
            ccw = (cur_r - target.r) % 4
            if cw == 2 and allow_180:
                actions.append("R180")
            elif cw <= ccw:
                actions.extend(["CW"] * cw)
            else:
                actions.extend(["CCW"] * ccw)
        dx = target.x - cur_x
        if dx < 0:
            actions.extend(["L"] * (-dx))
        elif dx > 0:
            actions.extend(["R"] * dx)
        actions.append("HD")
        return actions

    def _make_snapshot(self, game: TetrisGame) -> _PlanSnapshot:
        return _PlanSnapshot(
            spawn_seq=game.spawn_seq,
            board=tuple(tuple(c for c in row) for row in game.board),
            current_kind=game.current.kind,
            current_x=game.current.x,
            current_r=game.current.rotation,
            queue=tuple(game.queue),
            hold_kind=game.hold_kind,
            hold_used=game.hold_used,
            hold_enabled=bool(game.gameplay.hold_enabled),
            allow_180=bool(game.gameplay.allow_180),
        )

    def _plan_from_snapshot(self, snap: _PlanSnapshot) -> tuple[int, list[str], float]:
        board = [list(row) for row in snap.board]
        fast_mode = self.target_pps >= 1.8
        next_kind = (snap.queue[0] if snap.queue else None) if not fast_mode else None
        use_hold = False
        planned_kind = snap.current_kind
        cur_x = snap.current_x
        cur_r = snap.current_r

        if snap.hold_enabled and not snap.hold_used:
            current_best = self._best_placement_core(board, snap.current_kind, next_kind, fast_mode=fast_mode)
            if snap.hold_kind == "I":
                hold_next = snap.queue[1] if len(snap.queue) > 1 else None
                hold_best = self._best_placement_core(
                    board, snap.hold_kind, (hold_next if not fast_mode else None), fast_mode=fast_mode
                )
                if hold_best and (not current_best or hold_best.cleared > current_best.cleared):
                    use_hold = True
            elif snap.current_kind == "I":
                if current_best and current_best.cleared < 4:
                    use_hold = True

            if use_hold:
                if snap.hold_kind is None:
                    planned_kind = snap.queue[0] if snap.queue else snap.current_kind
                    cur_x, cur_r = 3, 0
                    next_kind = snap.queue[1] if len(snap.queue) > 1 else None
                else:
                    planned_kind = snap.hold_kind
                    cur_x, cur_r = 3, 0
                    next_kind = (snap.queue[0] if snap.queue else None) if not fast_mode else None

        target = self._best_placement_core(board, planned_kind, next_kind, fast_mode=fast_mode)
        if target is None:
            actions = ["HD"]
        else:
            actions = self._build_actions(planned_kind, cur_x, cur_r, snap.allow_180, target)
        if use_hold:
            actions = ["HOLD"] + actions

        non_drop_steps = max(1, len(actions) - 1)
        # High-PPS profile: lower per-step floor and less pre-drop budget to stay near target PPS.
        budget_ratio = 0.55 if self.target_pps >= 2.0 else 0.72
        min_step = 8.0 if self.target_pps >= 2.0 else 14.0
        max_step = 70.0
        step_ms = max(min_step, min(max_step, (self._piece_target_ms * budget_ratio) / non_drop_steps))
        return snap.spawn_seq, actions, step_ms

    def _submit_plan(self, game: TetrisGame) -> None:
        if self._future is not None:
            return
        # For higher PPS targets, avoid async warm-up delay on each spawn.
        if self.target_pps >= 2.0:
            try:
                spawn_seq, actions, step_ms = self._plan_from_snapshot(self._make_snapshot(game))
            except Exception:
                self._actions = ["HD"]
                self._action_idx = 0
                self._step_ms = 20.0
                return
            if spawn_seq == game.spawn_seq:
                self._actions = actions
                self._action_idx = 0
                self._step_ms = step_ms
            return
        snap = self._make_snapshot(game)
        self._future = self._executor.submit(self._plan_from_snapshot, snap)

    def _poll_plan(self, game: TetrisGame) -> None:
        if self._future is None or not self._future.done():
            return
        fut = self._future
        self._future = None
        try:
            spawn_seq, actions, step_ms = fut.result()
        except Exception:
            self._actions = ["HD"]
            self._action_idx = 0
            self._step_ms = 30.0
            return
        if spawn_seq != game.spawn_seq:
            return
        self._actions = actions
        self._action_idx = 0
        self._step_ms = step_ms

    def _exec_action(self, game: TetrisGame, a: str) -> bool:
        if a == "HOLD":
            return game.hold()
        if a == "L":
            return game.move_left()
        if a == "R":
            return game.move_right()
        if a == "CW":
            return game.rotate(1)
        if a == "CCW":
            return game.rotate(-1)
        if a == "R180":
            return game.rotate(2)
        if a == "HD":
            game.hard_drop()
            return True
        return False

    def tick(self, dt_ms: float, game: TetrisGame, incoming_lines: int = 0) -> None:
        if game.is_finished():
            return

        if game.spawn_seq != self._spawn_seq_seen:
            self._spawn_seq_seen = game.spawn_seq
            self._piece_elapsed_ms = 0.0
            self._piece_target_ms = 1000.0 / self.target_pps
            self._action_cd_ms = 0.0
            if self._future is not None:
                self._future.cancel()
            self._actions = []
            self._action_idx = 0
            self._step_ms = 30.0
            self._future = None
            self._submit_plan(game)

        self._poll_plan(game)
        if self._actions == [] and self._future is None:
            self._submit_plan(game)
        # Planning timeout fallback: if async plan is late, build a synchronous one to avoid PPS drops.
        if self._actions == [] and self._future is not None:
            timeout_ms = min(40.0, self._piece_target_ms * 0.25)
            if self._piece_elapsed_ms >= timeout_ms:
                if self._future is not None:
                    self._future.cancel()
                    self._future = None
                self._submit_plan(game)
        # Critical: never hard-drop while waiting for async plan.
        if self._actions == []:
            return

        self._piece_elapsed_ms += dt_ms
        self._action_cd_ms -= dt_ms
        if self._action_cd_ms > 0:
            return

        if self._action_idx >= len(self._actions):
            # No executable action left: request a fresh plan and wait.
            if self._future is None:
                self._actions = []
                self._action_idx = 0
                self._submit_plan(game)
            return

        action = self._actions[self._action_idx]
        # Keep PPS target: only allow final hard drop after per-piece target time,
        # unless piece is already grounded and risks lock failure.
        if action == "HD":
            grounded = not game._valid(game.current.x, game.current.y + 1, game.current.rotation)
            if self._piece_elapsed_ms < self._piece_target_ms and not grounded:
                self._action_cd_ms = min(16.0, self._piece_target_ms - self._piece_elapsed_ms)
                return

        ok = self._exec_action(game, action)
        if ok:
            self._action_idx += 1
            self._action_cd_ms = self._step_ms if action != "HD" else 0.0
        else:
            # Re-plan on divergence.
            self._actions = []
            self._action_idx = 0
            self._action_cd_ms = 8.0
            self._submit_plan(game)
