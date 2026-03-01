from __future__ import annotations

from dataclasses import asdict
import json
import sys

import pygame

from .battle import BotBattle
from .config import CONFIG_PATH, UserConfig, load_config, save_config
from .game import GameMode, TetrisGame, mode_defaults
from .pieces import BOARD_WIDTH, COLORS, HIDDEN_ROWS, VISIBLE_HEIGHT

MIN_W = 960
MIN_H = 640

BG = (17, 20, 26)
PANEL = (29, 34, 45)
TEXT = (236, 242, 255)
MUTED = (150, 162, 186)
ACCENT = (76, 212, 166)
WARN = (243, 115, 115)
GHOST_ALPHA = 80
VS_BREAK_MS = 6500
VS_COUNTDOWN_MS = 5000
VS_ROUND_BUFFER_MS = 3000


def calc_layout(screen_w: int, screen_h: int) -> dict:
    margin = max(16, int(min(screen_w, screen_h) * 0.02))
    gap = max(10, int(screen_w * 0.01))
    side_w = max(180, min(250, int(screen_w * 0.15)))

    usable_h = max(200, screen_h - margin * 2)
    cell_h = int(usable_h / VISIBLE_HEIGHT)
    cell_w = int((screen_w - margin * 2 - side_w * 2 - gap * 4) / BOARD_WIDTH)
    cell = max(18, min(36, cell_h, cell_w))
    board_w = BOARD_WIDTH * cell
    board_h = VISIBLE_HEIGHT * cell
    board_x = (screen_w - board_w) // 2
    board_y = (screen_h - board_h) // 2

    left_x = max(margin, board_x - gap - side_w)
    right_x = min(screen_w - margin - side_w, board_x + board_w + gap)
    left_w = side_w
    right_w = side_w

    # Left compact cards with Hold on top-left.
    left_top = board_y + max(8, gap // 2)
    hold_h = max(96, min(140, int(board_h * 0.18)))
    atk_h = max(102, min(138, int(board_h * 0.17)))
    stats_h = max(170, min(240, int(board_h * 0.30)))
    total_left_h = hold_h + atk_h + stats_h + gap * 2
    if total_left_h > board_h:
        reduce = total_left_h - board_h
        stats_h = max(150, stats_h - reduce)

    # Right side: Next on top-right, reserve vertical space for control hints.
    hints_h = max(72, int(cell * 3.0))
    next_h_cap = max(180, int(board_h * 0.64))
    next_h = min(next_h_cap, max(150, board_h - hints_h - gap * 2))

    layout = {
        "screen_w": screen_w,
        "screen_h": screen_h,
        "margin": margin,
        "cell": cell,
        "board_x": board_x,
        "board_y": board_y,
        "board_w": board_w,
        "board_h": board_h,
        "left_x": left_x,
        "left_w": left_w,
        "right_x": right_x,
        "right_w": right_w,
        "hold_rect": pygame.Rect(left_x, left_top, left_w, hold_h),
        "atk_rect": pygame.Rect(left_x, left_top + hold_h + gap, left_w, atk_h),
        "stats_rect": pygame.Rect(left_x, left_top + hold_h + atk_h + gap * 2, left_w, stats_h),
        "next_rect": pygame.Rect(right_x, board_y + max(8, gap // 2), right_w, next_h),
    }
    return layout


def make_fonts(cell: int):
    # Scale down more aggressively on small windows to prevent panel overlap.
    base = max(13, int(cell * 0.62))
    small = max(11, int(base * 0.7))
    title = max(28, int(base * 1.9))
    return (
        pygame.font.SysFont("consolas", title, bold=True),
        pygame.font.SysFont("consolas", base),
        pygame.font.SysFont("consolas", small),
    )


def build_board_base(layout: dict) -> pygame.Surface:
    cell = layout["cell"]
    surf = pygame.Surface((layout["board_w"], layout["board_h"]), pygame.SRCALPHA)
    for y in range(VISIBLE_HEIGHT):
        for x in range(BOARD_WIDTH):
            px = x * cell
            py = y * cell
            pygame.draw.rect(surf, (40, 47, 61), (px, py, cell - 1, cell - 1), border_radius=max(2, cell // 8))
    return surf


class InputRepeater:
    def __init__(self):
        self.left_hold = False
        self.right_hold = False
        self.soft_drop_hold = False
        self.left_elapsed = 0.0
        self.right_elapsed = 0.0
        self.soft_drop_repeat = 0.0
        self.soft_drop_grace_ms = 0.0
        self.left_repeat = 0.0
        self.right_repeat = 0.0
        self.last_spawn_seq = -1

    def on_press(self, side: str):
        if side == "left":
            self.left_hold = True
            self.left_elapsed = 0.0
            self.left_repeat = 0.0
        else:
            self.right_hold = True
            self.right_elapsed = 0.0
            self.right_repeat = 0.0

    def on_release(self, side: str):
        if side == "left":
            self.left_hold = False
            self.left_elapsed = 0.0
            self.left_repeat = 0.0
        else:
            self.right_hold = False
            self.right_elapsed = 0.0
            self.right_repeat = 0.0

    def on_soft_drop_press(self, game: TetrisGame):
        self.soft_drop_hold = True
        self.soft_drop_repeat = 0.0
        self.soft_drop_grace_ms = 0.0
        game.soft_drop()

    def on_soft_drop_release(self):
        self.soft_drop_hold = False
        self.soft_drop_repeat = 0.0
        self.soft_drop_grace_ms = 0.0

    def update(self, game: TetrisGame, dt_ms: float):
        if game.spawn_seq != self.last_spawn_seq:
            self.last_spawn_seq = game.spawn_seq
            self.soft_drop_repeat = 0.0
            if self.soft_drop_hold:
                # Require a fresh SDF interval for new spawned piece.
                self.soft_drop_grace_ms = float(max(1, int(game.gameplay.sdf_ms)))
            else:
                self.soft_drop_grace_ms = 0.0

        das = game.gameplay.das_ms
        arr = game.gameplay.arr_ms
        if self.left_hold and not self.right_hold:
            self.left_elapsed += dt_ms
            if self.left_elapsed >= das:
                self.left_repeat += dt_ms
                step_ms = max(1, arr)
                while self.left_repeat >= step_ms:
                    game.move_left()
                    self.left_repeat -= step_ms
        elif self.right_hold and not self.left_hold:
            self.right_elapsed += dt_ms
            if self.right_elapsed >= das:
                self.right_repeat += dt_ms
                step_ms = max(1, arr)
                while self.right_repeat >= step_ms:
                    game.move_right()
                    self.right_repeat -= step_ms

        if self.soft_drop_hold:
            if self.soft_drop_grace_ms > 0:
                self.soft_drop_grace_ms = max(0.0, self.soft_drop_grace_ms - dt_ms)
                return
            self.soft_drop_repeat += dt_ms
            sdf_ms = max(1, int(game.gameplay.sdf_ms))
            while self.soft_drop_repeat >= sdf_ms:
                if not game.soft_drop():
                    self.soft_drop_repeat = 0.0
                    break
                self.soft_drop_repeat -= sdf_ms


def key_name(code: int) -> str:
    try:
        return pygame.key.name(code).upper()
    except Exception:
        return str(code)


def draw_text(surface, font, txt, x, y, color=TEXT):
    surface.blit(font.render(txt, True, color), (x, y))


def draw_center_text(surface, font, txt, x, y, w, color=TEXT):
    img = font.render(txt, True, color)
    surface.blit(img, (x + (w - img.get_width()) // 2, y))


def fit_text(font, txt: str, max_width: int) -> str:
    if font.size(txt)[0] <= max_width:
        return txt
    if max_width <= font.size("...")[0]:
        return "..."
    out = txt
    while out and font.size(out + "...")[0] > max_width:
        out = out[:-1]
    return (out + "...") if out else "..."


def draw_text_fit(surface, font, txt, x, y, max_width, color=TEXT):
    surface.blit(font.render(fit_text(font, txt, max_width), True, color), (x, y))


def draw_block(surface, x, y, size: int, color, ghost=False):
    if ghost:
        block = pygame.Surface((size - 1, size - 1), pygame.SRCALPHA)
        block.fill((*color, GHOST_ALPHA))
        surface.blit(block, (x, y))
    else:
        pygame.draw.rect(surface, color, (x, y, size - 1, size - 1), border_radius=max(2, size // 8))


def draw_board(screen, game: TetrisGame, layout: dict, board_base: pygame.Surface):
    board_x = layout["board_x"]
    board_y = layout["board_y"]
    cell = layout["cell"]
    pygame.draw.rect(screen, PANEL, (board_x - 8, board_y - 8, layout["board_w"] + 16, layout["board_h"] + 16), border_radius=10)
    screen.blit(board_base, (board_x, board_y))
    for y in range(VISIBLE_HEIGHT):
        by = y + HIDDEN_ROWS
        for x in range(BOARD_WIDTH):
            c = game.board[by][x]
            if c is not None:
                draw_block(screen, board_x + x * cell, board_y + y * cell, cell, COLORS[c])

    if game.gameplay.ghost_piece:
        gy = game.ghost_y()
        for x, y in game._cells(game.current.x, gy, game.current.rotation):
            if y >= HIDDEN_ROWS:
                draw_block(screen, board_x + x * cell, board_y + (y - HIDDEN_ROWS) * cell, cell, COLORS[game.current.kind], ghost=True)

    for x, y in game._cells(game.current.x, game.current.y, game.current.rotation):
        if y >= HIDDEN_ROWS:
            draw_block(screen, board_x + x * cell, board_y + (y - HIDDEN_ROWS) * cell, cell, COLORS[game.current.kind])


def draw_mini_piece(screen, kind: str, x: int, y: int, cell=18):
    from .pieces import ROTATIONS

    matrix = ROTATIONS[kind][0]
    for yy in range(4):
        for xx in range(4):
            if matrix[yy][xx]:
                pygame.draw.rect(
                    screen,
                    COLORS[kind],
                    (x + xx * cell, y + yy * cell, cell - 1, cell - 1),
                    border_radius=3,
                )


def draw_board_in_rect(screen, game: TetrisGame, rect: pygame.Rect, show_ghost: bool = True):
    cell = max(8, min(rect.w // BOARD_WIDTH, rect.h // VISIBLE_HEIGHT))
    board_w = BOARD_WIDTH * cell
    board_h = VISIBLE_HEIGHT * cell
    ox = rect.x + (rect.w - board_w) // 2
    oy = rect.y + (rect.h - board_h) // 2
    pygame.draw.rect(screen, PANEL, (ox - 4, oy - 4, board_w + 8, board_h + 8), border_radius=8)
    for y in range(VISIBLE_HEIGHT):
        by = y + HIDDEN_ROWS
        for x in range(BOARD_WIDTH):
            c = game.board[by][x]
            px = ox + x * cell
            py = oy + y * cell
            if c is None:
                pygame.draw.rect(screen, (40, 47, 61), (px, py, cell - 1, cell - 1), border_radius=max(1, cell // 10))
            else:
                draw_block(screen, px, py, cell, COLORS.get(c, (120, 120, 120)))

    if show_ghost and game.gameplay.ghost_piece:
        gy = game.ghost_y()
        for x, y in game._cells(game.current.x, gy, game.current.rotation):
            if y >= HIDDEN_ROWS:
                draw_block(screen, ox + x * cell, oy + (y - HIDDEN_ROWS) * cell, cell, COLORS[game.current.kind], ghost=True)

    for x, y in game._cells(game.current.x, game.current.y, game.current.rotation):
        if y >= HIDDEN_ROWS:
            draw_block(screen, ox + x * cell, oy + (y - HIDDEN_ROWS) * cell, cell, COLORS[game.current.kind])


def draw_vs_match(
    screen,
    title_font,
    font,
    small,
    battle: BotBattle,
    player_wins: int,
    bot_wins: int,
    first_to: int,
    phase_text: str = "",
    phase_color=ACCENT,
    phase_alpha: float = 0.0,
):
    sw, sh = screen.get_width(), screen.get_height()
    screen.fill(BG)
    draw_center_text(screen, small, "VS BOT", 0, 12, sw, ACCENT)
    draw_center_text(screen, small, f"FIRST TO {first_to}", 0, 30, sw, MUTED)
    score_text = f"{player_wins}  -  {bot_wins}"
    draw_center_text(screen, font, score_text, 0, 46, sw, TEXT)

    margin = max(12, int(sw * 0.018))
    top = max(48, int(sh * 0.08))
    bottom = max(46, int(sh * 0.08))
    side_w = max(84, min(128, int(sw * 0.095)))
    col_gap = max(8, int(sw * 0.008))
    center_gap = max(22, int(sw * 0.028))

    cell_h = int((sh - top - bottom) / VISIBLE_HEIGHT)
    cell_w = int((sw - margin * 2 - center_gap - side_w * 4 - col_gap * 6) / (BOARD_WIDTH * 2))
    cell = max(12, min(28, cell_h, cell_w))
    board_w = BOARD_WIDTH * cell
    board_h = VISIBLE_HEIGHT * cell
    # Slightly shrink for cleaner spacing similar to solo.
    board_w = int(board_w * 0.94)
    board_h = int(board_h * 0.94)

    group_w = side_w * 2 + col_gap * 2 + board_w
    total_w = group_w * 2 + center_gap
    start_x = (sw - total_w) // 2
    top = (sh - board_h) // 2

    p_hold_col = pygame.Rect(start_x, top, side_w, board_h)
    p_board = pygame.Rect(p_hold_col.right + col_gap, top, board_w, board_h)
    p_next_col = pygame.Rect(p_board.right + col_gap, top, side_w, board_h)

    b_hold_col = pygame.Rect(p_next_col.right + center_gap, top, side_w, board_h)
    b_board = pygame.Rect(b_hold_col.right + col_gap, top, board_w, board_h)
    b_next_col = pygame.Rect(b_board.right + col_gap, top, side_w, board_h)

    draw_text(screen, small, "YOU", p_board.x, top - 24, TEXT)
    draw_text(screen, small, f"BOT {battle.bot_ctrl.target_pps:.2f} PPS", b_board.x, top - 24, MUTED)
    draw_board_in_rect(screen, battle.player, p_board, show_ghost=True)
    draw_board_in_rect(screen, battle.bot, b_board, show_ghost=False)

    def draw_incoming_bar(board_rect: pygame.Rect, pending_lines: int):
        bar_w = max(3, min(5, board_rect.w // 30))
        bx = board_rect.x - bar_w - 4
        by = board_rect.y
        bh = board_rect.h
        pygame.draw.rect(screen, (38, 20, 20), (bx, by, bar_w, bh), border_radius=3)
        if pending_lines > 0:
            fill_h = max(4, min(bh, int((pending_lines / 20.0) * bh)))
            pygame.draw.rect(screen, (220, 60, 60), (bx, by + bh - fill_h, bar_w, fill_h), border_radius=3)
            draw_text_fit(screen, small, str(pending_lines), bx - 10, by - 18, 30, WARN)

    draw_incoming_bar(p_board, battle.pending_player_lines())
    draw_incoming_bar(b_board, battle.pending_bot_lines())

    mini = max(6, int(cell * 0.58))
    hold_h = mini * 4 + 12
    next_h = min(board_h - 20, max(mini * 11 + 14, int(board_h * 0.52)))
    stat_h = max(72, board_h - hold_h - 8)
    p_hold = pygame.Rect(p_hold_col.x, p_hold_col.y, p_hold_col.w, hold_h)
    p_info = pygame.Rect(p_hold_col.x, p_hold.bottom + 8, p_hold_col.w, stat_h)
    p_next = pygame.Rect(p_next_col.x, p_next_col.y, p_next_col.w, next_h)

    b_hold = pygame.Rect(b_hold_col.x, b_hold_col.y, b_hold_col.w, hold_h)
    b_info = pygame.Rect(b_hold_col.x, b_hold.bottom + 8, b_hold_col.w, stat_h)
    b_next = pygame.Rect(b_next_col.x, b_next_col.y, b_next_col.w, next_h)

    def draw_side_stack(game: TetrisGame, hold_rect: pygame.Rect, next_rect: pygame.Rect, info_rect: pygame.Rect, title_color):
        for r, label in [(hold_rect, "HOLD"), (next_rect, "NEXT"), (info_rect, "INFO")]:
            pygame.draw.rect(screen, PANEL, r, border_radius=8)
            pygame.draw.rect(screen, (48, 58, 78), r, 2, border_radius=8)
            draw_text_fit(screen, small, label, r.x + 6, r.y - 16, r.w - 10, MUTED)
        if game.hold_kind:
            draw_mini_piece(screen, game.hold_kind, hold_rect.x + (hold_rect.w - mini * 4) // 2, hold_rect.y + 7, mini)
        mini_n = max(6, mini - 2)
        step = max(mini_n * 2 + 2, (next_rect.h - 12) // 5)
        for i, k in enumerate(game.queue[:5]):
            draw_mini_piece(screen, k, next_rect.x + (next_rect.w - mini_n * 4) // 2, next_rect.y + 6 + i * step, mini_n // 2 + 2)
        draw_text_fit(screen, small, f"PPS {game.pps():.2f}", info_rect.x + 6, info_rect.y + 6, info_rect.w - 12, title_color)
        draw_text_fit(screen, small, f"DMG {game.attack_total}", info_rect.x + 6, info_rect.y + 24, info_rect.w - 12, TEXT)
        draw_text_fit(screen, small, f"B2B x{game.b2b_chain}", info_rect.x + 6, info_rect.y + 42, info_rect.w - 12, ACCENT if game.b2b_chain > 0 else MUTED)
        draw_text_fit(screen, small, f"ATK +{game.last_attack}", info_rect.x + 6, info_rect.y + 60, info_rect.w - 12, WARN if game.last_attack > 0 else MUTED)
        draw_text_fit(screen, small, game.last_clear_label, info_rect.x + 6, info_rect.bottom - 18, info_rect.w - 12, title_color)

    draw_side_stack(battle.player, p_hold, p_next, p_info, TEXT)
    draw_side_stack(battle.bot, b_hold, b_next, b_info, MUTED)

    status = ""
    if first_to > 1:
        if player_wins == first_to - 1 and bot_wins == first_to - 1:
            status = "TIE BREAKER"
        elif player_wins == first_to - 1 and player_wins > bot_wins:
            status = "MATCH POINT - YOU"
        elif bot_wins == first_to - 1 and bot_wins > player_wins:
            status = "MATCH POINT - BOT"
    if status:
        draw_center_text(screen, small, status, 0, 74, sw, WARN if "TIE" in status else ACCENT)

    draw_center_text(screen, small, "ESC x2 Menu   P Pause   F11 Fullscreen", 0, sh - max(28, int(sh * 0.05)), sw, MUTED)

    if phase_text and phase_alpha > 0:
        txt = title_font.render(phase_text, True, phase_color)
        txt.set_alpha(max(0, min(255, int(phase_alpha))))
        screen.blit(txt, ((sw - txt.get_width()) // 2, int(sh * 0.42)))

    if battle.state.over and not (phase_text and phase_text.startswith("MATCH")):
        draw_center_text(screen, title_font, f"{battle.state.winner} Wins", 0, int(sh * 0.44), sw, ACCENT if battle.state.winner == "Player" else WARN)
        draw_center_text(screen, small, "ENTER Menu", 0, int(sh * 0.52), sw, MUTED)


def new_vs_totals() -> dict:
    return {
        "pieces": 0,
        "keys": 0,
        "lines": 0,
        "damage": 0,
        "time": 0.0,
        "max_combo": 0,
        "max_b2b": 0,
    }


def merge_vs_totals(dst: dict, game: TetrisGame) -> None:
    dst["pieces"] += game.pieces_placed
    dst["keys"] += game.keys_pressed
    dst["lines"] += game.lines_cleared
    dst["damage"] += game.attack_total
    dst["time"] += game.elapsed()
    dst["max_combo"] = max(dst["max_combo"], game.max_combo)
    dst["max_b2b"] = max(dst["max_b2b"], game.max_b2b_chain)


def draw_vs_break(screen, title_font, font, small, player_wins: int, bot_wins: int, first_to: int, round_winner: str, round_idx: int, rem_ms: int, now_ms: int):
    sw, sh = screen.get_width(), screen.get_height()
    screen.fill((11, 14, 20))
    pulse = 0.5 + 0.5 * ((now_ms % 900) / 900.0)
    for i in range(7):
        w = int(sw * (0.18 + i * 0.11))
        h = max(2, int((i + 1) * (2.2 + pulse * 1.8)))
        y = int(sh * (0.30 + i * 0.07))
        x = (sw - w) // 2
        col = (24 + i * 10, 35 + i * 9, 52 + i * 8)
        pygame.draw.rect(screen, col, (x, y, w, h), border_radius=3)

    is_opening = round_idx <= 0
    c = ACCENT if round_winner == "Player" else WARN if round_winner == "Bot" else MUTED
    header = "GET READY" if is_opening else ("ROUND WON" if round_winner == "Player" else "ROUND LOST" if round_winner == "Bot" else "ROUND DRAW")
    draw_center_text(screen, title_font, header, 0, int(sh * 0.20), sw, c)
    subtitle = f"MATCH START  |  FIRST TO {first_to}" if is_opening else f"ROUND {round_idx}  |  FIRST TO {first_to}"
    draw_center_text(screen, small, subtitle, 0, int(sh * 0.29), sw, MUTED)
    draw_center_text(screen, font, f"{player_wins}  -  {bot_wins}", 0, int(sh * 0.34), sw, TEXT)

    intro_ms = max(0, VS_BREAK_MS - VS_COUNTDOWN_MS)
    countdown_rem = max(0, rem_ms - intro_ms)
    countdown = max(1, min(5, (countdown_rem + 999) // 1000))
    draw_center_text(screen, small, "NEXT ROUND IN" if countdown_rem > 0 else "READY", 0, int(sh * 0.50), sw, MUTED)
    ring_r = max(42, int(min(sw, sh) * 0.08))
    cx = sw // 2
    cy = int(sh * 0.62)
    pygame.draw.circle(screen, (34, 42, 58), (cx, cy), ring_r + 8, 4)
    pygame.draw.circle(screen, (58, 75, 102), (cx, cy), ring_r + 2, 2)
    shown = str(countdown) if countdown_rem > 0 else "GO"
    txt = title_font.render(shown, True, c)
    screen.blit(txt, (cx - txt.get_width() // 2, cy - txt.get_height() // 2))
    draw_center_text(screen, small, "Prepare", 0, int(sh * 0.74), sw, MUTED)


def draw_vs_result_page(screen, title_font, font, small, player_wins: int, bot_wins: int, first_to: int, player_totals: dict, bot_totals: dict, round_log: list[dict], now_ms: int):
    sw, sh = screen.get_width(), screen.get_height()
    win = player_wins >= first_to
    base = (10, 24, 20) if win else (28, 12, 14)
    screen.fill(base)
    pulse = 0.65 + 0.35 * ((now_ms % 1200) / 1200.0)
    for i in range(11):
        w = int(sw * (0.18 + i * 0.065))
        h = max(2, int(2 + i * 1.5))
        x = (sw - w) // 2
        y = int(sh * 0.09 + i * sh * 0.045)
        col = (22 + i * 4, 70 + i * 8, 58 + i * 4) if win else (70 + i * 7, 30 + i * 3, 34 + i * 3)
        pygame.draw.rect(screen, col, (x, y, w, h), border_radius=3)

    head = "VICTORY" if win else "DEFEAT"
    hc = ACCENT if win else WARN
    draw_center_text(screen, title_font, head, 0, int(sh * 0.05), sw, hc)
    draw_center_text(screen, small, f"FINAL SCORE  {player_wins} - {bot_wins}    FIRST TO {first_to}", 0, int(sh * 0.13), sw, TEXT)

    card_w = min(int(sw * 0.86), 980)
    card_h = min(int(sh * 0.58), 520)
    card_x = (sw - card_w) // 2
    card_y = int(sh * 0.20)
    pygame.draw.rect(screen, (24, 30, 40), (card_x, card_y, card_w, card_h), border_radius=14)
    pygame.draw.rect(screen, (58, 72, 96), (card_x, card_y, card_w, card_h), 2, border_radius=14)

    mid = card_x + card_w // 2
    pad = 24
    draw_text_fit(screen, font, "YOU", card_x + pad, card_y + 14, card_w // 2 - pad * 2, ACCENT)
    draw_text_fit(screen, font, "BOT", mid + pad, card_y + 14, card_w // 2 - pad * 2, WARN)

    def safe_div(a: float, b: float) -> float:
        return a / b if b > 0 else 0.0

    rows = [
        ("ROUNDS", str(player_wins), str(bot_wins)),
        ("PIECES", str(player_totals["pieces"]), str(bot_totals["pieces"])),
        ("PPS", f"{safe_div(player_totals['pieces'], player_totals['time']):.2f}", f"{safe_div(bot_totals['pieces'], bot_totals['time']):.2f}"),
        ("KEYS", str(player_totals["keys"]), str(bot_totals["keys"])),
        ("KPP", f"{safe_div(player_totals['keys'], player_totals['pieces']):.2f}", f"{safe_div(bot_totals['keys'], bot_totals['pieces']):.2f}"),
        ("LINES", str(player_totals["lines"]), str(bot_totals["lines"])),
        ("DMG", str(player_totals["damage"]), str(bot_totals["damage"])),
        ("MAX COMBO", str(player_totals["max_combo"]), str(bot_totals["max_combo"])),
        ("MAX B2B", str(player_totals["max_b2b"]), str(bot_totals["max_b2b"])),
    ]
    row_h = max(24, int((card_h - 88) / (len(rows) + 1)))
    y = card_y + 52
    for label, lv, rv in rows:
        draw_text_fit(screen, small, label, mid - 90, y, 180, MUTED)
        draw_text_fit(screen, small, lv, card_x + pad, y, card_w // 2 - pad * 2, TEXT)
        draw_text_fit(screen, small, rv, mid + pad, y, card_w // 2 - pad * 2, TEXT)
        y += row_h

    line_y = card_y + card_h + 12
    draw_text_fit(screen, small, "ROUND LOG", card_x, line_y, card_w, MUTED)
    log_txt = "  ".join([f"R{i + 1}:{r['winner'][0]}" for i, r in enumerate(round_log[-12:])])
    draw_text_fit(screen, small, log_txt if log_txt else "-", card_x, line_y + 20, card_w, TEXT)

    alpha = int(150 + 105 * pulse)
    glow = pygame.Surface((sw, max(24, int(sh * 0.06))), pygame.SRCALPHA)
    glow.fill((76, 212, 166, alpha) if win else (243, 115, 115, alpha))
    screen.blit(glow, (0, sh - glow.get_height()))
    draw_center_text(screen, small, "ENTER MENU", 0, sh - max(28, int(sh * 0.045)), sw, (8, 10, 16))

def draw_side_info(screen, font, small, game: TetrisGame, layout: dict):
    left_x = layout["left_x"]
    right_x = layout["right_x"]
    hold_rect = layout["hold_rect"]
    atk_rect = layout["atk_rect"]
    stats_rect = layout["stats_rect"]
    next_rect = layout["next_rect"]

    draw_text(screen, small, "HOLD", hold_rect.x, hold_rect.y - max(20, layout["cell"] // 2), MUTED)
    pygame.draw.rect(screen, PANEL, hold_rect, border_radius=10)
    pygame.draw.rect(screen, (48, 58, 78), hold_rect, 2, border_radius=10)
    if game.hold_kind:
        mini = max(12, int(layout["cell"] * 0.58))
        draw_mini_piece(
            screen,
            game.hold_kind,
            hold_rect.x + (hold_rect.w - mini * 4) // 2,
            hold_rect.y + (hold_rect.h - mini * 4) // 2,
            mini,
        )

    # B2B / Damage panel (under Hold, above info card)
    pygame.draw.rect(screen, PANEL, atk_rect, border_radius=10)
    pygame.draw.rect(screen, (48, 58, 78), atk_rect, 2, border_radius=10)
    p = max(8, layout["cell"] // 3)
    line_h = max(20, int(small.get_height() * 1.15))
    draw_text(screen, small, f"B2B   x{game.b2b_chain}", atk_rect.x + p, atk_rect.y + p, ACCENT if game.b2b_chain > 0 else TEXT)
    draw_text(screen, small, f"MAX   x{game.max_b2b_chain}", atk_rect.x + p, atk_rect.y + p + line_h, MUTED)
    draw_text(screen, small, f"DMG   {game.attack_total}", atk_rect.x + p, atk_rect.y + p + line_h * 2)
    draw_text(screen, small, f"LAST  +{game.last_attack}", atk_rect.x + p, atk_rect.y + p + line_h * 3, WARN if game.last_attack > 0 else MUTED)
    draw_text_fit(screen, small, f"{game.last_attack_label}", atk_rect.x + p, atk_rect.bottom - line_h - p // 2, atk_rect.w - p * 2, MUTED)

    # Next queue
    draw_text(screen, small, "NEXT", next_rect.x, next_rect.y - max(20, layout["cell"] // 2), MUTED)
    pygame.draw.rect(screen, PANEL, next_rect, border_radius=10)
    pygame.draw.rect(screen, (48, 58, 78), next_rect, 2, border_radius=10)
    mini_next = max(10, int(layout["cell"] * 0.46))
    line_h = max(20, int(small.get_height() * 1.15))
    queue_h = max(120, next_rect.h - 20)
    y_step = max(mini_next * 4 + 4, queue_h // 5)
    for i, k in enumerate(game.queue[:5]):
        px = next_rect.x + (next_rect.w - mini_next * 4) // 2
        py = next_rect.y + 10 + i * y_step
        draw_mini_piece(screen, k, px, py, mini_next)

    # In-game info card (previous style + PPS)
    pygame.draw.rect(screen, PANEL, stats_rect, border_radius=10)
    pygame.draw.rect(screen, (48, 58, 78), stats_rect, 2, border_radius=10)
    p = max(8, layout["cell"] // 3)
    row_y = stats_rect.y + p
    line_h = max(20, int(small.get_height() * 1.15))
    draw_text_fit(screen, small, f"MODE   {game.mode.name.value}", stats_rect.x + p, row_y, stats_rect.w - p * 2)
    row_y += line_h
    draw_text_fit(screen, small, f"SCORE  {game.score}", stats_rect.x + p, row_y, stats_rect.w - p * 2)
    row_y += line_h
    draw_text_fit(screen, small, f"LINES  {game.lines_cleared}", stats_rect.x + p, row_y, stats_rect.w - p * 2)
    row_y += line_h
    draw_text_fit(screen, small, f"TIME   {game.elapsed():.2f}s", stats_rect.x + p, row_y, stats_rect.w - p * 2)
    row_y += line_h
    draw_text_fit(screen, small, f"PPS    {game.pps():.2f}", stats_rect.x + p, row_y, stats_rect.w - p * 2)
    row_y += line_h
    if game.mode not in (GameMode.SPRINT_40, GameMode.BLITZ):
        draw_text_fit(screen, small, f"LEVEL  {game.level}", stats_rect.x + p, row_y, stats_rect.w - p * 2)
        row_y += line_h
    if game.mode.time_limit_sec > 0:
        draw_text_fit(screen, small, f"LEFT   {game.remaining_time():.1f}s", stats_rect.x + p, row_y, stats_rect.w - p * 2, WARN if game.remaining_time() < 15 else TEXT)
        row_y += line_h
    if game.mode.target_lines > 0:
        draw_text_fit(screen, small, f"TARGET {max(0, game.mode.target_lines - game.lines_cleared)}", stats_rect.x + p, row_y, stats_rect.w - p * 2)
        row_y += line_h
    if game.last_clear_label and game.last_clear_label != "-":
        base_y = min(row_y, stats_rect.bottom - line_h * 2 - p)
        draw_text_fit(screen, small, game.last_clear_label, stats_rect.x + p, base_y, stats_rect.w - p * 2, ACCENT)
        extras = []
        if game.b2b_bonus_applied:
            extras.append("B2B")
        if game.combo > 0:
            extras.append(f"CMB {game.combo}")
        if game.last_attack > 0:
            extras.append(f"ATK {game.last_attack}")
        if extras:
            draw_text_fit(screen, small, " | ".join(extras), stats_rect.x + p, min(base_y + line_h, stats_rect.bottom - line_h - p), stats_rect.w - p * 2, MUTED)

    hints = ["ESC: Menu", "P: Pause", "R: Restart"]
    hints_y = next_rect.bottom + 8
    hint_line_h = max(14, int(small.get_height() * 1.05))
    available_h = max(30, layout["screen_h"] - layout["margin"] - hints_y)
    if available_h < len(hints) * hint_line_h:
        hint_line_h = max(11, available_h // len(hints))
    for i, hint in enumerate(hints):
        draw_text_fit(screen, small, hint, right_x + 6, hints_y + i * hint_line_h, layout["right_w"] - 12, MUTED)


def draw_menu(screen, title_font, font, small, index):
    sw = screen.get_width()
    sh = screen.get_height()
    modes = [GameMode.SPRINT_40, GameMode.BLITZ, GameMode.ZEN, GameMode.CUSTOM, GameMode.VS_BOT]
    screen.fill(BG)
    draw_center_text(screen, title_font, "LOCAL TETRIS", 0, int(sh * 0.12), sw)
    draw_center_text(screen, small, "Modern Guideline / TETR.IO-like Mechanics", 0, int(sh * 0.20), sw, MUTED)

    for i, mode in enumerate(modes):
        y = int(sh * 0.34) + i * int(max(44, sh * 0.075))
        color = ACCENT if i == index else TEXT
        draw_center_text(screen, font, mode.value, 0, y, sw, color)

    draw_center_text(screen, small, "ENTER Start   S Settings   Q Quit   F11 Fullscreen", 0, int(sh * 0.88), sw, MUTED)


def draw_result(screen, title_font, font, game: TetrisGame):
    sw = screen.get_width()
    sh = screen.get_height()
    screen.fill(BG)
    status = "Finished" if game.cleared_target or (game.mode.time_limit_sec > 0 and game.remaining_time() <= 0) else "Game Over"
    draw_center_text(screen, title_font, status, 0, int(sh * 0.07), sw)
    draw_center_text(screen, font, game.mode.name.value, 0, int(sh * 0.16), sw, MUTED)

    card_w = min(int(sw * 0.78), 860)
    card_h = min(int(sh * 0.62), 520)
    card_x = (sw - card_w) // 2
    card_y = int(sh * 0.24)
    pygame.draw.rect(screen, PANEL, (card_x, card_y, card_w, card_h), border_radius=14)
    pygame.draw.rect(screen, (52, 62, 84), (card_x, card_y, card_w, card_h), 2, border_radius=14)

    left = card_x + 28
    right = card_x + 390
    row_h = max(36, int(card_h * 0.11))
    draw_text(screen, font, f"SCORE  {game.score}", left, card_y + row_h * 0)
    draw_text(screen, font, f"LINES  {game.lines_cleared}", left, card_y + row_h * 1)
    draw_text(screen, font, f"TIME   {game.elapsed():.2f}s", left, card_y + row_h * 2)
    draw_text(screen, font, f"PIECES {game.pieces_placed}", left, card_y + row_h * 3)
    draw_text(screen, font, f"PPS    {game.pps():.3f}", left, card_y + row_h * 4)
    draw_text(screen, font, f"DMG    {game.attack_total}", left, card_y + row_h * 5)

    draw_text(screen, font, f"KEYS   {game.keys_pressed}", right, card_y + row_h * 0)
    draw_text(screen, font, f"KPP    {game.kpp():.3f}", right, card_y + row_h * 1)
    draw_text(screen, font, f"KPS    {game.kps():.3f}", right, card_y + row_h * 2)
    draw_text(screen, font, f"MAX CMB {game.max_combo}", right, card_y + row_h * 3)
    draw_text(screen, font, f"MAX B2B x{game.max_b2b_chain}", right, card_y + row_h * 4)
    draw_text(screen, font, f"B2B NOW x{game.b2b_chain}", right, card_y + row_h * 5, ACCENT if game.b2b_chain > 0 else TEXT)
    draw_text_fit(screen, font, f"CLEAR {game.last_clear_label}", right, card_y + row_h * 6, card_w // 2 - 40, ACCENT if game.last_clear_label != "-" else MUTED)
    draw_text_fit(screen, font, f"ATK TYPE {game.last_attack_label}", right, card_y + row_h * 7, card_w // 2 - 40, MUTED)

    draw_center_text(screen, font, "ENTER MENU   R RETRY   F11 FULLSCREEN", 0, int(sh * 0.92), sw, MUTED)


def settings_entries(cfg: UserConfig):
    return [
        ("gravity", "Gravity (cells/s)", "gameplay", "gravity", float, 0.05, 20.0, 0.05),
        ("lock_delay_ms", "Lock Delay (ms)", "gameplay", "lock_delay_ms", int, 50, 3000, 10),
        ("das_ms", "DAS (ms)", "gameplay", "das_ms", int, 0, 400, 5),
        ("arr_ms", "ARR (ms)", "gameplay", "arr_ms", int, 0, 100, 1),
        ("sdf_ms", "SDF (ms)", "gameplay", "sdf_ms", int, 1, 250, 1),
        ("ghost_piece", "Ghost Piece", "gameplay", "ghost_piece", bool, 0, 1, 1),
        ("allow_180", "Allow 180 Rotation", "gameplay", "allow_180", bool, 0, 1, 1),
        ("hold_enabled", "Hold Enabled", "gameplay", "hold_enabled", bool, 0, 1, 1),
        ("target_lines", "Custom Target Lines", "custom", "target_lines", int, 0, 500, 5),
        ("time_limit_sec", "Custom Time Limit (s)", "custom", "time_limit_sec", int, 0, 3600, 10),
        ("endless", "Custom Endless", "custom", "endless", bool, 0, 1, 1),
        ("pps", "Bot PPS", "bot", "pps", float, 0.2, 5.0, 0.05),
        ("first_to", "VS First To", "bot", "first_to", int, 1, 15, 1),
        ("left", "Bind Left", "bindings", "left", "key", 0, 0, 0),
        ("right", "Bind Right", "bindings", "right", "key", 0, 0, 0),
        ("soft_drop", "Bind Soft Drop", "bindings", "soft_drop", "key", 0, 0, 0),
        ("hard_drop", "Bind Hard Drop", "bindings", "hard_drop", "key", 0, 0, 0),
        ("rotate_cw", "Bind Rotate CW", "bindings", "rotate_cw", "key", 0, 0, 0),
        ("rotate_ccw", "Bind Rotate CCW", "bindings", "rotate_ccw", "key", 0, 0, 0),
        ("rotate_180", "Bind Rotate 180", "bindings", "rotate_180", "key", 0, 0, 0),
        ("hold", "Bind Hold", "bindings", "hold", "key", 0, 0, 0),
        ("pause", "Bind Pause", "bindings", "pause", "key", 0, 0, 0),
        ("restart", "Bind Restart", "bindings", "restart", "key", 0, 0, 0),
    ]


def get_obj(cfg: UserConfig, group: str):
    return getattr(cfg, group)


def render_settings(screen, title_font, font, small, cfg: UserConfig, idx: int, rebind_mode: bool):
    sw = screen.get_width()
    sh = screen.get_height()
    screen.fill(BG)
    draw_center_text(screen, title_font, "Settings", 0, 36, sw)
    draw_text(screen, small, f"Config file: {CONFIG_PATH.resolve()}", 28, 84, MUTED)
    entries = settings_entries(cfg)
    y0 = 122
    row_h = 26
    footer_y = sh - 52
    visible = max(6, (footer_y - y0 - 12) // row_h)
    scroll = max(0, min(idx - visible + 1, len(entries) - visible))
    for i in range(scroll, min(len(entries), scroll + visible)):
        _, label, group, field, kind, *_ = entries[i]
        obj = get_obj(cfg, group)
        val = getattr(obj, field)
        if kind == "key":
            vtxt = key_name(int(val))
        elif kind == bool:
            vtxt = "ON" if val else "OFF"
        elif kind == float:
            vtxt = f"{val:.2f}"
        else:
            vtxt = str(val)
        color = ACCENT if i == idx else TEXT
        draw_text(screen, font, f"{label:<24}", 70, y0 + (i - scroll) * row_h, color)
        draw_text(screen, font, vtxt, 500, y0 + (i - scroll) * row_h, color)

    if rebind_mode:
        draw_center_text(screen, font, "Press any key to bind. ESC to cancel.", 0, footer_y, sw, WARN)
    else:
        draw_center_text(screen, small, "UP/DOWN: Select  LEFT/RIGHT: Change  ENTER: Rebind Key  F5: Save  ESC: Back", 0, footer_y, sw, MUTED)


def adjust_entry(cfg: UserConfig, idx: int, direction: int):
    entries = settings_entries(cfg)
    _, _, group, field, kind, mn, mx, step = entries[idx]
    obj = get_obj(cfg, group)
    val = getattr(obj, field)
    if kind == bool:
        setattr(obj, field, not val)
    elif kind == int:
        setattr(obj, field, max(mn, min(mx, val + step * direction)))
    elif kind == float:
        nxt = val + step * direction
        nxt = max(mn, min(mx, nxt))
        setattr(obj, field, round(nxt, 3))


def create_game(cfg: UserConfig, mode: GameMode) -> TetrisGame:
    mc = mode_defaults(
        mode=mode,
        custom_lines=cfg.custom.target_lines,
        custom_time=cfg.custom.time_limit_sec,
        custom_endless=cfg.custom.endless,
    )
    return TetrisGame(cfg.gameplay, mc)


def run():
    pygame.init()
    pygame.display.set_caption("Local Tetris")
    info = pygame.display.Info()
    start_w = max(MIN_W, min(1280, info.current_w))
    start_h = max(MIN_H, min(800, info.current_h))
    fullscreen = False
    screen = pygame.display.set_mode((start_w, start_h), pygame.RESIZABLE)
    clock = pygame.time.Clock()
    layout = calc_layout(start_w, start_h)
    board_base = build_board_base(layout)
    title_font, font, small = make_fonts(layout["cell"])

    cfg = load_config()
    menu_idx = 0
    settings_idx = 0
    state = "menu"
    game = None
    battle = None
    selected_mode = GameMode.SPRINT_40
    repeat = InputRepeater()
    rebind_mode = False
    esc_guard_until = 0
    vs_player_wins = 0
    vs_bot_wins = 0
    vs_first_to = max(1, int(cfg.bot.first_to))
    vs_phase_text = ""
    vs_phase_color = ACCENT
    vs_phase_started_at = 0
    vs_break_until = 0
    vs_round_observe_until = 0
    vs_last_round_winner = ""
    vs_round_index = 0
    vs_round_log = []
    vs_player_totals = new_vs_totals()
    vs_bot_totals = new_vs_totals()

    modes = [GameMode.SPRINT_40, GameMode.BLITZ, GameMode.ZEN, GameMode.CUSTOM, GameMode.VS_BOT]

    while True:
        dt_ms = clock.tick(120)
        events = pygame.event.get()

        for event in events:
            if event.type == pygame.QUIT:
                save_config(cfg)
                pygame.quit()
                sys.exit(0)
            elif event.type == pygame.KEYDOWN and event.key == pygame.K_F11:
                fullscreen = not fullscreen
                if fullscreen:
                    screen = pygame.display.set_mode((info.current_w, info.current_h), pygame.FULLSCREEN)
                else:
                    screen = pygame.display.set_mode((start_w, start_h), pygame.RESIZABLE)
                layout = calc_layout(screen.get_width(), screen.get_height())
                board_base = build_board_base(layout)
                title_font, font, small = make_fonts(layout["cell"])
                continue
            elif event.type == pygame.VIDEORESIZE and not fullscreen:
                nw = max(MIN_W, event.w)
                nh = max(MIN_H, event.h)
                start_w, start_h = nw, nh
                screen = pygame.display.set_mode((nw, nh), pygame.RESIZABLE)
                layout = calc_layout(nw, nh)
                board_base = build_board_base(layout)
                title_font, font, small = make_fonts(layout["cell"])
                continue

            if state == "menu":
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_UP:
                        menu_idx = (menu_idx - 1) % len(modes)
                    elif event.key == pygame.K_DOWN:
                        menu_idx = (menu_idx + 1) % len(modes)
                    elif event.key == pygame.K_RETURN:
                        selected_mode = modes[menu_idx]
                        if selected_mode == GameMode.VS_BOT:
                            battle = BotBattle(cfg.gameplay, cfg.bot.pps)
                            vs_player_wins = 0
                            vs_bot_wins = 0
                            vs_first_to = max(1, int(cfg.bot.first_to))
                            vs_break_until = 0
                            vs_round_observe_until = 0
                            vs_last_round_winner = ""
                            vs_round_index = 0
                            vs_round_log = []
                            vs_player_totals = new_vs_totals()
                            vs_bot_totals = new_vs_totals()
                            vs_phase_text = ""
                            vs_phase_started_at = 0
                            game = None
                            repeat = InputRepeater()
                            vs_break_until = pygame.time.get_ticks() + VS_COUNTDOWN_MS
                            state = "vs_break"
                        else:
                            game = create_game(cfg, selected_mode)
                            battle = None
                            repeat = InputRepeater()
                            state = "play"
                    elif event.key == pygame.K_s:
                        state = "settings"
                    elif event.key == pygame.K_q:
                        save_config(cfg)
                        pygame.quit()
                        sys.exit(0)

            elif state == "settings":
                entries = settings_entries(cfg)
                _, _, group, field, kind, *_ = entries[settings_idx]
                if rebind_mode:
                    if event.type == pygame.KEYDOWN:
                        if event.key == pygame.K_ESCAPE:
                            rebind_mode = False
                        else:
                            setattr(get_obj(cfg, group), field, int(event.key))
                            rebind_mode = False
                else:
                    if event.type == pygame.KEYDOWN:
                        if event.key == pygame.K_UP:
                            settings_idx = max(0, settings_idx - 1)
                        elif event.key == pygame.K_DOWN:
                            settings_idx = min(len(entries) - 1, settings_idx + 1)
                        elif event.key == pygame.K_LEFT and kind != "key":
                            adjust_entry(cfg, settings_idx, -1)
                        elif event.key == pygame.K_RIGHT and kind != "key":
                            adjust_entry(cfg, settings_idx, 1)
                        elif event.key == pygame.K_RETURN and kind == "key":
                            rebind_mode = True
                        elif event.key == pygame.K_F5:
                            save_config(cfg)
                        elif event.key == pygame.K_ESCAPE:
                            save_config(cfg)
                            state = "menu"

            elif state == "play" and game:
                b = cfg.bindings
                if event.type == pygame.KEYDOWN:
                    tracked_keys = {
                        b.left, b.right, b.soft_drop, b.hard_drop, b.rotate_cw,
                        b.rotate_ccw, b.rotate_180, b.hold, b.pause, b.restart,
                    }
                    if event.key in tracked_keys:
                        game.register_key_press()
                    if event.key == b.left:
                        game.move_left()
                        repeat.on_press("left")
                    elif event.key == b.right:
                        game.move_right()
                        repeat.on_press("right")
                    elif event.key == b.soft_drop:
                        repeat.on_soft_drop_press(game)
                    elif event.key == b.hard_drop:
                        game.hard_drop()
                    elif event.key == b.rotate_cw:
                        game.rotate(1)
                    elif event.key == b.rotate_ccw:
                        game.rotate(-1)
                    elif event.key == b.rotate_180:
                        game.rotate(2)
                    elif event.key == b.hold:
                        game.hold()
                    elif event.key == b.pause:
                        repeat = InputRepeater()
                        state = "pause"
                    elif event.key == b.restart:
                        game = create_game(cfg, selected_mode)
                        repeat = InputRepeater()
                    elif event.key == pygame.K_ESCAPE:
                        now = pygame.time.get_ticks()
                        if now <= esc_guard_until:
                            esc_guard_until = 0
                            repeat = InputRepeater()
                            state = "menu"
                        else:
                            esc_guard_until = now + 1200
                elif event.type == pygame.KEYUP:
                    if event.key == b.left:
                        repeat.on_release("left")
                    elif event.key == b.right:
                        repeat.on_release("right")
                    elif event.key == b.soft_drop:
                        repeat.on_soft_drop_release()

            elif state == "play_vs" and battle:
                b = cfg.bindings
                player = battle.player
                if event.type == pygame.KEYDOWN:
                    tracked_keys = {
                        b.left, b.right, b.soft_drop, b.hard_drop, b.rotate_cw,
                        b.rotate_ccw, b.rotate_180, b.hold, b.pause,
                    }
                    if event.key in tracked_keys:
                        player.register_key_press()
                    if event.key == b.left:
                        player.move_left()
                        repeat.on_press("left")
                    elif event.key == b.right:
                        player.move_right()
                        repeat.on_press("right")
                    elif event.key == b.soft_drop:
                        repeat.on_soft_drop_press(player)
                    elif event.key == b.hard_drop:
                        player.hard_drop()
                    elif event.key == b.rotate_cw:
                        player.rotate(1)
                    elif event.key == b.rotate_ccw:
                        player.rotate(-1)
                    elif event.key == b.rotate_180:
                        player.rotate(2)
                    elif event.key == b.hold:
                        player.hold()
                    elif event.key == b.pause:
                        repeat = InputRepeater()
                        state = "pause_vs"
                    elif event.key == pygame.K_ESCAPE:
                        now = pygame.time.get_ticks()
                        if now <= esc_guard_until:
                            esc_guard_until = 0
                            repeat = InputRepeater()
                            state = "menu"
                        else:
                            esc_guard_until = now + 1200
                elif event.type == pygame.KEYUP:
                    if event.key == b.left:
                        repeat.on_release("left")
                    elif event.key == b.right:
                        repeat.on_release("right")
                    elif event.key == b.soft_drop:
                        repeat.on_soft_drop_release()

            elif state == "pause":
                if event.type == pygame.KEYDOWN:
                    if event.key == cfg.bindings.pause:
                        repeat = InputRepeater()
                        state = "play"
                    elif event.key == pygame.K_ESCAPE:
                        repeat = InputRepeater()
                        state = "menu"

            elif state == "pause_vs":
                if event.type == pygame.KEYDOWN:
                    if event.key == cfg.bindings.pause:
                        repeat = InputRepeater()
                        state = "play_vs"
                    elif event.key == pygame.K_ESCAPE:
                        repeat = InputRepeater()
                        state = "menu"

            elif state == "vs_break":
                if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    now = pygame.time.get_ticks()
                    if now <= esc_guard_until:
                        esc_guard_until = 0
                        repeat = InputRepeater()
                        state = "menu"
                    else:
                        esc_guard_until = now + 1200

            elif state == "vs_round_observe":
                if event.type == pygame.KEYDOWN and event.key == pygame.K_ESCAPE:
                    now = pygame.time.get_ticks()
                    if now <= esc_guard_until:
                        esc_guard_until = 0
                        repeat = InputRepeater()
                        state = "menu"
                    else:
                        esc_guard_until = now + 1200

            elif state == "result" and game:
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_RETURN:
                        state = "menu"
                    elif event.key == cfg.bindings.restart:
                        game = create_game(cfg, selected_mode)
                        repeat = InputRepeater()
                        state = "play"
            elif state == "result_vs" and battle:
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_RETURN:
                        state = "menu"

        screen.fill(BG)

        if state == "menu":
            draw_menu(screen, title_font, font, small, menu_idx)
        elif state == "settings":
            render_settings(screen, title_font, font, small, cfg, settings_idx, rebind_mode)
        elif state == "play" and game:
            repeat.update(game, dt_ms)
            game.tick(dt_ms)
            draw_board(screen, game, layout, board_base)
            draw_side_info(screen, font, small, game, layout)
            if pygame.time.get_ticks() <= esc_guard_until:
                draw_center_text(screen, small, "Press ESC again to return menu", 0, max(8, int(screen.get_height() * 0.02)), screen.get_width(), WARN)
            if game.is_finished():
                state = "result"
        elif state == "play_vs" and battle:
            now = pygame.time.get_ticks()
            repeat.update(battle.player, dt_ms)
            battle.player.tick(dt_ms)
            battle.tick(dt_ms)

            if battle.state.over:
                vs_round_index += 1
                vs_last_round_winner = battle.state.winner
                merge_vs_totals(vs_player_totals, battle.player)
                merge_vs_totals(vs_bot_totals, battle.bot)
                vs_round_log.append(
                    {
                        "winner": battle.state.winner or "Draw",
                        "p_atk": battle.player.attack_total,
                        "b_atk": battle.bot.attack_total,
                        "p_pps": battle.player.pps(),
                        "b_pps": battle.bot.pps(),
                    }
                )

                if battle.state.winner == "Player":
                    vs_player_wins += 1
                    vs_phase_text = "ROUND WIN"
                    vs_phase_color = ACCENT
                elif battle.state.winner == "Bot":
                    vs_bot_wins += 1
                    vs_phase_text = "ROUND LOST"
                    vs_phase_color = WARN
                else:
                    vs_phase_text = "ROUND DRAW"
                    vs_phase_color = MUTED
                vs_phase_started_at = now
                vs_round_observe_until = now + VS_ROUND_BUFFER_MS
                state = "vs_round_observe"

            phase_alpha = 0.0
            if vs_phase_text:
                elapsed = now - vs_phase_started_at
                phase_alpha = 255.0 * max(0.0, min(1.0, 1.0 - (elapsed / 850.0)))
            if battle.state.over:
                # Avoid overlapping center labels such as "ROUND LOST" and "BOT Wins".
                phase_alpha = 0.0
            draw_vs_match(
                screen,
                title_font,
                font,
                small,
                battle,
                vs_player_wins,
                vs_bot_wins,
                vs_first_to,
                vs_phase_text,
                vs_phase_color,
                phase_alpha,
            )
            if pygame.time.get_ticks() <= esc_guard_until:
                draw_center_text(screen, small, "Press ESC again to return menu", 0, max(8, int(screen.get_height() * 0.02)), screen.get_width(), WARN)
        elif state == "vs_round_observe" and battle:
            now = pygame.time.get_ticks()
            draw_vs_match(
                screen,
                title_font,
                font,
                small,
                battle,
                vs_player_wins,
                vs_bot_wins,
                vs_first_to,
                "",
                vs_phase_color,
                0.0,
            )
            remain = max(0, (vs_round_observe_until - now + 999) // 1000)
            sw = screen.get_width()
            sh = screen.get_height()
            box_h = max(26, int(sh * 0.045))
            box_y = sh - box_h - max(40, int(sh * 0.07))
            overlay = pygame.Surface((sw, box_h), pygame.SRCALPHA)
            overlay.fill((10, 12, 16, 180))
            screen.blit(overlay, (0, box_y))
            draw_center_text(screen, small, f"Observe board: {remain}s", 0, box_y + max(4, (box_h - small.get_height()) // 2), sw, MUTED)
            if now >= vs_round_observe_until:
                if vs_player_wins >= vs_first_to or vs_bot_wins >= vs_first_to:
                    state = "result_vs"
                else:
                    vs_break_until = now + VS_BREAK_MS
                    state = "vs_break"
        elif state == "vs_break" and battle:
            now = pygame.time.get_ticks()
            rem_ms = max(0, vs_break_until - now)
            draw_vs_break(
                screen,
                title_font,
                font,
                small,
                vs_player_wins,
                vs_bot_wins,
                vs_first_to,
                vs_last_round_winner,
                vs_round_index,
                rem_ms,
                now,
            )
            if pygame.time.get_ticks() <= esc_guard_until:
                draw_center_text(screen, small, "Press ESC again to return menu", 0, max(8, int(screen.get_height() * 0.02)), screen.get_width(), WARN)
            if rem_ms <= 0:
                vs_phase_text = ""
                vs_phase_started_at = 0
                repeat = InputRepeater()
                if vs_round_index > 0:
                    battle = BotBattle(cfg.gameplay, cfg.bot.pps)
                state = "play_vs"
        elif state == "pause" and game:
            draw_board(screen, game, layout, board_base)
            draw_side_info(screen, font, small, game, layout)
            draw_center_text(screen, title_font, "PAUSED", 0, int(screen.get_height() * 0.40), screen.get_width())
            draw_center_text(screen, small, "Press Pause key to continue", 0, int(screen.get_height() * 0.50), screen.get_width(), MUTED)
        elif state == "pause_vs" and battle:
            draw_vs_match(screen, title_font, font, small, battle, vs_player_wins, vs_bot_wins, vs_first_to)
            draw_center_text(screen, title_font, "PAUSED", 0, int(screen.get_height() * 0.40), screen.get_width())
            draw_center_text(screen, small, "Press Pause key to continue", 0, int(screen.get_height() * 0.50), screen.get_width(), MUTED)
        elif state == "result" and game:
            draw_result(screen, title_font, font, game)
        elif state == "result_vs" and battle:
            now = pygame.time.get_ticks()
            draw_vs_result_page(
                screen,
                title_font,
                font,
                small,
                vs_player_wins,
                vs_bot_wins,
                vs_first_to,
                vs_player_totals,
                vs_bot_totals,
                vs_round_log,
                now,
            )

        pygame.display.flip()


def export_default_config() -> None:
    cfg = load_config()
    CONFIG_PATH.write_text(json.dumps(asdict(cfg), indent=2), encoding="utf-8")
