from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import math
import time

from .config import Gameplay
from .pieces import (
    BOARD_HEIGHT,
    BOARD_WIDTH,
    HIDDEN_ROWS,
    I_KICKS,
    JLSTZ_KICKS,
    KICKS_180,
    ROTATIONS,
    ActivePiece,
    SevenBag,
)


class GameMode(str, Enum):
    SPRINT_40 = "40 Lines"
    BLITZ = "Blitz"
    ZEN = "Zen"
    CUSTOM = "Custom"
    VS_BOT = "VS Bot"


@dataclass
class ModeConfig:
    name: GameMode
    target_lines: int = 0
    time_limit_sec: int = 0
    endless: bool = False


@dataclass
class LockResult:
    cleared: int
    spin_name: str
    points: int
    b2b: bool
    combo: int


def mode_defaults(mode: GameMode, custom_lines: int, custom_time: int, custom_endless: bool) -> ModeConfig:
    if mode == GameMode.SPRINT_40:
        return ModeConfig(name=mode, target_lines=40, time_limit_sec=0)
    if mode == GameMode.BLITZ:
        return ModeConfig(name=mode, target_lines=0, time_limit_sec=120)
    if mode == GameMode.ZEN:
        return ModeConfig(name=mode, target_lines=0, time_limit_sec=0, endless=True)
    if mode == GameMode.VS_BOT:
        return ModeConfig(name=mode, target_lines=0, time_limit_sec=0, endless=True)
    return ModeConfig(
        name=mode,
        target_lines=max(0, custom_lines),
        time_limit_sec=max(0, custom_time),
        endless=custom_endless,
    )


class TetrisGame:
    def __init__(self, gameplay: Gameplay, mode_config: ModeConfig):
        self.gameplay = gameplay
        self.mode = mode_config
        self.board = [[None for _ in range(BOARD_WIDTH)] for _ in range(BOARD_HEIGHT)]
        self.bag = SevenBag()
        self.queue = [self.bag.pop() for _ in range(5)]
        self.hold_kind: str | None = None
        self.hold_used = False
        self.spawn_seq = 0
        self.current = self._spawn(self.queue.pop(0))
        self.queue.append(self.bag.pop())

        self.level = 1
        self.score = 0
        self.lines_cleared = 0
        self.combo = -1
        self.back_to_back = False
        self.start_ts = time.perf_counter()
        self.finish_ts: float | None = None
        self.last_event = ""
        self.last_points = 0
        self.pieces_placed = 0
        self.keys_pressed = 0
        self.max_combo = 0
        self.b2b_bonus_applied = False
        self.attack_total = 0
        self.last_attack = 0
        self.last_attack_label = "-"
        self.last_clear_label = "-"
        self.b2b_chain = 0
        self.max_b2b_chain = 0
        self.b2b_charge = 0

        self.gravity_acc = 0.0
        self.lock_timer_ms = 0.0
        self.last_move_was_rotation = False
        self.last_rotation_was_180 = False
        self.last_rotation_used_kick = False

        self.over = False
        self.cleared_target = False

    def _spawn(self, kind: str) -> ActivePiece:
        self.spawn_seq += 1
        # Spawn just above the visible field so entry feels natural.
        p = ActivePiece(kind=kind, x=3, y=HIDDEN_ROWS - 1, rotation=0)
        if not self._valid(p.x, p.y, p.rotation, kind):
            self.over = True
        return p

    def elapsed(self) -> float:
        end = self.finish_ts if self.finish_ts is not None else time.perf_counter()
        return max(0.0, end - self.start_ts)

    def pps(self) -> float:
        t = self.elapsed()
        if t <= 0:
            return 0.0
        return self.pieces_placed / t

    def kps(self) -> float:
        t = self.elapsed()
        if t <= 0:
            return 0.0
        return self.keys_pressed / t

    def kpp(self) -> float:
        if self.pieces_placed <= 0:
            return 0.0
        return self.keys_pressed / self.pieces_placed

    def register_key_press(self) -> None:
        self.keys_pressed += 1

    def _attack_base(self, cleared: int, spin_name: str) -> int:
        normal_base = {0: 0, 1: 0, 2: 1, 3: 2, 4: 4}.get(cleared, 0)
        if spin_name.startswith("T-Spin"):
            return max(0, cleared * 2)
        return normal_base

    @staticmethod
    def _combo_bonus(combo_idx: int) -> int:
        # TETR.IO-like combo progression (first clear combo=0).
        table = [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5]
        if combo_idx < 0:
            return 0
        if combo_idx < len(table):
            return table[combo_idx]
        return table[-1] + (combo_idx - (len(table) - 1))

    def _calc_attack(self, cleared: int, spin_name: str, all_clear: bool) -> tuple[int, str]:
        if cleared <= 0:
            self.last_attack = 0
            self.last_attack_label = "-"
            return 0, "-"

        base = self._attack_base(cleared, spin_name)
        combo_idx = max(0, self.combo)
        attack = base + self._combo_bonus(combo_idx)

        difficult = (
            cleared == 4
            or self._is_full_spin(spin_name)
            or self._is_mini_spin(spin_name)
        )
        labels: list[str] = []

        if difficult:
            self.b2b_chain += 1
            self.max_b2b_chain = max(self.max_b2b_chain, self.b2b_chain)
            if self.b2b_chain >= 2:
                attack += 1
                labels.append("B2B+1")
        else:
            self.b2b_chain = 0

        if all_clear:
            attack += 5
            self.b2b_chain += 2
            self.max_b2b_chain = max(self.max_b2b_chain, self.b2b_chain)
            labels.append("PC+5")

        self.attack_total += attack
        self.last_attack = attack
        self.last_attack_label = " ".join(labels) if labels else "BASE"
        return attack, self.last_attack_label

    def remaining_time(self) -> float:
        if self.mode.time_limit_sec <= 0:
            return 0.0
        return max(0.0, self.mode.time_limit_sec - self.elapsed())

    def is_finished(self) -> bool:
        if self.over:
            return True
        if self.mode.target_lines > 0 and self.lines_cleared >= self.mode.target_lines:
            return True
        if self.mode.time_limit_sec > 0 and self.remaining_time() <= 0:
            return True
        return False

    def _cells(self, x: int, y: int, r: int, kind: str | None = None):
        piece_kind = kind if kind is not None else self.current.kind
        matrix = ROTATIONS[piece_kind][r]
        for dy in range(4):
            for dx in range(4):
                if matrix[dy][dx]:
                    yield x + dx, y + dy

    def _valid(self, x: int, y: int, r: int, kind: str | None = None) -> bool:
        for cx, cy in self._cells(x, y, r, kind):
            if cx < 0 or cx >= BOARD_WIDTH or cy >= BOARD_HEIGHT:
                return False
            if cy >= 0 and self.board[cy][cx] is not None:
                return False
        return True

    def _try_move(self, dx: int, dy: int, *, clear_rotation_flag: bool = True) -> bool:
        nx = self.current.x + dx
        ny = self.current.y + dy
        if self._valid(nx, ny, self.current.rotation):
            self.current.x = nx
            self.current.y = ny
            if dy != 0:
                self.lock_timer_ms = 0.0
            if clear_rotation_flag:
                self.last_move_was_rotation = False
            return True
        return False

    def move_left(self) -> bool:
        return self._try_move(-1, 0, clear_rotation_flag=True)

    def move_right(self) -> bool:
        return self._try_move(1, 0, clear_rotation_flag=True)

    def soft_drop(self) -> bool:
        moved = self._try_move(0, 1, clear_rotation_flag=True)
        if moved:
            self.score += 1
        return moved

    def hard_drop(self) -> LockResult:
        dist = 0
        while self._try_move(0, 1, clear_rotation_flag=True):
            dist += 1
        self.score += dist * 2
        return self.lock_piece()

    def _kick_table(self, from_r: int, to_r: int):
        if self.current.kind == "O":
            return [(0, 0)]
        if abs(to_r - from_r) % 4 == 2:
            return KICKS_180.get((from_r, to_r), [(0, 0)])
        if self.current.kind == "I":
            return I_KICKS.get((from_r, to_r), [(0, 0)])
        return JLSTZ_KICKS.get((from_r, to_r), [(0, 0)])

    def rotate(self, delta: int) -> bool:
        if self.current.kind == "O":
            # O piece does not use matrix rotation in SRS gameplay feel.
            return False
        if delta == 2 and not self.gameplay.allow_180:
            return False
        old_r = self.current.rotation
        new_r = (old_r + delta) % 4
        for kx, ky in self._kick_table(old_r, new_r):
            nx = self.current.x + kx
            ny = self.current.y - ky
            if self._valid(nx, ny, new_r):
                self.current.rotation = new_r
                self.current.x = nx
                self.current.y = ny
                self.last_move_was_rotation = True
                self.last_rotation_was_180 = (delta == 2)
                self.last_rotation_used_kick = (kx != 0 or ky != 0)
                self.lock_timer_ms = 0.0
                return True
        return False

    def hold(self) -> bool:
        if not self.gameplay.hold_enabled or self.hold_used:
            return False
        cur = self.current.kind
        if self.hold_kind is None:
            self.hold_kind = cur
            self.current = self._spawn(self.queue.pop(0))
            self.queue.append(self.bag.pop())
        else:
            cur, self.hold_kind = self.hold_kind, cur
            self.current = self._spawn(cur)
        self.hold_used = True
        self.last_move_was_rotation = False
        return True

    def ghost_y(self) -> int:
        gy = self.current.y
        while self._valid(self.current.x, gy + 1, self.current.rotation):
            gy += 1
        return gy

    def _can_move_any(self) -> bool:
        x, y, r = self.current.x, self.current.y, self.current.rotation
        return (
            self._valid(x, y + 1, r)
            or self._valid(x - 1, y, r)
            or self._valid(x + 1, y, r)
        )

    def _t_corners(self) -> tuple[int, int]:
        cx = self.current.x + 1
        # With our 4x4 SRS matrices, T pivot is at (x+1, y+2).
        cy = self.current.y + 2
        corners = {
            "NW": (cx - 1, cy - 1),
            "NE": (cx + 1, cy - 1),
            "SW": (cx - 1, cy + 1),
            "SE": (cx + 1, cy + 1),
        }
        front_by_rot = {
            0: ("NW", "NE"),
            1: ("NE", "SE"),
            2: ("SW", "SE"),
            3: ("NW", "SW"),
        }

        def blocked(pos: tuple[int, int]) -> bool:
            px, py = pos
            if px < 0 or px >= BOARD_WIDTH or py >= BOARD_HEIGHT:
                return True
            if py < 0:
                return False
            return self.board[py][px] is not None

        occupied = 0
        for c in corners.values():
            if blocked(c):
                occupied += 1
        front_occ = 0
        for key in front_by_rot[self.current.rotation]:
            if blocked(corners[key]):
                front_occ += 1
        return occupied, front_occ

    def _clear_lines(self) -> int:
        kept = [row for row in self.board if any(c is None for c in row)]
        cleared = BOARD_HEIGHT - len(kept)
        for _ in range(cleared):
            kept.insert(0, [None for _ in range(BOARD_WIDTH)])
        self.board = kept
        return cleared

    def _score_for_lock(self, cleared: int, spin_name: str) -> int:
        self.b2b_bonus_applied = False
        if self._is_full_spin(spin_name):
            base = {0: 400, 1: 800, 2: 1200, 3: 1600, 4: 2600}.get(cleared, 0)
        elif self._is_mini_spin(spin_name):
            base = {0: 100, 1: 200, 2: 400, 3: 800, 4: 1600}.get(cleared, 0)
        else:
            base = {0: 0, 1: 100, 2: 300, 3: 500, 4: 800}.get(cleared, 0)

        b2b_qual = (
            cleared == 4
            or (cleared > 0 and (self._is_full_spin(spin_name) or self._is_mini_spin(spin_name)))
        )
        if b2b_qual and self.back_to_back:
            base = int(base * 1.5)
            self.b2b_bonus_applied = True

        if cleared > 0:
            self.combo += 1
            if self.combo > 0:
                base += 50 * self.combo
                self.max_combo = max(self.max_combo, self.combo)
        else:
            self.combo = -1

        if b2b_qual:
            self.back_to_back = True
        elif cleared > 0:
            self.back_to_back = False

        return base * self.level

    def _board_is_empty(self) -> bool:
        for row in self.board:
            for cell in row:
                if cell is not None:
                    return False
        return True

    def _detect_spin(self, predicted_clears: int) -> str:
        if not self.last_move_was_rotation:
            return ""

        if self.current.kind == "T":
            corners, front = self._t_corners()
            if corners < 3:
                return ""
            if predicted_clears >= 2:
                return "T-Spin"
            if predicted_clears == 1:
                if front >= 2 or self.last_rotation_was_180 or self.last_rotation_used_kick:
                    return "T-Spin"
                return "T-Spin Mini"
            if front >= 2 or self.last_rotation_was_180:
                return "T-Spin"
            return "T-Spin Mini"

        # Non-T spins require immobility to avoid false positives.
        if self._can_move_any():
            return ""
        if predicted_clears > 0:
            return f"{self.current.kind}-Spin"
        return f"Mini {self.current.kind}-Spin"

    @staticmethod
    def _is_full_spin(spin_name: str) -> bool:
        return spin_name.endswith("-Spin") and not spin_name.startswith("Mini ")

    @staticmethod
    def _is_mini_spin(spin_name: str) -> bool:
        return spin_name.startswith("Mini ") or spin_name == "T-Spin Mini"

    def _predict_cleared_lines(self) -> int:
        current_cells = set(self._cells(self.current.x, self.current.y, self.current.rotation))
        occupied_rows = []
        for y in range(BOARD_HEIGHT):
            full = True
            for x in range(BOARD_WIDTH):
                has_current = (x, y) in current_cells
                if self.board[y][x] is None and not has_current:
                    full = False
                    break
            if full:
                occupied_rows.append(y)
        return len(occupied_rows)

    @staticmethod
    def _line_word(cleared: int) -> str:
        return {0: "Zero", 1: "Single", 2: "Double", 3: "Triple", 4: "Quad"}.get(cleared, f"{cleared}L")

    @staticmethod
    def _normal_clear_name(cleared: int) -> str:
        return {1: "Single", 2: "Double", 3: "Triple", 4: "TETRIS"}.get(cleared, "")

    def _build_clear_label(self, cleared: int, spin_name: str, is_all_clear: bool) -> str:
        base = ""
        if spin_name == "T-Spin":
            base = f"T-Spin {self._line_word(cleared)}"
        elif spin_name == "T-Spin Mini":
            base = f"T-Spin Mini {self._line_word(cleared)}"
        elif spin_name:
            base = f"{spin_name} {self._line_word(cleared)}"
        else:
            base = self._normal_clear_name(cleared)

        if is_all_clear:
            base = f"{base} + Perfect Clear" if base else "Perfect Clear"
        return base or "-"

    def lock_piece(self) -> LockResult:
        predicted_clears = self._predict_cleared_lines()
        spin_name = self._detect_spin(predicted_clears)

        for x, y in self._cells(self.current.x, self.current.y, self.current.rotation):
            if y < 0:
                self.over = True
                continue
            self.board[y][x] = self.current.kind

        cleared = self._clear_lines()
        points = self._score_for_lock(cleared, spin_name)
        is_all_clear = (cleared > 0 and self._board_is_empty())
        if is_all_clear:
            points += 3500 * self.level
        self.score += points
        self.lines_cleared += cleared
        self.level = 1 + self.lines_cleared // 10
        self.pieces_placed += 1
        attack, attack_label = self._calc_attack(cleared, spin_name, is_all_clear)
        self.last_clear_label = self._build_clear_label(cleared, spin_name, is_all_clear)

        evt = []
        if self.last_clear_label != "-":
            evt.append(self.last_clear_label)
        if self.b2b_bonus_applied:
            evt.append("B2B")
        if self.combo > 0:
            evt.append(f"Combo {self.combo}")
        if attack > 0:
            evt.append(f"ATK {attack}")
            if attack_label != "BASE":
                evt.append(attack_label)
        self.last_event = " | ".join(evt)
        self.last_points = points

        self.current = self._spawn(self.queue.pop(0))
        self.queue.append(self.bag.pop())
        self.hold_used = False
        self.last_move_was_rotation = False
        self.last_rotation_was_180 = False
        self.last_rotation_used_kick = False
        self.lock_timer_ms = 0.0
        self.gravity_acc = 0.0

        if self.mode.target_lines > 0 and self.lines_cleared >= self.mode.target_lines:
            self.cleared_target = True
            self.finish_ts = time.perf_counter()
        if self.mode.time_limit_sec > 0 and self.remaining_time() <= 0:
            self.finish_ts = time.perf_counter()
            self.over = True

        return LockResult(
            cleared=cleared,
            spin_name=spin_name,
            points=points,
            b2b=self.back_to_back,
            combo=self.combo,
        )

    def tick(self, dt_ms: float) -> None:
        if self.is_finished():
            if self.finish_ts is None:
                self.finish_ts = time.perf_counter()
            return

        if self.mode.time_limit_sec > 0 and self.remaining_time() <= 0:
            self.over = True
            self.finish_ts = time.perf_counter()
            return

        base_gravity = self.gameplay.gravity * (1.0 + (self.level - 1) * 0.08)
        cells_per_sec = max(0.01, base_gravity)
        self.gravity_acc += (dt_ms / 1000.0) * cells_per_sec

        moved_down = False
        while self.gravity_acc >= 1.0:
            self.gravity_acc -= 1.0
            if self._try_move(0, 1, clear_rotation_flag=True):
                moved_down = True
            else:
                self.lock_timer_ms += dt_ms
                break

        if not moved_down and not self._valid(self.current.x, self.current.y + 1, self.current.rotation):
            self.lock_timer_ms += dt_ms
            if self.lock_timer_ms >= self.gameplay.lock_delay_ms:
                self.lock_piece()
        else:
            self.lock_timer_ms = 0.0

    def add_garbage(self, lines: int, holes: list[int]) -> None:
        if lines <= 0:
            return
        use_holes = holes[:lines]
        if len(use_holes) < lines:
            use_holes += [BOARD_WIDTH // 2] * (lines - len(use_holes))
        # Garbage rise should push the active piece upward together with the field.
        self.current.y -= lines
        for hole in use_holes:
            removed = self.board.pop(0)
            if any(c is not None for c in removed):
                self.over = True
            row = ["G" for _ in range(BOARD_WIDTH)]
            hole_idx = max(0, min(BOARD_WIDTH - 1, int(hole)))
            row[hole_idx] = None
            self.board.append(row)
        # Reset lock pressure after field shift to avoid stale pre-garbage lock state.
        self.lock_timer_ms = 0.0
        if not self._valid(self.current.x, self.current.y, self.current.rotation):
            self.over = True
