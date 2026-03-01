from __future__ import annotations

import random
from dataclasses import dataclass, field

from .bot import RandomPlacementBot
from .config import Gameplay
from .game import GameMode, TetrisGame, mode_defaults


@dataclass
class BattleState:
    pending_player: list[tuple[int, float]] = field(default_factory=list)
    pending_bot: list[tuple[int, float]] = field(default_factory=list)
    winner: str = ""
    over: bool = False


class BotBattle:
    def __init__(self, gameplay: Gameplay, bot_pps: float):
        self.player = TetrisGame(gameplay, mode_defaults(GameMode.VS_BOT, 0, 0, True))
        self.bot = TetrisGame(gameplay, mode_defaults(GameMode.VS_BOT, 0, 0, True))
        self.bot_ctrl = RandomPlacementBot(bot_pps)
        self.state = BattleState()
        self._rng = random.Random()
        self._last_player_pieces = self.player.pieces_placed
        self._last_bot_pieces = self.bot.pieces_placed
        self.garbage_delay_ms = 650.0

    def set_bot_pps(self, pps: float) -> None:
        self.bot_ctrl.set_pps(pps)

    def _random_holes(self, lines: int) -> list[int]:
        holes = []
        col = self._rng.randint(0, 9)
        for _ in range(lines):
            if self._rng.random() < 0.3:
                col = self._rng.randint(0, 9)
            holes.append(col)
        return holes

    @staticmethod
    def _pending_sum(queue: list[tuple[int, float]]) -> int:
        return sum(lines for lines, _ in queue)

    @staticmethod
    def _cancel_pending(queue: list[tuple[int, float]], atk: int) -> int:
        out = []
        remaining = atk
        for lines, delay in queue:
            if remaining <= 0:
                out.append((lines, delay))
                continue
            if lines <= remaining:
                remaining -= lines
            else:
                out.append((lines - remaining, delay))
                remaining = 0
        queue[:] = out
        return remaining

    def pending_player_lines(self) -> int:
        return self._pending_sum(self.state.pending_player)

    def pending_bot_lines(self) -> int:
        return self._pending_sum(self.state.pending_bot)

    def _handle_attack(self, atk: int, from_player: bool) -> None:
        if atk <= 0:
            return
        if from_player:
            atk = self._cancel_pending(self.state.pending_player, atk)
            if atk > 0:
                self.state.pending_bot.append((atk, self.garbage_delay_ms))
        else:
            atk = self._cancel_pending(self.state.pending_bot, atk)
            if atk > 0:
                self.state.pending_player.append((atk, self.garbage_delay_ms))

    def _apply_pending(self, dt_ms: float) -> None:
        def pop_ready(queue: list[tuple[int, float]]) -> int:
            out = []
            ready = 0
            for lines, delay in queue:
                nd = delay - dt_ms
                if nd <= 0:
                    ready += lines
                else:
                    out.append((lines, nd))
            queue[:] = out
            return ready

        p_ready = pop_ready(self.state.pending_player)
        if p_ready > 0:
            self.player.add_garbage(p_ready, self._random_holes(p_ready))
        b_ready = pop_ready(self.state.pending_bot)
        if b_ready > 0:
            self.bot.add_garbage(b_ready, self._random_holes(b_ready))

    def tick(self, dt_ms: float) -> None:
        if self.state.over:
            return
        self.bot_ctrl.tick(dt_ms, self.bot, self.pending_bot_lines())
        self.bot.tick(dt_ms)

        if self.player.pieces_placed > self._last_player_pieces:
            self._last_player_pieces = self.player.pieces_placed
            self._handle_attack(self.player.last_attack, from_player=True)
        if self.bot.pieces_placed > self._last_bot_pieces:
            self._last_bot_pieces = self.bot.pieces_placed
            self._handle_attack(self.bot.last_attack, from_player=False)
        self._apply_pending(dt_ms)

        if self.player.over and self.bot.over:
            self.state.over = True
            self.state.winner = "Draw"
        elif self.player.over:
            self.state.over = True
            self.state.winner = "Bot"
        elif self.bot.over:
            self.state.over = True
            self.state.winner = "Player"
