from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pygame

CONFIG_PATH = Path("config.json")


def _key(name: str) -> int:
    return pygame.key.key_code(name)


@dataclass
class Bindings:
    left: int = field(default_factory=lambda: _key("left"))
    right: int = field(default_factory=lambda: _key("right"))
    soft_drop: int = field(default_factory=lambda: _key("down"))
    hard_drop: int = field(default_factory=lambda: _key("space"))
    rotate_cw: int = field(default_factory=lambda: _key("up"))
    rotate_ccw: int = field(default_factory=lambda: _key("z"))
    rotate_180: int = field(default_factory=lambda: _key("a"))
    hold: int = field(default_factory=lambda: _key("c"))
    pause: int = field(default_factory=lambda: _key("p"))
    restart: int = field(default_factory=lambda: _key("r"))


@dataclass
class Gameplay:
    gravity: float = 1.0
    lock_delay_ms: int = 500
    das_ms: int = 120
    arr_ms: int = 20
    sdf_ms: int = 35
    ghost_piece: bool = True
    allow_180: bool = True
    hold_enabled: bool = True


@dataclass
class CustomMode:
    target_lines: int = 60
    time_limit_sec: int = 0
    start_level: int = 1
    endless: bool = False


@dataclass
class BotConfig:
    pps: float = 1.2
    first_to: int = 3


@dataclass
class UserConfig:
    bindings: Bindings = field(default_factory=Bindings)
    gameplay: Gameplay = field(default_factory=Gameplay)
    custom: CustomMode = field(default_factory=CustomMode)
    bot: BotConfig = field(default_factory=BotConfig)


def _update_dataclass(obj, src: dict) -> None:
    for k, v in src.items():
        if not hasattr(obj, k):
            continue
        if hasattr(getattr(obj, k), "__dataclass_fields__") and isinstance(v, dict):
            _update_dataclass(getattr(obj, k), v)
        else:
            setattr(obj, k, v)


def load_config() -> UserConfig:
    cfg = UserConfig()
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            _update_dataclass(cfg, data)
        except (json.JSONDecodeError, OSError, TypeError, ValueError):
            pass
    return cfg


def save_config(cfg: UserConfig) -> None:
    data = asdict(cfg)
    CONFIG_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
